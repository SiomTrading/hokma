"""NinjaTrader data in Parquet: what Hokma does with the data messages of the AddOn (SPEC-041 adenda C, nt8-addon/PROTOCOL.md adenda C).

The reading of a block, the check of its sums, the rules for each row and the class of every answer are a copy of the ingest API of the Trading Core
(trading-core-api, tc_core/ingest/blocks, tc_core/ingest/live and tc_core/ingest/rollovers, SPEC-002): the same code the STASynchronizer AddOn talks to,
so the AddOn reads the answers with its BlockResponseClassifier unchanged. The copied parts keep their logic, the names of the canonical fields (hora, precio_ticks...) and the reason
codes of a rejection, which are part of the contract; only their comments are translated. What changes is the destination: QuestDB is replaced by Parquet files in
{hokma_data_dir}/market/{CONTRACT}/ (SPEC-041 C7):

    velas_diario.parquet                      one file per contract
    session=YYYY-MM-DD/velas_minuto.parquet   one folder per CME session (18:00 to 17:00 New York)
    session=YYYY-MM-DD/tick.parquet           tick.part-*.parquet are the live tandas of the open session, folded into tick.parquet when it closes

The store has no pandas and no Parquet engine of its own: every file goes through _lib.py. Nothing here touches a network, an account or a token.
Hokma never deletes these files.

Four answers of the API are kept as they are: 200 STORED (also "duplicate": true for a block that is already saved), 400 invalid_request, 422
checksum_mismatch or invalid_rows, 503 unavailable with retry_after. The API answers 409 live_session_exists when a HISTORICO tick block meets VIVO rows of
the same range; here the two origins live side by side (C7), so that answer does not exist.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
import zlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from hokma.market import instruments
from hokma.market.tz import NEW_YORK

log = logging.getLogger("hokma.nt8")

INDEX_NAME = "nt8-index.json"
SIDECAR_NAME = "nt8-bloques.json"          # the blocks already saved of one contract, next to its files (the index is rebuilt from the folder and from this)
JOURNAL_NAME = ".live-tick.jsonl"          # the live ticks of a contract that are acknowledged and not yet in a Parquet part
INDEX_VERSION = 1
FLUSH_SECONDS = 30.0                       # the open session is written in tandas of at most this long
CLOSE_GRACE_SECONDS = 300.0                # a session is folded into its single file this long after 17:00 New York
EVENTS_KEPT = 50
RETRY_AFTER_S = 2
MAX_RECORDS = 5_000                        # records of one live batch (the API admits 5000; the AddOn sends at most 500)
MAX_ROWS = 2_000_000                       # rows of one block
MAX_DECOMPRESSED = 128 * 1024 * 1024       # bytes of one block once decompressed (gzip bomb)
SEEN_BATCHES = 2_000                       # (stream, batch_id) remembered per AddOn session to spot a batch id that comes back with other content
HOUR_NS = 3_600_000_000_000
SIDES = ("last", "bid", "ask")
_FOLDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$")
_SESSION_DIR = re.compile(r"^session=([0-9]{4}-[0-9]{2}-[0-9]{2})$")
_CONTRACT_NAME = re.compile(r"^([A-Z0-9]{1,6}) ([0-9]{2})-([0-9]{2})$")


# ------------------------------------------------------------------------------------------------------------------ errors and answers


class IngestError(Exception):
    """An answer that is not 200. body() is the flat body of the API: {"error": code, "code": code, "message", "detail"?, "retry_after"?}; the AddOn
    reads "error" as a string (BlockResponseClassifier.ReadCode)."""

    def __init__(self, code: str, message: str, *, status: int, detail: Optional[dict] = None, retry_after: Optional[int] = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.detail = detail or {}
        self.retry_after = retry_after

    def body(self) -> dict:
        out: dict = {"error": self.code, "code": self.code, "message": self.message}
        if self.detail:
            out["detail"] = self.detail
        if self.retry_after is not None:
            out["retry_after"] = self.retry_after
        return out


@dataclass
class Reply:
    """What goes in data_block_ack and data_rollovers_ack: the HTTP status, the body and retry_after (seconds) for 429 and 503."""
    http: int
    body: dict
    retry_after: Optional[int] = None


def bad(field_name: str, reason: str, message: str = "invalid header", **extra: object) -> IngestError:
    detail = {"field": field_name, "reason": reason}
    detail.update(extra)
    return IngestError("invalid_request", message, status=400, detail=detail)


def unavailable(what: str) -> IngestError:
    return IngestError("unavailable", "service unavailable, try again", status=503, detail={"dependency": what}, retry_after=RETRY_AFTER_S)


def invalid_rows_error(block_id: str, by_reason: dict, examples: list, total: int) -> IngestError:
    return IngestError("invalid_rows", "rows rejected; the block is not saved", status=422,
                       detail={"block_id": block_id, "rows_rejected": total, "by_reason": dict(by_reason), "examples": examples[:20]})


class BodyInvalid(Exception):
    """A defect of the body (bad gzip, gzip bomb, too many rows): it ends in 422 invalid_rows."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class ProtocolError(Exception):
    """The message cannot be tied to a stream and a batch: there is no ack to give."""

    def __init__(self, reason: str, field_name: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.field = field_name


class BatchRejected(Exception):
    """A batch that can be identified (stream and batch_id) and cannot be accepted: the answer is an ack with status rejected."""

    def __init__(self, stream_raw: Any, batch_id: int, reason: str, detail: Optional[dict] = None) -> None:
        super().__init__(reason)
        self.stream_raw = stream_raw
        self.batch_id = batch_id
        self.reason = reason
        self.detail = detail or {}


# ------------------------------------------------------------------------------------------------------------------ copy of tc_core/common/checksums.py

_INT_LIMIT = 2 ** 63
_MAX_STREAM_TEXT = 200
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_PROVIDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
_CONTRACT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/+-]{0,63}$")
_INT = re.compile(r"^(0|-?[1-9][0-9]{0,18})$")
_TICK_SIZE = re.compile(r"^(0|[1-9][0-9]{0,9})(\.[0-9]{1,8})?$")
ROOT_RE = re.compile(r"^[A-Z0-9]{1,6}$")
MIN_SESSION_DATE = date(1970, 1, 1)
MAX_SESSION_DATE = date(2200, 12, 31)
MAX_INT = 2**62          # cap of timestamps and sums in headers
DATASETS = ("tick", "velas_minuto", "velas_diario")
ORIGENES = ("HISTORICO", "VIVO")


@dataclass(frozen=True)
class DatasetSpec:
    name: str                       # tabla
    fields: tuple[str, ...]         # columns in the order of the canonical serialization; the first one is the time
    sort_fields: tuple[str, ...]
    sum_price_field: str
    sum_size_field: str
    optional_last: bool = False     # the last field only travels (and is serialized) when it has a value

    def index(self, field_name: str) -> int:
        return self.fields.index(field_name)


TICK = DatasetSpec("tick", ("hora", "precio_ticks", "tamano", "orden_en_hora", "bid_ticks", "ask_ticks", "tamano_bid", "tamano_ask", "agresor"),
                   ("hora", "orden_en_hora"), "precio_ticks", "tamano")
VELAS_MINUTO = DatasetSpec("velas_minuto", ("hora", "apertura_ticks", "maximo_ticks", "minimo_ticks", "cierre_ticks", "volumen"), ("hora",),
                           "cierre_ticks", "volumen")
VELAS_DIARIO = DatasetSpec("velas_diario", ("session", "apertura_ticks", "maximo_ticks", "minimo_ticks", "cierre_ticks", "volumen", "liquidacion_ticks",
                                            "liquidacion_final"), ("session",), "cierre_ticks", "volumen", optional_last=True)
SPECS: dict[str, DatasetSpec] = {d.name: d for d in (TICK, VELAS_MINUTO, VELAS_DIARIO)}


@dataclass(frozen=True)
class Sums:
    row_count: int
    sum_price_ticks: int
    sum_size: int
    min_ts: Optional[int]
    max_ts: Optional[int]
    content_sha256: Optional[str]


Record = tuple  # (time_ns, field2, ...) in the canonical order of DatasetSpec.fields


def _fmt(v: Any) -> str:
    return "" if v is None else str(v)


def canonical_line(rec: Record, optional_last: bool = False) -> str:
    if optional_last and rec and rec[-1] is None:
        rec = rec[:-1]                      # optional field with no value: the row is serialized with one field less
    return ";".join(_fmt(v) for v in rec) + "\n"


def sorted_records(spec: DatasetSpec, records: Iterable[Record]) -> list[Record]:
    idx = [spec.index(f) for f in spec.sort_fields]
    return sorted(records, key=lambda r: tuple(r[i] for i in idx))



def compute_sums(spec: DatasetSpec, records: Iterable[Record]) -> Sums:
    """The checksums of records in memory (sorted as the contract says); the time is the exact nanoseconds."""
    recs = []
    for r in records:
        if len(r) != len(spec.fields):
            raise ValueError(f"record with {len(r)} fields; {spec.name} expects {len(spec.fields)}")
        recs.append(tuple(r))
    recs = sorted_records(spec, recs)
    h = hashlib.sha256()
    pi, si = spec.index(spec.sum_price_field), spec.index(spec.sum_size_field)
    sp = ss = 0
    buf: list[str] = []
    for r in recs:
        buf.append(canonical_line(r, spec.optional_last))
        sp += int(r[pi] or 0)             # a null cierre_ticks (the final settlement row) adds 0
        ss += int(r[si])
        if len(buf) >= 8192:
            h.update("".join(buf).encode("utf-8"))
            buf.clear()
    if buf:
        h.update("".join(buf).encode("utf-8"))
    n = len(recs)
    return Sums(n, sp, ss, recs[0][0] if n else None, recs[-1][0] if n else None, h.hexdigest())


# ------------------------------------------------------------------------------------------------------------------ copy of tc_core/ingest/blocks/wire.py
# (the headers arrive as the dict of BlockPayload.Headers: names with underscore, no "X-" prefix; "side" is new)


def root_of(contract: str) -> str:
    """The root of a contract (R1): the text before the first space. ValueError unless it fits ^[A-Z0-9]{1,6}$."""
    root = (contract or "").split(" ", 1)[0]
    if not ROOT_RE.fullmatch(root):
        raise ValueError("raiz de contrato invalida")
    return root


def folder_of(contract: str) -> str:
    """The folder of a contract: its NinjaTrader name with an underscore instead of the space (ES 03-27 -> ES_03-27). It must be a plain name:
    a contract that would walk out of the folder is refused."""
    name = contract.replace(" ", "_")
    if not _FOLDER.match(name) or ".." in name:
        raise ValueError("contract without a valid folder name")
    return name


@dataclass(frozen=True)
class Target:
    spec: DatasetSpec
    kind: str                      # "tick" (9 fields) | "bar_minute" (6) | "bar_daily" (7, or 8 on the expiry day)
    min_size: int                  # minimum size allowed (real ticks > 0; volume >= 0)
    root: str = ""                 # root of the contract (ES)


