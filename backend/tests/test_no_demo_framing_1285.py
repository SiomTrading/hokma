"""Bug 1285 (SPEC-037): Hokma operates capital with controls and never presents itself as a demo, a simulation or a toy. No text that the
owner sees or an agent reads may bring back that framing. A test account (real prices) is called a "test account".

The scan covers the kit templates, the catalogs, the dashboard messages and the description and docstring of every registered tool.
Identifiers of code (`kind = "sim"`, `sim_engine.py`, the enum `paper` of evidence_stage) are not text and are not scanned."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

PHRASES = (
    "demo account", "cuenta demo", "simulate this", "simulated money", "dinero simulado", "in simulation", "en simulaci\u00f3n", "en simulacion",
    "practice broker", "br\u00f3ker de pr\u00e1ctica", "broker de pr\u00e1ctica", "paper trading", "paper account", "cuenta paper", "only demo", "solo demo",
    "not real money", "no real capital", "no operamos capital real", "real money blocked", "dinero real bloqueado", "source: simulated",
    "fuente: simulado", "demo broker", "br\u00f3ker demo", "simulated account", "cuenta simulada",
)
PATTERN = re.compile("|".join(re.escape(p) for p in PHRASES) + r"|\btoy\b|\bjuguete\b", re.IGNORECASE)
QUALITY_PRACTICE = re.compile(r'(?:\\?")practice(?:\\?")', re.IGNORECASE)      # "practice" as a quality value of a price

EXCEPTIONS: dict[tuple[str, str], str] = {}                 # (relative path, phrase lowercased) -> why; empty on purpose


def _files() -> list[Path]:
    files: list[Path] = []
    for pattern in ("kit/template/**/*.md", "kit/template/**/*.yaml", "kit/template/**/*.yml", "kit/README.md", "backend/hokma/catalog/*.json",
                    "dashboard/src/i18n/messages/*.ts"):
        files += sorted(ROOT.glob(pattern))
    return [f for f in files if f.is_file()]


def _hits_in_text(label: str, text: str, *, quality: bool = False) -> list[str]:
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        found = [m.group(0) for m in PATTERN.finditer(line)]
        if quality:
            found += [m.group(0) for m in QUALITY_PRACTICE.finditer(line)]
        for phrase in found:
            if (label, phrase.lower()) in EXCEPTIONS:
                continue
            out.append(f"{label}:{number}: {phrase!r}")
    return out


def test_no_demo_framing_1285():
    hits: list[str] = []
    for path in _files():
        hits += _hits_in_text(str(path.relative_to(ROOT)), path.read_text(encoding="utf-8"))
    assert not hits, "demo or simulation framing came back (bug 1285):\n" + "\n".join(hits)


def test_no_demo_framing_in_tool_descriptions_1285():
    from hokma.kit import hokma_tools

    hits: list[str] = []
    for name, spec in hokma_tools.TOOLS.items():
        description, _props, _required, handler = spec[0], spec[1], spec[2], spec[3]
        hits += _hits_in_text(f"tool {name} (description)", str(description), quality=True)
        hits += _hits_in_text(f"tool {name} (docstring)", getattr(handler, "__doc__", None) or "", quality=True)
    assert not hits, "demo or simulation framing came back in a tool (bug 1285):\n" + "\n".join(hits)


def test_the_exception_list_is_justified_1285():
    assert all(why.strip() for why in EXCEPTIONS.values())
