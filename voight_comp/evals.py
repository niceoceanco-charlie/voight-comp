"""Evals: repeatable tests that give a number, so you can tell if a change made things better or worse.

1. anonymize    - does the anonymizer hide what it must and keep what it should? No model needed.
2. synthesis    - on a fixed set of fictional interviews: are quotes real, citations valid, expected themes found?
3. corrections  - your own fixes, replayed: does the tool now get them right? This is the improvement loop.

Every eval writes a JSON file to data/eval-results/ and, if Langfuse is set up, a trace with scores.
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path

from . import anonymize as anon
from . import config, db, pipeline, prompts, providers, tracing

ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = ROOT / "evals"


def results_dir() -> Path:
    p = config.data_dir() / "eval-results"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _save(kind: str, run_id: int, payload: dict) -> Path:
    path = results_dir() / f"{kind}-run{run_id}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    return path


def list_results() -> list[dict]:
    out = []
    for path in sorted(results_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        out.append({"file": path.name, "kind": data.get("kind"), "run_id": data.get("run_id"),
                    "created_at": data.get("created_at"), "provider": data.get("provider"), "model": data.get("model"),
                    "settings": data.get("settings", {}), "scores": data.get("scores", {})})
    return out


def read_result(name: str) -> dict:
    path = (results_dir() / name).resolve()
    if path.parent != results_dir().resolve():
        raise ValueError("bad file name")
    return json.loads(path.read_text())


# ---------------------------------------------------------------- 1. anonymize


def eval_anonymize(cases_path: Path | None = None) -> dict:
    cases_path = cases_path or EVALS_DIR / "anonymization" / "cases.jsonl"
    cases = [json.loads(line) for line in cases_path.read_text().splitlines() if line.strip()]
    run = tracing.Run("eval_anonymize", None, "local", "spacy+regex", "anonymizer",
                      {"cases": len(cases), "name_finder": anon.ner_available()},
                      input_summary={"cases": len(cases)})
    rows, hidden, must_hide, kept, must_keep = [], 0, 0, 0, 0
    by_label: dict[str, list[int]] = {}
    with run:
        for case in cases:
            out, _ = anon.anonymize(case["text"], keep=case.get("keep_terms", []))
            leaks = [x for x in case.get("must_hide", []) if anon._pattern_for(x["text"], x["label"]).search(out)]
            lost = [k for k in case.get("must_keep", []) if k.lower() not in out.lower()]
            for x in case.get("must_hide", []):
                ok = x not in leaks
                by_label.setdefault(x["label"], [0, 0])
                by_label[x["label"]][0] += ok
                by_label[x["label"]][1] += 1
            hidden += len(case.get("must_hide", [])) - len(leaks)
            must_hide += len(case.get("must_hide", []))
            kept += len(case.get("must_keep", [])) - len(lost)
            must_keep += len(case.get("must_keep", []))
            rows.append({"id": case["id"], "note": case.get("note", ""), "leaked": [x["text"] for x in leaks],
                         "wrongly_hidden": lost, "output": out})
        run.score("hide_recall", hidden / must_hide if must_hide else 1, "Share of private details hidden")
        run.score("keep_precision", kept / must_keep if must_keep else 1, "Share of normal words left alone")
        for label, (ok, total) in by_label.items():
            run.score(f"hide_recall_{label.lower()}", ok / total)
        run.result = {"leaks": sum(len(r["leaked"]) for r in rows)}
    payload = {"kind": "anonymize", "run_id": run.id, "created_at": db.now(), "provider": "local",
               "model": "spacy+regex", "settings": run.settings, "scores": run.scores, "cases": rows}
    payload["file"] = _save("anonymize", run.id, payload).name
    return payload


# ---------------------------------------------------------------- 2. synthesis on a fixed set


def _reset_eval_study(name: str) -> None:
    with db.session() as conn:
        conn.execute("DELETE FROM studies WHERE name = ? AND kind = 'eval'", (name,))


def eval_synthesis(provider_name: str = "scripts", model: str | None = None, judge: str | None = None,
                   judge_model: str | None = None, folder: Path | None = None) -> dict:
    folder = folder or EVALS_DIR / "synthesis"
    spec = json.loads((folder / "expected.json").read_text())
    name = f"[eval] {spec.get('name', folder.name)}"
    _reset_eval_study(name)
    sid = pipeline.create_study(name, "eval", spec.get("context", ""), spec.get("instructions", ""))
    with db.session() as conn:
        for g in spec.get("glossary", []):
            db.insert(conn, "glossary", {"study_id": sid, "term": g["term"], "meaning": g.get("meaning", ""),
                                         "also_called": g.get("also_called", ""),
                                         "not_to_be_confused_with": g.get("not_to_be_confused_with", ""),
                                         "created_at": db.now()})
    for path in sorted(folder.glob("*.txt")):
        tid = pipeline.add_transcript(sid, path.stem.replace("_", " "), path.read_text(), filename=path.name)
        pipeline.approve(tid)  # fictional transcripts; approved automatically for the eval
        pipeline.summarize(tid, provider_name, model)
    synth_run = pipeline.synthesize(sid, provider_name, model, spec.get("goal", ""))
    provider = providers.get(provider_name, model)
    with db.session() as conn:
        runs = db.rows(conn, "SELECT kind, scores_json FROM runs WHERE study_id = ?", (sid,))
        themes = db.rows(conn, "SELECT name, description FROM themes WHERE study_id = ?", (sid,))
        insights = db.rows(conn, "SELECT id, statement, highlight_ids_json FROM insights WHERE study_id = ?", (sid,))
        summaries = db.rows(conn, "SELECT t.title, s.summary FROM summaries s JOIN transcripts t ON t.id = s.transcript_id "
                                  "WHERE t.study_id = ? ORDER BY t.id", (sid,))
        opps = db.rows(conn, "SELECT how_might_we FROM opportunities WHERE study_id = ?", (sid,))
        study, glossary, lessons = pipeline.study_settings(conn, sid)
        spend = db.row(conn, "SELECT COALESCE(SUM(c.cost_usd), 0) AS cost, COALESCE(SUM(c.latency_ms), 0) AS ms "
                             "FROM llm_calls c JOIN runs r ON r.id = c.run_id WHERE r.study_id = ?", (sid,))
    grounding = [db.unj(r["scores_json"], {}).get("quote_grounding", 0) for r in runs if r["kind"] == "summarize"]
    synth = next(db.unj(r["scores_json"], {}) for r in runs if r["kind"] == "synthesize")
    found = []
    blob = " ".join(f"{t['name']} {t['description']}" for t in themes).lower()
    for exp in spec.get("expected_themes", []):
        hit = any(k.lower() in blob for k in exp["keywords"])
        found.append({"theme": exp["name"], "found": hit})
    run = tracing.Run("eval_synthesis", sid, provider.name, provider.model, prompts.PROMPT_VERSIONS["synthesize"],
                      {**pipeline.settings_fingerprint(study, glossary, lessons), "judge": judge or ""},
                      input_summary={"transcripts": len(grounding), "expected_themes": len(found)})
    judged = []
    with run:
        run.score("quote_grounding", sum(grounding) / len(grounding) if grounding else 0)
        run.score("citation_validity", synth.get("citation_validity", 0))
        run.score("evidence_coverage", synth.get("evidence_coverage", 0))
        run.score("expected_theme_recall", sum(f["found"] for f in found) / len(found) if found else 0,
                  "Share of expected themes found by keyword match (crude on purpose; see docs)")
        if judge:
            jp = providers.get(judge, judge_model)
            with db.session() as conn:
                for ins in insights:
                    quotes = pipeline._quotes(conn, db.unj(ins["highlight_ids_json"], []))
                    out = run.call(f"judge insight {ins['id']}", jp, prompts.JUDGE_SYSTEM,
                                   prompts.judge_support_prompt(ins["statement"], quotes), prompts.JUDGE_SCHEMA,
                                   prompts.PROMPT_VERSIONS["judge_support"], max_tokens=2000)
                    judged.append({"insight": ins["statement"], "score": max(1, min(5, int(out.get("score", 1)))),
                                   "reason": out.get("reason", "")})
            if judged:
                run.score("insight_support_judge", sum(j["score"] for j in judged) / len(judged) / 5,
                          f"Judge {jp.model}: are insights backed by their quotes? (1.0 = all 5/5)")
        run.result = {"synthesize_run": synth_run}
    payload = {"kind": "synthesis", "run_id": run.id, "created_at": db.now(), "provider": provider.name,
               "model": provider.model, "settings": run.settings, "scores": run.scores, "themes_expected": found,
               "themes_made": themes, "insights_made": [i["statement"] for i in insights],
               "opportunities_made": [o["how_might_we"] for o in opps], "summaries": summaries,
               "judged": judged, "study_id": sid, "cost_usd": round(spend["cost"], 4),
               "latency_ms": spend["ms"]}
    payload["file"] = _save("synthesis", run.id, payload).name
    return payload


# ---------------------------------------------------------------- 3. corrections: the improvement loop


def _closest(target: str, candidates: list[str]) -> tuple[int, float]:
    best, best_i = 0.0, -1
    for i, c in enumerate(candidates):
        r = difflib.SequenceMatcher(None, target.lower(), c.lower()).ratio()
        if r > best:
            best, best_i = r, i
    return best_i, best


def eval_corrections(study_id: int, provider_name: str, model: str | None = None, judge: str | None = None,
                     judge_model: str | None = None, split: str = "test", use_lessons: bool = True) -> dict:
    """Rerun the steps you corrected, with today's glossary, context and lessons, and judge the new output
    against your fix. Nothing in the study is overwritten."""
    provider = providers.get(provider_name, model)
    jp = providers.get(judge or provider_name, judge_model or (model if not judge else None))
    with db.session() as conn:
        study, glossary, lessons = pipeline.study_settings(conn, study_id, with_lessons=use_lessons)
        where = "" if split == "all" else " AND split = ?"
        cases = db.rows(conn, f"SELECT * FROM corrections WHERE study_id = ?{where} ORDER BY id",
                        (study_id,) if split == "all" else (study_id, split))
        summaries, highlights, tids = pipeline._study_material(conn, study_id)
    if not cases:
        raise ValueError(f"No corrections with split '{split}' yet. Correct a few outputs first.")
    if split != "test" and use_lessons:
        lesson_ids = {c["id"] for c in lessons}
        overlap = [c["id"] for c in cases if c["id"] in lesson_ids]
    else:
        overlap = []
    system = prompts.system(study, glossary, lessons)
    settings = {**pipeline.settings_fingerprint(study, glossary, lessons), "split": split, "cases": len(cases),
                "judge": jp.model, "lessons_in_prompt": use_lessons, "cases_also_in_prompt": len(overlap)}
    run = tracing.Run("eval_corrections", study_id, provider.name, provider.model, prompts.PROMPT_VERSIONS["synthesize"],
                      settings, input_summary={"cases": len(cases), "split": split})
    results = []
    with run:
        fresh_synth = None
        fresh_transcripts: dict[int, dict] = {}
        for c in cases:
            if c["item_type"] == "highlight":
                tid = c["transcript_id"]
                if tid not in fresh_transcripts:
                    with db.session() as conn:
                        t = db.row(conn, "SELECT * FROM transcripts WHERE id = ?", (tid,))
                        pipeline.guard(conn, [tid], system + "\n" + t["anon_text"])
                    fresh_transcripts[tid] = pipeline.summarize_text(run, provider, system, f"T{tid}", t["anon_text"])
                new = fresh_transcripts[tid].get("highlights", [])
                texts = [f"{h['quote']} | tags: {', '.join(h.get('tags', []))} | {h.get('note', '')}" for h in new]
            else:
                if fresh_synth is None:
                    with db.session() as conn:
                        pipeline.guard(conn, tids, system + "\n" + prompts.synthesize_prompt(summaries, highlights))
                    fresh_synth = pipeline.synthesize_data(run, provider, system, summaries, highlights)
                if c["item_type"] == "theme":
                    texts = [f"{t['name']}: {t['description']}" for t in fresh_synth.get("themes", [])]
                elif c["item_type"] == "insight":
                    texts = [i["statement"] for i in fresh_synth.get("insights", [])]
                else:
                    texts = [o["how_might_we"] for o in fresh_synth.get("opportunities", [])]
            i, sim = _closest(c["original_text"], texts)
            candidate = texts[i] if i >= 0 else "(the tool produced nothing comparable)"
            judge_user = prompts.judge_correction_prompt(c["item_type"], db.unj(c["evidence_json"], []),
                                                         c["corrected_text"], c["reason"], candidate)
            with db.session() as conn:
                pipeline.guard(conn, tids, judge_user)
            out = run.call(f"judge correction {c['id']}", jp, prompts.JUDGE_SYSTEM, judge_user, prompts.JUDGE_SCHEMA,
                           prompts.PROMPT_VERSIONS["judge_correction"], max_tokens=2000)
            score = max(1, min(5, int(out.get("score", 1))))
            results.append({"correction_id": c["id"], "item_type": c["item_type"], "split": c["split"],
                            "original": c["original_text"], "corrected": c["corrected_text"], "reason": c["reason"],
                            "new_output": candidate, "matched_by_similarity": round(sim, 3), "score": score,
                            "fixed": score >= 4, "judge_reason": out.get("reason", "")})
        run.score("correction_fix_rate", sum(r["fixed"] for r in results) / len(results),
                  "Share of your corrections the tool now gets right (judge score 4 or 5)")
        run.score("correction_avg_score", sum(r["score"] for r in results) / len(results) / 5)
        run.result = {"cases": len(results)}
    payload = {"kind": "corrections", "run_id": run.id, "created_at": db.now(), "provider": provider.name,
               "model": provider.model, "study_id": study_id, "settings": settings, "scores": run.scores,
               "cases": results}
    payload["file"] = _save("corrections", run.id, payload).name
    return payload


# ---------------------------------------------------------------- compare: scripts vs local model vs Claude


def parse_spec(spec: str) -> tuple[str, str | None]:
    """'scripts', 'ollama', 'ollama:qwen3:8b', 'anthropic:claude-sonnet-5-5'"""
    provider, _, model = spec.strip().partition(":")
    return provider, (model or None)


def compare(specs: list[str], judge: str | None = None, judge_model: str | None = None) -> dict:
    """Run the fixed-study eval once per model on the same transcripts, and line the results up.

    This is how you see what a model adds over plain scripts: same input, same scores, outputs side by side.
    """
    rows = []
    for spec in specs:
        provider, model = parse_spec(spec)
        try:
            r = eval_synthesis(provider, model, judge, judge_model)
            rows.append({"spec": spec, "provider": r["provider"], "model": r["model"], "scores": r["scores"],
                         "file": r["file"], "error": "", "themes_made": r.get("themes_made", []),
                         "insights_made": r.get("insights_made", []), "summaries": r.get("summaries", []),
                         "cost_usd": r.get("cost_usd", 0), "latency_ms": r.get("latency_ms", 0)})
        except Exception as exc:
            rows.append({"spec": spec, "provider": provider, "model": model or "", "scores": {}, "file": "",
                         "error": f"{type(exc).__name__}: {exc}"})
    stamp = db.now().replace(":", "").replace("-", "")[:15]
    payload = {"kind": "compare", "created_at": db.now(), "run_id": stamp, "provider": "compare",
               "model": ", ".join(r["spec"] for r in rows), "settings": {"specs": specs, "judge": judge},
               "scores": {}, "rows": rows}
    path = results_dir() / f"compare-{stamp}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    payload["file"] = path.name
    return payload