_TARGETS: dict[str, tuple[DatasetSpec, str, int]] = {
    "tick": (TICK, "tick", 1),
    "velas_minuto": (VELAS_MINUTO, "bar_minute", 0),
    "velas_diario": (VELAS_DIARIO, "bar_daily", 0),
}


def target_for(dataset: str, root: str) -> Optional[Target]:
    t = _TARGETS.get(dataset)
    if t is None:
        return None
    spec, kind, min_size = t
    return Target(spec, kind, min_size, root)


def compute_block_id(provider: str, contract: str, dataset: str, from_ns: int, to_ns: int, content_sha256: str) -> str:
    text = "|".join((provider, contract, dataset, str(from_ns), str(to_ns), content_sha256.lower()))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PartSums:
    row_count: int
    sum_price_ticks: int
    sum_size: int
    min_ts: Optional[int]
    max_ts: Optional[int]
    content_sha256: str


@dataclass(frozen=True)
class BlockHeaders:
    block_id: str
    provider: str
    contract: str
    dataset: str
    origen: str
    from_ns: int
    to_ns: int
    session_date: Optional[str]
    whole: PartSums
    target: Target
    expiry_date: Optional[str] = None      # expiry_date: date of Instrument.Expiry (only with the eighth field)
    tick_size: Optional[str] = None        # tick_size: size of the tick in price, decimal text (only with the eighth field)
    side: str = "last"                     # last | bid | ask (dataset tick only)


def _field(name: str) -> str:
    return "X-" + name.replace("_", "-")


def _one(h: Mapping[str, Any], name: str, *, required: bool = True) -> Optional[str]:
    val = h.get(name)
    if val is None or val == "":
        if required:
            raise bad(_field(name), "missing")
        return None
    if isinstance(val, (list, tuple, dict, bool)):
        raise bad(_field(name), "duplicated")
    return str(val).strip()


def _int(name: str, raw: str, *, minimum: int = -MAX_INT, maximum: int = MAX_INT) -> int:
    if not _INT.match(raw):
        raise bad(_field(name), "not_an_integer")
    v = int(raw)
    if v < minimum or v > maximum:
        raise bad(_field(name), "out_of_range")
    return v


def _hex(name: str, raw: str) -> str:
    v = raw.lower()
    if not _HEX64.match(v):
        raise bad(_field(name), "not_sha256_hex")
    return v


def _sums(h: Mapping[str, Any]) -> PartSums:
    """The sums of the headers for the whole block."""
    row_count = _int("row_count", _one(h, "row_count") or "", minimum=0)
    price = _int("sum_price_ticks", _one(h, "sum_price_ticks") or "x")
    size = _int("sum_size", _one(h, "sum_size") or "x")
    sha = _hex("content_sha256", _one(h, "content_sha256") or "")
    mn_raw, mx_raw = _one(h, "min_ts", required=False), _one(h, "max_ts", required=False)
    mn = _int("min_ts", mn_raw) if mn_raw not in (None, "") else None
    mx = _int("max_ts", mx_raw) if mx_raw not in (None, "") else None
    if row_count == 0:
        mn = mx = None            # the AddOn sends 0 in empty blocks: it means nothing
    elif (mn is None) != (mx is None) or (mn is not None and mn > mx):
        raise bad("X-min-ts", "inconsistent_ts_range")
    return PartSums(row_count, price, size, mn, mx, sha)


def parse_headers(h: Mapping[str, Any], *, max_rows: int = MAX_ROWS) -> BlockHeaders:
    """The headers of a block (BlockPayload.Headers plus side). Any defect is 400 invalid_request."""
    provider = _one(h, "provider") or ""
    contract = _one(h, "contract") or ""
    dataset = (_one(h, "dataset") or "")
    if dataset in ("minute", "daily"):
        raise bad("X-dataset", "legacy_contract")
    origen = (_one(h, "origin") or "")
    if not _PROVIDER.match(provider):
        raise bad("X-provider", "invalid_format")
    if not _CONTRACT.match(contract):
        raise bad("X-contract", "invalid_format")
    try:
        root = root_of(contract)
        folder_of(contract)
    except ValueError:
        raise bad("X-contract", "invalid_root") from None
    target = target_for(dataset, root)
    if target is None:
        raise bad("X-dataset", "unknown_value")
    if origen not in ORIGENES:
        raise bad("X-origin", "unknown_value")
    side = _one(h, "side", required=False) or "last"
    if side not in SIDES or (dataset != "tick" and side != "last"):
        raise bad("X-side", "unknown_value")
    from_ns = _int("from", _one(h, "from") or "", minimum=1)
    to_ns = _int("to", _one(h, "to") or "", minimum=1)
    if from_ns >= to_ns:
        raise bad("X-from", "from_must_be_less_than_to")
    sd = _one(h, "session_date", required=False)
    if sd:
        if not _DATE.match(sd):
            raise bad("X-session-date", "invalid_format")
        try:         # 2026-13-45, 2026-02-30 y 0000-01-01 no son fechas: 400 antes de tocar disco (bug 945)
            parsed = date(int(sd[0:4]), int(sd[5:7]), int(sd[8:10]))
        except ValueError:
            raise bad("X-session-date", "invalid_date") from None
        if not MIN_SESSION_DATE <= parsed <= MAX_SESSION_DATE:
            raise bad("X-session-date", "out_of_range")
    for name in ("part", "parts_total"):          # a block is one single request; if the AddOn sends them, they are 1
        raw = _one(h, name, required=False)
        if raw not in (None, "") and _int(name, raw) != 1:
            raise bad(_field(name), "multipart_not_supported")
    expiry = _one(h, "expiry_date", required=False) or None
    if expiry is not None:
        if not _DATE.match(expiry):
            raise bad("X-expiry-date", "invalid_format")
        try:
            date(int(expiry[0:4]), int(expiry[5:7]), int(expiry[8:10]))
        except ValueError:
            raise bad("X-expiry-date", "invalid_date") from None
    tick_size = _one(h, "tick_size", required=False) or None
    if tick_size is not None and (not _TICK_SIZE.match(tick_size) or float(tick_size) <= 0):
        raise bad("X-tick-size", "invalid_format")
    whole = _sums(h)
    block_id = _hex("block_id", _one(h, "block_id") or "")
    if whole.row_count > max_rows:
        raise bad("X-row-count", "too_many_rows")
    expected = compute_block_id(provider, contract, dataset, from_ns, to_ns, whole.content_sha256)
    if block_id != expected:
        raise bad("X-block-id", "does_not_match_content")
    return BlockHeaders(block_id, provider, contract, dataset, origen, from_ns, to_ns, sd or None, whole, target, expiry, tick_size, side)


# ------------------------------------------------------------------------------------------------------------------ copy of tc_core/ingest/blocks/validate.py (+ the rows it accepts)

INT64_MAX = 9_223_372_036_854_775_807
INT_MAX = 2_147_483_647             # INT of QuestDB: the minimum (-2147483648) is the null and stays out
MS_NS = 1_000_000
MAX_LINE = 256                      # a valid line is under 150 bytes
MAX_EXAMPLES = 20
EXAMPLE_TEXT = 60

# reason -> kind of finding
FINDING_KIND = {
    "NOT_NUMERIC": "NOT_NUMERIC", "OFF_GRID": "OFF_GRID",
    "DUPLICATE_ROW": "DUPLICATES", "DUPLICATE_KEY": "DUPLICATES",
}
DEFAULT_KIND = "INVALID_ROWS"

DAY_NS = 86_400_000_000_000
_EPOCH = date(1970, 1, 1)
_FINAL_RE = re.compile(r"^(0|[1-9][0-9]{0,9})\.[0-9]{0,8}[1-9]$")


class MissingTickSize(Exception):
    """A block has a final settlement row and the header X-tick-size did not come: the grid cannot be decided."""


REASONS = ("OFF_GRID_NOT_EXPIRY", "EXACT_CLOSE_CONFLICT", "EXACT_ON_GRID", "FIELD_COUNT", "NOT_NUMERIC", "OFF_GRID", "NEGATIVE_VALUE", "NON_POSITIVE_PRICE", "NON_POSITIVE_SIZE",
           "VALUE_TOO_LARGE", "OUT_OF_RANGE", "OUT_OF_ORDER", "DUPLICATE_ROW", "DUPLICATE_KEY", "NOT_MILLISECOND",
           "BAR_INCONSISTENT", "QUOTE_IN_HISTORICAL", "PARTIAL_QUOTE", "INVALID_AGGRESSOR", "AGGRESSOR_MISMATCH",
           "EMPTY_LINE", "BAD_LINE_END", "LINE_TOO_LONG")


@dataclass
class ValidationResult:
    row_count: int = 0
    sum_price_ticks: int = 0
    sum_size: int = 0
    min_ts: Optional[int] = None
    max_ts: Optional[int] = None
    content_sha256: str = ""
    first_key: Optional[tuple] = None      # (time, order) of the first record (to validate the order between parts)
    last_key: Optional[tuple] = None
    errors_by_reason: Counter = field(default_factory=Counter)
    examples: list = field(default_factory=list)   # [{"line": n, "reason": r, "text": "..."}]
    bytes_total: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors_by_reason

    @property
    def error_count(self) -> int:
        return sum(self.errors_by_reason.values())


def _safe_text(line: bytes) -> str:
    t = line[:EXAMPLE_TEXT].decode("ascii", "replace")
    t = "".join(c if 32 <= ord(c) < 127 else "?" for c in t)
    return t + ("..." if len(line) > EXAMPLE_TEXT else "")


def _is_int(f: bytes, max_len: int = 19) -> bool:
    """Strict decimal integer: ASCII digits only, no leading zeros."""
    return f.isdigit() and (f[0] != 48 or len(f) == 1) and len(f) <= max_len


def _is_neg_int(f: bytes) -> bool:
    return f[:1] == b"-" and f[1:].isdigit() and f[1:2] != b"0" and len(f) <= 20


def _classify_bad_int(f: bytes, *, price: bool, max_len: int = 19) -> str:
    """The reason why f is not a strict decimal integer."""
    if not f:
        return "NOT_NUMERIC"
    if price and (b"." in f or b"," in f):
        return "OFF_GRID"
    if f.isdigit() and f[0] != 48 and len(f) > max_len:
        return "VALUE_TOO_LARGE"
    if _is_neg_int(f):
        return "NEGATIVE_VALUE"
    return "NOT_NUMERIC"


