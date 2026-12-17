"""The research work: add transcripts, anonymize, summarize, synthesize, ask, and learn from corrections."""
from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any

from . import anonymize as anon
from . import db, parsers, prompts, providers, tracing
from .config import get as env

# ---------------------------------------------------------------- studies and settings


def create_study(name: str, kind: str = "interviews", context: str = "", instructions: str = "") -> int:
    with db.session() as conn:
        return db.insert(conn, "studies", {"name": name, "kind": kind, "context": context,
                                           "instructions": instructions, "created_at": db.now()})


def study_settings(conn, study_id: int, with_lessons: bool = True) -> tuple[dict, list[dict], list[dict]]:
    study = db.row(conn, "SELECT * FROM studies WHERE id = ?", (study_id,))
    if not study:
        raise ValueError(f"No study {study_id}")
    glossary = db.rows(conn, "SELECT * FROM glossary WHERE study_id = ? ORDER BY term", (study_id,))
    lessons = []
    if with_lessons:
        lessons = db.rows(conn, "SELECT * FROM corrections WHERE study_id = ? AND split = 'lesson' "
                                "ORDER BY id DESC LIMIT 12", (study_id,))
    return study, glossary, lessons


def settings_fingerprint(study: dict, glossary: list[dict], lessons: list[dict]) -> dict:
    """What the model was told, in a few numbers, so runs can be compared later."""
    block = prompts.study_block(study, glossary, lessons)
    return {"glossary_terms": len(glossary), "lessons": len(lessons),
            "context_chars": len(study.get("context", "")), "instructions_chars": len(study.get("instructions", "")),
            "study_block_hash": hashlib.sha1(block.encode()).hexdigest()[:10]}


def keep_and_redact_terms(conn, study_id: int) -> tuple[list[str], list[tuple[str, str]]]:
    keep = [g["term"] for g in db.rows(conn, "SELECT term FROM glossary WHERE study_id = ?", (study_id,))]
    for g in db.rows(conn, "SELECT also_called FROM glossary WHERE study_id = ?", (study_id,)):
        keep += [t.strip() for t in g["also_called"].split(",") if t.strip()]
    custom = db.rows(conn, "SELECT term, action, label FROM custom_terms WHERE study_id = ?", (study_id,))
    keep += [c["term"] for c in custom if c["action"] == "keep"]
    redact = [(c["term"], c["label"]) for c in custom if c["action"] == "redact"]
    return keep, redact


# ---------------------------------------------------------------- transcripts and anonymizing


def add_transcript(study_id: int, title: str, raw_text: str, filename: str = "", source_kind: str = "interview",
                   source_url: str = "", published_at: str = "") -> int:
    with db.session() as conn:
        tid = db.insert(conn, "transcripts", {
            "study_id": study_id, "title": title, "filename": filename, "raw_text": raw_text,
            "source_kind": source_kind, "source_url": source_url, "published_at": published_at,
            "created_at": db.now(),
        })
    detect_redactions(tid)
    return tid


def add_file(study_id: int, filename: str, data: bytes, source_kind: str = "interview") -> int:
    text = parsers.parse(filename, data)
    if not text.strip():
        raise ValueError(f"{filename} has no text in it.")
    title = re.sub(r"\.[a-z0-9]+$", "", filename, flags=re.I).replace("_", " ").strip() or filename
    return add_transcript(study_id, title, text, filename=filename, source_kind=source_kind)


def detect_redactions(transcript_id: int) -> None:
    """(Re)find what to hide. Keeps your earlier on/off choices for words found again."""
    with db.session() as conn:
        t = db.row(conn, "SELECT * FROM transcripts WHERE id = ?", (transcript_id,))
        keep, redact = keep_and_redact_terms(conn, t["study_id"])
        old = {r["original"].lower(): r["enabled"] for r in
               db.rows(conn, "SELECT original, enabled FROM redactions WHERE transcript_id = ?", (transcript_id,))}
        _, rows = anon.anonymize(t["raw_text"], keep=keep, redact=redact)
        conn.execute("DELETE FROM redactions WHERE transcript_id = ?", (transcript_id,))
        for r in rows:
            r["enabled"] = old.get(r["original"].lower(), 1)
            db.insert(conn, "redactions", {"transcript_id": transcript_id, **r})
    apply_redactions(transcript_id)


