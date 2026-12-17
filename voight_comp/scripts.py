"""The no-model baseline: classic text analysis, no LLM at all.

It answers the same requests as Claude or a local model, so the evals can compare all three on the same
transcripts. What it does:
- summaries: extractive. It picks the most central sentences, word for word (a simple TextRank).
- highlights: central sentences that carry strong feeling or your glossary terms.
- tags and themes: TF-IDF keywords and NMF topic modeling (groups quotes that share words).
- sentiment: VADER, a word-list scorer.
- insights and opportunities: counts and templates only. This is where scripts can't interpret, and
  where the evals should show what a language model adds.
- judge: word-similarity, a crude stand-in for an LLM judge.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

ROLE_WORDS = {"interviewer", "moderator", "host", "researcher", "facilitator", "q"}
QUOTE_LINE = re.compile(r'^(H\d+) \[([^\]]*)\] (?:\(([^)]*)\) )?([^:\n]*): "(.*)"$', re.M)
# Tokens like [PERSON_1] are not words to count.
TOKEN = re.compile(r"\[[A-Z]+_\d+\]")


@lru_cache(maxsize=1)
def _vader():
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

    return SentimentIntensityAnalyzer()


def sentiment(text: str) -> tuple[str, float]:
    c = _vader().polarity_scores(text)["compound"]
    if c >= 0.5:
        return "positive", c
    if c <= -0.3:
        return "negative", c
    return ("mixed", c) if abs(c) > 0.15 else ("neutral", c)


# Words that say nothing about a theme: speech filler, pronoun contractions and vague verbs. Without these,
# themes come out named "I'm / like / told".
SPEECH_FILLER = set("""
i'm i've i'd i'll it's that's there's don't didn't doesn't can't won't isn't wasn't you're we're they're
like just really actually honestly basically literally maybe kind sort pretty lot lots thing things stuff
told tell said say says saying know think thought feel felt mean guess want wants wanted make makes made
get gets got getting go goes going went come came take takes took look looks looked people person half
way time times day days week weeks year years right good bad sure yeah okay ok um uh oh well also even
""".split())


def _stop_words():
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS

    return sorted(ENGLISH_STOP_WORDS | SPEECH_FILLER)


def _vectorizer(**kw):
    from sklearn.feature_extraction.text import TfidfVectorizer

    return TfidfVectorizer(stop_words=_stop_words(), token_pattern=r"(?u)\b[a-zA-Z][a-zA-Z'-]{2,}\b",
                           preprocessor=lambda s: TOKEN.sub(" ", s.lower()), **kw)


# A whole line in brackets is a header the tool or a fetch added ('[Show, "Title", 2026-01-05, from https://...]'),
# not something anyone said. So is a bare web address.
HEADER = re.compile(r"^\[[^\]]*\]$|https?://|^www\.", re.I)


def _sentences(text: str) -> list[tuple[str, str]]:
    """(speaker, sentence) for participant speech. Lines without a speaker count as the participant's. Header lines
    and questions are left out: a question is the asker's, not a finding."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or HEADER.search(line):
            continue
        m = re.match(r"^([^:\n]{1,40}):\s+(.*)$", line)
        speaker, body = (m.group(1).strip(), m.group(2)) if m else ("", line)
        if speaker.lower().rstrip(" 0123456789") in ROLE_WORDS:
            continue
        body = re.sub(r"^\[\d\d:\d\d\]\s*", "", body)
        for s in re.split(r"(?<=[.!?])\s+", body):
            if 6 <= len(s.split()) <= 60 and not s.rstrip().endswith("?"):
                out.append((speaker, s.strip()))
    return out


def _centrality(sentences: list[str]) -> list[float]:
    if len(sentences) < 2:
        return [1.0] * len(sentences)
    try:
        m = _vectorizer().fit_transform(sentences)
    except ValueError:  # only stop words
        return [0.0] * len(sentences)
    sim = (m @ m.T).toarray()
    # A few rounds of PageRank over the similarity graph (TextRank).
    n = len(sentences)
    rows = sim.sum(axis=1)
    rows[rows == 0] = 1
    w = sim / rows[:, None]
    score = [1.0 / n] * n
    for _ in range(20):
        score = [0.15 / n + 0.85 * sum(w[j][i] * score[j] for j in range(n)) for i in range(n)]
    top = max(score) or 1
    return [s / top for s in score]