class RowValidator:
    """Validates the canonical text of one part. feed takes pieces of any size; finish closes and reports."""

    def __init__(self, kind: str, from_ns: int, to_ns: int, *, min_size: int = 0,
                 allow_negative_price: bool = False, origen: str = "HISTORICO",
                 expiry_date: Optional[str] = None, tick_size: Optional[str] = None) -> None:
        if kind not in ("tick", "bar_minute", "bar_daily"):
            raise ValueError("kind desconocido")
        if origen not in ("HISTORICO", "VIVO"):
            raise ValueError("origen desconocido")
        self.kind = kind
        self.vivo = origen == "VIVO"
        self.from_ns = from_ns
        self.to_ns = to_ns
        self.min_size = min_size
        self.allow_negative_price = allow_negative_price
        self._nfields = {"tick": 9, "bar_minute": 6, "bar_daily": 7}[kind]
        self._tail = b""
        self._line_no = 0
        self._hash = hashlib.sha256()
        self.res = ValidationResult()
        self._prev_key: Optional[tuple] = None
        self._prev_line: Optional[bytes] = None
        self._finished = False
        self._skipping = False
        self.expiry_date = expiry_date
        self.tick_size = tick_size
        self.eight_rows = 0               # 8 field rows seen (final settlement)
        self.daily_rows: list = []        # (ts, o, h, l, cierre|None, vol, liq_ticks|None, liq_final|None), the valid rows
        self.rows: list = []              # valid rows of tick (9 fields, photo and aggressor) and of minute bars (6 fields), to write them

    # ---- API publica -------------------------------------------------------
    def feed(self, data: bytes) -> None:
        if not data:
            return
        self._hash.update(data)
        self.res.bytes_total += len(data)
        if self._skipping:                # rest of a line already reported as too long
            i = data.find(b"\n")
            if i < 0:
                return
            data = data[i + 1:]
            self._skipping = False
        buf = self._tail + data if self._tail else data
        lines = buf.split(b"\n")
        self._tail = lines.pop()          # what follows the last \n (empty if the piece ends in \n)
        if self.kind == "tick":
            self._check_ticks(lines)
        else:
            self._check_bars(lines)
        if len(self._tail) > MAX_LINE:    # a "line" with no end: it is reported once and dropped up to its \n
            self._line_no += 1
            self._error(self._line_no, "LINE_TOO_LONG", self._tail)
            self._tail = b""
            self._skipping = True

    def finish(self) -> ValidationResult:
        if self._finished:
            return self.res
        self._finished = True
        if self._tail:
            self._line_no += 1
            self._error(self._line_no, "BAD_LINE_END", self._tail)   # last line without \n
            self._tail = b""
        self.res.content_sha256 = self._hash.hexdigest()
        return self.res

    # ---- internos ---------------------------------------------------------
    def _error(self, line_no: int, reason: str, line: bytes) -> None:
        self.res.errors_by_reason[reason] += 1
        if len(self.res.examples) < MAX_EXAMPLES:
            self.res.examples.append({"line": line_no, "reason": reason, "text": _safe_text(line)})

    def _count_error(self, line: bytes) -> str:
        if not line:
            return "EMPTY_LINE"
        return "LINE_TOO_LONG" if len(line) > MAX_LINE else "FIELD_COUNT"

    def _num(self, f: bytes, *, price: bool, max_len: int = 10) -> tuple:
        """(value, reason) of an INT field: strict integer, or with a minus sign if it is a price and negatives are admitted."""
        if _is_int(f, max_len) or (price and self.allow_negative_price and _is_neg_int(f)):
            return int(f), None
        return None, _classify_bad_int(f, price=price, max_len=max_len)

    def _quote_reason(self, price: int, e1: bytes, e2: bytes, e3: bytes, e4: bytes, ag: bytes) -> Optional[str]:
        """Reason to reject the Bid/Ask photo and the aggressor of a trade, or None if they are fine."""
        if ag not in (b"", b"C", b"V"):
            return "INVALID_AGGRESSOR"
        given = (e1 != b"") + (e2 != b"") + (e3 != b"") + (e4 != b"")
        if given == 0:
            return None
        if not self.vivo:
            return "QUOTE_IN_HISTORICAL"
        if given != 4:
            return "PARTIAL_QUOTE"
        bid, r1 = self._num(e1, price=True)
        ask, r2 = self._num(e2, price=True)
        tb, r3 = self._num(e3, price=False)
        ta, r4 = self._num(e4, price=False)
        for r in (r1, r2, r3, r4):
            if r is not None:
                return r
        if bid == 0 or ask == 0 or (not self.allow_negative_price and (bid < 0 or ask < 0)):
            return "NON_POSITIVE_PRICE"
        if min(bid, ask) < -INT_MAX or max(bid, ask, tb, ta) > INT_MAX:
            return "VALUE_TOO_LARGE"
        want = b"C" if price >= ask else (b"V" if price <= bid else b"")
        return None if ag == want else "AGGRESSOR_MISMATCH"

    def _check_ticks(self, lines: list) -> None:
        res = self.res
        frm, to = self.from_ns, self.to_ns
        min_size = self.min_size
        allow_neg = self.allow_negative_price
        prev_key, prev_line = self._prev_key, self._prev_line
        n = self._line_no
        rows, sp, ss = res.row_count, res.sum_price_ticks, res.sum_size
        mn, mx = res.min_ts, res.max_ts
        first_key = res.first_key
        for line in lines:
            n += 1
            f = line.split(b";")
            if len(f) != 9:
                self._error(n, self._count_error(line), line)
                continue
            a, b, c, d, e1, e2, e3, e4, ag = f
            # fast path: ASCII digits only, no leading zeros; time up to 19 digits, the rest up to 10
            if (a.isdigit() and (a[0] != 48 or len(a) == 1) and len(a) <= 19 and
                    b.isdigit() and (b[0] != 48 or len(b) == 1) and len(b) <= 10 and
                    c.isdigit() and (c[0] != 48 or len(c) == 1) and len(c) <= 10 and
                    d.isdigit() and (d[0] != 48 or len(d) == 1) and len(d) <= 10):
                ts, price, size, orden = int(a), int(b), int(c), int(d)
            else:
                reason = None
                for name, fld in (("ts", a), ("price", b), ("size", c), ("orden", d)):
                    ml = 19 if name == "ts" else 10
                    if _is_int(fld, ml) or (name == "price" and allow_neg and _is_neg_int(fld)):
                        continue
                    reason = _classify_bad_int(fld, price=(name == "price"), max_len=ml)
                    break
                if reason is not None:
                    self._error(n, reason, line)
                    continue
                ts, price, size, orden = int(a), int(b), int(c), int(d)
            if ts > INT64_MAX or orden > INT_MAX or price > INT_MAX or price < -INT_MAX or size > INT_MAX:
                self._error(n, "VALUE_TOO_LARGE", line)
                continue
            if price == 0 or (price < 0 and not allow_neg):
                self._error(n, "NON_POSITIVE_PRICE", line)
                continue
            if size < min_size:
                self._error(n, "NON_POSITIVE_SIZE", line)
                continue
            if ts % MS_NS:
                self._error(n, "NOT_MILLISECOND", line)
                continue
            if ts < frm or ts >= to:
                self._error(n, "OUT_OF_RANGE", line)
                continue
            if e1 or e2 or e3 or e4 or ag:
                reason = self._quote_reason(price, e1, e2, e3, e4, ag)
                if reason is not None:
                    self._error(n, reason, line)
                    continue
            key = (ts, orden)
            if prev_key is not None and key <= prev_key:
                if key == prev_key:
                    self._error(n, "DUPLICATE_ROW" if line == prev_line else "DUPLICATE_KEY", line)
                else:
                    self._error(n, "OUT_OF_ORDER", line)
                continue
            prev_key, prev_line = key, line
            quote = (int(e1), int(e2), int(e3), int(e4)) if e1 else (None, None, None, None)
            self.rows.append((ts, price, size, orden, *quote, ag.decode("ascii") if ag else None))
            if first_key is None:
                first_key = key
                mn = ts
            mx = ts
            rows += 1
            sp += price
            ss += size
        self._line_no = n
        self._prev_key, self._prev_line = prev_key, prev_line
        res.row_count, res.sum_price_ticks, res.sum_size = rows, sp, ss
        res.min_ts, res.max_ts = mn, mx
        res.first_key = first_key
        res.last_key = prev_key

    def _eight_field(self, f: list) -> tuple:
        """The 8 field row of velas_diario (final settlement). Returns (reason|None, values)."""
        self.eight_rows += 1
        allow_neg = self.allow_negative_price
        vals: list = []
        for idx in (0, 1, 2, 3, 5):
            fld = f[idx]
            is_price = idx in (1, 2, 3)
            if _is_int(fld) or (is_price and allow_neg and _is_neg_int(fld)):
                vals.append(int(fld))
            else:
                return _classify_bad_int(fld, price=is_price), None
        ts, o, h, l, vol = vals
        settle: Optional[int] = None
        if f[6] != b"":
            if _is_int(f[6]) or (allow_neg and _is_neg_int(f[6])):
                settle = int(f[6])
            else:
                return _classify_bad_int(f[6], price=True), None
        # 1) it is the row of the expiry: only one per block, with X-expiry-date and the date of the session
        if self.eight_rows > 1 or self.expiry_date is None:
            return "OFF_GRID_NOT_EXPIRY", None
        day = (_EPOCH + timedelta(days=ts // DAY_NS)).isoformat() if 0 <= ts // DAY_NS < 100_000 else ""
        if day != self.expiry_date:
            return "OFF_GRID_NOT_EXPIRY", None
        # 2) exactly one of close and final settlement has a value
        has_close, has_final = f[4] != b"", f[7] != b""
        if has_close == has_final:
            return "EXACT_CLOSE_CONFLICT", None
        if has_close:
            return "NOT_NUMERIC", None            # 8 fields with the eighth empty: not the canonical form
        # 3) exact format: the shortest decimal that reproduces the double (the same as repr() of Python)
        try:
            text = f[7].decode("ascii")
        except UnicodeDecodeError:
            return "NOT_NUMERIC", None
        if not _FINAL_RE.fullmatch(text):
            return "NOT_NUMERIC", None
        try:
            if repr(float(text)) != text:
                return "NOT_NUMERIC", None
        except ValueError:
            return "NOT_NUMERIC", None
        # 4) really off the grid: if it falls on the grid it goes in cierre_ticks
        if self.tick_size is None:
            raise MissingTickSize()
        try:
            q = Decimal(text) / Decimal(self.tick_size)
        except (InvalidOperation, ZeroDivisionError):
            return "NOT_NUMERIC", None
        if q == q.to_integral_value():
            return "EXACT_ON_GRID", None
        # 5) the rest of the bar is whole ticks and consistent
        prices = (o, h, l) if settle is None else (o, h, l, settle)
        if ts > INT64_MAX or vol > INT64_MAX or any(p > INT_MAX or p < -INT_MAX for p in prices):
            return "VALUE_TOO_LARGE", None
        if any(p == 0 or (p < 0 and not allow_neg) for p in prices):
            return "NON_POSITIVE_PRICE", None
        if vol < self.min_size:
            return "NON_POSITIVE_SIZE", None
        if ts % MS_NS:
            return "NOT_MILLISECOND", None
        if ts < self.from_ns or ts >= self.to_ns:
            return "OUT_OF_RANGE", None
        if h < o or l > o or l > h:
            return "BAR_INCONSISTENT", None
        return None, (ts, o, h, l, None, vol, settle, float(text))

    def _check_bars(self, lines: list) -> None:
        res = self.res
        frm, to = self.from_ns, self.to_ns
        daily = self.kind == "bar_daily"
        nf = self._nfields
        allow_neg = self.allow_negative_price
        prev_key, prev_line = self._prev_key, self._prev_line
        n = self._line_no
        for line in lines:
            n += 1
            f = line.split(b";")
            eight = daily and len(f) == 8
            if len(f) != nf and not eight:
                self._error(n, self._count_error(line), line)
                continue
            vals: list = []
            reason = None
            row = None
            c = None
            if eight:
                reason, row = self._eight_field(f)
                if reason is None:
                    ts, o, h, l, c, vol = row[:6]
                    key = (ts,)
                    if prev_key is not None and key <= prev_key:
                        if key == prev_key:
                            reason = "DUPLICATE_ROW" if line == prev_line else "DUPLICATE_KEY"
                        else:
                            reason = "OUT_OF_ORDER"
                if reason is not None:
                    self._error(n, reason, line)
                    continue
            else:
                for idx, fld in enumerate(f):
                    if daily and idx == 6 and fld == b"":
                        vals.append(None)           # liquidacion ausente
                        continue
                    is_price = 1 <= idx <= 4 or (daily and idx == 6)
                    if _is_int(fld) or (is_price and allow_neg and _is_neg_int(fld)):
                        vals.append(int(fld))
                    else:
                        reason = _classify_bad_int(fld, price=is_price)
                        break
                key = None
                if reason is None:
                    ts, o, h, l, c, vol = vals[:6]
                    settle = vals[6] if daily else None
                    prices = (o, h, l, c) if settle is None else (o, h, l, c, settle)
                    if ts > INT64_MAX or vol > INT64_MAX or any(p > INT_MAX or p < -INT_MAX for p in prices):
                        reason = "VALUE_TOO_LARGE"
                    elif any(p == 0 or (p < 0 and not allow_neg) for p in prices):
                        reason = "NON_POSITIVE_PRICE"
                    elif vol < self.min_size:
                        reason = "NON_POSITIVE_SIZE"
                    elif ts % MS_NS:
                        reason = "NOT_MILLISECOND"
                    elif ts < frm or ts >= to:
                        reason = "OUT_OF_RANGE"
                    elif h < max(o, c) or l > min(o, c) or l > h:
                        reason = "BAR_INCONSISTENT"
                    else:
                        key = (ts,)
                        if prev_key is not None and key <= prev_key:
                            if key == prev_key:
                                reason = "DUPLICATE_ROW" if line == prev_line else "DUPLICATE_KEY"
                            else:
                                reason = "OUT_OF_ORDER"
                if reason is not None:
                    self._error(n, reason, line)
                    continue
                if daily:
                    row = (ts, o, h, l, c, vol, vals[6], None)
            prev_key, prev_line = key, line
            if daily and row is not None:
                self.daily_rows.append(row)
            elif not daily:
                self.rows.append((ts, o, h, l, c, vol))
            if res.first_key is None:
                res.first_key = (ts, 0)
                res.min_ts = ts
            res.max_ts = ts
            res.row_count += 1
            res.sum_price_ticks += c or 0            # the final settlement row adds 0
            res.sum_size += vol
        self._line_no = n
        self._prev_key, self._prev_line = prev_key, prev_line
        res.last_key = (prev_key[0], 0) if prev_key else None


# ------------------------------------------------------------------------------------------------------------------ copy of tc_core/ingest/live/protocol.py (the lot and the notice)

def is_int(v: Any) -> bool:
    return type(v) is int and -_INT_LIMIT < v < _INT_LIMIT       # excluye bool y float


def parse_stream(raw: Any) -> StreamId:
    """provider|contract|dataset[|LAST] or an object with those keys. Raises ProtocolError."""
    side = ""
    if isinstance(raw, str):
        if len(raw) > _MAX_STREAM_TEXT:
            raise ProtocolError("stream_too_long", "stream")
        parts = raw.split("|")
        if len(parts) == 3:
            provider, contract, dataset = parts
        elif len(parts) == 4:
            provider, contract, dataset, side = parts
        else:
            raise ProtocolError("stream_format", "stream")
    elif isinstance(raw, dict):
        provider, contract, dataset = raw.get("provider"), raw.get("contract"), raw.get("dataset")
        side = raw.get("side") or ""
        if not all(isinstance(x, str) for x in (provider, contract, dataset, side)):
            raise ProtocolError("stream_format", "stream")
    else:
        raise ProtocolError("stream_format", "stream")
    if side.upper() not in ("", "LAST"):
        raise ProtocolError("side_not_supported", "stream")
    if not _PROVIDER.match(provider):
        raise ProtocolError("invalid_provider", "stream")
    if not _CONTRACT.match(contract):
        raise ProtocolError("invalid_contract", "stream")
    try:
        root_of(contract)
    except ValueError:
        raise ProtocolError("invalid_root", "stream") from None
    if dataset not in DATASETS:
        raise ProtocolError("unknown_dataset", "stream")
    return StreamId(provider, contract, dataset)


@dataclass
class Batch:
    stream_raw: Any                # as it came, to give it back in the ack
    stream: "StreamId"
    batch_id: int
    session_date: Optional[str]
    rows: list                     # registros canonicos (tuplas de DatasetSpec.fields), ordenados por clave
    sums: Sums                     # calculadas sobre rows
    declared_rows: int
    declared_sha: str


@dataclass(frozen=True)
class StreamId:
    provider: str
    contract: str
    dataset: str


def _tick_record(rec: Any) -> Record:
    if not isinstance(rec, list) or len(rec) not in (4, 9):
        raise ValueError("tick_fields")
    ts, price, size, order = rec[0], rec[1], rec[2], rec[3]
    photo = list(rec[4:8]) if len(rec) == 9 else [None] * 4
    agr = rec[8] if len(rec) == 9 else None
    if not all(is_int(v) for v in (ts, price, size, order)):
        raise ValueError("tick_types")
    if not all(v is None or is_int(v) for v in photo):
        raise ValueError("tick_photo_types")
    if agr is not None and agr not in ("C", "V"):
        raise ValueError("tick_aggressor")
    return (ts, price, size, order, *photo, agr)


def _bar_record(rec: Any, daily: bool) -> Record:
    ok_len = (6, 7) if daily else (6,)
    if not isinstance(rec, list) or len(rec) not in ok_len:
        raise ValueError("bar_fields")
    core = rec[:6]
    if not all(is_int(v) for v in core):
        raise ValueError("bar_types")
    if daily:
        liq = rec[6] if len(rec) == 7 else None
        if liq is not None and not is_int(liq):
            raise ValueError("bar_types")
        return (*core, liq, None)          # the eighth field (liquidacion_final) does not travel live
    return tuple(core)


def parse_batch(msg: dict) -> Batch:
    """Reads and sorts a batch. ProtocolError if it is not known which stream and batch it is; BatchRejected if it is known."""
    stream_raw, batch_id = msg.get("stream"), msg.get("batch_id")
    if not isinstance(stream_raw, (str, dict)) or not is_int(batch_id) or batch_id < 0:
        raise ProtocolError("batch_unidentified", "batch_id")
    try:
        stream = parse_stream(stream_raw)
    except ProtocolError as e:
        raise BatchRejected(stream_raw, batch_id, e.reason) from None
    spec = SPECS[stream.dataset]

    def rej(reason: str, **detail: Any) -> BatchRejected:
        return BatchRejected(stream_raw, batch_id, reason, detail)

    sd = msg.get("session_date")
    if sd is not None and (not isinstance(sd, str) or not _DATE.match(sd)):
        raise rej("invalid_session_date")
    if sd is not None:
        try:
            date(int(sd[0:4]), int(sd[5:7]), int(sd[8:10]))
        except ValueError:
            raise rej("invalid_session_date") from None
    records = msg.get("records")
    if not isinstance(records, list):
        raise rej("records_not_a_list")
    if not records:
        raise rej("empty_batch")
    if len(records) > MAX_RECORDS:
        raise rej("too_many_records", max=MAX_RECORDS)
    declared = msg.get("row_count")
    if not is_int(declared) or declared != len(records):
        raise rej("row_count_mismatch", declared=declared if is_int(declared) else None, received=len(records))
    sha = msg.get("content_sha256")
    if not isinstance(sha, str) or not _HEX64.match(sha.lower()):
        raise rej("invalid_content_sha256")
    rows: list = []
    try:
        for rec in records:
            if stream.dataset == "tick":
                rows.append(_tick_record(rec))
            else:
                rows.append(_bar_record(rec, stream.dataset == "velas_diario"))
    except ValueError as e:
        raise rej(str(e)) from None
    rows = sorted_records(spec, rows)
    # Hash over the EXACT ns received (not cut to microseconds): what the AddOn computed.
    sums = compute_sums(spec, rows)
    return Batch(stream_raw, stream, batch_id, sd, rows, sums, len(records), sha.lower())


# ---- notices of the AddOn (alerts: CLOCK_NOT_SYNCED, LIVE_STOPPED, FLAPPING...) -----------------------------------------------------
_KIND = re.compile(r"^[A-Z][A-Z0-9_]{0,31}$")
_AT = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,3})?Z$")


