"""Fetch the public transcripts a test set links to, and keep only the stretch you picked.

Runs on your computer and costs nothing (no model). The text goes to data/podcasts/, which git ignores: the
transcripts belong to the shows, so only the links and times live in the public repo.

Each source in evals/testsets/<name>.json can say:
  transcript_url  the page with the transcript
  start, end      the stretch to keep, like "8:17" and "23:16"
  length          the episode length, used when the transcript has no timestamps (the stretch is then cut by
                  position: 7:00 to 15:00 of a 20:00 episode keeps 35% to 75% of the text)
  starts_after    text just before the transcript on the page (optional)
  ends_before     text just after it (optional)
"""

from __future__ import annotations

import html as htmllib
import re
from pathlib import Path

from . import config

TS = re.compile(r"(?:^|[\[(\s])(\d{1,2}):(\d{2})(?:\.\d+)?(?=[\])\s]|$)")
BLOCK = re.compile(r"</?(?:p|div|br|li|h[1-6]|tr|section|article|blockquote|dd|dt)\b[^>]*>", re.I)


def seconds(t: str) -> int:
    parts = [int(x) for x in t.strip().split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts
    return h * 3600 + m * 60 + s


def page_lines(raw: str) -> list[str]:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header)\b.*?</\1>", " ", raw)
    raw = BLOCK.sub("\n", raw)
    raw = re.sub(r"<[^>]+>", "", raw)
    text = htmllib.unescape(raw).replace("\xa0", " ")
    return [re.sub(r"\s+", " ", line).strip() for line in text.split("\n") if line.strip()]


def _find(lines: list[str], marker: str, last: bool) -> int | None:
    """Where a marker line is: a line that is exactly the marker wins over one that only contains it. For the start,
    the last exact match with real text after it (a heading can repeat as a list item just below it)."""
    m = marker.lower()
    exact = [i for i, l in enumerate(lines) if l.lower().strip(" #*:") == m]
    if last:
        exact = [i for i in exact if sum(len(l) for l in lines[i + 1:]) > 2000] or exact
    if exact:
        return exact[-1] if last else exact[0]
    loose = [i for i, l in enumerate(lines) if m in l.lower()]
    return loose[0] if loose else None


def _region(lines: list[str], starts_after: str = "", ends_before: str = "") -> list[str]:
    if starts_after:
        i = _find(lines, starts_after, last=True)
        if i is not None:
            lines = lines[i + 1:]
    if ends_before:
        i = _find(lines, ends_before, last=False)
        if i is not None:
            lines = lines[:i]
    return lines


def _stamp(line: str) -> int | None:
    """The time a turn starts, when the line opens with one or is a short speaker line holding one."""
    m = TS.search(line)
    if not m or (m.start() > 2 and len(line) > 80):
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _tidy(lines: list[str]) -> str:
    """Drop the timestamps, and put a short speaker line in front of what they said."""
    out: list[str] = []
    pending = ""
    for line in lines:
        line = TS.sub(" ", line).strip(" ()[]*-:").strip()
        if not line:
            continue
        if len(line) <= 40 and not re.search(r"[.?!,]$", line) and len(line.split()) <= 5:
            pending = line
            continue
        if pending and not re.match(r"^[A-Z][\w .,'-]{0,40}:", line):
            line = f"{pending}: {line}"
        pending = ""
        out.append(line)
    return "\n".join(out)


def trim(lines: list[str], src: dict) -> tuple[str, str]:
    """(text, how it was cut)."""
    lines = _region(lines, src.get("starts_after", ""), src.get("ends_before", ""))
    start, end = seconds(src.get("start", "0:00")), seconds(src.get("end", "999:00"))
    stamped = [(i, _stamp(l)) for i, l in enumerate(lines)]
    stamped = [(i, t) for i, t in stamped if t is not None]
    # A chapter list above the transcript has its own run of times, so use the longest run that only goes up.
    runs: list[list[tuple[int, int]]] = []
    for i, t in stamped:
        if runs and t >= runs[-1][-1][1]:
            runs[-1].append((i, t))
        else:
            runs.append([(i, t)])
    run = max(runs, key=len) if runs else []
    if len(run) >= 10:
        first = next((i for i, t in run if t >= start), None)
        last = next((i for i, t in run if t >= end), None)
        if first is not None:
            kept = lines[first:last] if last is not None else lines[first:run[-1][0] + 2]
            return _tidy(kept), f"by timestamps {src.get('start', '0:00')} to {src.get('end', 'end')}"
    length = seconds(src["length"]) if src.get("length") else 0
    if not length:
        return _tidy(lines), "whole transcript (no timestamps and no length given)"
    text = _tidy(lines)
    a, b = int(len(text) * start / length), int(len(text) * min(end, length) / length)
    a = text.rfind("\n", 0, a) + 1 if a else 0
    b2 = text.find("\n", b)
    return text[a:b2 if b2 > 0 else len(text)], f"by position {start * 100 // length}% to {min(end, length) * 100 // length}% (no timestamps)"


def out_path(src: dict) -> Path:
    return config.project_root() / src["file"]


def fetch_all(testset: dict, get=None) -> list[dict]:
    """Fetch and trim every source that has a transcript_url. Returns one line of results per source."""
    if get is None:
        import httpx

        def get(url: str) -> str:
            r = httpx.get(url, follow_redirects=True, timeout=60, headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) VoightComp/0.1 (local research tool)"})
            r.raise_for_status()
            return r.text

    results = []
    for src in testset.get("sources", []):
        url = src.get("transcript_url")
        if not url or not src.get("file"):
            continue
        row = {"file": src["file"], "title": src.get("title", ""), "split": src.get("split", "working")}
        try:
            text, how = trim(page_lines(get(url)), src)
            if len(text) < 500:
                raise ValueError(f"only {len(text)} characters came out; the page may have changed")
            path = out_path(src)
            path.parent.mkdir(parents=True, exist_ok=True)
            header = f"{src.get('show', '')}: {src.get('title', '')} ({src.get('date', '')})\nSource: {url}\n\n"
            path.write_text(header + text + "\n")
            row.update(chars=len(text), how=how)
        except Exception as exc:
            row.update(chars=0, error=str(exc)[:200])
        results.append(row)
    return results
