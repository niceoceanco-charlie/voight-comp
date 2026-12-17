"""Observability: every model call is written down, inside Voight Comp and (if you set it up) in Langfuse.

Words used here (plain versions in docs/learn-evals-and-observability.md):
- run: one press of a button, like "Summarize" or "Synthesize". In Langfuse this is a *trace*.
- call: one request to a model inside a run. In Langfuse this is a *generation*.
- score: a number that says how good a run was, like the share of quotes found word for word.
"""
from __future__ import annotations

import time
from typing import Any

from . import config, db

_langfuse = None
_langfuse_checked = False
_langfuse_error = ""


def _key_problem(public: str, secret: str) -> str:
    """Spot key mix-ups that are certain, without showing the keys. Anything else is left to Langfuse to judge."""
    if public.startswith("sk-lf-") and secret.startswith("pk-lf-"):
        return "LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are swapped in .env."
    for name, key in (("LANGFUSE_PUBLIC_KEY", public), ("LANGFUSE_SECRET_KEY", secret)):
        if key != key.strip() or key[:1] in "\"'" or " " in key:
            return f"{name} in .env has quotes or spaces in it; take them out."
    return ""


def _key_hint(public: str) -> str:
    """Added to a 401 message: a likely cause worth checking, said as a guess."""
    if public.startswith("pk-lf-"):
        return ""
    return (" Langfuse public keys usually start with pk-lf-; yours doesn't, so check it's the Public Key from "
            "Settings > API Keys and not the project ID.")


def _status_code(exc: Exception) -> int | None:
    for attr in ("status_code", "status"):
        code = getattr(exc, attr, None)
        if isinstance(code, int):
            return code
    return None


def check_langfuse(public: str, secret: str, base: str) -> tuple[object | None, str]:
    """Ask Langfuse whether it accepts these keys. Returns (client, "") or (None, the reason)."""
    problem = _key_problem(public, secret)
    if problem:
        return None, problem
    try:
        from langfuse import Langfuse

        client = Langfuse(public_key=public, secret_key=secret, base_url=base)
        if client.auth_check():
            return client, ""
        return None, f"Langfuse at {base} could not check your keys."
    except Exception as exc:  # a broken Langfuse setup must never stop research work
        code, text = _status_code(exc), str(exc)
        if code == 401 or "401" in text or "nauthorized" in text:
            return None, (f"Langfuse at {base} answered 401 Unauthorized: it doesn't accept these keys. "
                          "LANGFUSE_BASE_URL has to match the region the keys come from "
                          "(https://us.cloud.langfuse.com for US, https://cloud.langfuse.com for EU)." + _key_hint(public))
        if "no project" in text:
            return None, f"Langfuse at {base} found no project for these keys."
        return None, f"Langfuse at {base} answered {code or 'with an error'}: {text[:160]}"


def langfuse():
    """The Langfuse client, or None when keys are not set or Langfuse turns them down. Never required.
    The server, the CLI and loop rounds all come through here, so the keys are checked with Langfuse once per run
    and a bad key gives one clear message instead of a 401 on every trace."""
    global _langfuse, _langfuse_checked, _langfuse_error
    if _langfuse_checked:
        return _langfuse
    _langfuse_checked = True
    public, secret = config.get("LANGFUSE_PUBLIC_KEY") or "", config.get("LANGFUSE_SECRET_KEY") or ""
    if not (public and secret):
        return None
    base = config.get("LANGFUSE_BASE_URL") or config.get("LANGFUSE_HOST") or "http://localhost:3000"
    _langfuse, _langfuse_error = check_langfuse(public, secret, base)
    if _langfuse_error:
        print(f"[voight] Langfuse is off: {_langfuse_error}")
    return _langfuse


def set_langfuse_client(client) -> None:
    """For tests: plug in a client (for example one that exports to memory)."""
    global _langfuse, _langfuse_checked
    _langfuse, _langfuse_checked = client, True