def apply_redactions(transcript_id: int) -> None:
    with db.session() as conn:
        t = db.row(conn, "SELECT * FROM transcripts WHERE id = ?", (transcript_id,))
        rows = db.rows(conn, "SELECT * FROM redactions WHERE transcript_id = ?", (transcript_id,))
        text = anon.apply(t["raw_text"], rows)
        changes = {"anon_text": text}
        if text != t["anon_text"] and t["anon_status"] == "approved":
            changes.update(anon_status="needs_review", approved_at=None)  # changed -> look again
        db.update(conn, "transcripts", transcript_id, changes)


def set_redaction(redaction_id: int, enabled: bool) -> int:
    with db.session() as conn:
        r = db.row(conn, "SELECT transcript_id, token FROM redactions WHERE id = ?", (redaction_id,))
        # A token covers a full name and its parts; switch them together.
        conn.execute("UPDATE redactions SET enabled = ? WHERE transcript_id = ? AND token = ?",
                     (1 if enabled else 0, r["transcript_id"], r["token"]))
    apply_redactions(r["transcript_id"])
    return r["transcript_id"]


def add_custom_term(study_id: int, term: str, action: str, label: str = "OTHER") -> None:
    with db.session() as conn:
        db.insert(conn, "custom_terms", {"study_id": study_id, "term": term.strip(), "action": action,
                                         "label": label})
        ids = [r["id"] for r in db.rows(conn, "SELECT id FROM transcripts WHERE study_id = ?", (study_id,))]
    for tid in ids:
        detect_redactions(tid)


def hide_everywhere(study_id: int, term: str, label: str = "PERSON") -> list[str]:
    """Hide one word in every source of a study where it appears, without undoing anyone's approval: the only change
    is that more is hidden. Returns the titles that changed."""
    term = term.strip()
    pattern = anon._pattern_for(term, label)
    changed = []
    with db.session() as conn:
        if not db.row(conn, "SELECT id FROM custom_terms WHERE study_id = ? AND lower(term) = lower(?) AND action = "
                            "'redact'", (study_id, term)):
            db.insert(conn, "custom_terms", {"study_id": study_id, "term": term, "action": "redact", "label": label})
        for t in db.rows(conn, "SELECT id, title, raw_text, anon_text FROM transcripts WHERE study_id = ?", (study_id,)):
            hits = len(pattern.findall(t["raw_text"]))
            if not hits:
                continue
            rows = db.rows(conn, "SELECT * FROM redactions WHERE transcript_id = ?", (t["id"],))
            same = [r for r in rows if r["original"].lower() == term.lower()]
            if same:
                conn.execute("UPDATE redactions SET enabled = 1 WHERE transcript_id = ? AND lower(original) = lower(?)",
                             (t["id"], term))
            else:
                nums = [int(m.group(1)) for r in rows for m in [re.match(rf"\[{label}_(\d+)\]$", r["token"])] if m]
                db.insert(conn, "redactions", {"transcript_id": t["id"], "original": term, "label": label,
                                               "token": f"[{label}_{max(nums, default=0) + 1}]", "detector": "custom",
                                               "count": hits, "enabled": 1})
            rows = db.rows(conn, "SELECT * FROM redactions WHERE transcript_id = ?", (t["id"],))
            text = anon.apply(t["raw_text"], rows)
            if text != t["anon_text"]:
                db.update(conn, "transcripts", t["id"], {"anon_text": text})
                changed.append(t["title"])
    return changed


