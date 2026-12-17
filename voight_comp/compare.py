"""Compare models: the same approved transcripts through several models, then a blind judge.

1. Each model (no model, a local model through Ollama, Claude) summarizes the transcripts and synthesizes
   themes, insights and opportunities. Nothing is saved over your study's own results.
2. Checks that need no model run on every output: are quotes word for word, does each theme have two quotes.
3. A judge model (Claude Fable 5.2 by default) grades every output against a written rubric. It sees the
   outputs as A, B, C in a shuffled order, so it doesn't know which model wrote which.
4. You agree or disagree with some of the judge's grades (a spot check). That tells you how far to trust it.

Every model run and the judge run are traces in Langfuse (when it's set up); judge grades are attached to
each model's trace as scores. Cost comes from the token counts the providers report, not from estimates.
Only anonymized text from approved transcripts reaches any model, and guard() checks before each send.
"""
from __future__ import annotations

import json
import random
import string
import time

from . import config, db, pipeline, prompts, providers, standin_judge, tracing

JUDGE_KEYS = [k for k, _, _ in prompts.RUBRIC]


def parse_spec(spec: str) -> tuple[str, str | None]:
    """'scripts', 'ollama:qwen3:8b', 'anthropic:claude-opus-5-5'"""
    provider, _, model = spec.strip().partition(":")
    return provider, (model or None)


class StandinJudge:
    """Wraps the rule-based stand-in judge so it is traced like a model call (free, no tokens)."""

    name = "standin"
    model = standin_judge.VERSION

    def __init__(self, data: dict):
        self.data = data

    def complete(self, system: str, user: str, schema: dict, max_tokens: int = 16000) -> providers.Result:
        return providers.Result(self.data, json.dumps(self.data), 0, 0)


def spec_name(spec: str) -> str:
    provider, model = parse_spec(spec)
    if provider == "standin":
        return "Stand-in judge (rules, not a model; far too lenient)"
    if provider == "scripts":
        return "No model (scripts)"
    if provider == "ollama":
        return f"{model or config.get('OLLAMA_MODEL', 'qwen3:8b')} (Ollama)"
    return config.MODEL_NAMES.get(model or config.DEFAULT_ANTHROPIC_MODEL, model or "Claude")


# ---------------------------------------------------------------- cost estimate before a run


def estimate_cost(chars: int, specs: list[str], judge: str | None) -> float:
    """A guess at a run's Claude cost (about 4 characters per token) so the spend cap can stop a run before it
    starts. The real cost is computed afterwards from the token counts each call reports.

    The judge numbers come from a real run (Dec 17: Fable judging 3 outputs of a 1,533-character transcript read
    5,772 tokens and wrote 1,318, thinking included). Each output it grades adds about 1,500 tokens in and 450 out,
    on top of about 1,000 in and 150 out of instructions. The total gets 20% added so a slightly long answer still
    fits under the cap."""
    tokens_in = chars / 4
    total = 0.0
    for spec in specs:
        provider, model = parse_spec(spec)
        if provider != "anthropic":
            continue
        # summarize reads the transcript and writes about a third as much; synthesize reads the highlights.
        total += config.cost_usd(model or config.DEFAULT_ANTHROPIC_MODEL, int(tokens_in * 1.6 + 3000),
                                 int(tokens_in * 0.5 + 3000))
    if judge:
        provider, model = parse_spec(judge)
        if provider == "anthropic":
            total += config.cost_usd(model or config.DEFAULT_ANTHROPIC_MODEL,
                                     int(tokens_in + len(specs) * 1500 + 1000), len(specs) * 450 + 150)
    return round(total * 1.2, 4)


def source_chars(study_id: int, transcript_ids: list[int]) -> int:
    """How many characters of approved, anonymized text these sources hold."""
    if not transcript_ids:
        return 0
    with db.session() as conn:
        rows = db.rows(conn, f"SELECT anon_text FROM transcripts WHERE study_id = ? AND anon_status = 'approved' "
                             f"AND id IN ({','.join('?' * len(transcript_ids))})", (study_id, *transcript_ids))
    return sum(len(r["anon_text"] or "") for r in rows)


# ---------------------------------------------------------------- one model


