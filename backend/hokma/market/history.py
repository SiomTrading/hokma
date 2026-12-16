"""Candles from the providers the student connected, in the order set in Connections. Yahoo is only the last fallback.

`ConnectedSource` is a `MarketDataSource`: for a symbol it takes the asset class, lists the providers that can serve
bars for that class (the order of Connections first, then the ones that only serve bars), keeps the ones that are
switched on and have their key (and, for a desk chart, the ones the desk uses) and asks them one by one. A provider
that answers nothing, fails, has no access (403) or is rate limited is skipped without an error; when none serves the
bars, the fallback source (Yahoo) does. `Series.source` carries the name of the one that really served.

Every answer goes through the disk cache of the market (same rules as Yahoo) and each provider has its own request
limiter and a short memory of its failures, so a refused provider is not asked again on every poll.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hokma.core import tls
from hokma.market import symbols as symbol_map
from hokma.market.cache import DiskCache, RateLimiter
from hokma.market.errors import BAD_RESPONSE, NETWORK, NOT_ENTITLED, RATE_LIMITED, UNKNOWN_SYMBOL, UPSTREAM, MarketError
from hokma.market.intervals import of_seconds
from hokma.market.models import TIMEFRAME_SECONDS, Candle, Series, SessionPeriod
from hokma.market.providers import ProviderCatalog
from hokma.market.sessions import clock_session, session_for
from hokma.market.source import MarketDataSource
from hokma.market.tz import NEW_YORK

TIMEOUT_SECONDS = 8
MAX_BODY_BYTES = 16 * 1024 * 1024
# Seconds a cached answer is fresh (the same as Yahoo) and how long a failure or a refusal is remembered.
FRESH_FOR = {"1m": 20, "5m": 45, "15m": 90, "1h": 240, "1D": 900}
FAIL_MEMORY = 30
DENIED_MEMORY = 3600
ENTITLEMENT_MEMORY = 300               # how long "this account has no subscription for that symbol" is remembered, so the next read says why and does not ask again
# How far back each base asks (the longest the chart needs; Yahoo's own spans).
SPAN_DAYS = {"1m": 7, "5m": 60, "15m": 60, "1h": 730, "1D": 3650}
COINBASE_PAGE = 300
COINBASE_MAX_PAGES = 4                 # at most 1200 bars per answer: no storm of requests for a week of minutes
# Asset classes each provider serves bars for. It is not the live catalog: Alpaca streams only stocks but its bars
# also cover crypto. A provider without an entry here has no bars and is never asked.
HISTORY_CLASSES = {
    "alpaca": ("equity", "crypto"),
    "coinbase": ("crypto",),
    "finnhub": ("forex",),                 # Finnhub no longer serves stocks, ETFs or crypto (SPEC-016 3.6 rule 3 and 4)
    "schwab": ("equity", "future"),        # futures: `/NQ` through `symbols.to_provider`; the REF only documents pricehistory for stocks, so it is tried and Yahoo follows
    "ninjatrader_local": ("future",),      # the contract in force of the local NinjaTrader store (hokma.market.nt8_local); nothing leaves this PC
    "ibkr": ("equity", "future"),          # futures: the front contract of the root, asked of the one IBKR session; the bars of one contract only reach back as far as it has traded
}
# Classes where the broker is the ONLY source of the candles (SPEC-016 3.7: nothing else answers, not even Yahoo). A class that is not here is
# asked of the broker first and, when the broker has no bars, the next source answers and the chart says its own name.
EXCLUSIVE_CLASSES = ("equity",)
# Providers that serve bars but are not in the order of Connections for the class, by class, in the order they go last.
# The bars of stocks follow the use `bars` of Connections (4.4), so they need no entry here.
EXTRA_ORDER = {"crypto": ("alpaca",)}
BARS_USE = {"equity": "bars"}                 # the use of Connections whose order decides the bars of an asset class

HttpGet = Callable[[str, dict], tuple[int, str]]
Allowed = Callable[[str], bool] | None


class _KeepKeysOnHost(urllib.request.HTTPRedirectHandler):
    """A redirect to another host does not carry the provider's key headers (APCA-*, Authorization)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
            for store in (new.headers, new.unredirected_hdrs):
                for name in [n for n in store if n.lower().startswith("apca-") or n.lower() == "authorization"]:
                    del store[name]
        return new