@dataclass
class Event:
    stream_raw: Any
    batch_id: int
    kind: str
    at: str
    detail: str
    needs_decision: bool
    warnings_24h: int
    blocked_until: Optional[str]


def parse_event(msg: dict) -> Event:
    """An event of the AddOn: {stream, batch_id, kind, at, detail, needs_decision, warnings_24h, blocked_until?}.
    ProtocolError if it is not known which event it is; BatchRejected (answered with ack rejected) if it is known."""
    stream_raw, batch_id = msg.get("stream"), msg.get("batch_id")
    if not isinstance(stream_raw, str) or len(stream_raw) > _MAX_STREAM_TEXT or not is_int(batch_id) or batch_id < 0:
        raise ProtocolError("event_unidentified", "batch_id")

    def rej(reason: str) -> BatchRejected:
        return BatchRejected(stream_raw, batch_id, reason)

    kind, at = msg.get("kind"), msg.get("at")
    if not isinstance(kind, str) or not _KIND.match(kind):
        raise rej("invalid_kind")
    if not isinstance(at, str) or not _AT.match(at):
        raise rej("invalid_at")
    detail = msg.get("detail", "")
    if not isinstance(detail, str):
        raise rej("invalid_detail")
    nd = msg.get("needs_decision", False)
    if not isinstance(nd, bool):
        raise rej("invalid_needs_decision")
    w = msg.get("warnings_24h", 0)
    if not is_int(w) or not 0 <= w <= 1_000_000:
        raise rej("invalid_warnings_24h")
    bu = msg.get("blocked_until")
    if bu is not None and (not isinstance(bu, str) or not _AT.match(bu)):
        raise rej("invalid_blocked_until")
    return Event(stream_raw, batch_id, kind, at, detail[:200], nd, w, bu)


# ------------------------------------------------------------------------------------------------------------------ copy of tc_core/ingest/rollovers/validate.py

