"""Turn links, voice memos, video and pictures into text, on this computer.

Nothing here calls Claude. Audio and video are transcribed with Whisper running locally; pictures are
described by a small local vision model in Ollama. The text that comes out goes through the same
anonymizing and review screen as an uploaded transcript.
"""
from __future__ import annotations

import base64
import html
import io
import re
import shutil
import threading
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import config, db

AUDIO = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".oga", ".flac", ".caf", ".aiff", ".aif", ".opus", ".wma"}
VIDEO = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
IMAGE = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
TEXT = {".txt", ".md", ".vtt", ".srt", ".docx", ".json"}

# Sites where the link is a recording, not a page: download the audio and transcribe it.
RECORDING_HOSTS = ("youtube.com", "youtu.be", "vimeo.com", "soundcloud.com", "podcasts.apple.com",
                   "twitch.tv", "loom.com", "rumble.com")

_heavy = threading.Lock()  # one transcription or picture at a time, so the Mac keeps memory for Ableton


def kind_for(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in AUDIO:
        return "audio"
    if ext in VIDEO:
        return "video"
    if ext in IMAGE:
        return "image"
    if ext in TEXT:
        return "text"
    return "unknown"


def max_upload_bytes() -> int:
    return int(float(config.get("VOIGHT_MAX_UPLOAD_MB", "2048")) * 1024 * 1024)


def keep_originals() -> bool:
    return config.get("VOIGHT_KEEP_MEDIA", "yes").lower() not in ("no", "false", "0")


def media_dir(study_id: int) -> Path:
    p = config.data_dir() / "media" / str(study_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def safe_name(name: str) -> str:
    name = Path(name).name
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:120] or "file"


def storage_report() -> dict:
    root = config.data_dir()
    media = root / "media"
    media_bytes = sum(f.stat().st_size for f in media.rglob("*") if f.is_file()) if media.exists() else 0
    db_bytes = sum(f.stat().st_size for f in root.glob("voight.sqlite*") if f.is_file())
    free = shutil.disk_usage(root).free
    return {"media_bytes": media_bytes, "database_bytes": db_bytes, "disk_free_bytes": free,
            "max_upload_mb": max_upload_bytes() // (1024 * 1024), "keep_originals": keep_originals()}


# ---------------------------------------------------------------- creating and processing


def create_pending(study_id: int, title: str, media_kind: str, media_path: str = "", source_url: str = "",
                   filename: str = "", source_kind: str = "interview") -> int:
    size = Path(media_path).stat().st_size if media_path and Path(media_path).exists() else 0
    with db.session() as conn:
        return db.insert(conn, "transcripts", {
            "study_id": study_id, "title": title, "filename": filename, "raw_text": "", "source_kind": source_kind,
            "source_url": source_url, "media_kind": media_kind, "media_path": media_path, "media_bytes": size,
            "media_status": "processing", "created_at": db.now()})


def process(transcript_id: int) -> None:
    """Make text from the item's file or link, then anonymize it. Safe to run in a background thread."""
    from . import pipeline  # avoid an import loop

    with db.session() as conn:
        t = db.row(conn, "SELECT * FROM transcripts WHERE id = ?", (transcript_id,))
    try:
        with _heavy:
            if t["media_kind"] == "link":
                text, extra = from_link(t)
            elif t["media_kind"] in ("audio", "video"):
                text, extra = transcribe(Path(t["media_path"]))
            elif t["media_kind"] == "image":
                text, extra = describe_image(Path(t["media_path"]))
            else:
                raise ValueError(f"Can't read this kind of file: {t['media_kind']}")
        if not text.strip():
            raise ValueError("No words came out of it. If it's a recording, check that it has speech.")
        changes = {"raw_text": text, "media_status": "ready", "media_error": ""}
        changes.update({k: v for k, v in extra.items() if v})
        if changes.get("media_path") and Path(changes["media_path"]).exists():
            changes["media_bytes"] = Path(changes["media_path"]).stat().st_size
        if not keep_originals():
            path = Path(changes.get("media_path") or t["media_path"] or "")
            if path.is_file():
                path.unlink()
            changes.update(media_path="", media_bytes=0)
        with db.session() as conn:
            db.update(conn, "transcripts", transcript_id, changes)
        pipeline.detect_redactions(transcript_id)
    except Exception as exc:  # shown on the transcript's row in the app
        with db.session() as conn:
            db.update(conn, "transcripts", transcript_id,
                      {"media_status": "failed", "media_error": f"{type(exc).__name__}: {exc}"[:800]})


# ---------------------------------------------------------------- audio and video


def _whisper_backend() -> str:
    choice = config.get("VOIGHT_WHISPER_BACKEND", "auto").lower()
    if choice in ("mlx", "faster-whisper"):
        return choice
    try:
        import mlx_whisper  # noqa: F401  (Apple silicon only)
        return "mlx"
    except Exception:
        return "faster-whisper"


def whisper_info() -> dict:
    backend = _whisper_backend()
    model = config.get("VOIGHT_WHISPER_MODEL", "")
    if not model:
        model = "mlx-community/whisper-large-v3-turbo" if backend == "mlx" else "small"
    return {"backend": backend, "model": model}


def transcribe(path: Path) -> tuple[str, dict]:
    """Speech to text with Whisper on this computer. The first run downloads the Whisper model once."""
    from faster_whisper import decode_audio  # reads audio from audio and video files, no ffmpeg needed

    info = whisper_info()
    audio = decode_audio(str(path), sampling_rate=16000)
    duration = len(audio) / 16000
    if info["backend"] == "mlx":
        import mlx_whisper

        out = mlx_whisper.transcribe(audio, path_or_hf_repo=info["model"], condition_on_previous_text=False)
        segments = [(s["start"], s["text"]) for s in out.get("segments", [])]
    else:
        from faster_whisper import WhisperModel

        model = WhisperModel(info["model"], device="cpu", compute_type="int8")
        segs, _ = model.transcribe(audio, vad_filter=True, condition_on_previous_text=False)
        segments = [(s.start, s.text) for s in segs]
        del model
    return paragraphs(segments), {"duration_s": round(duration, 1)}


def paragraphs(segments: list[tuple[float, str]], gap_every_s: float = 60.0) -> str:
    """Whisper gives short pieces; join them into paragraphs with a time mark about once a minute."""
    out, current, next_mark = [], [], 0.0
    for start, text in segments:
        text = text.strip()
        if not text:
            continue
        if start >= next_mark and current:
            out.append(" ".join(current))
            current = []
        if start >= next_mark:
            m, s = divmod(int(start), 60)
            current.append(f"[{m:02d}:{s:02d}]")
            next_mark = start + gap_every_s
        current.append(text)
    if current:
        out.append(" ".join(current))
    return "\n\n".join(out)


# ---------------------------------------------------------------- pictures


IMAGE_PROMPT = (
    "You are helping a UX researcher. First copy out, exactly, every word you can read in this picture "
    "(sticky notes, whiteboards, screenshots, slides, handwriting), under the heading TEXT IN THE PICTURE. "
    "Then, under DESCRIPTION, say plainly what the picture shows and anything a researcher would note. "
    "Don't guess who people are."
)


def image_to_jpeg(path: Path, max_side: int = 1600) -> bytes:
    from PIL import Image

    try:
        from pillow_heif import register_heif_opener

        register_heif_opener()  # iPhone photos
    except Exception:
        pass
    with Image.open(path) as img:
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue()


def vision_model() -> str:
    return config.get("VOIGHT_VISION_MODEL", "gemma3:4b")


def describe_image(path: Path) -> tuple[str, dict]:
    """Ask a small vision model in Ollama on this computer. Pictures are never sent to Claude."""
    url = config.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    picture = base64.b64encode(image_to_jpeg(path)).decode()
    try:
        r = httpx.post(f"{url}/api/chat", timeout=600, json={
            "model": vision_model(), "stream": False, "keep_alive": "1m",
            "options": {"temperature": 0, "num_ctx": 8192},
            "messages": [{"role": "user", "content": IMAGE_PROMPT, "images": [picture]}]})
    except httpx.ConnectError as exc:
        raise RuntimeError("Ollama isn't running. Open the Ollama app, then try again.") from exc
    if r.status_code == 404:
        raise RuntimeError(f"The picture model isn't on this Mac yet. In Terminal run: ollama pull {vision_model()}")
    r.raise_for_status()
    return r.json()["message"]["content"].strip(), {}


# ---------------------------------------------------------------- links


class _TextFromHTML(HTMLParser):
    SKIP = {"script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "button"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def html_to_text(page: str) -> tuple[str, str]:
    p = _TextFromHTML()
    p.feed(page)
    text = html.unescape("".join(p.parts))
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    blocks, current = [], []
    for line in lines:
        if line:
            current.append(line)
        elif current:
            blocks.append(" ".join(current))
            current = []
    if current:
        blocks.append(" ".join(current))
    blocks = [b for b in blocks if len(b) > 40 or b.endswith((".", "?", "!", ":"))]  # drop menus and buttons
    return p.title.strip(), "\n\n".join(blocks)


def _is_recording_site(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in RECORDING_HOSTS)


def from_link(t: dict) -> tuple[str, dict]:
    url = t["source_url"]
    if urlparse(url).scheme not in ("http", "https"):
        raise ValueError("Links must start with http:// or https://")
    if _is_recording_site(url):
        return _download_recording(t)
    limit = max_upload_bytes()
    with httpx.stream("GET", url, follow_redirects=True, timeout=60,
                      headers={"User-Agent": "VoightComp/0.1 (local research tool)"}) as r:
        r.raise_for_status()
        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype.startswith(("audio/", "video/")):  # a podcast episode's MP3, for example
            ext = Path(urlparse(url).path).suffix or (".mp3" if ctype.startswith("audio/") else ".mp4")
            dest = media_dir(t["study_id"]) / f"{t['id']}-{safe_name(Path(urlparse(url).path).stem)}{ext}"
            size = 0
            with open(dest, "wb") as f:
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > limit:
                        f.close()
                        dest.unlink(missing_ok=True)
                        raise ValueError(f"The recording is over the {limit // 2**20} MB limit (VOIGHT_MAX_UPLOAD_MB).")
                    f.write(chunk)
            text, extra = transcribe(dest)
            return text, {**extra, "media_path": str(dest)}
        body = r.read()
    if ctype in ("text/plain", "text/markdown", "text/vtt"):
        from . import parsers

        return parsers.parse(Path(urlparse(url).path).name or "page.txt", body), {}
    if ctype not in ("text/html", "application/xhtml+xml", ""):
        raise ValueError(f"This link is a {ctype} file. Download it and upload the file instead.")
    title, text = html_to_text(body.decode(r.encoding or "utf-8", errors="replace"))
    return text, {"title": title[:200]} if title else {}


def _download_recording(t: dict) -> tuple[str, dict]:
    import yt_dlp

    out_dir = media_dir(t["study_id"])
    opts = {"format": "bestaudio/best", "outtmpl": str(out_dir / f"{t['id']}-%(id)s.%(ext)s"), "quiet": True,
            "noprogress": True, "noplaylist": True, "max_filesize": max_upload_bytes()}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(t["source_url"], download=True)
        path = Path(ydl.prepare_filename(info))
    if not path.exists():
        raise ValueError("The recording didn't download (it may be private, too large, or need a sign-in).")
    text, extra = transcribe(path)
    date = info.get("upload_date") or ""
    published = f"{date[:4]}-{date[4:6]}-{date[6:]}" if len(date) == 8 else ""
    return text, {**extra, "media_path": str(path), "title": (info.get("title") or "")[:200], "published_at": published}
