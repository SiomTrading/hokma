"""The catalog of data providers: who they are, which asset classes they cover, whether they need a key, their
limits and the `data_state` they declare. It lives in `providers.json` next to this file so a value (for example
whether the free Finnhub plan is live) changes without code. The same file carries the host that the package fixes
for the SiomTrading futures stream.

`set_catalog` swaps the catalog (tests point the hosts at local fake servers); nothing reads the environment.
"""
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path

CATALOG_FILE = Path(__file__).with_name("providers.json")
ASSET_CLASSES = ("equity", "crypto", "forex", "future")
# The keys `priority` accepts in connections.json: the asset classes plus the uses that are not an asset class
# (candles of stocks, options, news and company data). The order here is the order of the rows of "Order of use".
USES = ("equity", "bars", "options", "future", "crypto", "forex", "news")
AUTH_KINDS = ("key", "oauth", "gateway", "local")      # gateway: a program on the user's PC (IB's TWS or Gateway), no key in Hokma; local: data already on this PC (NinjaTrader, task 3824)
DATA_STATES = ("live", "delayed")
LOOPBACK_HOSTS = ("127.0.0.1",)               # the only address a gateway provider may have: the program runs on this same machine
GATEWAY_MODES = ("paper", "live")


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    name: str
    asset_classes: tuple[str, ...]
    needs_key: bool
    key_fields: tuple[str, ...]
    enabled_by_default: bool
    data_state: str
    delay_seconds: int | None
    max_symbols: int
    test_symbol: str
    url: str | None = None
    host: str | None = None
    port: int | None = None
    ports: dict = field(default_factory=dict)           # a program on the user's PC listens on one port per mode (IB Gateway: paper and live)
    auth: str = "key"                                  # "key" (a pasted key) or "oauth" (Schwab: keys plus a sign-in)
    stream: dict = field(default_factory=dict)         # the measured values of a streamer session (SPEC-016 2.2, T1)
    role: str | None = None                            # "broker" (Schwab, IB) or "free" (Alpaca): who serves a user's data (SPEC-016 3.6)
    gateway: dict = field(default_factory=dict)        # a gateway provider: where its program is downloaded from, per system (`download`)


@dataclass(frozen=True)
class PollingSpec:
    name: str
    interval_seconds: float
    delay_seconds: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderCatalog:
    providers: dict[str, ProviderSpec]
    default_priority: dict[str, tuple[str, ...]]
    polling: PollingSpec

    def get(self, provider_id: str) -> ProviderSpec | None:
        return self.providers.get(provider_id)

    def uses_of(self, provider_id: str) -> list[str]:
        """The uses (4.4) whose default order lists the provider, in the order of `USES`."""
        return [u for u in USES if provider_id in self.default_priority.get(u, ())]


def parse_catalog(raw: dict) -> ProviderCatalog:
    providers: dict[str, ProviderSpec] = {}
    for provider_id, item in raw["providers"].items():
        state = item["data_state"]
        if state not in DATA_STATES:
            raise ValueError(f"{provider_id}: data_state must be one of {DATA_STATES}")
        classes = tuple(item["asset_classes"])
        if not classes or any(c not in ASSET_CLASSES for c in classes):
            raise ValueError(f"{provider_id}: unknown asset class")
        if item.get("role") not in (None, "broker", "free"):
            raise ValueError(f"{provider_id}: role must be broker or free")
        auth = item.get("auth", "key")
        if auth not in AUTH_KINDS:
            raise ValueError(f"{provider_id}: auth must be one of {AUTH_KINDS}")
        if auth == "gateway":
            ports = item.get("ports") or {}
            if item.get("host") not in LOOPBACK_HOSTS or not all(isinstance(ports.get(m), int) and 0 < ports[m] < 65536 for m in GATEWAY_MODES):
                raise ValueError(f"{provider_id}: a gateway provider needs a loopback host and a port for paper and live")
        providers[provider_id] = ProviderSpec(
            id=provider_id, name=item["name"], asset_classes=classes, needs_key=bool(item["needs_key"]),
            key_fields=tuple(item.get("key_fields", ())), enabled_by_default=bool(item["enabled_by_default"]),
            data_state=state, delay_seconds=item.get("delay_seconds"), max_symbols=int(item["max_symbols"]),
            test_symbol=item["test_symbol"], url=item.get("url"),
            host=item.get("host"), port=item.get("port"), ports=dict(item.get("ports", {})), auth=auth, stream=dict(item.get("stream", {})),
            role=item.get("role"), gateway=dict(item.get("gateway", {})),
        )
    priority: dict[str, tuple[str, ...]] = {}
    for use in USES:
        order = [p for p in raw["default_priority"].get(use, []) if p in providers]
        if use in ASSET_CLASSES:
            # A provider that covers the class but is missing from the default order goes last. The uses that are not
            # an asset class (bars, options, news) list exactly the providers the file names.
            order += [p.id for p in providers.values() if use in p.asset_classes and p.id not in order and p.auth != "local"]   # local data is no row of the owner's order: a desk chooses it
        priority[use] = tuple(order)
    poll = raw["polling"]
    return ProviderCatalog(providers, priority, PollingSpec(
        poll["name"], float(poll["interval_seconds"]), {k: int(v) for k, v in poll["delay_seconds"].items()}))


_lock = threading.Lock()
_catalog: ProviderCatalog | None = None


def get_catalog() -> ProviderCatalog:
    global _catalog
    with _lock:
        if _catalog is None:
            _catalog = parse_catalog(json.loads(CATALOG_FILE.read_text(encoding="utf-8")))
        return _catalog


def set_catalog(catalog: ProviderCatalog | None) -> None:
    global _catalog
    with _lock:
        _catalog = catalog
