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


def _sentences(text: str) -> list[tuple[str, str]]:
    """(speaker, sentence) for participant speech. Lines without a speaker count as the participant's."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^([^:\n]{1,40}):\s+(.*)$", line)
        speaker, body = (m.group(1).strip(), m.group(2)) if m else ("", line)
        if speaker.lower().rstrip(" 0123456789") in ROLE_WORDS:
            continue
        body = re.sub(r"^\[\d\d:\d\d\]\s*", "", body)
        for s in re.split(r"(?<=[.!?])\s+", body):
            if 6 <= len(s.split()) <= 60:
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


def synthesize(user: str) -> dict:
    hl = [(m.group(1), m.group(2), m.group(5)) for m in QUOTE_LINE.finditer(user.split("HIGHLIGHTS", 1)[-1])]
    if not hl:
        return {"themes": [], "insights": [], "opportunities": []}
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
            topics.append(picked)
        assign = weights.argmax(axis=1)
        weight_of = [{words[i]: c for i, c in enumerate(comp) if " " not in words[i]} for comp in model.components_]
    except ValueError:
        topics, assign, weight_of = [["general"]], [0] * len(hl), [{}]
    themes, insights, opps = [], [], []
    for t, top_words in enumerate(topics):
        members = [hl[i] for i in range(len(hl)) if assign[i] == t]
        if not members:
            continue
        name = _theme_name(top_words, [q for _, _, q in members], weight_of[t])
        ids = [h for h, _, _ in members]
        sources = sorted({src for _, src, _ in members})
        themes.append({"name": name.capitalize(), "description": f"Quotes that share the words: {', '.join(top_words)}.",
                       "highlight_ids": ids})
        insights.append({"statement": f"{len(ids)} quotes from {len(sources)} source(s) talk about {', '.join(top_words)}.",
                         "why_it_matters": "Counted, not interpreted: no model was used.",
                         "confidence": "high" if len(sources) >= 3 else "medium" if len(sources) == 2 else "low",
                         "theme": name.capitalize(), "highlight_ids": ids[:6]})
        feel = [sentiment(q)[0] for _, _, q in members]
        if feel.count("negative") >= max(1, len(feel) // 3):
            hmw = f"How might we take the pain out of {name.lower()}?"
        else:
            hmw = f"How might we build on {name.lower()}?"
        opps.append({"how_might_we": hmw,
                     "description": "Built from the theme's own phrases and its quotes' tone; no model was used.", "insight_numbers": [len(insights)],
                     "impact": "medium"})
    return {"themes": themes, "insights": insights, "opportunities": opps}


def _phrases(quote: str, stop: set[str], max_len: int = 4) -> set[str]:
    """Runs of 1 to 4 words, as said, that start and end on a word that carries meaning."""
    raw = re.findall(r"[A-Za-z][A-Za-z'-]*", TOKEN.sub(" ", quote))
    # Skip names: a Capitalized word that doesn't start the sentence is likely a person, company or place the
    # anonymizer missed, and a theme name would repeat it on every screen.
    proper = {w.lower() for k, w in enumerate(raw) if k and w[0].isupper() and not w.isupper() and w != "I"}
    toks = [w.lower() for w in raw]
    out = set()
    for i in range(len(toks)):
        for j in range(i + 1, min(len(toks), i + max_len) + 1):
            span = toks[i:j]
            if span[0] in stop or span[-1] in stop or len(span[0]) < 3 or len(span[-1]) < 3 or proper & set(span):
                continue
            out.add(" ".join(span))
    return out


def _theme_name(top_words: list[str], quotes: list[str] | None = None, weight: dict | None = None) -> str:
    """Name a theme with phrases people actually said, ranked by how much they carry the topic's words:
    "Knockout questions and rejection email", not "worst knockout / questions"."""
    if not top_words:
        return "General"
    if quotes and weight:
        stop = set(_stop_words())

        def score(ph: str) -> float:
            ws = ph.split()
            content = [w for w in ws if w not in stop]
            base = sum(weight.get(w, 0.0) for w in content)
            return base * (1.0 if len(content) >= 2 else 0.6) / (1 + 0.2 * (len(ws) - len(content)))

        cands = set().union(*(_phrases(q, stop) for q in quotes))
        # A phrase counts only if two or more of the theme's quotes, or its top words, back it.
        ranked = sorted(cands, key=lambda ph: (-score(ph), ph))
        picked: list[str] = []
        for ph in ranked:
            if score(ph) <= 0:
                break
            if picked and set(ph.split()) & set(" ".join(picked).split()):
                continue
            picked.append(ph)
            if len(picked) == 2:
                break
        if picked:
            if len(picked) == 2 and score(picked[1]) < 0.35 * score(picked[0]):
                picked = picked[:1]
            return " and ".join(picked)
    return top_words[0] if len(top_words) == 1 else f"{top_words[0]} and {top_words[1]}"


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
        return transcript(user, glossary)
    if "themes" in keys:
        return synthesize(user)
    if "answer" in keys:
        return ask(user)
    if "score" in keys:
        return judge(user)
    return combine(user)


def as_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)
