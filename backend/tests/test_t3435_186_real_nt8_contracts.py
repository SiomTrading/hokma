"""The panel Backtest with the NinjaTrader 8 data of the owner (task 3435, 1.8.6): eight NQ contracts with overlapping ranges, the rollovers that the AddOn sent, and the real
routes of the panel in the order of the clicks (strategy, source NinjaTrader 8, NQ continuous, 5m, dates, Run, Optimize, evaluate). Every number comes from the store that
`nt8_real_support` writes."""
import os
import time
from datetime import datetime, timezone

import pytest
from backtest import api_support as api
from backtest.support import requires_engine
from factory.test_spec import text
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nt8_real_support import CONTRACTS, ROLLS, GAP, build_store, sessions
from permissions_support import OWNER_NONCE, OWNER_ONCE

from hokma.backtest import runlog
from hokma.backtest.runner import Services
from hokma.core import session
from hokma import i18n
from hokma.data import nt8_history
from hokma.factory import spec as factory_spec
from hokma.factory.registry import Entry, Registry
from hokma.kit import backtest_tools
from hokma.rpc.ws import SESSION_TOKEN
from hokma.verdict import api as verdict_api

pytestmark = requires_engine
def frag(key: str) -> str:
    """The longest fixed piece of a Spanish message of the catalog: what a line of the log must carry, without writing the text here."""
    import re

    return max(re.split(r"\{[a-z_]+\}", i18n.catalog("es")[key]), key=len)


def marks_of_adjusted() -> list[str]:
    return [i18n.catalog("es")[key].split("{")[0] for key in ("backtest.nt8.data_start", "backtest.nt8.data_end", "backtest.nt8.outside")]


TOKEN = {"X-Hokma-Token": SESSION_TOKEN}
OWNER = {**TOKEN, "X-Hokma-Owner": OWNER_NONCE}
RUN = {"strategy_id": "cross", "version": 1, "instruments": ["CONT:NQ"], "bar": "5m", "start": "2025-01-02", "end": "2026-11-30", "capital_usd": 5000000, "fee_table": "ibkr_futures",
       "params": {"fast": 5, "slow": 20}, "data_source": "nt8", "slippage_ticks": 1}
GRID = {"axes": [{"name": "fast", "kind": "int", "low": 3, "high": 5}, {"name": "slow", "kind": "int", "low": 10, "high": 30, "step": 10}], "constraints": [{"left": "fast", "op": "lt", "right": "slow"}]}
DONE = ("done", "account_blown")


class Source:
    name = "Yahoo Finance"

    def connected(self):
        return []

    def drop_cached(self, symbol):
        return None


@pytest.fixture(scope="module")
def panel(tmp_path_factory):
    from hokma.db import get_database, migrate
    from hokma.market import api as market_api

    base = tmp_path_factory.mktemp("real")
    patch = pytest.MonkeyPatch()
    for name, value in (("HOME", base / "home"), ("HOKMA_HOME", base / "work"), ("HOKMA_DATA_DIR", base / "data")):
        patch.setenv(name, str(value))
    patch.setenv("HOKMA_LANG", "es")
    migrate()
    db = get_database()
    build_store(base / "data" / "market", step=int(os.environ.get("T3435_STEP", "5")))
    registry = Registry()
    registry.add(Entry("cross", "strategy", api.Cross, "DT", "", {"fast": 5, "slow": 20}, "test"))
    services = Services(db=db, registry=registry, curve_dir=base / "curves")
    factory_spec.save_draft(text(strategy_id="cross"), db=db)
    patch.setattr(backtest_tools, "services", lambda: services)
    patch.setattr(market_api, "get_source", lambda: Source())
    session.forget_owner_for_tests()
    session.arm_owner_secret_for_tests(OWNER_ONCE)
    assert session.register_owner(OWNER_NONCE, OWNER_ONCE) == session.REGISTERED
    app = FastAPI()
    app.include_router(verdict_api.router)
    with TestClient(app) as client:
        yield client, db
    patch.undo()


def wait_job(client, job_id, seconds=300):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        body = client.get(f"/api/verdict/jobs/{job_id}", headers=TOKEN).json()
        if body["state"] in ("done", "failed"):
            return body
        time.sleep(0.3)
    raise AssertionError("the evaluation did not finish")


def log_of(client, token):
    return [line["text"] for line in client.get("/api/verdict/log", headers=TOKEN, params={"token": token}).json()["lines"]]


# ---- 1. the rollover: the continuous series joins the eight contracts like NinjaTrader 8 ---------------------------------------------------------------------

