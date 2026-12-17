"""The local web app. Runs only on this computer (127.0.0.1) unless you change VOIGHT_HOST."""
from __future__ import annotations

import threading
import traceback
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, anonymize, compare, config, db, evals, export, media, pipeline, providers, tracing

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Voight Comp", version=__version__)
db.init()

# ---------------------------------------------------------------- background jobs

JOBS: dict[str, dict[str, Any]] = {}


def start_job(label: str, steps: list, study_id: int | None = None) -> str:
    """Run (name, function) steps one after another in a thread. The app polls /api/jobs/{id}."""
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"id": job_id, "label": label, "study_id": study_id, "status": "running", "done": 0,
                    "total": len(steps), "current": "", "errors": [], "results": []}

    def work():
        job = JOBS[job_id]
        for name, fn in steps:
            job["current"] = name
            try:
                job["results"].append(fn())
            except Exception as exc:
                job["errors"].append(f"{name}: {exc}")
                traceback.print_exc()
            job["done"] += 1
        job["status"] = "failed" if job["errors"] and len(job["errors"]) == len(steps) else "done"
        job["current"] = ""

    if steps:  # with no steps, the caller runs the work and updates the job itself
        threading.Thread(target=work, daemon=True).start()
    return job_id


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(404, "No such job (the app may have restarted).")
    return JOBS[job_id]


@app.get("/api/jobs")
def list_jobs():
    return [j for j in JOBS.values() if j["status"] == "running"]


# ---------------------------------------------------------------- status


@app.get("/api/status")
def status():
    return {"version": __version__, "providers": providers.available(), "tracing": tracing.status(),
            "name_finder": anonymize.ner_available(), "whisper": media.whisper_info(),
            "vision_model": media.vision_model(), "storage": media.storage_report()}


# ---------------------------------------------------------------- studies, context, glossary


class StudyIn(BaseModel):
    name: str
    kind: str = "interviews"
    context: str = ""
    instructions: str = ""


class StudyPatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    context: str | None = None
    instructions: str | None = None


def _study(conn, study_id: int) -> dict:
    s = db.row(conn, "SELECT * FROM studies WHERE id = ?", (study_id,))
    if not s:
        raise HTTPException(404, "No such study")
    return s


@app.get("/api/studies")
def list_studies():
    with db.session() as conn:
        return db.rows(conn, "SELECT s.*, (SELECT COUNT(*) FROM transcripts t WHERE t.study_id = s.id) AS transcripts "
                             "FROM studies s WHERE s.kind != 'eval' ORDER BY s.id DESC")


@app.post("/api/studies")
def create_study(body: StudyIn):
    return {"id": pipeline.create_study(body.name.strip() or "Untitled study", body.kind, body.context, body.instructions)}


@app.get("/api/studies/{study_id}")
def get_study(study_id: int):
    with db.session() as conn:
        s = _study(conn, study_id)
        s["glossary"] = db.rows(conn, "SELECT * FROM glossary WHERE study_id = ? ORDER BY term", (study_id,))
        s["terms"] = db.rows(conn, "SELECT * FROM custom_terms WHERE study_id = ? ORDER BY term", (study_id,))
        s["lessons"] = db.rows(conn, "SELECT COUNT(*) AS n FROM corrections WHERE study_id = ? AND split = 'lesson'",
                               (study_id,))[0]["n"]
        return s


@app.patch("/api/studies/{study_id}")
def patch_study(study_id: int, body: StudyPatch):
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    with db.session() as conn:
        _study(conn, study_id)
        if changes:
            db.update(conn, "studies", study_id, changes)
    return {"ok": True}


@app.delete("/api/studies/{study_id}")
def delete_study(study_id: int):
    with db.session() as conn:
        paths = [r["media_path"] for r in db.rows(conn, "SELECT media_path FROM transcripts WHERE study_id = ?", (study_id,))]
        conn.execute("DELETE FROM studies WHERE id = ?", (study_id,))
    for p in paths:
        if p and Path(p).is_file():
            Path(p).unlink()
    return {"ok": True}


