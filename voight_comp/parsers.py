"""Turn uploaded files into plain transcript text: .txt .md .vtt .srt .docx .json"""
from __future__ import annotations

import io
import json
import re

TIMESTAMP = re.compile(r"^\s*\d{1,2}:\d{2}(:\d{2})?([.,]\d{1,3})?\s*-->\s*\d{1,2}:\d{2}(:\d{2})?([.,]\d{1,3})?.*$")
VTT_VOICE = re.compile(r"<v\s+([^>]+)>(.*?)(</v>|$)")
TAG = re.compile(r"<[^>]+>")
SUPPORTED = (".txt", ".md", ".vtt", ".srt", ".docx", ".json")


def parse(filename: str, data: bytes) -> str:
    name = filename.lower()
    if name.endswith(".docx"):
        return _docx(data)
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    if name.endswith(".vtt") or name.endswith(".srt"):
        return _captions(text)
    if name.endswith(".json"):
        return _json(text)
    return text.strip()


def _docx(data: bytes) -> str:
    import docx  # python-docx

    document = docx.Document(io.BytesIO(data))
    return "\n".join(p.text for p in document.paragraphs if p.text.strip()).strip()


def _json(text: str) -> str:
    """Accepts [{"speaker": "...", "text": "..."}] or {"segments": [...]} (a common export shape)."""
    obj = json.loads(text)
    segments = obj.get("segments", obj) if isinstance(obj, dict) else obj
    lines = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        speaker = seg.get("speaker") or seg.get("speaker_name") or ""
        words = (seg.get("text") or "").strip()
        if words:
            lines.append(f"{speaker}: {words}" if speaker else words)
    return _merge_speakers(lines)


def _captions(text: str) -> str:
    lines: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line == "WEBVTT" or line.isdigit() or TIMESTAMP.match(line):
            continue
        if line.startswith(("NOTE", "STYLE", "REGION", "Kind:", "Language:")):
            continue
        voice = VTT_VOICE.search(line)
        if voice:
            line = f"{voice.group(1).strip()}: {TAG.sub('', voice.group(2)).strip()}"
        else:
            line = TAG.sub("", line).strip()
        if line:
            lines.append(line)
    return _merge_speakers(lines)


SPEAKER = re.compile(r"^([A-Z][\w .'\-]{0,40}?):\s+(.*)$")


def _merge_speakers(lines: list[str]) -> str:
    """Caption files split one person's turn into many short lines. Join them back up."""
    merged: list[list[str]] = []
    current = None
    for line in lines:
        m = SPEAKER.match(line)
        speaker, words = (m.group(1), m.group(2)) if m else (None, line)
        if merged and (speaker is None or speaker == current):
            merged[-1][1] += " " + words
        else:
            current = speaker
            merged.append([speaker or "", words])
    return "\n\n".join(f"{s}: {w}" if s else w for s, w in merged).strip()


def speakers(text: str) -> list[str]:
    found: dict[str, int] = {}
    for line in text.split("\n"):
        m = SPEAKER.match(line.strip())
        if m:
            found[m.group(1)] = found.get(m.group(1), 0) + 1
    return [s for s, _ in sorted(found.items(), key=lambda kv: -kv[1])]
