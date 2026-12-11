"""The NinjaTrader 8 data of the owner as a store on disk: the eight NQ contracts of the card of Hokma 1.8.0 (minute bars, overlapping ranges) and the rollover table
that the AddOn sent. Prices are a random walk shared by every contract plus a gap per contract, so a roll has a real jump to adjust; the volume is high in the contract that
is in force by the table. Used by the tests that reproduce the run of the panel Backtest with the data of the owner (task 3435, 1.8.6)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from hokma.market import _lib
from hokma.market.nt8_store import Nt8Store

NY = ZoneInfo("America/New_York")
# contract -> (first session, last session) of the minute bars, from the card of Hokma 1.8.0
CONTRACTS = {
    "NQ 03-25": ("2024-09-05", "2025-03-21"), "NQ 06-25": ("2024-12-13", "2025-06-20"), "NQ 09-25": ("2025-03-10", "2025-09-19"), "NQ 12-25": ("2025-06-16", "2025-12-19"),
    "NQ 03-26": ("2025-09-12", "2026-03-20"), "NQ 06-26": ("2025-12-12", "2026-06-18"), "NQ 09-26": ("2026-03-13", "2026-09-18"), "NQ 12-26": ("2026-06-12", "2026-12-10"),
}
# the day each contract enters, as the AddOn sends them (NinjaTrader 8: the Monday of the expiry week of the previous contract)
ROLLS = {"NQ 06-25": "2025-03-17", "NQ 09-25": "2025-06-16", "NQ 12-25": "2025-09-15", "NQ 03-26": "2025-12-15", "NQ 06-26": "2026-03-16", "NQ 09-26": "2026-06-15",
         "NQ 12-26": "2026-09-14"}
GAP = 12.0                                            # points that each contract is above the previous one


def folder_of(contract: str) -> str:
    return contract.replace(" ", "_")


def sessions(first: str, last: str) -> list[date]:
    day, end, out = date.fromisoformat(first), date.fromisoformat(last), []
    while day <= end:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def _base_walk() -> dict[date, float]:
    rng, price, out = np.random.default_rng(7), 20000.0, {}
    for day in sessions("2024-09-01", "2026-12-31"):
        price += rng.normal(8, 120)
        out[day] = price
    return out


def session_rows(contract: str, day: date, base: float, step: int, front: bool) -> list[tuple]:
    """The minute bars of one CME session (18:00 New York of the day before to 17:00): one row every `step` minutes."""
    start = datetime.combine(day - timedelta(days=1 if day.weekday() else 3), datetime.min.time(), tzinfo=NY).replace(hour=18)
    start_ns = int(start.astimezone(timezone.utc).timestamp()) * 1_000_000_000
    count = 23 * 60 // step
    rng = np.random.default_rng(int(day.strftime("%Y%m%d")))
    path = base + np.cumsum(rng.normal(0, 2.0 * step ** 0.5, count)) + GAP * list(CONTRACTS).index(contract)
    rows = []
    for i in range(count):
        close = float(round(path[i] * 4) / 4)
        open_ = float(round((path[i - 1] if i else path[0]) * 4) / 4)
        rows.append((start_ns + i * step * 60_000_000_000, open_, max(open_, close) + 0.5, min(open_, close) - 0.5, close, int(rng.integers(300, 900) if front else rng.integers(10, 60)), None, None, "HISTORICO"))
    return rows


def build_store(base_dir: Path, *, step: int = 1, with_rollovers: bool = True, contracts: dict[str, tuple[str, str]] | None = None) -> Path:
    """Writes the store under `base_dir` (the folder `market` of the data folder of Hokma) and returns it."""
    walk = _base_walk()
    wanted = contracts or CONTRACTS
    names = list(CONTRACTS)
    for contract, (first, last) in wanted.items():
        index = names.index(contract)
        enters = date.fromisoformat(ROLLS.get(contract, "2000-01-01"))
        leaves = date.fromisoformat(ROLLS[names[index + 1]]) if index + 1 < len(names) else date(2100, 1, 1)
        for day in sessions(first, last):
            folder = base_dir / folder_of(contract) / f"session={day.isoformat()}"
            _lib.write_rows(folder / "velas_minuto.parquet", _lib.VELAS, session_rows(contract, day, walk[day], step, enters <= day < leaves))
    if with_rollovers:
        store = Nt8Store(base_dir, autoflush=False)
        items = [{"contrato": c, "mes_contrato": f"20{c[6:8]}-{c[3:5]}", "fecha_cambio": ROLLS[c], "contrato_saliente": names[names.index(c) - 1]} for c in ROLLS]
        reply = store.ingest_rollovers({"proveedor": "NinjaTrader", "raiz": "NQ", "regla": "NINJATRADER", "leido_utc": "2026-12-10T12:00:00Z", "version_cliente": "test", "contratos": items})
        assert reply.http == 200, reply.body
        store.close()
    return base_dir