RULE = "NINJATRADER"
MIN_YEAR, MAX_YEAR = 1900, 2100

_UTC_TS = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?(Z|\+00:00)$")
_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_DATE_PARTS = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def fail(field_name: str, reason: str) -> IngestError:
    return bad(field_name, reason, "invalid request")


@dataclass(frozen=True)
class RolloverItem:
    contrato: str
    mes_contrato: str            # AAAA-MM
    fecha_cambio: date
    contrato_saliente: Optional[str]


@dataclass(frozen=True)
class RolloverRequest:
    proveedor: str
    raiz: str
    leido_utc: datetime
    version_cliente: str
    contratos: tuple[RolloverItem, ...]


def _parse_utc(raw: Any) -> datetime:
    m = _UTC_TS.match(raw) if isinstance(raw, str) else None
    if not m:
        raise fail("leido_utc", "invalid_format")
    y, mo, d, h, mi, s = (int(m.group(i)) for i in range(1, 7))
    try:
        return datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc)
    except ValueError:
        raise fail("leido_utc", "invalid_format") from None


def _contract_ok(value: Any, raiz: str) -> bool:
    return (isinstance(value, str) and _CONTRACT.match(value) is not None
            and value.startswith(raiz + " ") and len(value) > len(raiz) + 1 and value[len(raiz) + 1] != " ")


def _parse_date(raw: Any, field: str) -> date:
    m = _DATE_PARTS.match(raw) if isinstance(raw, str) else None
    if not m:
        raise fail(field, "invalid_date")
    y = int(m.group(1))
    try:
        d = date(y, int(m.group(2)), int(m.group(3)))
    except ValueError:
        raise fail(field, "invalid_date") from None
    if not MIN_YEAR <= y <= MAX_YEAR:
        raise fail(field, "invalid_date")
    return d


def parse_request(body: Any, *, max_contracts: int) -> RolloverRequest:
    if not isinstance(body, dict):
        raise fail("body", "invalid_format")
    proveedor = body.get("proveedor")
    if not isinstance(proveedor, str) or not _PROVIDER.match(proveedor):
        raise fail("proveedor", "invalid_format")
    raiz = body.get("raiz")
    if not isinstance(raiz, str) or not ROOT_RE.fullmatch(raiz):
        raise fail("raiz", "invalid_root")
    if body.get("regla") != RULE:
        raise fail("regla", "invalid_rule")
    leido = _parse_utc(body.get("leido_utc"))
    version = body.get("version_cliente")
    version = version[:32] if isinstance(version, str) else ""
    items = body.get("contratos")
    if not isinstance(items, list) or not 1 <= len(items) <= max_contracts:
        raise fail("contratos", "invalid_count")

    out: list[RolloverItem] = []
    seen: set[str] = set()
    seen_prev: set[str] = set()
    for i, it in enumerate(items):
        p = f"contratos[{i}]"
        if not isinstance(it, dict):
            raise fail(p, "invalid_format")
        contrato = it.get("contrato")
        if not _contract_ok(contrato, raiz):
            raise fail(p + ".contrato", "invalid_contract")
        if contrato in seen:
            raise fail(p + ".contrato", "duplicate_contract")
        seen.add(contrato)
        mes = it.get("mes_contrato")
        mm = _MONTH.match(mes) if isinstance(mes, str) else None
        if not mm or not MIN_YEAR <= int(mm.group(1)) <= MAX_YEAR:
            raise fail(p + ".mes_contrato", "invalid_format")
        fecha = _parse_date(it.get("fecha_cambio"), p + ".fecha_cambio")
        prev = it.get("contrato_saliente")
        if prev is None:
            if i != 0:
                raise fail(p + ".contrato_saliente", "invalid_previous")
        else:
            if not _contract_ok(prev, raiz) or prev == contrato or prev in seen_prev:
                raise fail(p + ".contrato_saliente", "invalid_previous")
            seen_prev.add(prev)
        if out:
            if mes < out[-1].mes_contrato:
                raise fail(p + ".mes_contrato", "out_of_order")
            if fecha <= out[-1].fecha_cambio:
                raise fail(p + ".fecha_cambio", "out_of_order")
        out.append(RolloverItem(contrato, mes, fecha, prev))
    return RolloverRequest(proveedor, raiz, leido, version, tuple(out))


def parse_rollovers(body: Any, *, max_contracts: int = 500) -> RolloverRequest:
    """The body of data_rollovers. It is the one of POST /v1/ingest/rollovers (proveedor, raiz, regla, leido_utc, version_cliente, contratos); the English
    names of PROTOCOL.md (provider, root, read_utc, client_version, rows with contract, date, previous) are read too and mean the same."""
    if isinstance(body, dict) and "rows" in body and "contratos" not in body:
        rows = body.get("rows")
        body = {"proveedor": body.get("provider"), "raiz": body.get("root"), "regla": body.get("rule", RULE), "leido_utc": body.get("read_utc"),
                "version_cliente": body.get("client_version"),
                "contratos": [{"contrato": r.get("contract"), "mes_contrato": r.get("month") or _month_of(r.get("contract")), "fecha_cambio": r.get("date"),
                               "contrato_saliente": r.get("previous")} if isinstance(r, dict) else r for r in rows] if isinstance(rows, list) else rows}
    return parse_request(body, max_contracts=max_contracts)


def _month_of(contract: Any) -> Optional[str]:
    """ES 03-27 is the March 2027 contract: AAAA-MM."""
    match = _CONTRACT_NAME.match(contract) if isinstance(contract, str) else None
    return f"20{match.group(3)}-{match.group(2)}" if match else None


# ------------------------------------------------------------------------------------------------------------------ rows to Parquet columns


_SESSION_CACHE: dict[int, str] = {}


def session_date_of(ts_ns: int) -> str:
    """The CME session of an instant: it starts at 18:00 New York of the day before and ends at 17:00. A New York offset is a whole number of hours, so
    the answer is the same for every instant of one UTC hour and is cached by hour."""
    bucket = ts_ns // HOUR_NS
    day = _SESSION_CACHE.get(bucket)
    if day is None:
        local = datetime.fromtimestamp(bucket * 3600, tz=timezone.utc).astimezone(NEW_YORK)
        day = (local.date() + timedelta(days=1 if local.hour >= 18 else 0)).isoformat()
        if len(_SESSION_CACHE) > 100_000:
            _SESSION_CACHE.clear()
        _SESSION_CACHE[bucket] = day
    return day


def session_close_epoch(day: str) -> float:
    """17:00 New York of a session date, in epoch seconds."""
    return datetime(int(day[0:4]), int(day[5:7]), int(day[8:10]), 17, tzinfo=NEW_YORK).timestamp()


class Prices:
    """price_ticks to the exact decimal of the grid (ticks times the tick size), as a float: 0.1 * 7 is 0.7 here, not 0.7000000000000001."""

    def __init__(self, tick: Decimal) -> None:
        self.tick = tick
        self._cache: dict[int, float] = {}

    def __call__(self, ticks: Optional[int]) -> Optional[float]:
        if ticks is None:
            return None
        value = self._cache.get(ticks)
        if value is None:
            if len(self._cache) > 200_000:
                self._cache.clear()
            value = self._cache[ticks] = float(Decimal(ticks) * self.tick)
        return value


def tick_size_for(root: str, declared: Optional[str]) -> Decimal:
    """The tick size of a root: the one the block declares (final settlement), else the table of Hokma (market/instruments.json). Never invented: a root
    that is in neither is refused, because its prices cannot be written as decimals."""
    if declared:
        return Decimal(declared)
    known = instruments.tick_size(root + "=F", "future")
    if known is None:
        raise IngestError("invalid_rows", "rows rejected; the block is not saved", status=422,
                          detail={"by_reason": {"UNKNOWN_TICK_SIZE": 1}, "rows_rejected": 1, "examples": [{"line": 0, "reason": "UNKNOWN_TICK_SIZE", "text": root}]})
    return Decimal(str(known))


def tick_rows(rows: list, side: str, origen: str, price: Prices) -> list[tuple]:
    """Rows of the tick table. side last: the trade, with the Bid/Ask photo and the aggressor when the live feed has them. bid and ask: the quote
    history of a HISTORICO block (price and size of the quote, no photo)."""
    out = []
    for ts, p, size, seq, bid, ask, bid_size, ask_size, agressor in rows:
        if side == "last":
            out.append((ts, seq, "last", price(p), size, agressor, price(bid), price(ask), bid_size, ask_size, origen))
        else:
            out.append((ts, seq, side, price(p), size, agressor, None, None, None, None, origen))
    return out


def bar_rows(rows: list, origen: str, price: Prices) -> list[tuple]:
    """Rows of the bar tables. A 6 field row is a bar; the daily bar can carry the settlement (7th) and the final price of the expiry day (8th)."""
    out = []
    for row in rows:
        ts, o, h, l, c, vol = row[:6]
        settle = row[6] if len(row) > 6 else None
        final = row[7] if len(row) > 7 else None
        out.append((ts, price(o), price(h), price(l), price(c), vol, price(settle), final, origen))
    return out


def stored_body(block_id: str, rows: int, sha: Optional[str], sum_price: Optional[int], sum_size: Optional[int], min_ts: Optional[int], max_ts: Optional[int],
                duplicate: bool = False) -> dict:
    body: dict[str, Any] = {"status": "STORED", "block_id": block_id, "rows": rows, "row_count": rows, "content_sha256": sha,
                            "sum_price_ticks": sum_price, "sum_size": sum_size}
    if min_ts is not None and max_ts is not None:
        body["min_ts"], body["max_ts"] = min_ts, max_ts
    if duplicate:
        body["duplicate"] = True
    return body


def ack_body(stream_raw: Any, batch_id: int, status: str, *, rows: Optional[int] = None, reason: Optional[str] = None, detail: Optional[dict] = None) -> dict:
    """The body of data_batch_ack: ok, duplicate or rejected (ack_msg of the API)."""
    if status not in ("ok", "duplicate", "rejected"):
        raise ValueError("status de ack desconocido")
    body: dict = {"type": "ack", "stream": stream_raw, "batch_id": batch_id, "status": status}
    if rows is not None:
        body["rows"] = rows
    if reason:
        body["reason"] = reason
    if detail:
        body["detail"] = detail
    return body


def decompress(comp: bytes) -> bytes:
    """Only gzip (header and CRC), with a cap of bytes (gzip bomb) and of rows."""
    d = zlib.decompressobj(wbits=31)
    out = bytearray()
    pending = bytes(comp)
    try:
        while not d.eof:
            chunk = d.decompress(pending, 1 << 20)
            pending = d.unconsumed_tail
            out += chunk
            if len(out) > MAX_DECOMPRESSED:
                raise BodyInvalid("BODY_TOO_LARGE", "decompressed size is over the cap")
            if not chunk and not pending:
                break
        if not d.eof:
            raise BodyInvalid("GZIP_INVALID", "truncated gzip")
        if d.unused_data or pending:
            raise BodyInvalid("GZIP_INVALID", "data after the end of the gzip")
    except zlib.error:
        raise BodyInvalid("GZIP_INVALID", "invalid gzip body") from None
    if out.count(b"\n") > MAX_ROWS:
        raise BodyInvalid("TOO_MANY_ROWS", "more rows than a block admits")
    return bytes(out)