def _code_checks(out: dict, texts: dict[str, str]) -> dict:
    """No-model checks on one output."""
    hl = out["highlights"]
    verbatim = [h for h in hl if h["grounding"] == 1.0]
    themes = out["themes"]
    two = [t for t in themes if len(t["quotes"]) >= 2]
    checks = {
        "quotes_word_for_word": len(verbatim) / len(hl) if hl else 0.0,
        "themes_with_2_quotes": len(two) / len(themes) if themes else 0.0,
    }
    checks.update({k: v for k, v in out["synthesis_checks"].items() if k in ("citation_validity", "evidence_coverage")})
    return {k: round(v, 4) for k, v in checks.items()}


def run_one(compare_id: str, study_id: int, spec: str, transcripts: list[dict], system: str, goal: str,
            meta: dict | None = None) -> dict:
    provider_name, model = parse_spec(spec)
    provider = providers.get(provider_name, model)
    run = tracing.Run("compare_model", study_id, provider.name, provider.model, prompts.PROMPT_VERSIONS["synthesize"],
                      {"compare_id": compare_id, "transcripts": len(transcripts), **(meta or {})},
                      input_summary={"compare_id": compare_id, "transcripts": [t["label"] for t in transcripts]})
    started = time.perf_counter()
    with run:
        summaries, highlights = [], []
        for t in transcripts:
            data = pipeline.summarize_text(run, provider, system, t["label"], t["text"])
            summaries.append({"label": t["label"], "summary": data.get("summary", ""),
                              "participant": data.get("participant", "")})
            for h in data.get("highlights", []):
                highlights.append({
                    "id": len(highlights) + 1, "label": t["label"], "transcript_id": t["id"],
                    "quote": h.get("quote", ""), "speaker": h.get("speaker", ""), "tags": h.get("tags", []),
                    "sentiment": h.get("sentiment", "neutral"), "note": h.get("note", ""),
                    "grounding": pipeline.grounding(h.get("quote", ""), t["text"]),
                })
        synth = pipeline.synthesize_data(run, provider, system, summaries, highlights, goal) if highlights else {}
        by_id = {h["id"]: h for h in highlights}

        def quotes(ids):
            return [by_id[i]["quote"] for i in pipeline._ids(ids) if i in by_id]

        out = {
            "summaries": summaries,
            "highlights": highlights,
            "themes": [{"name": th.get("name", ""), "description": th.get("description", ""),
                        "quotes": quotes(th.get("highlight_ids", []))} for th in synth.get("themes", [])],
            "insights": [{"statement": i.get("statement", ""), "why_it_matters": i.get("why_it_matters", ""),
                          "confidence": i.get("confidence", ""), "quotes": quotes(i.get("highlight_ids", []))}
                         for i in synth.get("insights", [])],
            "opportunities": [o.get("how_might_we", "") for o in synth.get("opportunities", [])],
            "synthesis_checks": pipeline.synthesis_scores(synth, highlights),
        }
        checks = _code_checks(out, {t["label"]: t["text"] for t in transcripts})
        for k, v in checks.items():
            run.score(k, v)
        run.result = {"themes": len(out["themes"]), "insights": len(out["insights"])}
    with db.session() as conn:
        spend = db.row(conn, "SELECT COALESCE(SUM(cost_usd),0) AS cost, COALESCE(SUM(input_tokens),0) AS tin, "
                             "COALESCE(SUM(output_tokens),0) AS tout, COUNT(*) AS calls FROM llm_calls WHERE run_id = ?",
                       (run.id,))
    return {"spec": spec, "name": spec_name(spec), "provider": provider.name, "model": provider.model,
            "run_id": run.id, "trace_id": run.trace_id, "error": "", "output": out, "checks": checks,
            "cost_usd": round(spend["cost"], 6), "input_tokens": spend["tin"], "output_tokens": spend["tout"],
            "calls": spend["calls"], "seconds": round(time.perf_counter() - started, 1)}


# ---------------------------------------------------------------- the judge