class Run:
    """Use as: with Run(conn, "summarize", study_id, provider, model, version, settings) as run: run.call(...)"""

    def __init__(self, kind: str, study_id: int | None, provider: str, model: str, prompt_version: str,
                 settings: dict | None = None, input_summary: Any = None):
        self.kind, self.study_id, self.provider, self.model = kind, study_id, provider, model
        self.prompt_version, self.settings = prompt_version, settings or {}
        self.scores: dict[str, float] = {}
        self.result: dict[str, Any] = {}
        with db.session() as conn:
            self.id = db.insert(conn, "runs", {
                "study_id": study_id, "kind": kind, "provider": provider, "model": model,
                "prompt_version": prompt_version, "settings_json": db.j(self.settings), "started_at": db.now(),
            })
        self._span = None
        lf = langfuse()
        if lf is not None:
            try:
                self._span = lf.start_observation(
                    name=f"voight.{kind}", as_type="span", input=input_summary,
                    metadata={"run_id": self.id, "study_id": study_id, "provider": provider, "model": model,
                              "prompt_version": prompt_version, **{f"setting.{k}": v for k, v in self.settings.items()}},
                    version=prompt_version,
                )
                with db.session() as conn:
                    db.update(conn, "runs", self.id, {"langfuse_trace_id": self._span.trace_id})
            except Exception as exc:
                print(f"[voight] Langfuse trace not started: {exc}")
                self._span = None

    def __enter__(self) -> "Run":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.finish(error=str(exc) if exc else None)
        return False

    @property
    def trace_id(self) -> str | None:
        return self._span.trace_id if self._span is not None else None

    def call(self, step: str, provider, system: str, user: str, schema: dict, prompt_version: str,
             max_tokens: int = 16000) -> dict:
        """Send one request through `provider` and record it. Returns the parsed JSON."""
        gen = None
        if self._span is not None:
            try:
                gen = self._span.start_observation(
                    name=step, as_type="generation", model=provider.model, version=prompt_version,
                    input=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                    metadata={"provider": provider.name, "run_id": self.id},
                )
            except Exception:
                gen = None
        started = time.perf_counter()
        error, result = None, None
        try:
            result = provider.complete(system, user, schema, max_tokens=max_tokens)
            return result.data
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            latency = int((time.perf_counter() - started) * 1000)
            in_tok = result.input_tokens if result else 0
            out_tok = result.output_tokens if result else 0
            cost = config.cost_usd(provider.model, in_tok, out_tok)
            with db.session() as conn:
                db.insert(conn, "llm_calls", {
                    "run_id": self.id, "step": step, "provider": provider.name, "model": provider.model,
                    "prompt_version": prompt_version, "system_prompt": system, "user_prompt": user,
                    "output_text": result.text if result else None, "input_tokens": in_tok,
                    "output_tokens": out_tok, "latency_ms": latency, "cost_usd": cost, "error": error,
                    "created_at": db.now(),
                })
            if gen is not None:
                try:
                    gen.update(output=result.data if result else None, usage_details={"input": in_tok, "output": out_tok},
                               cost_details={"total": cost} if cost else None,
                               level="ERROR" if error else None, status_message=error)
                    gen.end()
                except Exception:
                    pass

    def score(self, name: str, value: float, comment: str | None = None) -> None:
        self.scores[name] = round(float(value), 4)
        lf = langfuse()
        if lf is not None and self._span is not None:
            try:
                lf.create_score(name=name, value=float(value), trace_id=self._span.trace_id, comment=comment,
                                data_type="NUMERIC")
            except Exception:
                pass

    def finish(self, error: str | None = None) -> None:
        with db.session() as conn:
            db.update(conn, "runs", self.id, {
                "status": "failed" if error else "done", "error": error, "scores_json": db.j(self.scores),
                "result_json": db.j(self.result), "finished_at": db.now(),
            })
        if self._span is not None:
            try:
                self._span.update(output={"scores": self.scores, **self.result},
                                  level="ERROR" if error else None, status_message=error)
                self._span.end()
                langfuse().flush()
            except Exception:
                pass
            self._span = None


def score_trace(trace_id: str | None, name: str, value: float, comment: str | None = None) -> None:
    """Attach a score to an earlier trace, for example your thumbs up or down."""
    lf = langfuse()
    if lf is None or not trace_id:
        return
    try:
        lf.create_score(name=name, value=float(value), trace_id=trace_id, comment=comment, data_type="NUMERIC")
        lf.flush()
    except Exception:
        pass


def status() -> dict:
    """For the header light: on only when Langfuse accepted the keys, with the reason when it didn't."""
    lf = langfuse()
    return {"langfuse": lf is not None, "langfuse_error": _langfuse_error,
            "langfuse_url": (config.get("LANGFUSE_BASE_URL") or config.get("LANGFUSE_HOST")) if lf else ""}