def validate_body(h: BlockHeaders, data: bytes) -> RowValidator:
    """Validates the canonical text of a block row by row. Returns the finished validator (its rows are the accepted ones) or raises 422 invalid_rows."""
    t = h.target
    v = RowValidator(t.kind, h.from_ns, h.to_ns, min_size=t.min_size, origen=h.origen, expiry_date=h.expiry_date, tick_size=h.tick_size)
    try:
        for start in range(0, len(data), 1 << 20):
            v.feed(data[start:start + (1 << 20)])
        res = v.finish()
    except MissingTickSize:
        raise bad("X-tick-size", "missing_for_expiry_row") from None
    if not res.ok:
        raise invalid_rows_error(h.block_id, dict(res.errors_by_reason), res.examples, res.error_count)
    return v


def check_sums(h: BlockHeaders, res: ValidationResult) -> None:
    """Recalculated sums against the declared ones. Any difference is 422 checksum_mismatch and nothing is written."""
    exp = h.whole
    diff = {}
    if res.row_count != exp.row_count:
        diff["row_count"] = {"declared": exp.row_count, "computed": res.row_count}
    if res.sum_price_ticks != exp.sum_price_ticks:
        diff["sum_price_ticks"] = {"declared": exp.sum_price_ticks, "computed": res.sum_price_ticks}
    if res.sum_size != exp.sum_size:
        diff["sum_size"] = {"declared": exp.sum_size, "computed": res.sum_size}
    if exp.row_count and exp.min_ts is not None and (res.min_ts, res.max_ts) != (exp.min_ts, exp.max_ts):
        diff["ts_range"] = {"declared": [exp.min_ts, exp.max_ts], "computed": [res.min_ts, res.max_ts]}
    sha = res.content_sha256 if res.row_count else hashlib.sha256(b"").hexdigest()
    if sha != exp.content_sha256:
        diff["content_sha256"] = {"declared": exp.content_sha256, "computed": sha}
    if diff:
        raise IngestError("checksum_mismatch", "what was received does not match what was declared", status=422, detail={"block_id": h.block_id, "scope": "block", "fields": diff})


def _lib():
    """The Parquet side, imported on first use: a machine without the wheel answers "unavailable" and the rest of Hokma starts."""
    from hokma.market import _lib as lib

    return lib


