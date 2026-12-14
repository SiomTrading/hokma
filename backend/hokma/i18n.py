"""Messages the student sees (CLI, installer helpers, hooks). Code, comments, docs and logs are English;
text shown to people lives in the catalogs under `hokma/catalog/`, Spanish by default, English available.

Language: HOKMA_LANG, then the file `<data>/language`, then Spanish. Standard library only, so the isolated
scripts (guard hook, MCP launcher) can use it too.
"""
import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

DEFAULT_LANGUAGE = "es"
LANGUAGES = ("es", "en")
CATALOG_DIR = Path(__file__).resolve().parent / "catalog"


def _data_dir() -> Path | None:
    value = os.environ.get("HOKMA_DATA_DIR")
    return Path(value) if value else None


_override: ContextVar[str | None] = ContextVar("hokma_language_override", default=None)


@contextmanager
def use_language(lang: str | None):
    """Messages raised inside the block use `lang` (the language of the panel that asked), not the engine's own."""
    token = _override.set(lang if lang in LANGUAGES else None)
    try:
        yield
    finally:
        _override.reset(token)


def accepted_language(header: str) -> str | None:
    """The first language of an Accept-Language header that Hokma has, or None."""
    code = (header or "").split(",")[0].split(";")[0].strip().lower().split("-")[0]
    return code if code in LANGUAGES else None


def language() -> str:
    forced = _override.get()
    if forced:
        return forced
    chosen = os.environ.get("HOKMA_LANG", "").strip().lower()
    if chosen not in LANGUAGES:
        chosen = ""
        data = _data_dir()
        if data is not None:
            try:
                chosen = (data / "language").read_text(encoding="utf-8").strip().lower()
            except OSError:
                chosen = ""
    return chosen if chosen in LANGUAGES else DEFAULT_LANGUAGE


@lru_cache(maxsize=None)
def catalog(lang: str) -> dict[str, str]:
    with open(CATALOG_DIR / f"{lang}.json", encoding="utf-8") as f:
        return json.load(f)


def t(key: str, /, **params: object) -> str:
    """Text for `key` in the active language (English, then the key itself, as fallbacks)."""
    text = catalog(language()).get(key)
    if text is None:
        text = catalog("en").get(key, key)
    try:
        return text.format(**params)
    except (KeyError, IndexError, ValueError):
        return text


def both(key: str, /, **params: object) -> tuple[str, str]:
    """The text of `key` in Spanish and in English, for a line that is stored in both languages (the run log of a backtest)."""
    out = []
    for lang in ("es", "en"):
        text = catalog(lang).get(key, key)
        try:
            out.append(text.format(**params))
        except (KeyError, IndexError, ValueError):
            out.append(text)
    return out[0], out[1]
