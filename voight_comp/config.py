"""Settings, read from environment variables and an optional .env file."""
from __future__ import annotations

import os
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


_load_dotenv(Path.cwd() / ".env")


def project_root() -> Path:
    """The Voight Comp folder (holds samples/ and evals/).

    Works whether the package is installed editable (code runs from the folder) or not
    (code runs from .venv/site-packages, so we look at the folder you ran the command from).
    """
    if get("VOIGHT_HOME"):
        return Path(get("VOIGHT_HOME")).expanduser().resolve()
    here = Path(__file__).resolve().parent.parent
    if (here / "evals").is_dir() and (here / "samples").is_dir():
        return here
    cwd = Path.cwd()
    for folder in (cwd, *cwd.parents):
        if (folder / "evals").is_dir() and (folder / "samples").is_dir() and (folder / "pyproject.toml").exists():
            return folder
    return here


def get(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def data_dir() -> Path:
    p = Path(get("VOIGHT_DATA_DIR", "./data")).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return data_dir() / "voight.sqlite"


ANTHROPIC_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"

# US dollars per million tokens (input, output), Anthropic first-party rates, Dec 2026.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    price = PRICES.get(model)
    if not price:
        return 0.0
    return round((input_tokens * price[0] + output_tokens * price[1]) / 1_000_000, 6)