class GlossaryIn(BaseModel):
    term: str
    meaning: str = ""
    also_called: str = ""
    not_to_be_confused_with: str = ""


def _redetect(study_id: int) -> None:
    with db.session() as conn:
        ids = [r["id"] for r in db.rows(conn, "SELECT id FROM transcripts WHERE study_id = ? AND media_status = 'ready'",
                                        (study_id,))]
    for tid in ids:
        pipeline.detect_redactions(tid)


@app.post("/api/studies/{study_id}/glossary")
def add_glossary(study_id: int, body: GlossaryIn):
    with db.session() as conn:
        _study(conn, study_id)
        gid = db.insert(conn, "glossary", {"study_id": study_id, **body.model_dump(), "created_at": db.now()})
    _redetect(study_id)  # glossary words are never hidden
    return {"id": gid}


@app.delete("/api/glossary/{gid}")
def delete_glossary(gid: int):
    with db.session() as conn:
        g = db.row(conn, "SELECT study_id FROM glossary WHERE id = ?", (gid,))
        conn.execute("DELETE FROM glossary WHERE id = ?", (gid,))
    if g:
        _redetect(g["study_id"])
    return {"ok": True}


class TermIn(BaseModel):
    term: str
    action: str = "redact"  # redact | keep
    label: str = "OTHER"


@app.post("/api/studies/{study_id}/terms")
def add_term(study_id: int, body: TermIn):
    if body.action not in ("redact", "keep") or not body.term.strip():
        raise HTTPException(400, "Give a word and choose hide or keep.")
    pipeline.add_custom_term(study_id, body.term, body.action, body.label.upper())
    return {"ok": True}


@app.delete("/api/terms/{term_id}")
def delete_term(term_id: int):
    with db.session() as conn:
        t = db.row(conn, "SELECT study_id FROM custom_terms WHERE id = ?", (term_id,))
        conn.execute("DELETE FROM custom_terms WHERE id = ?", (term_id,))
    if t:
        _redetect(t["study_id"])
    return {"ok": True}


# ---------------------------------------------------------------- adding transcripts, files and links


@app.post("/api/studies/{study_id}/upload")
async def upload(study_id: int, files: list[UploadFile] = File(...), source_kind: str = "interview"):
    with db.session() as conn:
        _study(conn, study_id)
    added, errors = [], []
    limit = media.max_upload_bytes()
    for f in files:
        kind = media.kind_for(f.filename or "")
        tid = None
        try:
            if kind == "unknown":
                raise ValueError("this kind of file isn't supported yet")
            if kind == "text":
                data = await f.read()
                added.append(pipeline.add_file(study_id, f.filename, data, source_kind))
                continue
            title = Path(f.filename).stem.replace("_", " ")
            tid = media.create_pending(study_id, title, kind, filename=f.filename, source_kind=source_kind)
            dest = media.media_dir(study_id) / f"{tid}-{media.safe_name(f.filename)}"
            size = 0
            with open(dest, "wb") as out:
                while chunk := await f.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError(f"over the {limit // 2**20} MB limit")
                    out.write(chunk)
            with db.session() as conn:
                db.update(conn, "transcripts", tid, {"media_path": str(dest), "media_bytes": size})
            threading.Thread(target=media.process, args=(tid,), daemon=True).start()
            added.append(tid)
        except Exception as exc:
            if tid is not None:
                _delete_transcript(tid)
            errors.append(f"{f.filename}: {exc}")
    return {"added": added, "errors": errors}


class PasteIn(BaseModel):
    title: str
    text: str
    source_kind: str = "interview"


@app.post("/api/studies/{study_id}/paste")
def paste(study_id: int, body: PasteIn):
    if not body.text.strip():
        raise HTTPException(400, "Paste some text first.")
    return {"id": pipeline.add_transcript(study_id, body.title.strip() or "Pasted transcript", body.text,
                                          source_kind=body.source_kind)}


