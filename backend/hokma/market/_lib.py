"""The only file of the market module that imports pandas and the Parquet engine (SPEC-041 adenda C, SPEC-017 rule 4).

`nt8_store` reaches them through this file, lazily, so a machine without the Parquet wheel keeps every other part of Hokma working and the data
messages answer "unavailable" instead of crashing the bridge. Everything crosses this boundary as plain Python rows (tuples in the column order below,
`ts` as integer nanoseconds UTC) and paths. A file is written to a temporary name next to the final one and put in place with `os.replace`, like
`ParquetStore` of the backtest catalog: a reader never sees a half written file.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

VELAS = "velas"
TICK = "tick"
COLUMNS = {
    VELAS: ("ts", "open", "high", "low", "close", "volume", "settle", "final_price", "origen"),
    TICK: ("ts", "seq", "lado", "precio", "volumen", "agresor", "bid", "ask", "bid_size", "ask_size", "origen"),
}
_TS = pa.timestamp("ns", tz="UTC")
_TYPES = {
    VELAS: (_TS, pa.float64(), pa.float64(), pa.float64(), pa.float64(), pa.int64(), pa.float64(), pa.float64(), pa.string()),
    TICK: (_TS, pa.int64(), pa.string(), pa.float64(), pa.int64(), pa.string(), pa.float64(), pa.float64(), pa.int64(), pa.int64(), pa.string()),
}
# Where a HISTORICO row stands against a VIVO row of the same key: the provider history is the reference.
_RANK = {"VIVO": 0, "HISTORICO": 1}


@dataclass(frozen=True)
class Stats:
    rows: int
    min_ts: int | None            # nanoseconds UTC
    max_ts: int | None


def _schema(kind: str) -> pa.Schema:
    return pa.schema([pa.field(name, kind_type) for name, kind_type in zip(COLUMNS[kind], _TYPES[kind])])


def _table(kind: str, rows: list[tuple]) -> pa.Table:
    """A table from rows; `ts` comes as integer nanoseconds and leaves as a timestamp."""
    width = len(COLUMNS[kind])
    columns: list[list[Any]] = [[] for _ in range(width)]
    for row in rows:
        for index in range(width):
            columns[index].append(row[index])
    arrays = []
    for index, (name, arrow_type) in enumerate(zip(COLUMNS[kind], _TYPES[kind])):
        if name == "ts":
            arrays.append(pa.array(columns[index], type=pa.int64()).cast(arrow_type))
        else:
            arrays.append(pa.array(columns[index], type=arrow_type))
    return pa.Table.from_arrays(arrays, schema=_schema(kind))


def _ts_int(table: pa.Table) -> pa.Array:
    return table.column("ts").cast(pa.int64()).combine_chunks()


def _read(path: Path, kind: str, columns: tuple[str, ...] | None = None) -> pa.Table:
    """The file as a table. With `columns` only those are read from disk (the file keeps strings and settle prices that a backtest never uses: bug 1347)."""
    names = list(columns) if columns is not None else list(COLUMNS[kind])
    table = pq.read_table(path, columns=names)
    schema = _schema(kind)
    return table.select(names).cast(pa.schema([schema.field(n) for n in names]))


def _merge(kind: str, table: pa.Table) -> pa.Table:
    """One row per key. Velas: key `ts`, a HISTORICO row replaces a VIVO one and a VIVO row never replaces a HISTORICO one. Tick: key
    (origen, lado, ts, seq): the two origins live side by side (the live tick has the Bid/Ask photo, the history has none) and inside each one the last
    row that arrived wins. Output sorted by time."""
    keys = pd.DataFrame({"ts": _ts_int(table).to_numpy(zero_copy_only=False), "origen": table.column("origen").to_pylist()})
    keys["pos"] = range(len(keys))
    if kind == VELAS:
        keys["rank"] = keys["origen"].map(_RANK).fillna(0).astype("int64")
        keys = keys.sort_values(["ts", "rank", "pos"], kind="stable").drop_duplicates("ts", keep="last")
        keys = keys.sort_values("ts", kind="stable")
    else:
        keys["seq"] = table.column("seq").to_numpy(zero_copy_only=False)
        keys["lado"] = table.column("lado").to_pylist()
        keys = keys.sort_values(["ts", "seq", "lado", "origen", "pos"], kind="stable").drop_duplicates(["ts", "seq", "lado", "origen"], keep="last")
    return table.take(pa.array(keys["pos"].to_numpy(), type=pa.int64()))


def _stats(table: pa.Table) -> Stats:
    if table.num_rows == 0:
        return Stats(0, None, None)
    low_high = pc.min_max(_ts_int(table))
    return Stats(table.num_rows, int(low_high["min"].as_py()), int(low_high["max"].as_py()))


def stats_of(path: Path) -> Stats:
    """Rows and time span of a file, reading only the time column."""
    table = pq.read_table(path, columns=["ts"])
    return _stats(table)


def read_rows(path: Path, kind: str) -> list[tuple]:
    """The rows of a file, `ts` as integer nanoseconds (tests and the rebuild of the index)."""
    table = _read(path, kind)
    ts = _ts_int(table).to_pylist()
    columns = [table.column(name).to_pylist() for name in COLUMNS[kind]]
    columns[0] = ts
    return list(zip(*columns))


def read_frame(path: Path, kind: str, columns: tuple[str, ...] | None = None) -> pd.DataFrame:
    """A file as a table of columns (`ts` a UTC timestamp): one pass in native code, for the readers that take years of minutes. `columns` limits what is read."""
    return _read(path, kind, columns).to_pandas()


def write_rows(path: Path, kind: str, rows: list[tuple]) -> Stats:
    """Write rows as they are (sorted by time) to `path`, atomically."""
    table = _table(kind, rows)
    _put(path, table)
    return _stats(table)


def prepare(path: Path, kind: str, sources: list[Path], new_rows: list[tuple]) -> tuple[Path, Stats]:
    """Merge the rows of `sources` (the existing files of a table: the main file and its live parts) with `new_rows` and write the result next to `path` under a
    temporary name. Nothing visible changes until `commit`. Returns the temporary path and the stats of what it holds."""
    tables = [_read(source, kind) for source in sources if source.is_file()]
    if new_rows:
        tables.append(_table(kind, new_rows))
    merged = _merge(kind, pa.concat_tables(tables)) if tables else _table(kind, [])
    temporary = path.with_name(path.name + ".tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(merged, temporary, compression="zstd")
    return temporary, _stats(merged)


def commit(temporary: Path, path: Path) -> None:
    os.replace(temporary, path)               # a reader never sees a half written file


def discard(temporary: Path) -> None:
    try:
        temporary.unlink()
    except OSError:
        pass


def _put(path: Path, table: pa.Table) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    pq.write_table(table, temporary, compression="zstd")
    os.replace(temporary, path)
