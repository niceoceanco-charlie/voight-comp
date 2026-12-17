"""A stand-in judge made of rules, for when a real judge model isn't available (no API key, no spend).

It grades the same rubric as the model judge, 1 to 5, and every reason starts with a named failure pattern in
square brackets, like "[filler words in theme name]". The improvement loop groups reasons by those patterns.

It is NOT a substitute for a model judge. It only notices what rules can notice: counts, word overlap, filler
words, templates, missing glossary terms. Rounds graded by it are marked "stand-in" on the scoreboard, and
any change kept on its say-so should be checked again with the real judge.
"""
from __future__ import annotations

import re

from .prompts import RUBRIC

KEYS = [k for k, _, _ in RUBRIC]
VERSION = "standin-rules-v2"
# v2 (round 2): v1 gave "Review hope and read" a 4 for specificity. Words glued together after stop words are
# removed aren't phrases anyone said, so v2 checks that each part of a theme name appears in its quotes.

# Words that make a theme name say nothing: pronouns, contractions, fillers, speech verbs.
FILLER = set("""i i'm i've i'd i'll im ive me my we we're you you're they they're he she it it's that's there's
like just really actually basically kind sort thing things stuff lot lots way told said says say tell know think
thought want wanted got get gets getting going went go make made yeah okay ok um uh well also even still maybe
one two three first time times day days year years every each much many some something anything nothing
people person guy guys""".split())
STOP = FILLER | set("""a an the and or but of to in on for with at by from as is are was were be been being this
these those what which who whom how why when where not no do does did have has had can could would should will
about into over than then so if its their our your his her them us""".split())
TEMPLATE_INSIGHT = re.compile(r"^\d+ quotes? from \d+ source", re.I)
VAGUE_HMW = re.compile(r"^how might we (address|improve|fix|help with) [\w'-]+\??$", re.I)


def words(text: str) -> list[str]:
    return re.findall(r"[a-z][a-z'-]+", text.lower())


def content(text: str) -> set[str]:
    return {w for w in words(text) if w not in STOP and len(w) > 2}


def _clamp(x: float) -> int:
    return max(1, min(5, round(x)))


