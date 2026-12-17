"""The improvement loop: a repeatable way to make Voight Comp better and prove it.

One round:
1. Run Compare on the test set's working transcripts and, separately, its held-out transcripts.
2. The judge grades every output on the rubric; the code checks run too. The judge's model, rubric and prompt
   are frozen (evals/loop.json), so scores from round to round mean the same thing. Every trace carries the
   round number and the git commit, so Langfuse can filter by them.
3. A failure report groups the judge's low-score reasons into named patterns (evals/rounds/NN.md).
4. You (or Claude) make one targeted change per pattern, then run the next round with --change "what changed".
5. Keep or revert: a change is kept only if the working score goes up and the held-out score doesn't go down.
   Held-out transcripts are never looked at while making changes, so they catch changes that only fit the
   working set.
6. Your Disagree notes that start with "app:" go to evals/backlog.md: things to fix in the app itself.
7. Judge trust: your agree rate with the judge, per round. If it drops, the scoreboard flags it.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections import Counter, defaultdict

from . import compare, config, db, pipeline, prompts, providers

PATTERN = re.compile(r"\[([^\]]+)\]\s*([^\[]*)")
LOW = 3  # grades at or below this count as failures in the report


def root():
    return config.project_root() / "evals"


def rounds_dir():
    d = root() / "rounds"
    d.mkdir(parents=True, exist_ok=True)
    return d


def settings() -> dict:
    return json.loads((root() / "loop.json").read_text())


def testset(name: str) -> dict:
    return json.loads((root() / "testsets" / f"{name}.json").read_text())


def judge_fingerprint(judge_spec: str) -> str:
    """Changes whenever the judge's model, rubric or prompt changes. Rounds only compare within one."""
    from . import standin_judge

    parts = [judge_spec, json.dumps(prompts.RUBRIC), prompts.JUDGE_COMPARE_SYSTEM,
             prompts.PROMPT_VERSIONS["judge_compare"]]
    if judge_spec.startswith("standin"):
        parts.append(standin_judge.VERSION)
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:10]


def git_commit() -> str:
    try:
        cwd = config.project_root()
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=cwd, capture_output=True, text=True,
                             timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "voight_comp"], cwd=cwd, capture_output=True,
                               text=True, timeout=10).stdout.strip()
        return (sha or "unknown") + ("+changes" if dirty else "")
    except Exception:
        return "unknown"


# ---------------------------------------------------------------- the test-set study


def study_for(name: str) -> int:
    """Find or make the study for a test set, add its files, and approve the fictional ones that ship with the
    app. Anything else (podcasts, your own files) must be approved on the Review screen first."""
    ts = testset(name)
    study_name = f"Loop test set: {name}"
    with db.session() as conn:
        row = db.row(conn, "SELECT id FROM studies WHERE name = ?", (study_name,))
    if row:
        sid = row["id"]
    else:
        sid = pipeline.create_study(study_name, "interviews", ts.get("context", ""), ts.get("instructions", ""))
        with db.session() as conn:
            for g in ts.get("glossary", []):
                db.insert(conn, "glossary", {"study_id": sid, "term": g["term"], "meaning": g.get("meaning", ""),
                                             "also_called": g.get("also_called", ""),
                                             "not_to_be_confused_with": g.get("not_to_be_confused_with", ""),
                                             "created_at": db.now()})
    with db.session() as conn:
        have = {r["filename"] or r["source_url"]: r["id"] for r in
                db.rows(conn, "SELECT id, filename, source_url FROM transcripts WHERE study_id = ?", (sid,))}
    for src in ts.get("sources", []):
        if src.get("file") and src["file"].split("/")[-1] not in have:
            path = config.project_root() / src["file"]
            if not path.exists():
                raise ValueError(f"{src['file']} isn't on this computer yet. Run: uv run python -m voight_comp loop "
                                 f"fetch --testset {name}")
            tid = pipeline.add_file(sid, path.name, path.read_bytes())
            if src["file"].startswith(("samples/", "evals/synthesis/")):
                pipeline.approve(tid)  # fictional files that ship with the app: no real people in them
        elif src.get("link") and src["link"] not in have:
            from . import media

            tid = media.create_pending(sid, src["link"][:200], "link", source_url=src["link"], source_kind="podcast")
            media.process(tid)
    return sid