def judge(compare_id: str, study_id: int, judge_spec: str, rows: list[dict], transcripts: list[dict],
          glossary: list[dict], goal: str, tids: list[int], seed: int, meta: dict | None = None) -> dict:
    ok = [r for r in rows if not r["error"]]
    rng = random.Random(seed)
    order = ok[:]
    rng.shuffle(order)
    labels = {}
    outputs = []
    for letter, r in zip(string.ascii_uppercase, order):
        labels[letter] = r["spec"]
        outputs.append({"label": letter, **r["output"]})
    user = prompts.judge_compare_prompt(transcripts, glossary, outputs, goal)
    with db.session() as conn:
        pipeline.guard(conn, tids, prompts.JUDGE_COMPARE_SYSTEM + "\n" + user)
    provider_name, model = parse_spec(judge_spec)
    if provider_name == "standin":
        jp = StandinJudge(standin_judge.grade(outputs, transcripts, glossary))
    else:
        jp = providers.get(provider_name, model)
    run = tracing.Run("compare_judge", study_id, jp.name, jp.model, prompts.PROMPT_VERSIONS["judge_compare"],
                      {"compare_id": compare_id, "outputs": len(outputs), "seed": seed, **(meta or {})},
                      input_summary={"compare_id": compare_id, "labels": list(labels)})
    with run:
        data = run.call("judge", jp, prompts.JUDGE_COMPARE_SYSTEM, user, prompts.JUDGE_COMPARE_SCHEMA,
                        prompts.PROMPT_VERSIONS["judge_compare"], max_tokens=16000)
        grades = {}
        for g in data.get("grades", []):
            spec = labels.get(str(g.get("label", "")).strip().upper()[:1])
            if not spec:
                continue
            grades[spec] = {"label": g["label"], "best": g.get("best", ""), "worst": g.get("worst", ""),
                            "scores": {k: max(1, min(5, int(g.get(k, 1) or 1))) for k in JUDGE_KEYS},
                            "why": {k: g.get(k + "_why", "") for k in JUDGE_KEYS}}
        run.result = {"graded": len(grades)}
    for r in ok:
        g = grades.get(r["spec"])
        if not g:
            continue
        g["average"] = round(sum(g["scores"].values()) / len(JUDGE_KEYS), 2)
        r["judge"] = g
        # Grades go onto each model's own trace, so Langfuse shows them next to the run they grade.
        for k, v in g["scores"].items():
            tracing.score_trace(r["trace_id"], f"judge_{k}", v / 5, g["why"][k])
        tracing.score_trace(r["trace_id"], "judge_average", g["average"] / 5, f"Judge {jp.model}, blind label {g['label']}")
        with db.session() as conn:
            row = db.row(conn, "SELECT scores_json FROM runs WHERE id = ?", (r["run_id"],))
            scores = {**db.unj(row["scores_json"], {}), **{f"judge_{k}": v / 5 for k, v in g["scores"].items()},
                      "judge_average": g["average"] / 5}
            db.update(conn, "runs", r["run_id"], {"scores_json": db.j(scores)})
    with db.session() as conn:
        spend = db.row(conn, "SELECT COALESCE(SUM(cost_usd),0) AS cost, COALESCE(SUM(input_tokens),0) AS tin, "
                             "COALESCE(SUM(output_tokens),0) AS tout FROM llm_calls WHERE run_id = ?", (run.id,))
    return {"spec": judge_spec, "name": spec_name(judge_spec), "model": jp.model, "run_id": run.id,
            "trace_id": run.trace_id, "labels": labels, "seed": seed, "cost_usd": round(spend["cost"], 6),
            "input_tokens": spend["tin"], "output_tokens": spend["tout"]}


# ---------------------------------------------------------------- the whole comparison