def grade_output(out: dict, transcripts: list[dict], glossary: list[dict]) -> dict:
    themes, insights, opps = out.get("themes", []), out.get("insights", []), out.get("opportunities", [])
    g: dict = {}

    # theme support: two or more quotes, and the theme's name shows up in its quotes.
    if not themes:
        g["theme_support"] = (1, "[no themes] The output has no themes.")
    else:
        thin = [t["name"] for t in themes if len(t.get("quotes", [])) < 2]
        unseen = [t["name"] for t in themes
                  if content(t["name"]) and not content(t["name"]) & content(" ".join(t.get("quotes", [])))]
        score = 5 - 3 * len(thin) / len(themes) - 2 * len(unseen) / len(themes)
        if thin:
            why = f"[theme with fewer than 2 quotes] {len(thin)} of {len(themes)} themes, e.g. \"{thin[0]}\"."
        elif unseen:
            why = f"[theme name not in its quotes] {len(unseen)} of {len(themes)} themes, e.g. \"{unseen[0]}\"."
        else:
            why = "Every theme has two or more quotes that use its words."
        g["theme_support"] = (_clamp(score), why)

    # insight support: has quotes, and says something its quotes share words with.
    if not insights:
        g["insight_support"] = (1, "[no insights] The output has no insights.")
    else:
        bare = [i["statement"] for i in insights if not i.get("quotes")]
        loose = [i["statement"] for i in insights if i.get("quotes")
                 and not content(i["statement"]) & content(" ".join(i["quotes"]))]
        score = 5 - 3 * len(bare) / len(insights) - 2 * len(loose) / len(insights)
        if bare:
            why = f"[insight with no quote] {len(bare)} of {len(insights)} insights cite nothing."
        elif loose:
            why = f"[insight not backed by its quotes] {len(loose)} of {len(insights)}, e.g. \"{loose[0][:80]}\"."
        else:
            why = "Each insight shares concrete words with the quotes it cites."
        g["insight_support"] = (_clamp(score), why)

    # coverage: how many transcripts are quoted in themes or insights.
    labels = [t["label"] for t in transcripts]
    by_label = {t["label"]: t["text"] for t in transcripts}
    quoted = set()
    for item in themes + insights:
        for q in item.get("quotes", []):
            for lab, text in by_label.items():
                if q and q[:60] in text:
                    quoted.add(lab)
    share = len(quoted) / len(labels) if labels else 0
    missing = [lab for lab in labels if lab not in quoted]
    g["coverage"] = (_clamp(1 + 4 * share),
                     f"[transcript not covered] {', '.join(missing)} not quoted in any theme or insight."
                     if missing else f"All {len(labels)} transcripts are quoted.")

    # specificity: theme names made of filler, template insights, one-word opportunities.
    problems = []
    filler_names = [t["name"] for t in themes
                    if sum(w in FILLER for w in words(t["name"])) >= max(1, len(words(t["name"])) // 2)]
    if filler_names:
        problems.append((f"[filler words in theme name] {len(filler_names)} of {len(themes)}, "
                         f"e.g. \"{filler_names[0]}\".", len(filler_names) / max(1, len(themes))))
    slash = [t["name"] for t in themes if " / " in t["name"]]
    if slash:
        problems.append((f"[theme name is a word list] {len(slash)} of {len(themes)}, e.g. \"{slash[0]}\".",
                         len(slash) / max(1, len(themes))))
    def glued_part(part: str, quotes: list[str]) -> bool:
        """Every word of the part is in the quotes, but never side by side: words glued together after stop
        words were dropped ("review hope" from "review the first hundred and hope"). A model's own wording,
        with words the quotes don't use, isn't flagged here; theme support covers that."""
        ws = words(part)
        text = " ".join(quotes).lower()
        if len(ws) < 2 or not all(re.search(rf"\b{re.escape(w)}\b", text) for w in ws):
            return False
        return re.search(r"\b" + r"\W+".join(re.escape(w) for w in ws) + r"\b", text) is None

    glued = [t["name"] for t in themes if t["name"] not in slash and any(
        glued_part(part, t.get("quotes", [])) for part in re.split(r"\s+and\s+|,\s*", t["name"].lower()))]
    if glued:
        problems.append((f"[theme name not a phrase from its quotes] {len(glued)} of {len(themes)}, "
                         f"e.g. \"{glued[0]}\".", len(glued) / max(1, len(themes))))
    templ = [i["statement"] for i in insights if TEMPLATE_INSIGHT.search(i["statement"])]
    if templ:
        problems.append((f"[template insight] {len(templ)} of {len(insights)} insights only count quotes.",
                         len(templ) / max(1, len(insights))))
    vague = [o for o in opps if VAGUE_HMW.search(o.strip())]
    if vague:
        problems.append((f"[vague opportunity] {len(vague)} of {len(opps)}, e.g. \"{vague[0]}\".",
                         len(vague) / max(1, len(opps))))
    if not opps:
        problems.append(("[no opportunities] The output has no opportunities.", 1.0))
    penalty = sum(p for _, p in problems)
    g["specificity"] = (_clamp(5 - 1.5 * penalty),
                        " ".join(w for w, _ in problems) or "Theme names and insights are specific.")

    # glossary use: terms the transcripts use (by name or alias) should appear by their glossary name.
    if not glossary:
        g["glossary_use"] = (3, "No glossary for this study.")
    else:
        all_text = " ".join(by_label.values()).lower()
        out_text = " ".join([t["name"] + " " + t.get("description", "") for t in themes]
                            + [i["statement"] for i in insights] + list(opps)).lower()
        relevant, used = [], []
        for term in glossary:
            names = [term["term"]] + [a.strip() for a in term.get("also_called", "").split(",") if a.strip()]
            if any(re.search(rf"\b{re.escape(n.lower())}\b", all_text) for n in names):
                relevant.append(term["term"])
                if re.search(rf"\b{re.escape(term['term'].lower())}\b", out_text):
                    used.append(term["term"])
        if not relevant:
            g["glossary_use"] = (3, "The transcripts don't use any glossary terms.")
        else:
            missing_terms = [t for t in relevant if t not in used]
            g["glossary_use"] = (_clamp(1 + 4 * len(used) / len(relevant)),
                                 f"[glossary term unused] {', '.join(missing_terms)} come up in the transcripts but "
                                 f"not in themes, insights or opportunities." if missing_terms
                                 else f"Uses {', '.join(used)} by their glossary names.")
    return g


def grade(outputs: list[dict], transcripts: list[dict], glossary: list[dict]) -> dict:
    """Same shape as the model judge's answer: {"grades": [{label, <key>, <key>_why, best, worst}]}"""
    grades = []
    for o in outputs:
        g = grade_output(o, transcripts, glossary)
        row = {"label": o["label"]}
        for k in KEYS:
            row[k], row[k + "_why"] = g[k]
        ranked = sorted(KEYS, key=lambda k: g[k][0])
        row["best"], row["worst"] = ranked[-1], ranked[0]
        grades.append(row)
    return {"grades": grades}