def refresh_sources(name: str) -> int | None:
    """Swap the study's copies of a test set's files for the ones now on disk, but only while no round has used
    this test set: after that the text has to stay the same, or rounds stop being comparable. Returns how many
    were replaced, or None when a round already used them."""
    if any(r.get("testset") == name for r in scoreboard()):
        return None
    ts = testset(name)
    files = {src["file"].split("/")[-1] for src in ts.get("sources", []) if src.get("file")}
    with db.session() as conn:
        row = db.row(conn, "SELECT id FROM studies WHERE name = ?", (f"Loop test set: {name}",))
        if not row:
            return 0
        old = [r["id"] for r in db.rows(conn, "SELECT id, filename FROM transcripts WHERE study_id = ?", (row["id"],))
               if r["filename"] in files]
        for tid in old:
            conn.execute("DELETE FROM transcripts WHERE id = ?", (tid,))
    return len(old)


def split_ids(name: str, sid: int) -> dict[str, list[int]]:
    ts = testset(name)
    split_of = {}
    for src in ts.get("sources", []):
        split_of[(src.get("file") or "").split("/")[-1] or src.get("link")] = src.get("split", "working")
    out: dict[str, list[int]] = {"working": [], "held_out": [], "not_approved": []}
    with db.session() as conn:
        for r in db.rows(conn, "SELECT id, filename, source_url, anon_status FROM transcripts WHERE study_id = ? "
                               "ORDER BY id", (sid,)):
            key = r["filename"] or r["source_url"]
            if r["anon_status"] != "approved":
                out["not_approved"].append(r["id"])
                continue
            out[split_of.get(key, "working")].append(r["id"])
    return out


# ---------------------------------------------------------------- scoreboard


def scoreboard() -> list[dict]:
    path = rounds_dir() / "scoreboard.json"
    return json.loads(path.read_text()) if path.exists() else []


