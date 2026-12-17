"""Every prompt Voight Comp sends, with a version. Change a prompt -> bump its version, so traces
and eval results show which version produced what. See docs/learn-evals-and-observability.md."""
from __future__ import annotations

PROMPT_VERSIONS = {
    "judge_compare": "judge-compare-v1",
    "transcript": "transcript-v1",
    "combine": "combine-v1",
    "synthesize": "synthesize-v1",
    "ask": "ask-v1",
    "judge_correction": "judge-correction-v1",
    "judge_support": "judge-support-v1",
}

BASE = """You are a senior qualitative researcher helping a product team make sense of research.
The text you read is anonymized: tokens like [PERSON_1], [COMPANY_2] or [PLACE_1] stand in for real
names. Keep tokens exactly as written and never guess who or what they stand for.
Only use what the material says. When you quote, copy the words exactly, character for character.
Write plainly, the way the team talks. Prefer the team's own terms from the glossary below."""


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or list(properties),
            "additionalProperties": False}


STR = {"type": "string"}
STR_LIST = {"type": "array", "items": STR}
SENTIMENT = {"type": "string", "enum": ["positive", "negative", "neutral", "mixed"]}
LEVEL = {"type": "string", "enum": ["low", "medium", "high"]}

TRANSCRIPT_SCHEMA = _obj({
    "summary": STR,
    "participant": STR,
    "key_points": STR_LIST,
    "highlights": {"type": "array", "items": _obj({
        "quote": STR, "speaker": STR, "tags": STR_LIST, "sentiment": SENTIMENT, "note": STR,
    })},
})

COMBINE_SCHEMA = _obj({"summary": STR, "participant": STR, "key_points": STR_LIST})

SYNTH_SCHEMA = _obj({
    "themes": {"type": "array", "items": _obj({"name": STR, "description": STR, "highlight_ids": STR_LIST})},
    "insights": {"type": "array", "items": _obj({
        "statement": STR, "why_it_matters": STR, "confidence": LEVEL, "theme": STR, "highlight_ids": STR_LIST,
    })},
    "opportunities": {"type": "array", "items": _obj({
        "how_might_we": STR, "description": STR, "insight_numbers": {"type": "array", "items": {"type": "integer"}},
        "impact": LEVEL,
    })},
})

ASK_SCHEMA = _obj({"answer": STR, "highlight_ids": STR_LIST, "caveats": STR})

JUDGE_SCHEMA = _obj({"score": {"type": "integer"}, "reason": STR})


def study_block(study: dict, glossary: list[dict], lessons: list[dict] | None = None) -> str:
    """The part of every prompt that teaches the model your business. This is how outputs improve."""
    parts = []
    if study.get("context", "").strip():
        parts.append("ABOUT THIS BUSINESS AND STUDY\n" + study["context"].strip())
    if glossary:
        lines = []
        for g in glossary:
            line = f"- {g['term']}: {g['meaning']}".rstrip(": ")
            if g.get("also_called"):
                line += f" (people also say: {g['also_called']})"
            if g.get("not_to_be_confused_with"):
                line += f" Not the same as: {g['not_to_be_confused_with']}."
            lines.append(line)
        parts.append("GLOSSARY (the team's terms; use these words and meanings)\n" + "\n".join(lines))
    if study.get("instructions", "").strip():
        parts.append("THE RESEARCHER'S RULES\n" + study["instructions"].strip())
    if lessons:
        lines = []
        for c in lessons:
            lines.append(f"- A {c['item_type']} said: \"{c['original_text']}\"\n  The researcher corrected it to: "
                         f"\"{c['corrected_text']}\"" + (f"\n  Why: {c['reason']}" if c.get("reason") else ""))
        parts.append("PAST CORRECTIONS FROM THE RESEARCHER (learn from these; do not repeat the mistakes)\n"
                     + "\n".join(lines))
    return "\n\n".join(parts)


def system(study: dict, glossary: list[dict], lessons: list[dict] | None = None) -> str:
    block = study_block(study, glossary, lessons)
    return BASE + ("\n\n" + block if block else "")


def transcript_prompt(title: str, text: str, part: str = "") -> str:
    return f"""Read this transcript{part} and return:
- summary: 3 to 5 sentences on what this person told us.
- participant: one line on who they are (role, context), using tokens for names.
- key_points: the 3 to 7 most important things, one sentence each.
- highlights: 5 to 15 of the most useful quotes. Each quote is copied exactly from the transcript,
  one to three sentences long, from the participant rather than the interviewer when possible.
  tags are 1 to 3 short topic labels (reuse glossary terms where they fit). note says why it matters.

TITLE: {title}

TRANSCRIPT:
{text}"""


def combine_prompt(title: str, parts: list[dict]) -> str:
    joined = "\n\n".join(f"PART {i + 1}\nSummary: {p['summary']}\nKey points:\n- " + "\n- ".join(p["key_points"])
                         for i, p in enumerate(parts))
    return f"""These are notes on consecutive parts of one long transcript ("{title}").
Combine them into one summary (3 to 5 sentences), one participant line and 3 to 7 key points.

{joined}"""