class LinksIn(BaseModel):
    urls: list[str]
    source_kind: str = "podcast"


@app.post("/api/studies/{study_id}/links")
def add_links(study_id: int, body: LinksIn):
    added = []
    for url in [u.strip() for u in body.urls if u.strip()]:
        tid = media.create_pending(study_id, url[:200], "link", source_url=url, source_kind=body.source_kind)
        threading.Thread(target=media.process, args=(tid,), daemon=True).start()
        added.append(tid)
    return {"added": added}


@app.get("/api/studies/{study_id}/transcripts")
def list_transcripts(study_id: int):
    with db.session() as conn:
        return db.rows(conn, "SELECT t.id, t.title, t.source_kind, t.source_url, t.filename, t.anon_status, "
                             "t.media_kind, t.media_status, t.media_error, t.media_bytes, t.duration_s, t.created_at, "
                             "LENGTH(t.raw_text) AS characters, "
                             "(SELECT COUNT(*) FROM redactions r WHERE r.transcript_id = t.id AND r.enabled = 1) AS hidden, "
                             "(SELECT COUNT(*) FROM summaries s WHERE s.transcript_id = t.id) AS summarized "
                             "FROM transcripts t WHERE t.study_id = ? ORDER BY t.id", (study_id,))


@app.get("/api/transcripts/{tid}")
def get_transcript(tid: int):
    with db.session() as conn:
        t = db.row(conn, "SELECT * FROM transcripts WHERE id = ?", (tid,))
        if not t:
            raise HTTPException(404, "No such transcript")
        t["redactions"] = db.rows(conn, "SELECT * FROM redactions WHERE transcript_id = ? ORDER BY label, token, original",
                                  (tid,))
        t["summary"] = db.row(conn, "SELECT * FROM summaries WHERE transcript_id = ?", (tid,))
        t["has_media"] = bool(t["media_path"]) and Path(t["media_path"]).is_file()
        return t


@app.get("/api/transcripts/{tid}/media")
def get_media(tid: int):
    with db.session() as conn:
        t = db.row(conn, "SELECT media_path FROM transcripts WHERE id = ?", (tid,))
    if not t or not t["media_path"] or not Path(t["media_path"]).is_file():
        raise HTTPException(404, "No original file kept for this item.")
    return FileResponse(t["media_path"])


class RedactionIn(BaseModel):
    enabled: bool


@app.post("/api/redactions/{rid}")
def toggle_redaction(rid: int, body: RedactionIn):
    return {"transcript_id": pipeline.set_redaction(rid, body.enabled)}


@app.post("/api/transcripts/{tid}/approve")
def approve(tid: int):
    try:
        pipeline.approve(tid)
    except pipeline.NotApproved as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


@app.post("/api/transcripts/{tid}/retry")
def retry(tid: int):
    with db.session() as conn:
        db.update(conn, "transcripts", tid, {"media_status": "processing", "media_error": ""})
    threading.Thread(target=media.process, args=(tid,), daemon=True).start()
    return {"ok": True}


def _delete_transcript(tid: int) -> None:
    with db.session() as conn:
        t = db.row(conn, "SELECT media_path FROM transcripts WHERE id = ?", (tid,))
        conn.execute("DELETE FROM transcripts WHERE id = ?", (tid,))
    if t and t["media_path"] and Path(t["media_path"]).is_file():
        Path(t["media_path"]).unlink()


@app.delete("/api/transcripts/{tid}")
def delete_transcript(tid: int):
    _delete_transcript(tid)
    return {"ok": True}


# ---------------------------------------------------------------- running the model


class RunIn(BaseModel):
    provider: str = "scripts"
    model: str | None = None
    transcript_ids: list[int] | None = None
    goal: str = ""


