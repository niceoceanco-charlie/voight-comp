"""A Markdown report of a study: themes, insights, opportunities and the quotes behind them."""
from __future__ import annotations

from . import db


def study_markdown(study_id: int) -> str:
    with db.session() as conn:
        study = db.row(conn, "SELECT * FROM studies WHERE id = ?", (study_id,))
        ts = db.rows(conn, "SELECT t.id, t.title, t.source_url, s.summary, s.participant FROM transcripts t "
                           "LEFT JOIN summaries s ON s.transcript_id = t.id WHERE t.study_id = ? ORDER BY t.id", (study_id,))
        hs = {h["id"]: h for h in db.rows(conn, "SELECT h.*, t.title FROM highlights h JOIN transcripts t "
                                                "ON t.id = h.transcript_id WHERE h.study_id = ?", (study_id,))}
        themes = db.rows(conn, "SELECT * FROM themes WHERE study_id = ? AND rating >= 0 ORDER BY id", (study_id,))
        insights = db.rows(conn, "SELECT * FROM insights WHERE study_id = ? AND rating >= 0 ORDER BY id", (study_id,))
        opps = db.rows(conn, "SELECT * FROM opportunities WHERE study_id = ? AND rating >= 0 ORDER BY id", (study_id,))
        fixes = db.rows(conn, "SELECT * FROM corrections WHERE study_id = ? ORDER BY id", (study_id,))

    def quotes(ids_json: str, limit: int = 4) -> list[str]:
        out = []
        for i in db.unj(ids_json, [])[:limit]:
            h = hs.get(i)
            if h:
                out.append(f'> "{h["quote"]}" (from {h["title"]})')
        return out

    lines = [f"# {study['name']}", "", "_Made with Voight Comp. Names and other private details were replaced with "
             "tokens like [PERSON_1] before any model saw the transcripts._", ""]
    if study["context"]:
        lines += ["## About this study", "", study["context"], ""]
    lines += ["## Themes", ""]
    for th in themes:
        lines += [f"### {th['name']}", "", th["description"], "", *quotes(th["highlight_ids_json"]), ""]
    lines += ["## Insights", ""]
    for n, ins in enumerate(insights, 1):
        lines += [f"{n}. **{ins['statement']}** ({ins['confidence']} confidence)", "",
                  f"   {ins['why_it_matters']}", "", *["   " + q for q in quotes(ins["highlight_ids_json"], 3)], ""]
    lines += ["## Opportunities", ""]
    for op in opps:
        lines += [f"- **{op['how_might_we']}** ({op['impact']} impact). {op['description']}"]
    lines += ["", "## Sources", ""]
    for t in ts:
        summary = f": {t['summary']}" if t["summary"] else ""
        lines += [f"- **{t['title']}**{summary}"]
    if fixes:
        lines += ["", "## Your corrections", ""]
        for c in fixes:
            lines += [f"- {c['item_type']}: \"{c['original_text']}\" became \"{c['corrected_text']}\""
                      + (f" ({c['reason']})" if c["reason"] else "")]
    return "\n".join(lines).strip() + "\n"
