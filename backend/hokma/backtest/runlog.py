"""The log of the panel Backtest (task 3435, 1.8.6): what a run or an optimization does, in plain words, one line each, so the owner sees the source, the contracts joined,
the range that was really used, the bars loaded, the combinations done and the cause of any failure. Kept in memory (a ring of the last lines) and read by the panel through
`GET /api/verdict/log`. Every line carries the token that the panel sent with its POST, so the screen shows the lines of its own run and no other.

A line has two texts (Spanish and English): the panel asks for the language of the installation. Nothing here changes how a run runs.
"""
from __future__ import annotations

import contextvars
import itertools
import threading
import time
from collections import deque
from typing import Any

import logging
import logging.handlers
import re
import traceback
from pathlib import Path

MAX_LINES = 600
FILE_BYTES, FILE_BACKUPS = 5_000_000, 5
_SECRET = re.compile(r"(?i)(api[_-]?key|token|secret|password|authorization|bearer)([\"']?\s*[=:]\s*[\"']?)(?:(?:bearer|basic)\s+)?\S+")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{4,}")        # "Bearer abc": the scheme and the secret that follows it, with or without a key name before
_FILE: dict[str, Any] = {"logger": None, "path": None}
_LOCK = threading.Lock()
_LINES: deque[dict[str, Any]] = deque(maxlen=MAX_LINES)
_SEQ = itertools.count(1)
_TOKEN: contextvars.ContextVar[str | None] = contextvars.ContextVar("hokma_runlog_token", default=None)   # one value for each request: two runs at once do not take each other's lines


def log_path() -> Path:
    """The file where everything stays: `<HOKMA_HOME>/logs/optimizer.log`, rotated by size, UTF-8."""
    from hokma.core.config import hokma_home

    return hokma_home() / "logs" / "optimizer.log"


def _file() -> logging.Logger | None:
    path = log_path()
    if _FILE["logger"] is not None and _FILE["path"] == path:
        return _FILE["logger"]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger(f"hokma.optimizer_log.{path}")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        if not logger.handlers:
            handler = logging.handlers.RotatingFileHandler(path, maxBytes=FILE_BYTES, backupCount=FILE_BACKUPS, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(message)s"))
            logger.addHandler(handler)
        _FILE.update(logger=logger, path=path)
        return logger
    except OSError:
        return None


def clean(text: str) -> str:
    """No secret goes to the file: a value after key, token, secret, password or authorization is hidden."""
    return _BEARER.sub(lambda m: m.group(1) + " ***", _SECRET.sub(lambda m: m.group(1) + m.group(2) + "***", text))


def to_file(level: str, text: str, token: str | None = None) -> None:
    """One line of the file: time, id of the run, level and the text on a single line."""
    logger = _file()
    if logger is None:
        return
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    logger.info(clean(f"{stamp} | {token or '-'} | {level.upper()} | " + " ".join(text.split())))


def error_trace(exc: BaseException) -> None:
    """The exception with its traceback, to the file only."""
    to_file("error", "EXCEPTION " + "".join(traceback.format_exception(exc)).replace("\n", " // "), _TOKEN.get())


def begin(token: str | None) -> None:
    """The lines that follow belong to `token` (the run that the panel just started)."""
    _TOKEN.set(token or None)


def current_token() -> str | None:
    """The token of the run that this request is making, or None."""
    return _TOKEN.get()


def end() -> None:
    _TOKEN.set(None)


def add(es: str, en: str | None = None, *, level: str = "info", ui: bool = True) -> None:
    """One line. `level` is info, warn or error. With `ui=False` it goes to the file only (one line per combination of a grid)."""
    to_file(level, es, _TOKEN.get())
    if not ui:
        return
    with _LOCK:
        if _LINES and _LINES[-1]["es"] == es and _LINES[-1]["token"] == _TOKEN.get():
            return                                                    # the same line twice in a row (a grid of failed points) says nothing new
        _LINES.append({"seq": next(_SEQ), "at": time.time(), "token": _TOKEN.get(), "level": level, "es": es, "en": en or es})


def since(after: int = 0, token: str | None = None, language: str = "es") -> list[dict[str, Any]]:
    """The lines after `after` (all of them when 0), the ones of `token` when it is given."""
    key = "en" if language == "en" else "es"
    with _LOCK:
        found = [line for line in _LINES if line["seq"] > after and (token is None or line["token"] == token)]
    return [{"seq": line["seq"], "at": line["at"], "token": line["token"], "level": line["level"], "text": line[key]} for line in found]


def clear() -> None:
    with _LOCK:
        _LINES.clear()


# What each stable code of a failure means for the owner (the cause, in Spanish and English). The detail of the failure goes after it.
CAUSES = {
    "stale": ("los datos terminan antes de la fecha pedida", "the data end before the requested date"),
    "no_data": ("la fuente no tiene barras en ese rango", "the source has no bars in that range"),
    "insufficient_data": ("hay muy pocas barras para armar ese intervalo; amplía el rango o usa un intervalo menor", "there are too few bars to build that interval; widen the range or use a smaller interval"),
    "unsupported_bar": ("esta fuente no puede armar ese intervalo de tiempo", "this source cannot build that interval"),
    "invalid_ohlc": ("hay barras con precios incoherentes", "there are bars with inconsistent prices"),
    "negative_volume": ("hay barras con volumen negativo", "there are bars with a negative volume"),
    "wrong_contract": ("la estrategia opera un contrato distinto al de los datos", "the strategy trades a contract other than the one of the data"),
    "no_valid_trial": ("ninguna combinación dio un resultado válido", "no combination gave a valid result"),
    "bad_spec": ("la configuración de la corrida no es válida", "the setup of the run is not valid"),
    "bad_input": ("un dato de la configuración no es válido", "a value of the setup is not valid"),
    "cancelled": ("la optimización se detuvo a pedido tuyo", "the optimization was stopped at your request"),
}


def explain(code: str, detail: str = "") -> tuple[str, str]:
    """The cause of a failure as a sentence (Spanish, English), with the detail of the engine after it."""
    es, en = CAUSES.get(code, ("fallo la corrida", "the run failed"))
    tail = f" Detalle: {detail[:400]}" if detail else ""
    tail_en = f" Detail: {detail[:400]}" if detail else ""
    return f"Error ({code}): {es}.{tail}", f"Error ({code}): {en}.{tail_en}"


def last_error(token: str | None, language: str = "es") -> str | None:
    """The text of the last error line of a run (for the answer of a run that failed), or None."""
    key = "en" if language == "en" else "es"
    with _LOCK:
        for line in reversed(_LINES):
            if line["token"] == token and line["level"] == "error":
                return line[key]
    return None