@app.post("/api/studies/{study_id}/summarize")
def summarize(study_id: int, body: RunIn):
    with db.session() as conn:
        rows = db.rows(conn, "SELECT id, title FROM transcripts WHERE study_id = ? AND anon_status = 'approved' "
                             "ORDER BY id", (study_id,))
    if body.transcript_ids:
        rows = [r for r in rows if r["id"] in body.transcript_ids]
    if not rows:
        raise HTTPException(400, "Approve at least one transcript on its review screen first.")
    steps = [(r["title"], lambda tid=r["id"]: pipeline.summarize(tid, body.provider, body.model)) for r in rows]
    return {"job": start_job("Summarize", steps, study_id)}


@app.post("/api/studies/{study_id}/synthesize")
def synthesize(study_id: int, body: RunIn):
    return {"job": start_job("Synthesize", [("Themes, insights and opportunities",
                                             lambda: pipeline.synthesize(study_id, body.provider, body.model, body.goal))],
                             study_id)}


class AskIn(BaseModel):
    question: str
    provider: str = "scripts"
    model: str | None = None


@app.post("/api/studies/{study_id}/ask")
def ask(study_id: int, body: AskIn):
    try:
        return pipeline.ask(study_id, body.question, body.provider, body.model)
    except (pipeline.NotApproved, ValueError) as exc:
        raise HTTPException(400, str(exc))
    except providers.ProviderError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/studies/{study_id}/results")
def results(study_id: int):
    with db.session() as conn:
        hs = db.rows(conn, "SELECT h.*, t.title FROM highlights h JOIN transcripts t ON t.id = h.transcript_id "
                           "WHERE h.study_id = ? ORDER BY h.transcript_id, h.id", (study_id,))
        by_id = {h["id"]: h for h in hs}
        for h in hs:
            h["tags"] = db.unj(h["tags_json"], [])

        def attach(items: list[dict], key: str = "highlight_ids_json") -> list[dict]:
            for it in items:
                it["quotes"] = [{"id": i, "quote": by_id[i]["quote"], "title": by_id[i]["title"]}
                                for i in db.unj(it.get(key), []) if i in by_id]
            return items

        insights = attach(db.rows(conn, "SELECT * FROM insights WHERE study_id = ? ORDER BY id", (study_id,)))
        ins_n = {ins["id"]: n for n, ins in enumerate(insights, 1)}
        opps = db.rows(conn, "SELECT * FROM opportunities WHERE study_id = ? ORDER BY id", (study_id,))
        for op in opps:
            op["insight_numbers"] = [ins_n[i] for i in db.unj(op["insight_ids_json"], []) if i in ins_n]
        return {
            "summaries": db.rows(conn, "SELECT s.*, t.title FROM summaries s JOIN transcripts t ON t.id = s.transcript_id "
                                       "WHERE t.study_id = ? ORDER BY t.id", (study_id,)),
            "themes": attach(db.rows(conn, "SELECT * FROM themes WHERE study_id = ? ORDER BY id", (study_id,))),
            "insights": insights, "opportunities": opps, "highlights": hs,
        }


# ---------------------------------------------------------------- feedback


class RateIn(BaseModel):
    item_type: str
    item_id: int
    value: int


@app.post("/api/rate")
def rate(body: RateIn):
    if body.item_type not in pipeline.ITEM_TABLES or body.value not in (-1, 0, 1):
        raise HTTPException(400, "Bad rating")
    pipeline.rate(body.item_type, body.item_id, body.value)
    return {"ok": True}


class CorrectIn(BaseModel):
    item_type: str
    item_id: int
    corrected_text: str
    reason: str = ""
    glossary_term: GlossaryIn | None = None


@app.post("/api/correct")
def correct(body: CorrectIn):
    if body.item_type not in pipeline.ITEM_TABLES or not body.corrected_text.strip():
        raise HTTPException(400, "Write what it should have said.")
    gl = body.glossary_term.model_dump() if body.glossary_term else None
    cid = pipeline.add_correction(body.item_type, body.item_id, body.corrected_text, body.reason, gl)
    with db.session() as conn:
        return db.row(conn, "SELECT id, split FROM corrections WHERE id = ?", (cid,))