def _keywords(texts: list[str], k: int = 3) -> list[list[str]]:
    try:
        vec = _vectorizer(ngram_range=(1, 2), max_features=2000)
        m = vec.fit_transform(texts)
    except ValueError:
        return [[] for _ in texts]
    words = vec.get_feature_names_out()
    out = []
    for i in range(m.shape[0]):
        row = m.getrow(i)
        pairs = sorted(zip(row.indices, row.data), key=lambda p: -p[1])
        picked: list[str] = []
        for idx, _ in pairs:
            w = words[idx]
            if not any(w in p or p in w for p in picked):
                picked.append(w)
            if len(picked) == k:
                break
        out.append(picked)
    return out


def transcript(user: str, glossary: list[str]) -> dict:
    body = user.split("TRANSCRIPT:", 1)[-1]
    sents = _sentences(body)
    if not sents:
        return {"summary": "No participant speech found.", "participant": "Unknown", "key_points": [], "highlights": []}
    texts = [s for _, s in sents]
    cent = _centrality(texts)
    keys = _keywords(texts)
    ranked = sorted(range(len(texts)), key=lambda i: -cent[i])
    summary_ids = sorted(ranked[:3])
    key_ids = sorted(ranked[:5])

    def hl_score(i: int) -> float:
        feel = abs(sentiment(texts[i])[1])
        gloss = sum(1 for g in glossary if g and g in texts[i].lower())
        return cent[i] + 0.6 * feel + 0.4 * gloss

    hl_ids = sorted(sorted(range(len(texts)), key=lambda i: -hl_score(i))[:8])
    speakers = [sp for sp, _ in sents if sp]
    highlights = []
    for i in hl_ids:
        gl = [g for g in glossary if g and g in texts[i].lower()]
        tags = (gl + keys[i])[:3] or ["general"]
        highlights.append({"quote": texts[i], "speaker": sents[i][0], "tags": tags, "sentiment": sentiment(texts[i])[0],
                           "note": f"Central sentence (score {cent[i]:.2f}), picked without a model."})
    return {"summary": " ".join(texts[i] for i in summary_ids),
            "participant": (max(set(speakers), key=speakers.count) if speakers else "Participant") + " (no model: role unknown)",
            "key_points": [texts[i] for i in key_ids], "highlights": highlights}


def combine(user: str) -> dict:
    summaries = re.findall(r"^Summary: (.*)$", user, re.M)
    points = re.findall(r"^- (.*)$", user, re.M)
    return {"summary": " ".join(summaries)[:1500], "participant": "Participant", "key_points": points[:7]}