def synthesize_prompt(summaries: list[dict], highlights: list[dict], goal: str = "") -> str:
    s = "\n".join(f"- {x['label']}: {x['summary']}" for x in summaries)
    h = "\n".join(f"H{x['id']} [{x['label']}] ({', '.join(x['tags'])}) {x['speaker']}: \"{x['quote']}\"" for x in highlights)
    return f"""Synthesize this research across all transcripts.{(' Research goal: ' + goal) if goal else ''}

Return:
- themes: 3 to 8 patterns that show up across people. Each lists the highlight ids (like "H12") that support it.
- insights: 3 to 10 clear statements of what is true for these people and why it matters to the team.
  Each cites the highlight ids that back it up and names the theme it belongs to. Use confidence
  "high" only when several different transcripts support it.
- opportunities: 2 to 8 "How might we ..." questions the team could act on. insight_numbers lists which
  insights (counting from 1, in the order you wrote them) lead to it.
Only cite highlight ids from the list below.

TRANSCRIPT SUMMARIES
{s}

HIGHLIGHTS
{h}"""


def ask_prompt(question: str, summaries: list[dict], highlights: list[dict]) -> str:
    s = "\n".join(f"- {x['label']}: {x['summary']}" for x in summaries)
    h = "\n".join(f"H{x['id']} [{x['label']}] {x['speaker']}: \"{x['quote']}\"" for x in highlights)
    return f"""Answer the question using only this research. Cite the highlight ids you rely on.
If the research does not answer it, say so in the answer and leave highlight_ids empty.

QUESTION: {question}

SUMMARIES
{s}

HIGHLIGHTS
{h}"""


JUDGE_SYSTEM = """You grade outputs from a research synthesis tool. Be strict and consistent.
Reply only in the requested JSON. Scores are whole numbers from 1 (bad) to 5 (excellent)."""


def judge_correction_prompt(item_type: str, evidence: list[str], corrected: str, reason: str, candidate: str) -> str:
    ev = "\n".join(f"- \"{q}\"" for q in evidence) or "(none recorded)"
    return f"""A researcher corrected a {item_type} written by the tool. Judge whether a NEW {item_type}
from the tool now gets it right.

Evidence the tool was looking at:
{ev}

The researcher's corrected version: "{corrected}"
Why they corrected it: "{reason or 'not given'}"

NEW {item_type} from the tool: "{candidate}"

Score 5 if the new version means the same as the correction and fixes the stated problem,
3 if it is partly fixed, 1 if it makes the same mistake. Give a one-sentence reason."""


def judge_support_prompt(statement: str, quotes: list[str]) -> str:
    q = "\n".join(f"- \"{x}\"" for x in quotes) or "(no quotes cited)"
    return f"""Is this research insight supported by the quotes it cites?

Insight: "{statement}"
Cited quotes:
{q}

Score 5 if the quotes clearly support it, 3 if partly, 1 if not at all or no quotes. One-sentence reason."""


# ---------------------------------------------------------------- the judge for "Compare models"

RUBRIC = [
    ("theme_support", "Theme support", "Each theme is a real pattern, and the quotes it cites actually show it."),
    ("insight_support", "Insight support", "Each insight follows from its quotes. Nothing is invented or overstated."),
    ("coverage", "Coverage", "The output captures the important things the participants said, not just a few."),
    ("specificity", "Specificity", "Concrete and particular to these people, not generic statements that fit any study."),
    ("glossary_use", "Glossary use", "Uses the study's own terms correctly (see the glossary). 3 if the glossary is empty."),
]

_GRADE = {"label": STR}
for _key, _name, _desc in RUBRIC:
    _GRADE[_key] = {"type": "integer"}
    _GRADE[_key + "_why"] = STR
_GRADE["best"] = STR
_GRADE["worst"] = STR
JUDGE_COMPARE_SCHEMA = _obj({"grades": {"type": "array", "items": _obj(_GRADE)}})

JUDGE_COMPARE_SYSTEM = """You grade research synthesis outputs for a UX research team. Several tools read the same
transcripts. You see their outputs under neutral labels (A, B, C...) in random order. You do not know which tool
wrote which, and length, polish and confidence are not quality. Check claims against the transcripts.
Grade each output on its own against the rubric, from 1 (bad) to 5 (excellent), with one short reason per score
that points at something specific. Reply only in the requested JSON."""


def judge_compare_prompt(transcripts: list[dict], glossary: list[dict], outputs: list[dict], goal: str = "") -> str:
    rubric = "\n".join(f"- {k} ({n}): {d}" for k, n, d in RUBRIC)
    gl = "\n".join(f"- {g['term']}: {g.get('meaning', '')}" for g in glossary) or "(empty)"
    tx = "\n\n".join(f"=== {t['label']} ===\n{t['text']}" for t in transcripts)
    outs = []
    for o in outputs:
        lines = [f"##### OUTPUT {o['label']} #####"]
        for s in o.get("summaries", []):
            lines.append(f"Summary of {s['label']}: {s['summary']}")
        lines.append("Themes:")
        for th in o.get("themes", []):
            lines.append(f"- {th['name']}: {th['description']}")
            lines += [f'    quote: "{q}"' for q in th.get("quotes", [])[:6]]
        lines.append("Insights:")
        for i, ins in enumerate(o.get("insights", []), 1):
            lines.append(f"{i}. {ins['statement']} (why it matters: {ins.get('why_it_matters', '')})")
            lines += [f'    quote: "{q}"' for q in ins.get("quotes", [])[:6]]
        lines.append("Opportunities:")
        lines += [f"- {op}" for op in o.get("opportunities", [])]
        outs.append("\n".join(lines))
    labels = ", ".join(o["label"] for o in outputs)
    return f"""Grade outputs {labels}.{(' The research goal was: ' + goal) if goal else ''}

RUBRIC (score each 1 to 5)
{rubric}

GLOSSARY
{gl}

TRANSCRIPTS (names are hidden as tokens like [PERSON_1]; that is expected)
{tx}

{chr(10).join(outs)}

Return one grade per output label, with best and worst naming the single strongest and weakest thing in it."""