@app.get("/api/studies/{study_id}/corrections")
def corrections(study_id: int):
    with db.session() as conn:
        return db.rows(conn, "SELECT * FROM corrections WHERE study_id = ? ORDER BY id DESC", (study_id,))


@app.delete("/api/corrections/{cid}")
def delete_correction(cid: int):
    with db.session() as conn:
        conn.execute("DELETE FROM corrections WHERE id = ?", (cid,))
    return {"ok": True}


# ---------------------------------------------------------------- traces and evals


@app.get("/api/runs")
def list_runs(study_id: int | None = None, limit: int = 100):
    with db.session() as conn:
        where, params = ("WHERE r.study_id = ?", [study_id]) if study_id else ("", [])
        return db.rows(conn, f"SELECT r.*, (SELECT COUNT(*) FROM llm_calls c WHERE c.run_id = r.id) AS calls, "
                             f"(SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls c WHERE c.run_id = r.id) AS cost_usd, "
                             f"(SELECT COALESCE(SUM(latency_ms), 0) FROM llm_calls c WHERE c.run_id = r.id) AS latency_ms "
                             f"FROM runs r {where} ORDER BY r.id DESC LIMIT ?", [*params, limit])


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    with db.session() as conn:
        r = db.row(conn, "SELECT * FROM runs WHERE id = ?", (run_id,))
        if not r:
            raise HTTPException(404, "No such run")
        r["calls"] = db.rows(conn, "SELECT * FROM llm_calls WHERE run_id = ? ORDER BY id", (run_id,))
        return r


class EvalIn(BaseModel):
    kind: str  # anonymize | synthesis | corrections | compare
    provider: str = "scripts"
    model: str | None = None
    judge: str | None = None
    judge_model: str | None = None
    study_id: int | None = None
    split: str = "test"
    use_lessons: bool = True
    specs: list[str] = []  # compare only: "scripts", "ollama:qwen3:8b", "anthropic:claude-opus-5-5"


@app.post("/api/evals")
def run_eval(body: EvalIn):
    if body.kind == "anonymize":
        fn = evals.eval_anonymize
    elif body.kind == "synthesis":
        fn = lambda: evals.eval_synthesis(body.provider, body.model, body.judge, body.judge_model)  # noqa: E731
    elif body.kind == "corrections":
        if not body.study_id:
            raise HTTPException(400, "Pick a study.")
        fn = lambda: evals.eval_corrections(body.study_id, body.provider, body.model, body.judge,  # noqa: E731
                                            body.judge_model, body.split, body.use_lessons)
    elif body.kind == "compare":
        specs = [x for x in body.specs if x.strip()] or ["scripts", "ollama", "anthropic"]
        fn = lambda: evals.compare(specs, body.judge, body.judge_model)  # noqa: E731
    else:
        raise HTTPException(400, "Unknown eval")
    return {"job": start_job(f"Eval: {body.kind}", [(body.kind, fn)], body.study_id)}


# ---------------------------------------------------------------- compare models on your own transcripts


class CompareIn(BaseModel):
    study_id: int
    transcript_ids: list[int]
    specs: list[str]  # "scripts", "ollama:qwen3:8b", "anthropic:claude-opus-5-5"
    judge: str | None = config.DEFAULT_JUDGE  # "" for no judge
    goal: str = ""


@app.post("/api/compare/estimate")
def compare_estimate(body: CompareIn):
    with db.session() as conn:
        ids = body.transcript_ids or [0]
        row = db.row(conn, f"SELECT COALESCE(SUM(LENGTH(anon_text)),0) AS n FROM transcripts WHERE study_id = ? "
                           f"AND id IN ({','.join('?' * len(ids))})", (body.study_id, *ids))
    judge = body.judge if body.judge and not body.judge.startswith("scripts") else None
    cap = config.app_settings()["spend_cap_usd"]
    return {"characters": row["n"], "estimate_usd": compare.estimate_cost(row["n"], body.specs, judge),
            "spent_24h_usd": round(providers.spent_last_24h(), 4), "cap_usd": cap}