def http_get(url: str, headers: dict, body: bytes | None = None) -> tuple[int, str]:
    """GET (POST with a body) `url` over `tls.outbound_context`. Returns (status, text); raises MarketError(network)."""
    request = urllib.request.Request(url, data=body, headers={"User-Agent": "Mozilla/5.0 (compatible; Hokma)",
                                                              "Accept": "application/json", **headers})
    try:
        with tls.opener(_KeepKeysOnHost).open(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, response.read(MAX_BODY_BYTES).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        try:
            text = error.read(MAX_BODY_BYTES).decode("utf-8", "replace")
        except OSError:
            text = ""
        return error.code, text
    except (urllib.error.URLError, TimeoutError, OSError):
        raise MarketError(NETWORK, 502) from None


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(text: str):
    try:
        return json.loads(text)
    except ValueError:
        raise MarketError(BAD_RESPONSE, 502) from None


def _number(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _candle(t, o, h, l, c, v) -> Candle | None:
    values = [_number(x) for x in (o, h, l, c)]
    if not isinstance(t, int) or None in values:
        return None
    return Candle(t, *values, _number(v) or 0.0)         # type: ignore[arg-type]


# ---------- one request builder and one parser per provider ----------

class Denied(Exception):
    """The provider answered that this account has no access (401, 402, 403)."""


def _check(status: int) -> None:
    if status in (401, 402, 403):
        raise Denied
    if status == 404:
        raise MarketError(UNKNOWN_SYMBOL, 404)
    if status == 429:
        raise MarketError(RATE_LIMITED, 429)
    if status != 200:
        raise MarketError(UPSTREAM, 502)


def _alpaca(fetch: HttpGet, secret: str, symbol: str, asset: str, base: str, now: float) -> list[Candle]:
    keys = _json(secret)
    headers = {"APCA-API-KEY-ID": keys["key_id"], "APCA-API-SECRET-KEY": keys["secret"]}
    timeframe = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "1h": "1Hour", "1D": "1Day"}[base]
    params = {"timeframe": timeframe, "start": _iso(now - SPAN_DAYS[base] * 86400), "limit": 10000, "sort": "asc"}
    if asset == "crypto":
        match = symbol_map.CRYPTO.match(symbol)
        if not match or match.group(2) not in ("USD", "USDT", "USDC", "BTC"):
            raise MarketError(UNKNOWN_SYMBOL, 404)
        pair = f"{match.group(1)}/{match.group(2)}"
        url = "https://data.alpaca.markets/v1beta3/crypto/us/bars?" + urllib.parse.urlencode({**params, "symbols": pair})
    else:
        mapped = symbol_map.to_provider("alpaca", symbol, asset)
        if mapped is None:
            raise MarketError(UNKNOWN_SYMBOL, 404)
        url = (f"https://data.alpaca.markets/v2/stocks/{urllib.parse.quote(mapped, safe='')}/bars?"
               + urllib.parse.urlencode({**params, "feed": "iex", "adjustment": "raw"}))
    status, text = fetch(url, headers)
    _check(status)
    data = _json(text)
    bars = data.get("bars") if isinstance(data, dict) else None
    if isinstance(bars, dict):
        bars = bars.get(pair) if asset == "crypto" else None
    if not isinstance(bars, list):
        raise MarketError(BAD_RESPONSE, 502)
    out = []
    for bar in bars:
        try:
            stamp = int(datetime.fromisoformat(str(bar["t"]).replace("Z", "+00:00")).timestamp())
        except (KeyError, ValueError):
            continue
        item = _candle(stamp, bar.get("o"), bar.get("h"), bar.get("l"), bar.get("c"), bar.get("v"))
        if item:
            out.append(item)
    return out


COINBASE_GRANULARITY = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1D": 86400}


def _coinbase(fetch: HttpGet, secret: str, symbol: str, asset: str, base: str, now: float) -> list[Candle]:
    step = COINBASE_GRANULARITY[base]
    end = int(now)
    stop = end - SPAN_DAYS[base] * 86400
    found: dict[int, Candle] = {}
    for _ in range(COINBASE_MAX_PAGES):
        start = max(stop, end - COINBASE_PAGE * step)
        query = urllib.parse.urlencode({"granularity": step, "start": _iso(start), "end": _iso(end)})
        status, text = fetch(f"https://api.exchange.coinbase.com/products/{urllib.parse.quote(symbol, safe='')}/candles?{query}", {})
        _check(status)
        rows = _json(text)
        if not isinstance(rows, list):
            raise MarketError(BAD_RESPONSE, 502)
        for row in rows:
            if isinstance(row, list) and len(row) >= 6:
                item = _candle(row[0], row[3], row[2], row[1], row[4], row[5])     # time, low, high, open, close, volume
                if item:
                    found[item.t] = item
        if not rows or start <= stop:
            break
        end = start
    return sorted(found.values(), key=lambda candle: candle.t)


FINNHUB_RESOLUTION = {"1m": "1", "5m": "5", "15m": "15", "1h": "60", "1D": "D"}


def _finnhub(fetch: HttpGet, secret: str, symbol: str, asset: str, base: str, now: float) -> list[Candle]:
    mapped = symbol_map.to_provider("finnhub", symbol, asset)
    if mapped is None:
        raise MarketError(UNKNOWN_SYMBOL, 404)
    kind = {"equity": "stock", "crypto": "crypto", "forex": "forex"}[asset]
    query = urllib.parse.urlencode({"symbol": mapped, "resolution": FINNHUB_RESOLUTION[base],
                                    "from": int(now - SPAN_DAYS[base] * 86400), "to": int(now)})
    status, text = fetch(f"https://finnhub.io/api/v1/{kind}/candle?{query}", {"X-Finnhub-Token": secret})
    _check(status)
    data = _json(text)
    if not isinstance(data, dict) or data.get("s") == "no_data":
        raise MarketError(UNKNOWN_SYMBOL, 404)
    columns = [data.get(key) for key in ("t", "o", "h", "l", "c", "v")]
    if data.get("s") != "ok" or not all(isinstance(column, list) for column in columns[:5]):
        raise MarketError(BAD_RESPONSE, 502)
    volumes = columns[5] if isinstance(columns[5], list) else []
    out = []
    for index, stamp in enumerate(columns[0]):
        try:
            item = _candle(stamp, columns[1][index], columns[2][index], columns[3][index], columns[4][index],
                           volumes[index] if index < len(volumes) else 0)
        except IndexError:
            continue
        if item:
            out.append(item)
    return out


SCHWAB_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 30}          # Schwab has no 60 minute bar: 1h is 30 minutes folded in two
CLOCK_ALIGNED = frozenset({"schwab", "alpaca", "ibkr"})                              # providers that send every session as it comes (SPEC-016 3.4)
_HOUR_CLOCK = clock_session(NEW_YORK)