def _save_scoreboard(rows: list[dict]) -> None:
    (rounds_dir() / "scoreboard.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))


def _split_score(result: dict) -> dict:
    """Average judge score (1-5) and code checks, per model, for one Compare result."""
    out = {}
    for r in result["rows"]:
        if r.get("error"):
            out[r["spec"]] = {"error": r["error"]}
            continue
        j = r.get("judge") or {}
        out[r["spec"]] = {"judge_average": j.get("average"), "judge": j.get("scores", {}), "checks": r["checks"],
                          "cost_usd": r.get("cost_usd", 0)}
    return out


def _headline(scores: dict, spec: str) -> float | None:
    s = scores.get(spec) or {}
    return s.get("judge_average")


def _same_split(a: dict, b: dict) -> bool:
    """Two rounds can only be compared on the same transcripts. Rounds that saved their transcript ids compare
    those; older rounds compare how many were in each split."""
    if a.get("working_ids") and b.get("working_ids"):
        return a["working_ids"] == b["working_ids"] and a.get("held_out_ids") == b.get("held_out_ids")
    return a.get("n_working") == b.get("n_working") and a.get("n_held_out") == b.get("n_held_out")


def decide(new: dict, board: list[dict], spec: str, tolerance: float) -> tuple[str, str]:
    """keep / revert / baseline, against the last kept round graded by the same frozen judge."""
    same = [r for r in board if r["judge_fingerprint"] == new["judge_fingerprint"] and r["decision"] in
            ("keep", "baseline") and r.get("testset") == new.get("testset") and _same_split(r, new)]
    if not same:
        return "baseline", "First round with this judge on these transcripts: the starting point."
    prev = same[-1]
    w0, h0 = _headline(prev["working"], spec), _headline(prev["held_out"], spec)
    w1, h1 = _headline(new["working"], spec), _headline(new["held_out"], spec)
    if None in (w0, h0, w1, h1):
        return "revert", "Missing a score; can't show the change helped."
    if w1 > w0 and h1 >= h0 - tolerance:
        return "keep", f"Working {w0:.2f} to {w1:.2f}, held-out {h0:.2f} to {h1:.2f} (round {prev['round']})."
    if w1 <= w0:
        return "revert", f"Working didn't go up: {w0:.2f} to {w1:.2f} (round {prev['round']})."
    return "revert", f"Held-out dropped: {h0:.2f} to {h1:.2f}, so the change only fits the working set."


# ---------------------------------------------------------------- failure report


def failure_patterns(results: list[dict]) -> list[dict]:
    """Group low grades' reasons by their [pattern]. Reasons without one (a model judge's own words) are grouped
    by the rubric line they belong to."""
    groups: dict[str, dict] = defaultdict(lambda: {"count": 0, "keys": Counter(), "examples": []})
    for res in results:
        for r in res["rows"]:
            j = r.get("judge")
            if not j:
                continue
            for k, v in j["scores"].items():
                if v > LOW:
                    continue
                why = j["why"].get(k, "")
                found = [(m.group(1), m.group(2).strip()) for m in PATTERN.finditer(why)]
                for name, text in found or [(f"low {k.replace('_', ' ')}", why)]:
                    g = groups[name]
                    g["count"] += 1
                    g["keys"][k] += 1
                    if len(g["examples"]) < 3:
                        g["examples"].append({"model": r["name"], "grade": v, "why": text})
    return sorted(({"pattern": n, "count": g["count"], "rubric": dict(g["keys"]), "examples": g["examples"]}
                   for n, g in groups.items()), key=lambda p: -p["count"])


def _report(entry: dict, patterns: list[dict]) -> str:
    spec = entry["spec"]
    w, h = _headline(entry["working"], spec), _headline(entry["held_out"], spec)
    lines = [f"# Round {entry['round']:02d}", "",
             f"- When: {entry['at']}",
             f"- Commit: `{entry['commit']}`",
             f"- Change: {entry['change'] or '(none: baseline)'}",
             f"- Judge: {entry['judge_name']}{' (a real model)' if entry['judge_real'] else ''}, "
             f"fingerprint `{entry['judge_fingerprint']}`",
             f"- Test set: {entry['testset']} ({entry['n_working']} working, {entry['n_held_out']} held out)",
             f"- Score for {compare.spec_name(spec)}: working **{w}**, held out **{h}** (1 to 5)",
             f"- Decision: **{entry['decision']}**. {entry['why']}", ""]
    if entry.get("trust_flag"):
        lines += [f"> Judge trust flag: {entry['trust_flag']}", ""]
    lines += ["## Scores by rubric line (working set)", "", "| Line | Grade |", "|---|---|"]
    for k, v in (entry["working"].get(spec, {}).get("judge") or {}).items():
        lines.append(f"| {k.replace('_', ' ')} | {v} |")
    lines += ["", "## Failure patterns (grades of 3 or lower, working set only)", ""]
    if not patterns:
        lines.append("None.")
    for p in patterns:
        lines.append(f"### {p['pattern']} ({p['count']})")
        for ex in p["examples"]:
            lines.append(f"- {ex['model']}, grade {ex['grade']}: {ex['why']}")
        lines.append("")
    lines += ["## Next", "", "Make one targeted change per pattern above, then run the next round with "
              "`--change \"what you changed\"`. Don't read the held-out transcripts while making changes.", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- one round


def run_round(change: str = "", judge: str | None = None, specs: list[str] | None = None,
              testset_name: str | None = None, progress=None) -> dict:
    cfg = settings()
    judge = judge or cfg["judge"]
    specs = specs or cfg["specs"]
    name = testset_name or cfg["testset"]
    ts = testset(name)
    sid = study_for(name)
    ids = split_ids(name, sid)
    if not ids["working"] or not ids["held_out"]:
        raise ValueError(f"The test set needs approved working and held-out transcripts. Approve "
                         f"{len(ids['not_approved'])} waiting on the Review screen of '{ts['name']}', and mark at least "
                         f"one source held_out in evals/testsets/{name}.json.")
    # Check the whole round against the spend cap before anything runs, so it can't stop halfway after paying.
    estimate = sum(compare.estimate_cost(compare.source_chars(sid, ids[split]), specs, judge)
                   for split in ("working", "held_out"))
    if estimate:
        providers.check_spend_cap(estimate)
    board = scoreboard()
    n = (board[-1]["round"] + 1) if board else 1
    commit = git_commit()
    fp = judge_fingerprint(judge)
    results = {}
    for split in ("working", "held_out"):
        meta = {"loop_round": n, "commit": commit, "split": split, "testset": name, "judge_fingerprint": fp}
        results[split] = compare.run_compare(sid, ids[split], specs, judge, ts.get("goal", ""), progress=progress,
                                             meta=meta, seed=cfg.get("judge_seed", 7))
        if results[split].get("judge_error"):
            raise RuntimeError(f"The judge failed on the {split} set: {results[split]['judge_error']}")
    entry = {
        "round": n, "at": db.now(), "commit": commit, "change": change, "testset": name, "spec": specs[0],
        "specs": specs, "judge": judge, "judge_name": compare.spec_name(judge),
        "judge_real": not judge.startswith("standin"), "judge_fingerprint": fp,
        "n_working": len(ids["working"]), "n_held_out": len(ids["held_out"]),
        "working_ids": sorted(ids["working"]), "held_out_ids": sorted(ids["held_out"]),
        "working": _split_score(results["working"]), "held_out": _split_score(results["held_out"]),
        "files": {s: r["file"] for s, r in results.items()},
        "cost_usd": round(sum(r["total_cost_usd"] for r in results.values()), 6),
    }
    entry["decision"], entry["why"] = decide(entry, board, specs[0], cfg.get("held_out_tolerance", 0.0))
    entry["trust"], entry["trust_flag"] = _trust(board)
    patterns = failure_patterns([results["working"]])
    entry["patterns"] = [{"pattern": p["pattern"], "count": p["count"]} for p in patterns]
    (rounds_dir() / f"{n:02d}.md").write_text(_report(entry, patterns))
    board.append(entry)
    _save_scoreboard(board)
    return entry


def _trust(board: list[dict]) -> tuple[dict, str]:
    """Agree rate with the judge on the spot checks you've done so far, overall and since the last round."""
    from .evals import read_result

    per_round = []
    for r in board:
        checks = []
        for f in r.get("files", {}).values():
            try:
                checks += read_result(f).get("spot_checks", [])
            except Exception:
                pass
        if checks:
            per_round.append((r["round"], sum(c["agree"] for c in checks) / len(checks), len(checks)))
    if not per_round:
        return {"rounds": []}, ""
    flag = ""
    rates = [p[1] for p in per_round]
    if len(rates) >= 2 and rates[-1] < rates[-2] - 0.15:
        flag = (f"You agreed with the judge less in round {per_round[-1][0]} ({rates[-1]:.0%}) than in round "
                f"{per_round[-2][0]} ({rates[-2]:.0%}). Check the rubric before trusting new scores.")
    elif rates[-1] < 0.6:
        flag = f"You agreed with the judge on only {rates[-1]:.0%} of grades. Don't trust its scores yet."
    return {"rounds": [{"round": r, "rate": round(x, 3), "checked": c} for r, x, c in per_round]}, flag


def collect_backlog() -> list[str]:
    """Disagree notes that start with "app:" are about the app, not the output. They go to evals/backlog.md."""
    from .evals import read_result

    items = []
    for r in scoreboard():
        for f in r.get("files", {}).values():
            try:
                checks = read_result(f).get("spot_checks", [])
            except Exception:
                continue
            for c in checks:
                note = (c.get("note") or "").strip()
                if note.lower().startswith("app:"):
                    items.append(f"- Round {r['round']}, {c['key'].replace('_', ' ')}: {note[4:].strip()}")
    path = root() / "backlog.md"
    head = "# App backlog from the improvement loop\n\nDisagree notes that start with \"app:\" land here.\n\n"
    existing = path.read_text() if path.exists() else head
    new = [i for i in items if i not in existing]
    if new:
        path.write_text(existing.rstrip("\n") + "\n" + "\n".join(new) + "\n")
    elif not path.exists():
        path.write_text(head)
    return new