@app.post("/api/compare")
def compare_run(body: CompareIn):
    judge = body.judge if body.judge and not body.judge.startswith("scripts") else None
    job_id = start_job("Compare models", [], body.study_id)
    job = JOBS[job_id]
    job["total"] = len(body.specs) + (1 if judge else 0)

    def progress(i, total, name):
        job.update(done=i, total=total, current=name)

    def work():
        try:
            job["results"].append(compare.run_compare(body.study_id, body.transcript_ids, body.specs, judge,
                                                      body.goal, progress))
            job["status"] = "done"
        except Exception as exc:
            traceback.print_exc()
            job["errors"].append(str(exc))
            job["status"] = "failed"
        job["done"], job["current"] = job["total"], ""

    threading.Thread(target=work, daemon=True).start()
    return {"job": job_id}


# ---------------------------------------------------------------- improvement loop


@app.get("/api/loop")
def loop_board():
    from . import loop

    cfg = loop.settings()
    return {"settings": cfg, "rounds": loop.scoreboard(), "judge_name": compare.spec_name(cfg["judge"]),
            "testsets": sorted(p.stem for p in (loop.root() / "testsets").glob("*.json"))}


@app.get("/api/loop/report/{n}")
def loop_report(n: int):
    from . import loop

    path = loop.rounds_dir() / f"{n:02d}.md"
    if not path.exists():
        raise HTTPException(404, "No report for that round.")
    return {"round": n, "markdown": path.read_text()}


class RoundIn(BaseModel):
    change: str = ""
    judge: str = ""
    testset: str = ""


@app.post("/api/loop/round")
def loop_round(body: RoundIn):
    from . import loop

    job_id = start_job("Improvement round", [], None)
    job = JOBS[job_id]
    job["total"] = 2

    def work():
        try:
            job["results"].append(loop.run_round(body.change, body.judge or None, None, body.testset or None))
            job["status"] = "done"
        except Exception as exc:
            traceback.print_exc()
            job["errors"].append(str(exc))
            job["status"] = "failed"
        job["done"], job["current"] = job["total"], ""

    threading.Thread(target=work, daemon=True).start()
    return {"job": job_id}


class SpotIn(BaseModel):
    file: str
    spec: str
    key: str
    agree: bool
    note: str = ""


@app.post("/api/compare/spot-check")
def compare_spot(body: SpotIn):
    try:
        return compare.spot_check(body.file, body.spec, body.key, body.agree, body.note)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/compare/trust")
def compare_trust():
    return compare.judge_trust()


class SettingsIn(BaseModel):
    spend_cap_usd: float | None = None
    default_judge: str | None = None  # a model spec, or "" for no judge


@app.get("/api/settings")
def get_settings():
    return {**config.app_settings(), "spent_24h_usd": round(providers.spent_last_24h(), 4)}


@app.post("/api/settings")
def set_settings(body: SettingsIn):
    changes = {}
    if body.spend_cap_usd is not None:
        if body.spend_cap_usd < 0:
            raise HTTPException(400, "The cap can't be below zero.")
        changes["spend_cap_usd"] = round(body.spend_cap_usd, 2)
    if body.default_judge is not None:
        changes["default_judge"] = body.default_judge
    return config.save_app_settings(changes)


@app.get("/api/evals")
def list_evals():
    return evals.list_results()


@app.get("/api/evals/{name}")
def get_eval(name: str):
    try:
        return evals.read_result(name)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "No such result")


@app.get("/api/studies/{study_id}/export.md", response_class=PlainTextResponse)
def export_md(study_id: int):
    return PlainTextResponse(export.study_markdown(study_id), media_type="text/markdown; charset=utf-8")


# ---------------------------------------------------------------- the page

app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