def _fold_to_hours(candles: list[Candle]) -> list[Candle]:
    """30 minute bars into hours on the clock (every hour on the hour): the only interval Schwab does not give. No session
    anchor of ours (SPEC-016 3.3)."""
    out: dict[int, Candle] = {}
    for candle in candles:
        start = _HOUR_CLOCK.bounds(candle.t, of_seconds(3600))[0]
        held = out.get(start)
        out[start] = (Candle(start, candle.o, candle.h, candle.l, candle.c, candle.v) if held is None else
                      Candle(start, held.o, max(held.h, candle.h), min(held.l, candle.l), candle.c, held.v + candle.v))
    return list(out.values())


def _schwab(fetch: HttpGet, secret: str, symbol: str, asset: str, base: str, now: float) -> list[Candle]:
    """`GET /marketdata/v1/pricehistory` through `hokma.schwab.endpoints` (SPEC-015 5.5): the span of `SPAN_DAYS` by
    `startDate` and `endDate` in ms, with the extended hours (every session Schwab has, as it sends them), `empty: true` is no
    bars and not an error. The daily bar is the one Schwab gives: date, open, high, low, close and volume are not touched. `fetch` and
    `secret` are unused: the session and the host belong to `hokma.schwab`."""
    from hokma.schwab import endpoints, http, models

    mapped = symbol_map.to_provider("schwab", symbol, asset)
    if mapped is None:
        raise MarketError(UNKNOWN_SYMBOL, 404)
    window = {"startDate": int((now - SPAN_DAYS[base] * 86400) * 1000), "endDate": int(now * 1000),
              "needExtendedHoursData": True}
    if base == "1D":
        window.update(periodType="year", frequencyType="daily", frequency=1)
    else:
        window.update(frequencyType="minute", frequency=SCHWAB_MINUTES[base])
    try:
        data = models.dump(endpoints.price_history(mapped, **window))
    except http.SchwabError as error:
        if error.code == http.DENIED and asset == "future":
            raise MarketError(UPSTREAM, 502) from None      # the account may have no futures bars: that must not shut Schwab for stocks for an hour
        if error.code == http.DENIED:
            raise Denied from None
        if error.code == http.RATE_LIMITED:
            raise MarketError(RATE_LIMITED, 429) from None
        if error.code == http.NOT_FOUND:
            raise MarketError(UNKNOWN_SYMBOL, 404) from None
        raise MarketError(UPSTREAM, 502) from None          # no session, refused, unreachable, server: skipped for a while
    if not isinstance(data, dict) or not isinstance(data.get("candles", []), list):
        raise MarketError(BAD_RESPONSE, 502)
    if data.get("empty") is True:
        return []
    out = []
    for row in data.get("candles") or []:
        if not isinstance(row, dict) or not isinstance(row.get("datetime"), (int, float)):
            continue
        item = _candle(int(row["datetime"]) // 1000, row.get("open"), row.get("high"), row.get("low"), row.get("close"),
                       row.get("volume"))
        if item:
            out.append(item)
    out.sort(key=lambda candle: candle.t)
    return _fold_to_hours(out) if base == "1h" else out


