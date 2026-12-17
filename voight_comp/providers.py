"""Model providers. All three answer the same question the same way: give back JSON that fits a schema.

- anthropic: Claude through the Anthropic API (needs ANTHROPIC_API_KEY or `ant auth login`).
- ollama: a local model on your Mac through Ollama. Text never leaves the machine.
- scripts: no model at all. Classic text analysis (TextRank, TF-IDF, topic modeling, VADER). The baseline.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from . import config


@dataclass
class Result:
    data: dict
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class ProviderError(RuntimeError):
    pass


def parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start:end + 1])
        raise ProviderError(f"The model did not return valid JSON. It started with: {text[:200]!r}")


class AnthropicProvider:
    name = "anthropic"
    # These can rerun a declined request on another model inside the same call.
    FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"}

    def __init__(self, model: str | None = None, effort: str | None = None):
        import anthropic

        self.model = model or config.DEFAULT_ANTHROPIC_MODEL
        self.effort = effort or config.get("VOIGHT_EFFORT", "medium")
        self.client = anthropic.Anthropic()

    def complete(self, system: str, user: str, schema: dict, max_tokens: int = 16000) -> Result:
        check_spend_cap()
        kwargs: dict[str, Any] = dict(
            model=self.model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"format": {"type": "json_schema", "schema": schema}, "effort": self.effort},
        )
        if self.model in self.FALLBACK_MODELS:
            resp = self.client.beta.messages.create(**kwargs, betas=["server-side-fallback-2026-07-01"],
                                                    fallbacks="default")
        else:
            resp = self.client.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            raise ProviderError("Claude declined this request (refusal). See the trace for details.")
        if resp.stop_reason == "max_tokens":
            raise ProviderError("The answer was cut off at the token limit. Try a shorter batch.")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        return Result(parse_json(text), text, resp.usage.input_tokens, resp.usage.output_tokens)


class SpendCapReached(ProviderError):
    pass


def spent_last_24h() -> float:
    from datetime import datetime, timedelta, timezone

    from . import db

    since = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(microsecond=0).isoformat()
    with db.session() as conn:
        row = db.row(conn, "SELECT COALESCE(SUM(cost_usd), 0) AS c FROM llm_calls WHERE created_at >= ?", (since,))
    return float(row["c"] or 0)


def check_spend_cap(extra: float = 0.0) -> None:
    """Stop before a cloud call once the last 24 hours have used up the cap you set."""
    cap = float(config.app_settings().get("spend_cap_usd") or 0)
    if cap <= 0:
        return
    spent = spent_last_24h()
    if spent + extra >= cap:
        raise SpendCapReached(f"Spend cap reached: ${spent:.2f} spent on Claude in the last 24 hours, cap ${cap:.2f}"
                              f"{f', this run would add about ${extra:.2f}' if extra else ''}. "
                              "Raise it in Evals > Compare models, or wait.")


class OllamaProvider:
    name = "ollama"

    def __init__(self, model: str | None = None):
        self.model = model or config.get("OLLAMA_MODEL", "qwen3:8b")
        self.url = config.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
        self.num_ctx = int(config.get("OLLAMA_NUM_CTX", "16384"))

    def complete(self, system: str, user: str, schema: dict, max_tokens: int = 16000) -> Result:
        body = {
            "model": self.model, "stream": False, "format": schema,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": 0, "num_ctx": self.num_ctx, "num_predict": max_tokens},
        }
        think = config.get("OLLAMA_THINK", "").lower()
        if think in ("true", "false"):
            body["think"] = think == "true"
        elif self.model.startswith(("qwen3", "deepseek-r1")):
            body["think"] = False  # faster, and the JSON schema already shapes the answer
        try:
            r = httpx.post(f"{self.url}/api/chat", json=body, timeout=900)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Could not reach Ollama at {self.url}. Is the Ollama app running? ({exc})")
        if r.status_code != 200:
            raise ProviderError(f"Ollama said {r.status_code}: {r.text[:300]}")
        out = r.json()
        text = out.get("message", {}).get("content", "")
        return Result(parse_json(text), text, out.get("prompt_eval_count", 0), out.get("eval_count", 0))

    @staticmethod
    def list_models() -> list[str]:
        url = config.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
        try:
            r = httpx.get(f"{url}/api/tags", timeout=3)
            return sorted(m["name"] for m in r.json().get("models", []))
        except Exception:
            return []


class ScriptsProvider:
    """No model at all: classic text analysis (see scripts.py). The baseline every model should beat."""

    name = "scripts"
    model = "scripts-v1"

    def __init__(self, model: str | None = None):
        pass

    def complete(self, system: str, user: str, schema: dict, max_tokens: int = 16000) -> Result:
        from . import scripts

        data = scripts.complete(system, user, schema)
        text = scripts.as_text(data)
        return Result(data, text, 0, 0)


def get(provider: str, model: str | None = None):
    provider = (provider or "scripts").lower()
    if provider == "anthropic":
        return AnthropicProvider(model)
    if provider == "ollama":
        return OllamaProvider(model)
    return ScriptsProvider(model)  # "scripts", or the old name "mock"


def available() -> dict:
    import os

    return {
        "anthropic": {"ready": bool(os.environ.get("ANTHROPIC_API_KEY")) or _ant_profile(),
                      "models": config.ANTHROPIC_MODELS, "default": config.DEFAULT_ANTHROPIC_MODEL,
                      "names": config.MODEL_NAMES},
        "ollama": {"ready": bool(OllamaProvider.list_models()), "models": OllamaProvider.list_models(),
                   "default": config.get("OLLAMA_MODEL", "qwen3:8b")},
        "scripts": {"ready": True, "models": [ScriptsProvider.model], "default": ScriptsProvider.model},
    }


def _ant_profile() -> bool:
    from pathlib import Path

    return (Path.home() / ".config" / "anthropic").exists()