def run_compare(study_id: int, transcript_ids: list[int], specs: list[str], judge_spec: str | None = None,
                goal: str = "", progress=None, meta: dict | None = None, seed: int | None = None) -> dict:
    if not specs:
        raise ValueError("Pick at least one model to compare.")
    compare_id = db.now().replace(":", "").replace("-", "")[:15] + "-" + "".join(
        random.choices(string.ascii_lowercase, k=4))
    with db.session() as conn:
        study, glossary, lessons = pipeline.study_settings(conn, study_id)
        ts = db.rows(conn, f"SELECT id, title, anon_text, anon_status FROM transcripts WHERE study_id = ? "
                           f"AND id IN ({','.join('?' * len(transcript_ids))}) ORDER BY id", (study_id, *transcript_ids))
        if not ts:
            raise ValueError("Pick at least one source.")
        not_ok = [t["title"] for t in ts if t["anon_status"] != "approved"]
        if not_ok:
            raise pipeline.NotApproved(f"Approve these on Review first: {', '.join(not_ok)}")
        system = prompts.system(study, glossary, lessons)
        transcripts = [{"id": t["id"], "label": f"T{t['id']}", "text": t["anon_text"]} for t in ts]
        tids = [t["id"] for t in ts]
        pipeline.guard(conn, tids, system + "\n" + "\n".join(t["text"] for t in transcripts))
    chars = sum(len(t["text"]) for t in transcripts)
    estimate = estimate_cost(chars, specs, judge_spec)
    if estimate:
        providers.check_spend_cap(estimate)
    steps = len(specs) + (1 if judge_spec else 0)
    rows = []
    for i, spec in enumerate(specs):
        if progress:
            progress(i, steps, spec_name(spec))
        try:
            rows.append(run_one(compare_id, study_id, spec, transcripts, system, goal, meta))
        except Exception as exc:
            rows.append({"spec": spec, "name": spec_name(spec), "error": f"{type(exc).__name__}: {exc}",
                         "cost_usd": 0, "input_tokens": 0, "output_tokens": 0, "checks": {}})
    judge_info, judge_error = None, ""
    if judge_spec and any(not r["error"] for r in rows):
        if progress:
            progress(len(specs), steps, f"judge: {spec_name(judge_spec)}")
        try:
            judge_info = judge(compare_id, study_id, judge_spec, rows, transcripts, glossary, goal, tids,
                               seed=random.randrange(1_000_000) if seed is None else seed, meta=meta)
        except Exception as exc:
            judge_error = f"{type(exc).__name__}: {exc}"
    total = sum(r.get("cost_usd", 0) for r in rows) + (judge_info["cost_usd"] if judge_info else 0)
    payload = {
        "kind": "model_compare", "run_id": compare_id, "created_at": db.now(), "study_id": study_id,
        "provider": "compare", "model": ", ".join(r["name"] for r in rows),
        "settings": {"specs": specs, "judge": judge_spec or "", "transcripts": tids, "goal": goal,
                     "characters": chars, "estimate_usd": estimate, **(meta or {})},
        "scores": {}, "rows": rows, "judge": judge_info, "judge_error": judge_error,
        "total_cost_usd": round(total, 6), "spot_checks": [],
    }
    path = _path(compare_id)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    payload["file"] = path.name
    return payload


def _path(compare_id: str):
    from .evals import results_dir

    return results_dir() / f"compare-models-{compare_id}.json"


# ---------------------------------------------------------------- spot check: how far to trust the judge


def spot_check(file: str, spec: str, key: str, agree: bool, note: str = "") -> dict:
    from .evals import read_result, results_dir

    data = read_result(file)
    if data.get("kind") != "model_compare":
        raise ValueError("Not a model comparison.")
    if key not in JUDGE_KEYS:
        raise ValueError("Unknown grade.")
    row = next((r for r in data["rows"] if r["spec"] == spec and r.get("judge")), None)
    if not row:
        raise ValueError("No judge grade for that model.")
    data["spot_checks"] = [s for s in data.get("spot_checks", []) if not (s["spec"] == spec and s["key"] == key)]
    data["spot_checks"].append({"spec": spec, "key": key, "agree": bool(agree), "note": note,
                                "judge_score": row["judge"]["scores"][key], "at": db.now()})
    (results_dir() / file).write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tracing.score_trace(row.get("trace_id"), f"human_agrees_judge_{key}", 1 if agree else 0, note or None)
    if data.get("judge"):
        tracing.score_trace(data["judge"].get("trace_id"), "human_agrees_with_judge", 1 if agree else 0,
                            f"{spec} {key}: {note}".strip())
    return data


def judge_trust() -> dict:
    """Across every comparison: how often you agreed with the judge."""
    from .evals import list_results, read_result

    checks = []
    for r in list_results():
        if r["kind"] == "model_compare":
            checks += read_result(r["file"]).get("spot_checks", [])
    agreed = sum(1 for c in checks if c["agree"])
    return {"checked": len(checks), "agreed": agreed, "rate": round(agreed / len(checks), 3) if checks else None}