def _iso(ns: Optional[int]) -> Optional[str]:
    return None if ns is None else datetime.fromtimestamp(ns // 1_000_000_000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def _day_of_ns(ns: int) -> str:
    return (date(1970, 1, 1) + timedelta(days=ns // 86_400_000_000_000)).isoformat()


# ------------------------------------------------------------------------------------------------------------------ the store


class Nt8Store:
    """The Parquet files and the index. Every method that takes a message is blocking (it reads, checks, writes): the bridge calls it from its own threads, never
    from the loop that serves orders. One lock per contract folder; the index and the small state have their own lock and are never held while a file is read or
    written, so GET /api/nt8/data answers while a big block is being written."""

    def __init__(self, base: Path, *, clock: Callable[[], float] = time.time, flush_s: float = FLUSH_SECONDS, close_grace_s: float = CLOSE_GRACE_SECONDS,
                 autoflush: bool = True, events_kept: int = EVENTS_KEPT) -> None:
        self.base = Path(base)
        self._clock = clock
        self.flush_s, self.close_grace_s, self.events_kept = flush_s, close_grace_s, events_kept
        self.autoflush = autoflush
        self._idx = threading.RLock()
        self._guard = threading.Lock()
        self._folders: dict[str, threading.RLock] = {}
        self._loaded = False
        self._index: dict[str, Any] = {}
        self._blocks: dict[str, list[dict]] = {}
        self._dirty = False
        self._pending: dict[str, float] = {}                       # folder -> when its first unflushed tick was acknowledged
        self._with_parts: set[tuple[str, str]] = set()             # (folder, session) with live tick parts not yet folded
        self._seen: dict[tuple[str, int], str] = {}                # (stream, batch_id) -> content_sha256 of this AddOn session
        self._parts_n = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---- loading and the index ----

    def _folder_lock(self, folder: str) -> threading.RLock:
        with self._guard:
            return self._folders.setdefault(folder, threading.RLock())

    def _ensure(self) -> None:
        if self._loaded:
            return
        with self._idx:
            if self._loaded:
                return
            self._load()
            self._loaded = True

    def _new_index(self) -> dict[str, Any]:
        return {"version": INDEX_VERSION, "contracts": {}, "rollovers": {}, "live": {"assets": [], "last_tick_ns": None}, "events": {"last": None, "recent": []}}

    def _load(self) -> None:
        index = None
        try:
            index = json.loads((self.base / INDEX_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            index = None
        fresh = self._new_index()
        if not isinstance(index, dict) or index.get("version") != INDEX_VERSION or not isinstance(index.get("contracts"), dict):
            index = fresh
            self._dirty = True                                      # missing or unreadable: it is rebuilt from the folder below
        for key, default in fresh.items():
            if not isinstance(index.get(key), type(default)):
                index[key] = default
        self._index = index
        if not self.base.is_dir():
            return
        try:
            self._recover_journals()
        except Exception as error:                                  # noqa: BLE001  (the journal stays on disk for the next start)
            log.warning("the live ticks that were waiting could not be written at start: %s", type(error).__name__)
        self._reconcile()

    def _reconcile(self) -> None:
        """The index agrees with the folder or it is rebuilt from it: a contract that is not in the index, or whose sessions, files or size differ, is read again."""
        found = sorted(d.name for d in self.base.iterdir() if d.is_dir() and not d.name.startswith(".") and _FOLDER.match(d.name))
        contracts = self._index["contracts"]
        for name in [n for n in contracts if n not in found]:
            del contracts[name]
            self._dirty = True
        for name in found:
            scan = self._scan(name)
            entry = contracts.get(name)
            if entry is None or not self._same(entry, scan):
                try:
                    contracts[name] = self._rebuild(name)
                except Exception as error:                          # noqa: BLE001
                    log.warning("the index of a contract could not be rebuilt: %s", type(error).__name__)
                    continue
                self._dirty = True
            for session in scan["parts"]:
                self._mark_parts(name, session, True)
        if self._dirty:
            self._save_index()

    @staticmethod
    def _same(entry: dict, scan: dict) -> bool:
        sessions = entry.get("sessions", {})
        return (sessions.get("tick", []) == scan["sessions"]["tick"] and sessions.get("velas_minuto", []) == scan["sessions"]["velas_minuto"]
                and bool(entry.get("daily")) == scan["daily"] and entry.get("bytes") == scan["bytes"])

    def _scan(self, folder: str) -> dict[str, Any]:
        """Names and sizes only: sessions by table, whether there is a daily file, total bytes and the sessions that still have live parts."""
        root = self.base / folder
        sessions: dict[str, list[str]] = {"tick": [], "velas_minuto": []}
        parts: list[str] = []
        total = 0
        daily = False
        for item in root.iterdir():
            if item.is_file() and item.name == "velas_diario.parquet":
                daily = True
                total += item.stat().st_size
            elif item.is_dir():
                match = _SESSION_DIR.match(item.name)
                if not match:
                    continue
                for f in item.iterdir():
                    if not f.name.endswith(".parquet"):
                        continue
                    total += f.stat().st_size
                    if f.name == "velas_minuto.parquet":
                        sessions["velas_minuto"].append(match.group(1))
                    elif f.name == "tick.parquet" or f.name.startswith("tick.part-"):
                        if match.group(1) not in sessions["tick"]:
                            sessions["tick"].append(match.group(1))
                        if f.name != "tick.parquet" and match.group(1) not in parts:
                            parts.append(match.group(1))
        for names in sessions.values():
            names.sort()
        return {"sessions": sessions, "daily": daily, "bytes": total, "parts": parts}

    def _rebuild(self, folder: str) -> dict[str, Any]:
        """The entry of a contract read from its files (time span of every file) and from its sidecar of blocks."""
        lib = _lib()
        root = self.base / folder
        entry = self._empty_entry(folder.replace("_", " ", 1), None)
        sidecar = self._read_sidecar(folder)
        if sidecar:
            entry["contract"] = sidecar.get("contract") or entry["contract"]
            entry["root"] = root_of(entry["contract"]) if _safe_root(entry["contract"]) else entry["root"]
        first: dict[str, int] = {}
        last: dict[str, int] = {}

        def note(table: str, stats: Any) -> None:
            if stats.min_ts is not None:
                first[table] = min(first.get(table, stats.min_ts), stats.min_ts)
                last[table] = max(last.get(table, stats.max_ts), stats.max_ts)

        daily = root / "velas_diario.parquet"
        if daily.is_file():
            stats = lib.stats_of(daily)
            entry["daily"] = {"from": _day_of_ns(stats.min_ts) if stats.rows else None, "to": _day_of_ns(stats.max_ts) if stats.rows else None, "rows": stats.rows}
            note("velas_diario", stats)
        for item in sorted(root.iterdir()):
            match = _SESSION_DIR.match(item.name) if item.is_dir() else None
            if not match:
                continue
            for f in sorted(item.iterdir()):
                if f.name == "velas_minuto.parquet":
                    table = "velas_minuto"
                elif f.name == "tick.parquet" or (f.name.startswith("tick.part-") and f.name.endswith(".parquet")):
                    table = "tick"
                else:
                    continue
                entry["sessions"][table] = sorted(set(entry["sessions"][table]) | {match.group(1)})
                note(table, lib.stats_of(f))
        entry["first_ts"], entry["last_ts"] = first, last
        entry["bytes"] = self._scan(folder)["bytes"]
        self._refresh_rollover(entry)
        return entry

    @staticmethod
    def _empty_entry(contract: str, root: Optional[str]) -> dict[str, Any]:
        return {"contract": contract, "root": root or (root_of(contract) if _safe_root(contract) else contract.split(" ", 1)[0]), "rollover": None,
                "sessions": {"velas_minuto": [], "tick": []}, "daily": None, "first_ts": {}, "last_ts": {}, "bytes": 0}

    def _entry(self, folder: str, contract: str) -> dict[str, Any]:
        with self._idx:
            entry = self._index["contracts"].get(folder)
            if entry is None:
                entry = self._index["contracts"][folder] = self._empty_entry(contract, None)
                self._refresh_rollover(entry)
            return entry

    def _refresh_rollover(self, entry: dict) -> None:
        table = self._index.get("rollovers", {}).get(entry["root"])
        row = (table or {}).get("rows", {}).get(entry["contract"])
        entry["rollover"] = {"date": row["date"], "previous": row["previous"]} if row else None

    def _save_index(self) -> None:
        with self._idx:
            _atomic_json(self.base / INDEX_NAME, self._index)
            self._dirty = False

    def _save_if_dirty(self) -> None:
        with self._idx:
            if self._dirty:
                self._save_index()

    def _read_sidecar(self, folder: str) -> Optional[dict]:
        try:
            data = json.loads((self.base / folder / SIDECAR_NAME).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _blocks_of(self, folder: str) -> list[dict]:
        with self._idx:
            blocks = self._blocks.get(folder)
            if blocks is None:
                blocks = self._blocks[folder] = list((self._read_sidecar(folder) or {}).get("blocks", []))
            return blocks

    def _save_blocks(self, folder: str, contract: str) -> None:
        with self._idx:
            _atomic_json(self.base / folder / SIDECAR_NAME, {"contract": contract, "blocks": self._blocks[folder]})

    def _bytes_of(self, folder: str) -> int:
        return self._scan(folder)["bytes"]

    def _note_write(self, folder: str, contract: str, table: str, session: Optional[str], stats: Any) -> None:
        """After a file of a table was written: its sessions, time span and the size of the folder go to the index (saved when the caller says so)."""
        with self._idx:
            entry = self._entry(folder, contract)
            if table == "velas_diario":
                entry["daily"] = {"from": _day_of_ns(stats.min_ts) if stats.rows else None, "to": _day_of_ns(stats.max_ts) if stats.rows else None, "rows": stats.rows}
            elif session is not None and session not in entry["sessions"][table]:
                entry["sessions"][table] = sorted([*entry["sessions"][table], session])
            if stats.min_ts is not None:
                entry["first_ts"][table] = min(entry["first_ts"].get(table, stats.min_ts), stats.min_ts)
                entry["last_ts"][table] = max(entry["last_ts"].get(table, stats.max_ts), stats.max_ts)
            entry["bytes"] = self._bytes_of(folder)
            self._dirty = True

    # ---- what the card and the AddOn ask ----

    def stored_keys(self, provider: str, contract: str) -> list[str]:
        """The keys of data_stored: the [from, to) ranges (ns UTC) of the blocks already saved of this provider and contract, in the form the AddOn compares
        (StoredKey): velas_minuto|from|to, velas_diario|from|to, tick|from|to (side last), tick|bid|from|to, tick|ask|from|to."""
        self._ensure()
        if not _PROVIDER.match(provider or "") or not _CONTRACT.match(contract or ""):
            raise bad("provider", "missing_or_invalid")
        try:
            folder = folder_of(contract)
        except ValueError:
            raise bad("contract", "missing_or_invalid") from None
        keys: list[str] = []
        for block in list(self._blocks_of(folder)):
            if block["provider"] != provider or block["contract"] != contract:
                continue
            head = block["dataset"] if block["dataset"] != "tick" or block["side"] == "last" else "tick|" + block["side"]
            key = f"{head}|{block['from']}|{block['to']}"
            if key not in keys:
                keys.append(key)
        return keys

    def summary(self) -> dict[str, Any]:
        """The answer of GET /api/nt8/data: what is on disk per contract, the live state and the last notice of the AddOn."""
        self._ensure()
        with self._idx:
            contracts = []
            total = 0
            for folder, entry in sorted(self._index["contracts"].items()):
                sessions = entry["sessions"]
                daily = {"from": entry["daily"]["from"], "to": entry["daily"]["to"]} if entry.get("daily") and entry["daily"].get("from") else None
                minute = {"from": sessions["velas_minuto"][0], "to": sessions["velas_minuto"][-1]} if sessions["velas_minuto"] else None
                tick = {"from": sessions["tick"][0], "to": sessions["tick"][-1]} if sessions["tick"] else None
                total += int(entry["bytes"])
                if daily is None and minute is None and tick is None:
                    continue
                last = max(entry["last_ts"].values()) if entry["last_ts"] else None
                contracts.append({"contract": folder, "root": entry["root"], "daily": daily, "minute": minute, "tick": tick, "last_ts": _iso(last), "bytes": int(entry["bytes"])})
            live = self._index["live"]
            event = self._index["events"]["last"]
            return {"has_data": bool(contracts), "dir": str(self.base), "total_bytes": total, "contracts": contracts,
                    "live": {"assets": list(live.get("assets") or []), "last_tick": _iso(live.get("last_tick_ns"))},
                    "last_event": {"kind": event["kind"], "detail": event["detail"], "at": event["at"]} if event else None}

    def set_live_assets(self, instruments_: Iterable[str]) -> None:
        """data_live_hello: the contracts the AddOn captures now (their roots go to the card). A new AddOn session starts its batch ids again."""
        self._ensure()
        roots = sorted({str(c).split(" ", 1)[0] for c in instruments_ if isinstance(c, str) and c})
        with self._idx:
            self._seen.clear()
            self._index["live"]["assets"] = roots
            self._dirty = True
        self._save_if_dirty()

    # ---- historic blocks ----

    def ingest_block(self, headers: Any, gz: Any) -> Reply:
        """data_block: the same reading, checks and answers as POST /v1/ingest/blocks. Nothing is written unless the whole block is valid and its sums are the
        declared ones; a block that is already saved answers 200 STORED with duplicate true and writes nothing."""
        try:
            if not isinstance(headers, dict):
                raise bad("headers", "missing")
            h = parse_headers(headers)
            try:
                data = decompress(base64.b64decode(gz, validate=True) if isinstance(gz, str) else b"")
            except ValueError:
                raise bad("gz", "not_base64", "invalid body") from None
            except BodyInvalid as error:
                raise invalid_rows_error(h.block_id, {error.reason: 1}, [{"line": 0, "reason": error.reason, "text": error.detail[:60]}], 1) from None
            validator = validate_body(h, data)
            check_sums(h, validator.res)
            res = validator.res
            self._ensure()
            folder = folder_of(h.contract)
            with self._folder_lock(folder):
                known = self._known_block(folder, h)
                if known is not None:
                    return Reply(200, stored_body(h.block_id, known["rows"], known["sha"], known["sum_price_ticks"], known["sum_size"], known["min_ts"], known["max_ts"], True))
                self._write_block(folder, h, validator)
            return Reply(200, stored_body(h.block_id, res.row_count, res.content_sha256, res.sum_price_ticks, res.sum_size, res.min_ts, res.max_ts))
        except IngestError as error:
            return Reply(error.status, error.body(), error.retry_after)
        except (OSError, ImportError) as error:
            log.warning("a data block could not be written: %s", type(error).__name__)
            failed = unavailable("write")
            return Reply(failed.status, failed.body(), failed.retry_after)
        except Exception as error:                                  # noqa: BLE001  (a defect of ours: the AddOn retries and the log has the type)
            log.exception("a data block failed: %s", type(error).__name__)
            return Reply(500, {"error": "internal_error", "code": "internal_error", "message": "internal error"}, RETRY_AFTER_S)

    def _known_block(self, folder: str, h: BlockHeaders) -> Optional[dict]:
        for block in self._blocks_of(folder):
            if block["id"] == h.block_id and block["side"] == h.side and block["dataset"] == h.dataset:
                return block
        return None

    def _write_block(self, folder: str, h: BlockHeaders, validator: RowValidator) -> None:
        lib = _lib()
        t = h.target
        price = Prices(tick_size_for(t.root, h.tick_size))
        files: list[tuple[Path, str, Optional[str], list[tuple]]] = []        # (final path, table, session, new rows)
        if t.kind == "bar_daily":
            rows = bar_rows(validator.daily_rows, h.origen, price)
            files.append((self.base / folder / "velas_diario.parquet", "velas_diario", None, rows))
        else:
            if t.kind == "tick":
                rows = tick_rows(validator.rows, h.side, h.origen, price)
                table, kind = "tick", lib.TICK
            else:
                rows = bar_rows(validator.rows, h.origen, price)
                table, kind = "velas_minuto", lib.VELAS
            by_session: dict[str, list[tuple]] = {}
            for row in rows:
                by_session.setdefault(session_date_of(row[0]), []).append(row)
            for session, part in sorted(by_session.items()):
                files.append((self.base / folder / f"session={session}" / f"{table}.parquet", table, session, part))
        files = [item for item in files if item[3]]                                  # an empty block saves no file, only its record
        if h.target.kind == "tick":
            self._settle(folder, h.contract, [s for _p, _t, s, _r in files])      # the live parts of those sessions go into their single file first
        prepared: list[tuple[Path, Path, str, Optional[str], Any]] = []
        try:
            for path, table, session, part in files:
                kind = lib.TICK if table == "tick" else lib.VELAS
                temporary, stats = lib.prepare(path, kind, [path], part)
                prepared.append((temporary, path, table, session, stats))
        except BaseException:
            for temporary, *_rest in prepared:
                lib.discard(temporary)
            raise
        for temporary, path, _table, _session, _stats in prepared:
            lib.commit(temporary, path)
        record = {"id": h.block_id, "side": h.side, "dataset": h.dataset, "provider": h.provider, "contract": h.contract, "origin": h.origen,
                  "from": h.from_ns, "to": h.to_ns, "rows": validator.res.row_count, "sum_price_ticks": validator.res.sum_price_ticks, "sum_size": validator.res.sum_size,
                  "min_ts": validator.res.min_ts, "max_ts": validator.res.max_ts, "sha": h.whole.content_sha256}
        for _t, _p, table, session, stats in prepared:
            self._note_write(folder, h.contract, table, session, stats)
        with self._idx:
            self._entry(folder, h.contract)
            self._blocks_of(folder).append(record)
            self._save_blocks(folder, h.contract)
            self._dirty = True
            self._save_index()

    # ---- rollovers ----

    def ingest_rollovers(self, body: Any) -> Reply:
        """data_rollovers: the table of rollovers of a root, checked as the API checks it. Only adds: a changed date or previous contract is a new row."""
        try:
            request = parse_rollovers(body)
            self._ensure()
            with self._idx:
                table = self._index["rollovers"].setdefault(request.raiz, {"provider": request.proveedor, "rows": {}})
                current = table["rows"]
                new = 0
                for item in request.contratos:
                    row = {"date": item.fecha_cambio.isoformat(), "previous": item.contrato_saliente, "month": item.mes_contrato}
                    if current.get(item.contrato) != row:
                        current[item.contrato] = row
                        new += 1
                table.update({"provider": request.proveedor, "read_utc": request.leido_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "client_version": request.version_cliente})
                for entry in self._index["contracts"].values():
                    if entry["root"] == request.raiz:
                        self._refresh_rollover(entry)
                vigentes = [{"contrato": i.contrato, "fecha_cambio": current[i.contrato]["date"], "contrato_saliente": current[i.contrato]["previous"]} for i in request.contratos]
                self._dirty = True
                self._save_index()
            log.info("rollovers saved for %s: %d received, %d new", request.raiz, len(request.contratos), new)
            return Reply(200, {"raiz": request.raiz, "recibidos": len(request.contratos), "nuevos": new, "sin_cambio": len(request.contratos) - new, "vigentes": vigentes})
        except IngestError as error:
            return Reply(error.status, error.body(), error.retry_after)
        except OSError as error:
            log.warning("the rollovers could not be saved: %s", type(error).__name__)
            failed = unavailable("write")
            return Reply(failed.status, failed.body(), failed.retry_after)

    # ---- live ----

    def ingest_batch(self, msg: Any) -> Optional[dict]:
        """data_batch: one live batch. The answer is the body of data_batch_ack, or None when no answer is possible (the batch cannot be identified, or the disk
        did not take it: with no ack the AddOn keeps it and sends it again). A tick batch is acknowledged after it is in the journal on disk (flushed to the
        device); the Parquet part of the open session is written in tandas of at most 30 s."""
        try:
            batch = parse_batch(msg)
        except ProtocolError as error:
            log.warning("a live batch could not be identified (%s)", error.reason)
            return None
        except BatchRejected as error:
            return ack_body(error.stream_raw, error.batch_id, "rejected", reason=error.reason, detail=error.detail)
        stream = batch.stream
        key = (f"{stream.provider}|{stream.contract}|{stream.dataset}", batch.batch_id)
        with self._idx:
            seen = self._seen.get(key)
        if seen is not None:
            if seen == batch.declared_sha:
                return ack_body(batch.stream_raw, batch.batch_id, "duplicate", rows=batch.declared_rows)
            return ack_body(batch.stream_raw, batch.batch_id, "rejected", reason="batch_id_conflict")
        try:
            self._ensure()
            return self._live(batch, key)
        except IngestError as error:
            reason = error.code
            detail = {"by_reason": error.detail.get("by_reason"), "rows_rejected": error.detail.get("rows_rejected")} if error.code == "invalid_rows" else {}
            return ack_body(batch.stream_raw, batch.batch_id, "rejected", reason=reason, detail=detail or None)
        except (OSError, ImportError) as error:
            log.warning("a live batch could not be written: %s", type(error).__name__)
            return None
        except Exception as error:                                  # noqa: BLE001
            log.exception("a live batch failed: %s", type(error).__name__)
            return None

    def _live(self, batch: Batch, key: tuple[str, int]) -> dict:
        stream = batch.stream
        spec = SPECS[stream.dataset]
        target = target_for(stream.dataset, root_of(stream.contract))
        first, last = batch.rows[0][0], batch.rows[-1][0]
        whole = PartSums(batch.declared_rows, batch.sums.sum_price_ticks, batch.sums.sum_size, first, last, batch.declared_sha)
        block_id = compute_block_id(stream.provider, stream.contract, stream.dataset, first, last + 1_000_000, batch.declared_sha)
        h = BlockHeaders(block_id, stream.provider, stream.contract, stream.dataset, "VIVO", first, last + 1_000_000, batch.session_date, whole, target)
        text = "".join(canonical_line(r, spec.optional_last) for r in batch.rows).encode("utf-8")
        validator = validate_body(h, text)
        check_sums(h, validator.res)
        folder = folder_of(stream.contract)
        price = Prices(tick_size_for(target.root, None))
        with self._folder_lock(folder):
            if target.kind == "tick":
                rows = tick_rows(validator.rows, "last", "VIVO", price)
                self._journal(folder, stream.contract, rows)
                with self._idx:
                    self._index["live"]["last_tick_ns"] = max(self._index["live"].get("last_tick_ns") or 0, last)
                    self._dirty = True
            else:
                lib = _lib()
                if target.kind == "bar_daily":
                    rows = bar_rows(validator.daily_rows, "VIVO", price)
                    groups = {None: rows}
                else:
                    rows = bar_rows(validator.rows, "VIVO", price)
                    groups = {}
                    for row in rows:
                        groups.setdefault(session_date_of(row[0]), []).append(row)
                for session, part in groups.items():
                    if session is None:
                        path, table = self.base / folder / "velas_diario.parquet", "velas_diario"
                    else:
                        path, table = self.base / folder / f"session={session}" / "velas_minuto.parquet", "velas_minuto"
                    temporary, stats = lib.prepare(path, lib.VELAS, [path], part)
                    lib.commit(temporary, path)
                    self._note_write(folder, stream.contract, table, session, stats)
        with self._idx:
            if len(self._seen) >= SEEN_BATCHES:
                self._seen.pop(next(iter(self._seen)))
            self._seen[key] = batch.declared_sha
        if target.kind != "tick":
            self._save_if_dirty()
        self._start_flusher()
        return ack_body(batch.stream_raw, batch.batch_id, "ok", rows=batch.declared_rows)

    def _journal(self, folder: str, contract: str, rows: list[tuple]) -> None:
        """Append the rows of a tick batch to the journal of the contract and flush them to the device before the ack."""
        by_session: dict[str, list[list]] = {}
        for row in rows:
            by_session.setdefault(session_date_of(row[0]), []).append(list(row))
        path = self.base / folder / JOURNAL_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = "".join(json.dumps({"s": s, "r": r}, separators=(",", ":")) + "\n" for s, r in sorted(by_session.items()))
        last_error: Optional[OSError] = None
        for _attempt in range(3):
            try:
                with open(path, "ab") as handle:
                    handle.write(lines.encode("utf-8"))
                    handle.flush()
                    os.fsync(handle.fileno())
                last_error = None
                break
            except OSError as error:
                last_error = error
                time.sleep(0.05)
        if last_error is not None:
            raise last_error
        with self._idx:
            self._entry(folder, contract)
            self._pending.setdefault(folder, self._clock())

    def _recover_journals(self) -> None:
        for item in sorted(self.base.iterdir()):
            if item.is_dir() and (item / JOURNAL_NAME).is_file():
                self._flush_journal(item.name)

    def _flush_journal(self, folder: str) -> None:
        """The journal of a contract becomes Parquet parts, one per session, and is removed. A repeat after a crash between the two steps only repeats rows, and
        the merge keeps one of each key."""
        lib = _lib()
        with self._folder_lock(folder):
            path = self.base / folder / JOURNAL_NAME
            if not path.is_file():
                with self._idx:
                    self._pending.pop(folder, None)
                return
            by_session: dict[str, list[tuple]] = {}
            for line in path.read_bytes().splitlines():
                try:
                    obj = json.loads(line)
                    by_session.setdefault(obj["s"], []).extend(tuple(r) for r in obj["r"])
                except (ValueError, KeyError, TypeError):
                    continue                                        # a line cut by a crash: that batch was not acknowledged
            contract = (self._index["contracts"].get(folder) or {}).get("contract") or folder.replace("_", " ", 1)
            written = []
            for session, rows in sorted(by_session.items()):
                with self._idx:
                    self._parts_n += 1
                    name = f"tick.part-{int(self._clock() * 1000):015d}-{self._parts_n:05d}.parquet"
                part = self.base / folder / f"session={session}" / name
                written.append((session, lib.write_rows(part, lib.TICK, rows)))
            path.unlink()
            with self._idx:
                self._pending.pop(folder, None)
            for session, stats in written:
                self._mark_parts(folder, session, True)
                self._note_write(folder, contract, "tick", session, stats)

    def _mark_parts(self, folder: str, session: str, present: bool) -> None:
        with self._idx:
            (self._with_parts.add if present else self._with_parts.discard)((folder, session))

    def _compact(self, folder: str, session: str) -> None:
        """Fold the live parts of a session into its single tick.parquet (the compaction at the close of the session)."""
        lib = _lib()
        with self._folder_lock(folder):
            directory = self.base / folder / f"session={session}"
            parts = sorted(directory.glob("tick.part-*.parquet"))
            if not parts:
                self._mark_parts(folder, session, False)
                return
            main = directory / "tick.parquet"
            temporary, stats = lib.prepare(main, lib.TICK, [main, *parts], [])
            lib.commit(temporary, main)
            for part in parts:
                part.unlink()
            self._mark_parts(folder, session, False)
            contract = (self._index["contracts"].get(folder) or {}).get("contract") or folder.replace("_", " ", 1)
            self._note_write(folder, contract, "tick", session, stats)

    def _settle(self, folder: str, contract: str, sessions: list[Optional[str]]) -> None:
        """Before a historic tick block is merged into a session: its pending ticks and parts are folded in, so the merge sees all of it."""
        self._flush_journal(folder)
        for session in sessions:
            with self._idx:
                open_session = session is not None and (folder, session) in self._with_parts
            if open_session:
                self._compact(folder, session)

    # ---- the 30 s tanda and the close of a session ----

    def flush(self, *, force: bool = False, compact: str = "closed") -> None:
        """Write the journals that are 30 s old (all of them with force) and fold the sessions that closed (compact: closed, all or none)."""
        self._ensure()
        now = self._clock()
        with self._idx:
            due = [f for f, since in self._pending.items() if force or now - since >= self.flush_s]
        for folder in due:
            self._flush_journal(folder)
        if compact != "none":
            with self._idx:
                sessions = sorted(self._with_parts)
            for folder, session in sessions:
                if compact == "all" or now >= session_close_epoch(session) + self.close_grace_s:
                    self._compact(folder, session)
        self._save_if_dirty()

    def _start_flusher(self) -> None:
        if not self.autoflush or (self._thread is not None and self._thread.is_alive()):
            return
        with self._idx:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._flusher, daemon=True, name="nt8-data-flush")
            self._thread.start()

    def _flusher(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.flush()
            except Exception as error:                              # noqa: BLE001  (the next turn tries again; the journal is on disk)
                log.warning("the live ticks could not be written: %s", type(error).__name__)

    def close(self) -> None:
        """At shutdown: stop the timer and write what is pending. The open session keeps its parts: it is folded when it closes."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(5)
        if self._loaded:
            try:
                self.flush(force=True, compact="none")
            except Exception as error:                              # noqa: BLE001
                log.warning("the live ticks could not be written at shutdown: %s", type(error).__name__)

    # ---- notices of the AddOn ----

    def record_event(self, msg: Any) -> Optional[dict]:
        """data_event: the notices AddOnEvents sent to the API. The last one and the last 50 are kept in the index; the answer is the ack of the events stream."""
        try:
            event = parse_event(msg)
        except ProtocolError as error:
            log.warning("a notice of the AddOn could not be identified (%s)", error.reason)
            return None
        except BatchRejected as error:
            return ack_body(error.stream_raw, error.batch_id, "rejected", reason=error.reason)
        try:
            self._ensure()
            item = {"kind": event.kind, "detail": event.detail, "at": event.at, "needs_decision": event.needs_decision, "warnings_24h": event.warnings_24h}
            if event.blocked_until:
                item["blocked_until"] = event.blocked_until
            with self._idx:
                events = self._index["events"]
                events["last"] = item
                events["recent"] = [*events["recent"], item][-self.events_kept:]
                self._dirty = True
                self._save_index()
        except OSError as error:
            log.warning("a notice of the AddOn could not be saved: %s", type(error).__name__)
            return None
        return ack_body(event.stream_raw, event.batch_id, "ok", rows=1)


def _safe_root(contract: str) -> bool:
    try:
        root_of(contract)
        return True
    except ValueError:
        return False
