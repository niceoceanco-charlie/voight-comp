"""SQLite storage. One file, no server. See docs/data-model.md for the tables in plain words."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS studies (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'interviews',      -- interviews | podcasts | mixed
  context TEXT NOT NULL DEFAULT '',             -- the business, the audience, the research goal
  instructions TEXT NOT NULL DEFAULT '',        -- extra rules for the model, in your words
  created_at TEXT NOT NULL
);

-- Your company's words. Every prompt gets this list. Glossary terms are never anonymized.
CREATE TABLE IF NOT EXISTS glossary (
  id INTEGER PRIMARY KEY,
  study_id INTEGER NOT NULL REFERENCES studies(id) ON DELETE CASCADE,
  term TEXT NOT NULL,
  meaning TEXT NOT NULL DEFAULT '',
  also_called TEXT NOT NULL DEFAULT '',          -- comma separated: lingo people use for the same thing
  not_to_be_confused_with TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'manual',         -- manual | correction
  created_at TEXT NOT NULL
);

-- Words to always hide, or always keep, during anonymizing.
CREATE TABLE IF NOT EXISTS custom_terms (
  id INTEGER PRIMARY KEY,
  study_id INTEGER NOT NULL REFERENCES studies(id) ON DELETE CASCADE,
  term TEXT NOT NULL,
  action TEXT NOT NULL,                          -- redact | keep
  label TEXT NOT NULL DEFAULT 'OTHER'
);

CREATE TABLE IF NOT EXISTS transcripts (
  id INTEGER PRIMARY KEY,
  study_id INTEGER NOT NULL REFERENCES studies(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  source_kind TEXT NOT NULL DEFAULT 'interview', -- interview | podcast | other
  source_url TEXT NOT NULL DEFAULT '',
  published_at TEXT NOT NULL DEFAULT '',
  filename TEXT NOT NULL DEFAULT '',
  raw_text TEXT NOT NULL,                        -- never sent to a model
  anon_text TEXT NOT NULL DEFAULT '',            -- the only text a model ever sees
  anon_status TEXT NOT NULL DEFAULT 'needs_review', -- needs_review | approved
  approved_at TEXT,
  media_kind TEXT NOT NULL DEFAULT 'text',      -- text | link | audio | video | image
  media_path TEXT NOT NULL DEFAULT '',          -- original file kept on this computer (data/media)
  media_bytes INTEGER NOT NULL DEFAULT 0,
  media_status TEXT NOT NULL DEFAULT 'ready',   -- processing | ready | failed
  media_error TEXT NOT NULL DEFAULT '',
  duration_s REAL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS redactions (
  id INTEGER PRIMARY KEY,
  transcript_id INTEGER NOT NULL REFERENCES transcripts(id) ON DELETE CASCADE,
  original TEXT NOT NULL,
  label TEXT NOT NULL,                           -- PERSON | COMPANY | PLACE | EMAIL | PHONE | URL | ADDRESS | ID | OTHER
  token TEXT NOT NULL,                           -- what replaces it, e.g. [PERSON_1]
  detector TEXT NOT NULL,                        -- regex | ner | speaker | custom | alias
  count INTEGER NOT NULL DEFAULT 1,
  enabled INTEGER NOT NULL DEFAULT 1
);

-- Every model call groups under a run. A run is one press of a button (or one eval).
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  study_id INTEGER,
  kind TEXT NOT NULL,                            -- summarize | synthesize | ask | eval_anonymize | eval_synthesis | eval_corrections
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  prompt_version TEXT NOT NULL DEFAULT '',
  settings_json TEXT NOT NULL DEFAULT '{}',      -- glossary size, context hash, etc. at run time
  status TEXT NOT NULL DEFAULT 'running',        -- running | done | failed
  error TEXT,
  scores_json TEXT NOT NULL DEFAULT '{}',
  result_json TEXT NOT NULL DEFAULT '{}',
  langfuse_trace_id TEXT,
  started_at TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY,
  run_id INTEGER REFERENCES runs(id) ON DELETE CASCADE,
  step TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  system_prompt TEXT NOT NULL,
  user_prompt TEXT NOT NULL,
  output_text TEXT,
  input_tokens INTEGER DEFAULT 0,
  output_tokens INTEGER DEFAULT 0,
  latency_ms INTEGER DEFAULT 0,
  cost_usd REAL DEFAULT 0,
  error TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS summaries (
  transcript_id INTEGER PRIMARY KEY REFERENCES transcripts(id) ON DELETE CASCADE,
  run_id INTEGER,
  summary TEXT NOT NULL,
  key_points_json TEXT NOT NULL DEFAULT '[]',
  participant TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS highlights (
  id INTEGER PRIMARY KEY,
  study_id INTEGER NOT NULL,
  transcript_id INTEGER NOT NULL REFERENCES transcripts(id) ON DELETE CASCADE,
  run_id INTEGER,
  quote TEXT NOT NULL,
  speaker TEXT NOT NULL DEFAULT '',
  tags_json TEXT NOT NULL DEFAULT '[]',
  sentiment TEXT NOT NULL DEFAULT 'neutral',
  note TEXT NOT NULL DEFAULT '',
  grounding REAL NOT NULL DEFAULT 0,             -- 1 = word for word in the transcript, 0.5 = close, 0 = not found
  rating INTEGER NOT NULL DEFAULT 0              -- your thumbs: 1 up, -1 down, 0 none
);

CREATE TABLE IF NOT EXISTS themes (
  id INTEGER PRIMARY KEY,
  study_id INTEGER NOT NULL,
  run_id INTEGER,
  name TEXT NOT NULL,
  description TEXT NOT NULL,
  highlight_ids_json TEXT NOT NULL DEFAULT '[]',
  rating INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS insights (
  id INTEGER PRIMARY KEY,
  study_id INTEGER NOT NULL,
  run_id INTEGER,
  theme_id INTEGER,
  statement TEXT NOT NULL,
  why_it_matters TEXT NOT NULL DEFAULT '',
  confidence TEXT NOT NULL DEFAULT 'medium',
  highlight_ids_json TEXT NOT NULL DEFAULT '[]',
  rating INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS opportunities (
  id INTEGER PRIMARY KEY,
  study_id INTEGER NOT NULL,
  run_id INTEGER,
  how_might_we TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  insight_ids_json TEXT NOT NULL DEFAULT '[]',
  impact TEXT NOT NULL DEFAULT 'medium',
  rating INTEGER NOT NULL DEFAULT 0
);

-- Your fixes. Each one is a test case: "for this input, the right answer looks like this".
CREATE TABLE IF NOT EXISTS corrections (
  id INTEGER PRIMARY KEY,
  study_id INTEGER NOT NULL,
  item_type TEXT NOT NULL,                        -- highlight | theme | insight | opportunity | summary
  item_id INTEGER NOT NULL,
  transcript_id INTEGER,                          -- for highlight fixes: which transcript to rerun
  run_id INTEGER,
  prompt_version TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  original_text TEXT NOT NULL,
  corrected_text TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  evidence_json TEXT NOT NULL DEFAULT '[]',       -- the quotes the model was looking at
  split TEXT NOT NULL DEFAULT 'lesson',           -- lesson: shown to the model in future prompts | test: held out for evals
  langfuse_item_id TEXT,
  created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or config.db_path()), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init(path: Path | None = None) -> None:
    with connect(path) as conn:
        conn.executescript(SCHEMA)


@contextmanager
def session(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def rows(conn: sqlite3.Connection, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def insert(conn: sqlite3.Connection, table: str, values: dict[str, Any]) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(values.values()))
    return int(cur.lastrowid)


def update(conn: sqlite3.Connection, table: str, row_id: int, values: dict[str, Any], key: str = "id") -> None:
    sets = ", ".join(f"{k} = ?" for k in values)
    conn.execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", [*values.values(), row_id])


def j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def unj(text: str | None, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return default