def test_the_continuous_joins_the_eight_contracts_with_the_rollovers_of_the_addon_without_holes_or_duplicates(panel):
    joined = nt8_history.join("NQ", datetime(2024, 9, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc))
    frame = joined.frame
    assert frame.index.is_monotonic_increasing and not frame.index.has_duplicates
    expected = sessions("2024-09-05", "2026-12-10")
    assert sorted(set(frame["session"])) == [d.isoformat() for d in expected]                      # every weekday session once, from the first to the last of the eight contracts
    assert [r["to"] for r in joined.rolls] == [c for c in CONTRACTS if c != "NQ 03-25"]
    assert all(r["how"] == "table" and abs(r["gap"] - GAP) < 1e-6 for r in joined.rolls)            # the day each contract enters is the one the AddOn sent
    assert [r["day"] for r in joined.rolls] == [ROLLS[c] for c in CONTRACTS if c != "NQ 03-25"]
    top = nt8_history.store_dir()
    for index, name in enumerate(CONTRACTS):                                                          # every bar is the real price of its contract plus the differences of the rolls after it
        folder = top / name.replace(" ", "_")
        raw = nt8_history.minute_bars(folder)
        mine = frame[frame["session"].isin(set(joined.frame[joined.frame.index.isin(raw.index)]["session"]))]
        sample = mine[mine.index.isin(raw.index)]
        sample = sample[sample["session"].map(lambda day: next(s for s in joined.segments if s.span.contract == name).start <= day)]
        if sample.empty:
            continue
        at = sample.index[len(sample) // 2]
        assert frame.loc[at, "close"] == pytest.approx(raw.loc[at, "close"] + GAP * (len(CONTRACTS) - 1 - index))
    assert frame["close"].iloc[-1] == pytest.approx(frame[frame["session"] == "2026-12-10"]["close"].iloc[-1])      # the newest bars are the real prices
    by_day = {d: g for d, g in frame.groupby("session")}
    assert len(by_day["2025-12-12"]) == len(by_day["2025-12-15"])                                    # the contract that leaves and the one that enters serve whole sessions


def test_without_the_table_of_the_addon_the_rule_of_ninjatrader_is_used(tmp_path):
    root = tmp_path / "market"
    build_store(root, step=30, with_rollovers=False)
    joined = nt8_history.join("NQ", datetime(2025, 1, 2, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc), base=root)
    assert all(r["how"] == "rule" for r in joined.rolls) and [r["day"] for r in joined.rolls][3] == "2025-12-15"      # Monday of the expiry week of the contract before


def test_a_range_outside_the_data_is_brought_inside_and_says_so():
    utc = timezone.utc
    start, end, notes = nt8_history.effective_range("2024-09-05", "2026-12-10", datetime(2024, 1, 1, tzinfo=utc), datetime(2027, 6, 1, tzinfo=utc))
    assert start.date().isoformat() == "2024-09-04" and end.date().isoformat() == "2026-12-11" and len(notes) == 2
    start, end, notes = nt8_history.effective_range("2024-09-05", "2026-12-10", datetime(2027, 2, 1, tzinfo=utc), datetime(2027, 3, 1, tzinfo=utc))
    assert end.date().isoformat() == "2026-12-11" and (end - start).days == 28 and frag("backtest.nt8.outside") in notes[0][0]
    start, end, notes = nt8_history.effective_range("2024-09-05", "2026-12-10", datetime(2025, 2, 1, tzinfo=utc), datetime(2025, 3, 1, tzinfo=utc))
    assert notes == []


# ---- 2 and 5. the panel, click by click -----------------------------------------------------------------------------------------------------------------

def test_the_panel_lists_the_range_of_the_source(panel):
    client, _ = panel
    body = client.get("/api/verdict/data-range", headers=TOKEN, params={"source": "nt8", "instrument": "CONT:NQ"}).json()
    assert (body["known"], body["first"], body["last"], len(body["contracts"]), body["rollovers"]) == (True, "2024-09-05", "2026-12-10", 8, "table")
    assert client.get("/api/verdict/data-range", headers=TOKEN, params={"source": "yahoo", "instrument": "CONT:NQ"}).json()["known"] is False


def test_the_backtest_of_the_eight_contracts_runs_and_the_log_tells_how(panel):
    client, db = panel
    made = client.post("/api/verdict/run", headers=OWNER, json={**RUN, "run_token": "full"})
    assert made.status_code == 200, made.text
    body = made.json()
    assert body["status"] in DONE and body["trades"] > 100 and "nt8_continuous:8_contracts" in body["warnings"]
    lines = log_of(client, "full")
    joined = "\n".join(lines)
    assert "Contratos cosidos (8)" in joined and "Rollover NQ 03-26 a NQ 06-26 el 2026-03-16" in joined and "Rango efectivo: 2025-01-02 a 2026-11-30" in joined
    assert any(line.startswith("Barras de 5m para la corrida") for line in lines)
    assert any("terminado" in line for line in lines)


@pytest.mark.parametrize("start,end,adjusted", [("2026-11-02", "2026-11-06", False), ("2026-11-02", "2026-11-04", False), ("2026-11-02", "2027-03-30", "clock"), ("2024-01-01", "2025-02-01", True), ("2026-10-01", "2026-12-30", "clock"),
                                                ("2027-02-01", "2027-03-01", True), ("2020-01-01", "2020-02-01", True)])
def test_a_short_range_and_a_range_outside_the_data_always_run(panel, start, end, adjusted):
    client, _ = panel
    token = f"r-{start}-{end}"
    made = client.post("/api/verdict/run", headers=OWNER, json={**RUN, "start": start, "end": end, "run_token": token})
    assert made.status_code == 200, made.text
    assert made.json()["status"] in DONE, made.text
    joined = "\n".join(log_of(client, token))
    if adjusted == "clock":                       # the end is cut to today: the range moves only once today is past the day after the last day of the data (2026-12-10)
        from datetime import date

        adjusted = date.today() > date(2026, 12, 11)
    assert any(mark in joined for mark in marks_of_adjusted()) is adjusted, joined


def test_the_evaluation_of_a_short_run_finishes(panel):
    client, _ = panel
    made = client.post("/api/verdict/run", headers=OWNER, json={**RUN, "start": "2026-11-02", "end": "2026-11-06", "run_token": "short"})
    assert made.json()["status"] in DONE
    started = client.post("/api/verdict/cross/1/evaluate", headers=TOKEN)
    done = wait_job(client, started.json()["job_id"])
    assert done["state"] == "done" and done["error"] is None, done


def test_a_run_that_fails_says_why_in_words_and_returns_the_message(panel):
    client, _ = panel
    made = client.post("/api/verdict/run", headers=OWNER, json={**RUN, "instruments": ["FUT:NQ:2026-12"], "start": "2026-11-02", "end": "2026-11-06", "run_token": "wrong"})
    body = made.json()
    assert body["status"] == "failed" and "wrong_contract" in body["message"] and "opera un contrato distinto" in body["message"]
    assert any(frag("backtest.log.run_failed") in line for line in log_of(client, "wrong"))


# ---- 3. a result is the one of its run -------------------------------------------------------------------------------------------------------------------

def test_the_optimization_of_other_dates_never_travels_with_a_run(panel):
    client, _ = panel
    start = "2026-03-02"
    opt = client.post("/api/verdict/optimize", headers=OWNER, json={**RUN, "start": start, "space": GRID, "run_token": "opt"})
    assert opt.status_code == 200, opt.text
    found = opt.json()
    assert found["status"] == "done" and found["trials_run"] == 18 and found["best"] is not None
    assert any(frag("backtest.log.optimization_start") in line for line in log_of(client, "opt")) and any(line.startswith(i18n.catalog("es")["backtest.log.optimization_done"].split("{")[0] + str(found['run_id'])) for line in log_of(client, "opt"))
    ran = client.post("/api/verdict/run", headers=OWNER, json={**RUN, "start": start, "params": found["best"]["params"], "run_token": "best"}).json()
    done = wait_job(client, client.post("/api/verdict/cross/1/evaluate", headers=TOKEN).json()["job_id"])
    assert done["state"] == "done", done
    runs = client.get("/api/verdict/cross/1", headers=TOKEN).json()["runs"]
    assert runs["run"] == ran["run_id"] and runs["optimize"] == found["run_id"]                       # the same dates: the optimization is the evidence of this run
    other = client.post("/api/verdict/run", headers=OWNER, json={**RUN, "start": "2026-10-01", "end": "2026-11-30", "params": found["best"]["params"]}).json()
    done = wait_job(client, client.post("/api/verdict/cross/1/evaluate", headers=TOKEN).json()["job_id"])
    assert done["state"] == "done", done
    runs = client.get("/api/verdict/cross/1", headers=TOKEN).json()["runs"]
    assert runs["run"] == other["run_id"] and runs["optimize"] is None                                # other dates: no optimization of an old range comes back


def test_everything_is_in_the_independent_log_file_without_secrets(panel):
    client, _ = panel
    runlog.add("api_key=ABC123 token: SECRET9", "x", level="warn")
    body = client.get("/api/verdict/log/file", headers=TOKEN).json()
    assert body["path"].endswith("optimizer.log")
    text_ = "\n".join(body["lines"])
    assert "REQUEST Backtest" in text_ and "Contratos cosidos (8)" in text_ and frag("backtest.log.grid_progress") in text_ and "wrong_contract" in text_
    assert "ABC123" not in text_ and "SECRET9" not in text_ and "| full |" in text_