IBKR_BAR_SIZE = {"1m": "1 min", "5m": "5 mins", "15m": "15 mins", "1h": "1 hour", "1D": "1 day"}
IBKR_SECONDS = 90.0                                               # the most a history answer is waited for


def _ibkr_duration(base: str) -> str:
    """The span of `SPAN_DAYS` in the words of the API of TWS: days up to a year, years beyond it (a count of days over 365 is not accepted)."""
    days = SPAN_DAYS[base]
    return f"{days} D" if days <= 365 else f"{-(-days // 365)} Y"


def _ibkr_candle_time(base: str, start_ms: int) -> int:
    """Seconds of a bar. A daily bar comes as a date (midnight UTC): its candle starts at midnight New York of that day, as the other broker's."""
    seconds = start_ms // 1000
    if base == "1D" and seconds % 86400 == 0:
        day = datetime.fromtimestamp(seconds, timezone.utc).date()
        return int(datetime(day.year, day.month, day.day, tzinfo=NEW_YORK).timestamp())
    return seconds


def _ibkr(fetch: HttpGet, secret: str, symbol: str, asset: str, base: str, now: float) -> list[Candle]:
    """`reqHistoricalData` through the one IBKR session (no HTTP): the span of `SPAN_DAYS`, the extended hours (every session IBKR has), TRADES. A future is
    asked by the nearest contract that has not expired (`reqContractDetails`). `fetch` and `secret` are unused: the session and the socket belong to
    `hokma.broker.ibkr`. A session that is not live, a contract IBKR does not know or no answer is skipped for a while, never a guess."""
    from hokma.broker.ibkr import session as ibkr_session
    from hokma.market.adapters import ibkr as feed

    mapped = symbol_map.to_provider("ibkr", symbol, asset)
    if mapped is None:
        raise MarketError(UNKNOWN_SYMBOL, 404)
    session = ibkr_session.get_session()
    try:
        if asset == "future":
            today = datetime.fromtimestamp(now, NEW_YORK).date()
            target = feed.future_target("/" + mapped.lstrip("/"), today)
            if target is None or feed.is_expired(target, today):          # an ended contract is not listed by IBKR (Error 200): never asked (bug 1326)
                raise MarketError(UNKNOWN_SYMBOL, 404)
            found = session.run_blocking(session.contract_details(target.spec), IBKR_SECONDS)
            front = feed.front_of(found, today)
            if front is None:
                raise MarketError(UNKNOWN_SYMBOL, 404)
            spec = front.spec
        else:
            spec = feed.equity_spec(mapped)
        bars = session.history_blocking(spec, _ibkr_duration(base), IBKR_BAR_SIZE[base], "TRADES", False, "", IBKR_SECONDS)
    except MarketError:
        raise
    except ibkr_session.SessionError as error:
        if error.code == "not_entitled":                            # IBKR knows the asset and the account has no subscription for it: say so, never "no data"
            raise MarketError(NOT_ENTITLED, 403) from None
        raise MarketError(UNKNOWN_SYMBOL if error.code == "unknown_contract" else UPSTREAM, 404 if error.code == "unknown_contract" else 502) from None
    except Exception:                                                # noqa: BLE001  (not live, a timeout, a drop: skipped for a while)
        raise MarketError(UPSTREAM, 502) from None
    out = []
    for bar in bars:
        item = _candle(_ibkr_candle_time(base, bar.start_ms), bar.open, bar.high, bar.low, bar.close, bar.volume)
        if item:
            out.append(item)
    out.sort(key=lambda candle: candle.t)
    return out