def _word_clusters(hl: list[tuple[str, str, str]]) -> list[tuple[list[str], list[tuple[str, str, str]]]]:
    """Group quotes by shared words (NMF). Used only for quotes no glossary term covers."""
    quotes = [q for _, _, q in hl]
    k = max(1, min(6, len(hl) // 4))
    try:
        from sklearn.decomposition import NMF

        vec = _vectorizer(ngram_range=(1, 2), min_df=1, max_features=3000)
        m = vec.fit_transform(quotes)
        k = min(k, m.shape[1]) or 1
        model = NMF(n_components=k, init="nndsvda", random_state=0, max_iter=500)
        weights = model.fit_transform(m)
        words = vec.get_feature_names_out()
        topics = []
        for comp in model.components_:
            order = [words[idx] for idx in comp.argsort()[::-1]]
            picked: list[str] = []
            for w in order:
                if not any(w in p or p in w for p in picked):
                    picked.append(w)
                if len(picked) == 3:
                    break
            # Lead with the strongest two-word phrase, if one ranks near the top: "knockout questions" says
            # more than "knockout".
            phrase = next((w for w in order[:8] if " " in w), None)
            if phrase:
                picked = [phrase] + [w for w in picked if w not in phrase and phrase.find(w) < 0][:2]
            topics.append(picked)
        assign = weights.argmax(axis=1)
    except ValueError:
        topics, assign = [["general"]], [0] * len(hl)
    out = []
    for t, top_words in enumerate(topics):
        members = [hl[i] for i in range(len(hl)) if assign[i] == t]
        if len(members) >= 2:
            out.append((top_words, members))
    return out


CONTACT = re.compile(r"\b(reach|contact|call|text|email) me\b|\[PHONE_\d+\]", re.I)
NUMBERS = ("three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen twenty thirty forty fifty "
           "sixty seventy eighty ninety hundred half").split()
DETAIL = re.compile(r"\b((?:\d[\d,.]*%?|" + "|".join(NUMBERS) + r")(?:\s+(?:hundred|thousand|percent))?"
                    r"\s+(?:of\s+the\s+)?[a-z]{3,}(?:\s+(?:later|ago|each|per\s+[a-z]+))?)", re.I)


def glossary_entries(system: str) -> list[dict]:
    """The study's glossary from the prompt: each term as written, plus what people also call it."""
    section = system.split("GLOSSARY", 1)[1].split("\n\n", 1)[0] if "GLOSSARY" in system else ""
    out = []
    for m in re.finditer(r"^- ([^:\n(]+)(.*)$", section, re.M):
        aliases = re.search(r"people also say: ([^)]*)\)", m.group(2))
        out.append({"term": m.group(1).strip(),
                    "aliases": [a.strip() for a in aliases.group(1).split(",") if a.strip()] if aliases else []})
    return out


def _mentions(entry: dict, text: str) -> bool:
    for name in [entry["term"]] + entry["aliases"]:
        ws = name.lower().split()
        last = re.escape(ws[-1]) + r"(?:s|es|ed)?"
        if ws[-1].endswith("ing") and len(ws[-1]) > 5:  # "ghosting" also matches "ghosted", "ghosts"
            last = f"(?:{last}|{re.escape(ws[-1][:-3])}(?:ed|s)?)"
        pattern = r"\b" + r"\s+".join([re.escape(w) for w in ws[:-1]] + [last]) + r"\b"
        if re.search(pattern, text.lower()):
            return True
    return False


def _sharpest(quotes: list[str], max_words: int = 14) -> tuple[str, float]:
    """The most strongly felt clause in a set of quotes, trimmed: the line a theme's opportunity answers."""
    best, score = "", 1.0
    for q in quotes:
        for part in re.split(r",\s*(?:and|but|so|because)\s+|;\s+|(?<=[.!?])\s+", q):
            part = part.strip().rstrip(".!?,")
            if len(part.split()) < 4:
                continue
            c = sentiment(part)[1]
            if c < score:
                best, score = part, c
    if not best and quotes:
        best = quotes[0].rstrip(".!?")
    ws = best.split()
    return (" ".join(ws[:max_words]) + ("..." if len(ws) > max_words else "")), score


def _details(quotes: list[str], k: int = 3) -> list[str]:
    stop = set(_stop_words())
    found: list[str] = []
    for q in quotes:
        for m in DETAIL.finditer(q):
            d = m.group(1).lower()
            if d.split()[-1] in stop:
                continue
            if d not in found:
                found.append(d)
    return found[:k]


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z][a-z'-]*", TOKEN.sub(" ", text.lower().replace("\u2019", "'")))


def _shared_phrase(quotes: list[str]) -> tuple[str, int]:
    """The two- or three-word phrase the most quotes say, word for word ("ghost jobs", "hiring manager"). It must
    start and end on a real word, not filler, and two or more quotes must say it. ("", 0) when none does."""
    stop = set(_stop_words())
    seen: dict[str, set[int]] = {}
    for i, q in enumerate(quotes):
        ws = _words(q)
        for n in (2, 3):
            for j in range(len(ws) - n + 1):
                g = ws[j:j + n]
                if g[0] in stop or g[-1] in stop or len(g[0]) < 3 or len(g[-1]) < 3:
                    continue
                seen.setdefault(" ".join(g), set()).add(i)
    best = max(seen.items(), key=lambda kv: (len(kv[1]), len(kv[0].split())), default=("", set()))
    return (best[0], len(best[1])) if len(best[1]) >= 2 else ("", 0)


def _tone(quotes: list[str]) -> tuple[str, int, int]:
    """How people sound about a theme: (word, negative count, positive count)."""
    # Score each clause, not the whole quote: "the process was fine, but being ghosted hurt" is a complaint, and
    # the whole sentence averages out to neutral.
    neg = pos = 0
    for q in quotes:
        cs = [sentiment(c)[1] for c in re.split(r",\s*|;\s*|(?<=[.!?])\s+", q) if len(c.split()) >= 3] or [sentiment(q)[1]]
        if min(cs) <= -0.3:
            neg += 1
        elif max(cs) >= 0.5:
            pos += 1
    if neg > pos and neg * 2 >= len(quotes):
        return "a problem", neg, pos
    if neg > pos:
        return "a problem for some", neg, pos
    if pos > neg and pos * 2 >= len(quotes):
        return "working", neg, pos
    if neg and pos:
        return "split", neg, pos
    return "mentioned without strong feeling", neg, pos


def _dedupe(members: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    out, seen = [], set()
    for h in members:
        key = " ".join(_words(h[2]))
        if key and key not in seen:
            seen.add(key)
            out.append(h)
    return out


def synthesize(user: str, glossary=None) -> dict:
    """Themes by topic, not by shared words. Your glossary terms are the topics: every term two or more quotes
    use becomes a theme. Quotes no term covers are grouped by shared words, as before. Contact lines (a phone
    number, "reach me at...") are left out. Each opportunity answers the theme's most strongly felt line."""
    hl = [(m.group(1), m.group(2), m.group(5)) for m in QUOTE_LINE.finditer(user.split("HIGHLIGHTS", 1)[-1])]
    hl = _dedupe([h for h in hl if not HEADER.search(h[2])])
    if not hl:
        return {"themes": [], "insights": [], "opportunities": []}
    entries = [g if isinstance(g, dict) else {"term": g, "aliases": []} for g in (glossary or [])]
    usable = [h for h in hl if not (CONTACT.search(h[2]) and sentiment(h[2])[0] != "negative")]
    # Count transcripts from the summaries list when it's there: a transcript with no highlights still counts.
    summary_part = user.split("TRANSCRIPT SUMMARIES", 1)[-1].split("HIGHLIGHTS", 1)[0] if "TRANSCRIPT SUMMARIES" in user else ""
    n = max(len({src for _, src, _ in hl}), len(re.findall(r"^- [^:\n]+:", summary_part, re.M)))

    groups: list[tuple] = []  # (name, description, members)
    left = list(usable)
    by_count = sorted(entries, key=lambda e: -sum(_mentions(e, q) for _, _, q in usable))
    for e in by_count:
        members = [h for h in left if _mentions(e, h[2])]
        if len(members) < 2:
            continue
        also = f" (or {', '.join(e['aliases'])})" if e["aliases"] else ""
        groups.append((e["term"][0].upper() + e["term"][1:], f"Quotes that mention {e['term']}{also}.", members))
        left = [h for h in left if h not in members]
    if len(groups) < 6 and len(left) >= 4:
        for _, members in _word_clusters(left):
            if len(groups) >= 6:
                break
            # No glossary term covers these. Name the group by a phrase two or more of its quotes say word for word.
            # With no such phrase the group is a bag of shared words, not a theme, so it's left out.
            phrase, k = _shared_phrase([q for _, _, q in members])
            if not phrase:
                continue
            # Keep only the quotes that say it, so every quote in the theme is about the theme.
            members = [h for h in members if phrase in " ".join(_words(h[2]))]
            groups.append((phrase[0].upper() + phrase[1:], f'Quotes where people say "{phrase}".', members))

    themes, insights, opps, used_lines = [], [], [], set()
    for name, description, members in groups[:6]:
        ids = [h for h, _, _ in members]
        quotes = [q for _, _, q in members]
        sources = sorted({src for _, src, _ in members})
        # Each theme gets its own sharpest line, so two themes don't answer the same complaint.
        line, feel = _sharpest([q for q in quotes if not any(u in q for u in used_lines)] or quotes)
        used_lines.add(line.rstrip("."))
        details = _details(quotes)
        tone, neg, pos = _tone(quotes)
        topic = name if name[:2].isupper() else name[0].lower() + name[1:]
        themes.append({"name": name, "description": f"{description} In {len(sources)} of {n} transcripts.",
                       "highlight_ids": ids})
        if tone == "a problem":
            statement = (f"People describe {topic} as a problem: {neg} of the {len(quotes)} quotes about it "
                         f"{'is a complaint' if neg == 1 else 'are complaints'}")
        elif tone == "a problem for some":
            statement = (f"Some people describe {topic} as a problem: {neg} of the {len(quotes)} quotes about it "
                         f"{'is a complaint' if neg == 1 else 'are complaints'}")
        elif tone == "working":
            statement = (f"People say {topic} works for them: {pos} of the {len(quotes)} quotes about it "
                         f"{'is' if pos == 1 else 'are'} positive")
        elif tone == "split":
            statement = f"People are split on {topic}: {neg} quotes negative, {pos} positive"
        else:
            statement = f"People bring up {topic} without strong feeling either way"
        statement += f", with specifics like {', '.join(details)}" if details else ""
        statement += f". The sharpest line: \"{line}\""
        reach = ("several transcripts, so it is a pattern" if len(sources) >= 3 else
                 "two transcripts, so it may be a pattern" if len(sources) == 2 else "one transcript, so it is one person's view")
        insights.append({"statement": statement,
                         "why_it_matters": f"It comes from {reach}. Read by rules, not a model: check the quotes.",
                         "confidence": "high" if len(sources) >= 3 else "medium" if len(sources) == 2 else "low",
                         "theme": name, "highlight_ids": ids[:6]})
        if feel < -0.05:
            hmw = f"How might we change {topic} so people stop saying \"{line}\"?"
        elif feel > 0.3:
            hmw = f"How might we do more of what works in {topic}, like \"{line}\"?"
        else:
            hmw = f"How might we help with {topic}, where people say \"{line}\"?"
        opps.append({"how_might_we": hmw, "description": "Built from the theme's most strongly felt line; no model was used.",
                     "insight_numbers": [len(insights)], "impact": "high" if len(sources) >= 3 else "medium"})
    return {"themes": themes, "insights": insights, "opportunities": opps}


def _theme_name(top_words: list[str]) -> str:
    """A readable name from the topic's top terms: "Knockout questions and rejection", not "knockout / rejection"."""
    if not top_words:
        return "General"
    if len(top_words) == 1:
        return top_words[0]
    return f"{top_words[0]} and {top_words[1]}"


def _similarity(a: str, b: str) -> float:
    try:
        m = _vectorizer(ngram_range=(1, 2)).fit_transform([a, b])
        return float((m[0] @ m[1].T).toarray()[0][0])
    except ValueError:
        return 0.0


def ask(user: str) -> dict:
    q = re.search(r"QUESTION: (.*)", user)
    question = q.group(1) if q else ""
    hl = [(m.group(1), m.group(5)) for m in QUOTE_LINE.finditer(user.split("HIGHLIGHTS", 1)[-1])]
    scored = sorted(((_similarity(question, quote), hid) for hid, quote in hl), reverse=True)
    hits = [hid for s, hid in scored[:5] if s > 0.05]
    answer = (f"These {len(hits)} quotes share the most words with your question. No model was used, so read them "
              f"and draw the conclusion yourself.") if hits else "No quotes share words with the question."
    return {"answer": answer, "highlight_ids": hits, "caveats": "Word matching only, no understanding."}


def judge(user: str) -> dict:
    fix = re.search(r'corrected version: "(.*)"\n', user)
    new = re.search(r'NEW \w+ from the tool: "(.*)"\n', user)
    if fix and new:
        a, b = fix.group(1), new.group(1)
    else:
        ins = re.search(r'Insight: "(.*)"\n', user)
        quotes = " ".join(re.findall(r'^- "(.*)"$', user, re.M))
        a, b = (ins.group(1) if ins else ""), quotes
    s = _similarity(a, b)
    return {"score": max(1, min(5, 1 + round(s * 5))), "reason": f"Word similarity {s:.2f} (no-model judge, crude)."}


def complete(system: str, user: str, schema: dict) -> dict:
    keys = set(schema.get("properties", {}))
    section = system.split("GLOSSARY", 1)[1].split("\n\n", 1)[0] if "GLOSSARY" in system else ""
    glossary = [m.group(1).strip().lower() for m in re.finditer(r"^- ([^:\n(]+)", section, re.M)]
    if "highlights" in keys:
        glossary = glossary + [a.lower() for e in glossary_entries(system) for a in e["aliases"]]
        return transcript(user, glossary)
    if "themes" in keys:
        return synthesize(user, glossary_entries(system))
    if "answer" in keys:
        return ask(user)
    if "score" in keys:
        return judge(user)
    return combine(user)


def as_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)