def approve(transcript_id: int) -> None:
    with db.session() as conn:
        t = db.row(conn, "SELECT media_status FROM transcripts WHERE id = ?", (transcript_id,))
        if t["media_status"] != "ready":
            raise NotApproved("This item is still being turned into text, or that failed. Approve it once it's ready.")
        db.update(conn, "transcripts", transcript_id, {"anon_status": "approved", "approved_at": db.now()})


class NotApproved(RuntimeError):
    pass


def guard(conn, transcript_ids: list[int], payload: str) -> None:
    """The last check before any text goes to any model: approved, and no hidden word slipped in. Every problem in
    every source is listed at once, so they can all be fixed before the next try."""
    problems = []
    for tid in transcript_ids:
        t = db.row(conn, "SELECT title, anon_status FROM transcripts WHERE id = ?", (tid,))
        if t["anon_status"] != "approved":
            problems.append(f"'{t['title']}' has not been approved on its review screen yet.")
            continue
        reds = db.rows(conn, "SELECT original, label, enabled FROM redactions WHERE transcript_id = ?", (tid,))
        leaks = anon.leak_check(payload, reds)
        if leaks:
            problems.append(f"Hidden words from '{t['title']}' ({len(leaks)} found):\n"
                            + _where(conn, transcript_ids, tid, leaks, reds))
    if problems:
        raise NotApproved("Stopped before sending. Nothing was sent.\n" + "\n".join(problems))


def _where(conn, transcript_ids: list[int], tid: int, leaks: list[str], reds) -> str:
    """Say where each leaked word sits, so it can be fixed on the right screen. This prints on your own computer
    only; it is never sent anywhere."""
    others = [db.row(conn, "SELECT id, title, anon_text FROM transcripts WHERE id = ?", (o,))
              for o in transcript_ids if o != tid]
    source = db.row(conn, "SELECT title FROM transcripts WHERE id = ?", (tid,))["title"]
    lines = []
    for word in leaks:
        r = next(r for r in reds if r["original"] == word)
        pattern = anon._pattern_for(r["original"], r["label"])
        spots = [f"'{o['title']}'" for o in others if o and pattern.search(o["anon_text"] or "")]
        where = (f"it is still visible in {', '.join(spots)}" if spots else
                 "it is in the study's context, goal, glossary or a correction (the instructions sent with the text)")
        if anon.looks_common(word):
            fix = (f"It looks like an ordinary word, not a name, so it doesn't need hiding. Open '{source}' on the "
                   f"Review screen, untick it (or type it under Missed something? and choose Never hide it), then "
                   f"Approve for models again.")
        elif spots:
            fix = (f"Open {', '.join(spots)} on the Review screen, type it under Missed something?, choose Hide it "
                   f"everywhere, then Approve for models again.")
        else:
            fix = "Change it there, or untick it on the Review screen if it isn't private."
        lines.append(f"  {word} ({r['label']}): {where}. {fix}")
    return "\n".join(lines)


# ---------------------------------------------------------------- grounding: is the quote really in the transcript?