def _ninjatrader_local(fetch: HttpGet, secret: str, symbol: str, asset: str, base: str, now: float) -> list[Candle]:
    """The saved bars of NinjaTrader 8 for the contract in force behind a root. No network, no key; `MarketError` when the store has nothing for it."""
    from hokma.market import nt8_local

    return nt8_local.candles(symbol, base, int(now))


FETCHERS = {"alpaca": _alpaca, "coinbase": _coinbase, "finnhub": _finnhub, "schwab": _schwab, "ibkr": _ibkr, "ninjatrader_local": _ninjatrader_local}


# ---------- the series around the bars ----------

def _kind_of(asset: str) -> str:
    return {"future": "future", "crypto": "crypto", "forex": "currency"}.get(asset, "equity")


def _session_period(kind: str, now: int) -> SessionPeriod | None:
    """The regular session that is current or next, like Yahoo's `currentTradingPeriod`, from the instrument kind."""
    if kind == "crypto":
        start = now - now % 86400
        return SessionPeriod(start, start + 86400)
    session = session_for(kind, NEW_YORK)
    label = session.label(now)
    while label.weekday() >= 5:
        label += timedelta(days=1)
    start = session.start(label)
    if kind == "equity":
        return SessionPeriod(start, start + 6 * 3600 + 1800)
    return SessionPeriod(start, start + 23 * 3600)


def _local_there(provider_id: str) -> bool:
    """A provider of data that is already on this PC exists only while the data is there, whatever the switch of the config says."""
    from hokma.market import nt8_local

    return provider_id == nt8_local.PROVIDER_ID and nt8_local.available()


class ConnectedSource:
    """The chain. `fallback` is the Yahoo source; `config` is the `ConnectionService` (enabled, key, order, secret)."""

    def __init__(self, fallback: MarketDataSource, config, catalog: ProviderCatalog, cache_dir: Path,
                 fetch: HttpGet = http_get, clock: Callable[[], float] = time.time,
                 fetchers: dict | None = None) -> None:
        self.fallback = fallback
        self.name = getattr(fallback, "name", "Yahoo Finance")
        self._config, self._catalog, self._clock = config, catalog, clock
        self._cache = DiskCache(cache_dir)
        self._fetch = fetch
        self._fetchers = fetchers if fetchers is not None else FETCHERS
        self._limiters = {pid: RateLimiter(limit=limit, window=60.0) for pid, limit in
                          {"alpaca": 150, "coinbase": 240, "finnhub": 50, "schwab": 100, "ibkr": 20, "ninjatrader_local": 600}.items()}
        self._memory: dict[tuple, float] = {}              # (provider, symbol, base) -> epoch until which it is skipped
        self._denied: dict[str, float] = {}                # provider -> epoch until which its refusal is remembered
        self._no_subscription: dict[tuple, float] = {}     # (provider, symbol) -> epoch until which the lack of a subscription is remembered

    # ---- what the chain is made of ----

    def broker_for(self, asset: str | None) -> str | None:
        """The broker that is the only source of the candles of this asset class while one is connected (SPEC-016 3.6 and 3.7): the one the
        user chose among those connected and signed in, else the first. No other provider and no Yahoo answers for it."""
        if asset is None:
            return None
        brokers = []
        for pid in self._fetchers:
            spec = self._catalog.get(pid)
            if spec is None or spec.role != "broker" or asset not in HISTORY_CLASSES.get(pid, ()):
                continue
            if not self._config.is_enabled(pid) or (spec.needs_key and not self._config.has_key(pid)):
                continue
            if spec.auth == "oauth" and not getattr(self._config, "signed_in", lambda _id: True)(pid):
                continue
            brokers.append(pid)
        if not brokers:
            return None
        chosen = getattr(self._config, "data_source", lambda: None)()
        return chosen if chosen in brokers else brokers[0]

    def providers_for(self, symbol: str, allowed: Allowed = None) -> list[str]:
        """Ids of the providers that serve bars of `symbol` here, in the order they are asked."""
        asset = symbol_map.classify(symbol)
        if asset is None:
            return []
        broker = self.broker_for(asset)
        if broker is not None and not (asset == "future" and allowed is not None and not allowed(broker)):
            return [broker] if allowed is None or allowed(broker) else []     # a desk that left its broker out of the futures reads the sources it did choose (NinjaTrader local)
        order = [p for p in self._config.order(BARS_USE.get(asset, asset)) if p in self._fetchers]
        order += [p for p in EXTRA_ORDER.get(asset, ()) if p in self._fetchers and p not in order]
        order += [p for p in self._fetchers if asset in HISTORY_CLASSES.get(p, ()) and p not in order]
        out = []
        for pid in order:
            spec = self._catalog.get(pid)
            if spec is None or asset not in HISTORY_CLASSES.get(pid, ()):
                continue
            if allowed is not None and not allowed(pid):
                continue
            if spec.auth == "local" and not _local_there(pid):
                continue
            if not self._config.is_enabled(pid) or (spec.needs_key and not self._config.has_key(pid)):
                continue
            if spec.auth == "oauth" and not getattr(self._config, "signed_in", lambda _id: True)(pid):
                continue                                   # keys saved but no session: nothing to ask
            out.append(pid)
        return out

    def connected(self) -> list[tuple[str, str]]:
        """(id, name) of the providers that serve bars and are connected now (enabled, with their key, signed in): the ones the chart can draw from. The first one is
        the one the owner chose as the source of live data when it is among them (task 3447)."""
        out = []
        for pid in self._fetchers:
            spec = self._catalog.get(pid)
            if spec is None or pid not in HISTORY_CLASSES or not self._config.is_enabled(pid) or (spec.needs_key and not self._config.has_key(pid)):
                continue
            if spec.auth == "local" and not _local_there(pid):
                continue
            if spec.auth == "oauth" and not getattr(self._config, "signed_in", lambda _id: True)(pid):
                continue
            out.append((pid, spec.name))
        chosen = getattr(self._config, "data_source", lambda: None)()
        return sorted(out, key=lambda item: item[0] != chosen)

    def history_from(self, source_id: str, symbol: str, timeframe: str) -> Series:
        """The candles of ONE source and no other: a source that does not have the symbol or the length raises, it never falls to the next one (task 3447)."""
        self._ready()
        if source_id == "yahoo":
            return self.fallback.history(symbol, timeframe)
        asset = symbol_map.classify(symbol)
        if source_id not in dict(self.connected()) or asset is None or asset not in HISTORY_CLASSES.get(source_id, ()):
            raise MarketError(UNKNOWN_SYMBOL, 404)
        try:
            series = self._from(source_id, symbol, asset, timeframe)
        except Denied as error:
            raise MarketError(UPSTREAM, 502) from error
        if series is None:
            raise MarketError(UNKNOWN_SYMBOL, 404)
        return series

    def drop_cached(self, symbol: str) -> None:
        """Forget what the chain kept for a symbol, so the next read asks the provider again (the closed candle of the source, SPEC-016 3.3)."""
        for pid in self._fetchers:
            for base in FRESH_FOR:
                self._cache.drop(f"{pid}|{symbol}|{base}")
        for key in [k for k in self._memory if k[1] == symbol]:
            del self._memory[key]

    def for_desk(self, allowed: Iterable[str] | None) -> "MarketDataSource":
        """The same chain restricted to the providers a desk uses; `None` is the whole chain."""
        return self if allowed is None else _Scoped(self, frozenset(allowed))

    # ---- MarketDataSource ----

    def search(self, query: str):
        return self.fallback.search(query)

    def history(self, symbol: str, timeframe: str, allowed: Allowed = None) -> Series:
        self._ready()
        asset = symbol_map.classify(symbol)
        asked = self.providers_for(symbol, allowed)
        for pid in asked:
            try:
                series = self._from(pid, symbol, asset, timeframe)
            except (MarketError, Denied):
                continue
            if series is not None:
                return series
        if asset in EXCLUSIVE_CLASSES and self.broker_for(asset) is not None:
            if any(self._no_subscription.get((pid, symbol), 0) > self._clock() for pid in asked):
                raise MarketError(NOT_ENTITLED, 403)  # the broker is the source and the account has no subscription for the asset
            raise MarketError(UPSTREAM, 502)          # the broker is the source and gave nothing: no other source, not even Yahoo
        return self.fallback.history(symbol, timeframe)

    def _ready(self) -> None:
        if not getattr(self._config, "loaded", True):
            self._config.load()

    def _from(self, pid: str, symbol: str, asset: str, base: str) -> Series | None:
        now = int(self._clock())
        if self._denied.get(pid, 0) > now or self._memory.get((pid, symbol, base), 0) > now:
            return None
        key = f"{pid}|{symbol}|{base}"
        cached = self._cache.get(key)
        stale = False
        if cached and now - cached[0] <= FRESH_FOR[base]:
            candles, fetched_at = _load(cached[1]), cached[0]
        else:
            try:
                candles = self._download(pid, symbol, asset, base, now)
                fetched_at = now
                self._cache.put(key, json.dumps([[c.t, c.o, c.h, c.l, c.c, c.v] for c in candles]), now)
            except Denied:
                self._denied[pid] = now + DENIED_MEMORY
                raise
            except MarketError as error:
                self._memory[(pid, symbol, base)] = now + FAIL_MEMORY
                if error.code == NOT_ENTITLED:
                    self._no_subscription[(pid, symbol)] = now + ENTITLEMENT_MEMORY
                if not cached:
                    raise
                candles, fetched_at, stale = _load(cached[1]), cached[0], True      # the last answer, marked stale
        if not candles:
            self._memory[(pid, symbol, base)] = now + FAIL_MEMORY
            return None
        return self._series(pid, symbol, asset, base, candles, fetched_at, stale, now)

    def _download(self, pid: str, symbol: str, asset: str, base: str, now: int) -> list[Candle]:
        if not self._limiters[pid].allow():
            raise MarketError(RATE_LIMITED, 429)
        spec = self._catalog.get(pid)
        secret = self._config.read_secret(pid) if spec.needs_key and spec.auth != "oauth" else ""
        if secret is None:
            raise Denied
        return self._fetchers[pid](self._fetch, secret, symbol, asset, base, now)

    def _series(self, pid: str, symbol: str, asset: str, base: str, candles: list[Candle], fetched_at: int,
                stale: bool, now: int) -> Series:
        kind = _kind_of(asset)
        spec = self._catalog.get(pid)
        last = candles[-1]
        return Series(
            symbol=symbol, name=symbol, kind=kind, exchange=spec.name, currency="USD",
            timezone="UTC" if kind == "crypto" else "America/New_York", utc_offset_seconds=0,
            candles=candles, previous_close=None, last_trade_at=min(now, last.t + TIMEFRAME_SECONDS[base]),
            session=_session_period(kind, now), fetched_at=fetched_at, stale=stale, source=spec.name,
            clock_aligned=pid in CLOCK_ALIGNED)


def _load(body: str) -> list[Candle]:
    try:
        return [Candle(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])) for r in json.loads(body)]
    except (ValueError, TypeError, IndexError):
        return []


class _Scoped:
    """A `ConnectedSource` that only asks the providers of one desk."""

    def __init__(self, chain: ConnectedSource, allowed: frozenset[str]) -> None:
        self._chain, self._allowed = chain, allowed
        self.name = chain.name
        self.fallback = chain.fallback

    def search(self, query: str):
        return self._chain.search(query)

    def history(self, symbol: str, timeframe: str) -> Series:
        return self._chain.history(symbol, timeframe, self._allowed.__contains__)