def _norm(s: str) -> str:
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = re.sub(r"[^\w\s\[\]']", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def grounding(quote: str, text: str) -> float:
    """1.0 word for word, 0.5 close (small differences), 0.0 not found. A deterministic eval on every run."""
    q, t = _norm(quote), _norm(text)
    if not q:
        return 0.0
    pieces = [p.strip() for p in re.split(r"\s*(?:\.\.\.|…)\s*", quote) if p.strip()]
    if q in t or (len(pieces) > 1 and all(_norm(p) in t for p in pieces)):
        return 1.0
    m = difflib.SequenceMatcher(None, t, q, autojunk=False)
    block = m.find_longest_match(0, len(t), 0, len(q))
    if block.size / len(q) >= 0.8:
        return 0.5
    # Close paraphrase: compare against the best window of the same length.
    words_q, words_t = q.split(), t.split()
    n = len(words_q)
    best = 0.0
    for i in range(0, max(1, len(words_t) - n + 1), max(1, n // 3)):
        ratio = difflib.SequenceMatcher(None, " ".join(words_t[i:i + n]), q).ratio()
        best = max(best, ratio)
        if best >= 0.9:
            return 0.5
    return 0.0


# ---------------------------------------------------------------- summarize one transcript


def chunk_limit(provider) -> int:
    if provider.name == "ollama":
        return max(8000, provider.num_ctx * 3 - 12000)  # about 3 characters per token, room for the answer
    if provider.name == "anthropic":
        return 1_500_000
    return 10_000_000


def _chunks(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    out, current = [], ""
    for para in text.split("\n\n"):
        if len(current) + len(para) > limit and current:
            out.append(current)
            current = ""
        current += para + "\n\n"
    if current.strip():
        out.append(current)
    return out


def summarize_text(run: tracing.Run, provider, system: str, title: str, text: str) -> dict:
    parts = _chunks(text, chunk_limit(provider))
    results = []
    for i, part in enumerate(parts):
        label = f" (part {i + 1} of {len(parts)})" if len(parts) > 1 else ""
        results.append(run.call(f"transcript{label}", provider, system, prompts.transcript_prompt(title, part, label),
                                prompts.TRANSCRIPT_SCHEMA, prompts.PROMPT_VERSIONS["transcript"]))
    if len(results) == 1:
        return results[0]
    combined = run.call("combine parts", provider, system, prompts.combine_prompt(title, results),
                        prompts.COMBINE_SCHEMA, prompts.PROMPT_VERSIONS["combine"])
    combined["highlights"] = [h for r in results for h in r.get("highlights", [])]
    return combined


def summarize(transcript_id: int, provider_name: str, model: str | None = None) -> int:
    provider = providers.get(provider_name, model)
    with db.session() as conn:
        t = db.row(conn, "SELECT * FROM transcripts WHERE id = ?", (transcript_id,))
        study, glossary, lessons = study_settings(conn, t["study_id"])
        system = prompts.system(study, glossary, lessons)
        guard(conn, [transcript_id], system + "\n" + t["anon_text"])
    run = tracing.Run("summarize", t["study_id"], provider.name, provider.model, prompts.PROMPT_VERSIONS["transcript"],
                      settings_fingerprint(study, glossary, lessons),
                      input_summary={"transcript": t["title"], "characters": len(t["anon_text"])})
    with run:
        out = summarize_text(run, provider, system, f"T{transcript_id}", t["anon_text"])
        highlights = out.get("highlights", [])
        scores = [grounding(h.get("quote", ""), t["anon_text"]) for h in highlights]
        with db.session() as conn:
            conn.execute("DELETE FROM summaries WHERE transcript_id = ?", (transcript_id,))
            conn.execute("DELETE FROM highlights WHERE transcript_id = ?", (transcript_id,))
            db.insert(conn, "summaries", {"transcript_id": transcript_id, "run_id": run.id,
                                          "summary": out.get("summary", ""), "participant": out.get("participant", ""),
                                          "key_points_json": db.j(out.get("key_points", []))})
            for h, g in zip(highlights, scores):
                db.insert(conn, "highlights", {
                    "study_id": t["study_id"], "transcript_id": transcript_id, "run_id": run.id,
                    "quote": h.get("quote", ""), "speaker": h.get("speaker", ""), "tags_json": db.j(h.get("tags", [])),
                    "sentiment": h.get("sentiment", "neutral"), "note": h.get("note", ""), "grounding": g})
        run.score("quote_grounding", sum(scores) / len(scores) if scores else 0,
                  "Share of quotes found word for word in the transcript (close matches count half).")
        run.score("highlight_count", len(highlights))
        run.result = {"highlights": len(highlights)}
    return run.id


# ---------------------------------------------------------------- synthesize across the study


def _study_material(conn, study_id: int) -> tuple[list[dict], list[dict], list[int]]:
    ts = db.rows(conn, "SELECT t.id, t.title, s.summary FROM transcripts t JOIN summaries s ON s.transcript_id = t.id "
                       "WHERE t.study_id = ? AND t.anon_status = 'approved' ORDER BY t.id", (study_id,))
    hs = db.rows(conn, "SELECT h.*, t.title FROM highlights h JOIN transcripts t ON t.id = h.transcript_id "
                       "WHERE h.study_id = ? AND t.anon_status = 'approved' AND h.rating >= 0 ORDER BY h.id", (study_id,))
    # Models see "T12", never the title: titles come from file names and can hold a name.
    for t in ts:
        t["label"] = f"T{t['id']}"
    for h in hs:
        h["tags"] = db.unj(h["tags_json"], [])
        h["label"] = f"T{h['transcript_id']}"
    return ts, hs, [t["id"] for t in ts]


def _ids(values: list[Any]) -> list[int]:
    out = []
    for v in values:
        m = re.search(r"\d+", str(v))
        if m:
            out.append(int(m.group(0)))
    return out


def synthesize_data(run: tracing.Run, provider, system: str, summaries: list[dict], highlights: list[dict],
                    goal: str = "") -> dict:
    return run.call("synthesize", provider, system, prompts.synthesize_prompt(summaries, highlights, goal),
                    prompts.SYNTH_SCHEMA, prompts.PROMPT_VERSIONS["synthesize"])


def synthesis_scores(data: dict, highlights: list[dict]) -> dict:
    """Checks that need no model: do citations point at real quotes, and how much of the evidence is used?"""
    valid = {h["id"] for h in highlights}
    by_id = {h["id"]: h for h in highlights}
    cited, ok = 0, 0
    used: set[int] = set()
    breadth = []
    for item in data.get("themes", []) + data.get("insights", []):
        ids = _ids(item.get("highlight_ids", []))
        cited += len(ids)
        ok += sum(1 for i in ids if i in valid)
        used.update(i for i in ids if i in valid)
    for ins in data.get("insights", []):
        ts = {by_id[i]["transcript_id"] for i in _ids(ins.get("highlight_ids", [])) if i in by_id}
        breadth.append(len(ts))
    return {
        "citation_validity": ok / cited if cited else 0.0,
        "evidence_coverage": len(used) / len(valid) if valid else 0.0,
        "transcripts_per_insight": sum(breadth) / len(breadth) if breadth else 0.0,
        "themes": len(data.get("themes", [])), "insights": len(data.get("insights", [])),
        "opportunities": len(data.get("opportunities", [])),
    }


def synthesize(study_id: int, provider_name: str, model: str | None = None, goal: str = "") -> int:
    provider = providers.get(provider_name, model)
    with db.session() as conn:
        study, glossary, lessons = study_settings(conn, study_id)
        summaries, highlights, tids = _study_material(conn, study_id)
        if not highlights:
            raise ValueError("Nothing to synthesize yet. Approve and summarize at least one transcript first.")
        system = prompts.system(study, glossary, lessons)
        user = prompts.synthesize_prompt(summaries, highlights, goal)
        guard(conn, tids, system + "\n" + user)
    run = tracing.Run("synthesize", study_id, provider.name, provider.model, prompts.PROMPT_VERSIONS["synthesize"],
                      settings_fingerprint(study, glossary, lessons),
                      input_summary={"transcripts": len(summaries), "highlights": len(highlights)})
    with run:
        data = synthesize_data(run, provider, system, summaries, highlights, goal)
        valid = {h["id"] for h in highlights}
        with db.session() as conn:
            for table in ("themes", "insights", "opportunities"):
                conn.execute(f"DELETE FROM {table} WHERE study_id = ?", (study_id,))
            theme_ids = {}
            for th in data.get("themes", []):
                tid = db.insert(conn, "themes", {"study_id": study_id, "run_id": run.id, "name": th["name"],
                                                 "description": th["description"],
                                                 "highlight_ids_json": db.j([i for i in _ids(th["highlight_ids"]) if i in valid])})
                theme_ids[th["name"].strip().lower()] = tid
            insight_ids = []
            for ins in data.get("insights", []):
                insight_ids.append(db.insert(conn, "insights", {
                    "study_id": study_id, "run_id": run.id, "theme_id": theme_ids.get(ins.get("theme", "").strip().lower()),
                    "statement": ins["statement"], "why_it_matters": ins.get("why_it_matters", ""),
                    "confidence": ins.get("confidence", "medium"),
                    "highlight_ids_json": db.j([i for i in _ids(ins["highlight_ids"]) if i in valid])}))
            for op in data.get("opportunities", []):
                linked = [insight_ids[n - 1] for n in op.get("insight_numbers", []) if 1 <= n <= len(insight_ids)]
                db.insert(conn, "opportunities", {"study_id": study_id, "run_id": run.id,
                                                  "how_might_we": op["how_might_we"], "description": op.get("description", ""),
                                                  "insight_ids_json": db.j(linked), "impact": op.get("impact", "medium")})
        for k, v in synthesis_scores(data, highlights).items():
            run.score(k, v)
        run.result = {"themes": len(data.get("themes", [])), "insights": len(data.get("insights", []))}
    return run.id


# ---------------------------------------------------------------- ask a question of the research


def ask(study_id: int, question: str, provider_name: str, model: str | None = None) -> dict:
    provider = providers.get(provider_name, model)
    with db.session() as conn:
        study, glossary, lessons = study_settings(conn, study_id)
        summaries, highlights, tids = _study_material(conn, study_id)
        system = prompts.system(study, glossary, lessons)
        user = prompts.ask_prompt(question, summaries, highlights)
        guard(conn, tids, system + "\n" + user)
    run = tracing.Run("ask", study_id, provider.name, provider.model, prompts.PROMPT_VERSIONS["ask"],
                      settings_fingerprint(study, glossary, lessons), input_summary={"question": question})
    with run:
        data = run.call("ask", provider, system, user, prompts.ASK_SCHEMA, prompts.PROMPT_VERSIONS["ask"])
        valid = {h["id"]: h for h in highlights}
        ids = _ids(data.get("highlight_ids", []))
        run.score("citation_validity", sum(1 for i in ids if i in valid) / len(ids) if ids else 1.0)
        data["quotes"] = [{"id": i, "quote": valid[i]["quote"], "title": valid[i]["title"]} for i in ids if i in valid]
        run.result = {"answer": data.get("answer", "")}
    data["run_id"] = run.id
    return data


# ---------------------------------------------------------------- your feedback: ratings and corrections

ITEM_TABLES = {"highlight": "highlights", "theme": "themes", "insight": "insights", "opportunity": "opportunities"}


def item_text(item_type: str, item: dict) -> str:
    if item_type == "highlight":
        return f"{item['quote']} | tags: {', '.join(db.unj(item['tags_json'], []))} | {item['note']}".strip(" |")
    if item_type == "theme":
        return f"{item['name']}: {item['description']}"
    if item_type == "insight":
        return item["statement"]
    if item_type == "opportunity":
        return item["how_might_we"]
    return ""


def evidence_for(conn, item_type: str, item: dict) -> list[str]:
    if item_type == "highlight":
        return [item["quote"]]
    if item_type == "opportunity":
        quotes = []
        for iid in db.unj(item["insight_ids_json"], []):
            ins = db.row(conn, "SELECT highlight_ids_json FROM insights WHERE id = ?", (iid,))
            if ins:
                quotes += _quotes(conn, db.unj(ins["highlight_ids_json"], []))
        return quotes[:12]
    return _quotes(conn, db.unj(item.get("highlight_ids_json"), []))[:12]


def _quotes(conn, ids: list[int]) -> list[str]:
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return [r["quote"] for r in db.rows(conn, f"SELECT quote FROM highlights WHERE id IN ({marks})", ids)]


def rate(item_type: str, item_id: int, value: int) -> None:
    table = ITEM_TABLES[item_type]
    with db.session() as conn:
        db.update(conn, table, item_id, {"rating": value})
        item = db.row(conn, f"SELECT run_id FROM {table} WHERE id = ?", (item_id,))
        run = db.row(conn, "SELECT langfuse_trace_id FROM runs WHERE id = ?", (item["run_id"],)) if item else None
    tracing.score_trace(run and run["langfuse_trace_id"], f"human_rating_{item_type}", value,
                        f"{item_type} {item_id}")


def add_correction(item_type: str, item_id: int, corrected_text: str, reason: str = "",
                   glossary_term: dict | None = None) -> int:
    """Save your fix. It becomes a lesson in future prompts or a held-out test case (see docs)."""
    table = ITEM_TABLES[item_type]
    with db.session() as conn:
        item = db.row(conn, f"SELECT * FROM {table} WHERE id = ?", (item_id,))
        run = db.row(conn, "SELECT * FROM runs WHERE id = ?", (item["run_id"],)) or {}
        count = conn.execute("SELECT COUNT(*) FROM corrections WHERE study_id = ?", (item["study_id"],)).fetchone()[0]
        split = "test" if count % 3 == 2 else "lesson"  # every third fix is held out to measure honestly
        cid = db.insert(conn, "corrections", {
            "study_id": item["study_id"], "item_type": item_type, "item_id": item_id, "run_id": item["run_id"],
            "transcript_id": item.get("transcript_id"),
            "prompt_version": run.get("prompt_version", ""), "model": run.get("model", ""),
            "original_text": item_text(item_type, item), "corrected_text": corrected_text.strip(),
            "reason": reason.strip(), "evidence_json": db.j(evidence_for(conn, item_type, item)),
            "split": split, "created_at": db.now()})
        db.update(conn, table, item_id, {"rating": -1})
        if glossary_term and glossary_term.get("term"):
            db.insert(conn, "glossary", {"study_id": item["study_id"], "term": glossary_term["term"].strip(),
                                         "meaning": glossary_term.get("meaning", "").strip(),
                                         "also_called": glossary_term.get("also_called", "").strip(),
                                         "not_to_be_confused_with": glossary_term.get("not_to_be_confused_with", "").strip(),
                                         "source": "correction", "created_at": db.now()})
        correction = db.row(conn, "SELECT * FROM corrections WHERE id = ?", (cid,))
        study = db.row(conn, "SELECT name FROM studies WHERE id = ?", (item["study_id"],))
    tracing.score_trace(run.get("langfuse_trace_id"), f"human_rating_{item_type}", -1, f"corrected as #{cid}")
    sync_correction_to_langfuse(correction, study["name"], run.get("langfuse_trace_id"))
    return cid


def dataset_name(study_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", study_name.lower()).strip("-") or "study"
    return f"voight-comp/{slug}/corrections"


def sync_correction_to_langfuse(c: dict, study_name: str, trace_id: str | None) -> None:
    lf = tracing.langfuse()
    if lf is None:
        return
    name = dataset_name(study_name)
    try:
        try:
            lf.create_dataset(name=name, description="Researcher corrections from Voight Comp. Each item: what the "
                                                       "tool wrote, and what it should have written.")
        except Exception:
            pass  # already there
        item = lf.create_dataset_item(
            dataset_name=name, id=f"voight-correction-{c['id']}",
            input={"item_type": c["item_type"], "evidence": db.unj(c["evidence_json"], []), "original": c["original_text"]},
            expected_output={"corrected": c["corrected_text"], "reason": c["reason"]},
            metadata={"split": c["split"], "prompt_version": c["prompt_version"], "model": c["model"]},
            source_trace_id=trace_id)
        with db.session() as conn:
            db.update(conn, "corrections", c["id"], {"langfuse_item_id": getattr(item, "id", None)})
        lf.flush()
    except Exception as exc:
        print(f"[voight] Correction not sent to Langfuse: {exc}")
