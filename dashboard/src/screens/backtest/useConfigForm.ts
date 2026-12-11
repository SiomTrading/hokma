import { useCallback, useEffect, useState } from "react";
import { isRange, isSeconds, parseInterval } from "../chart/intervals";
import { instrumentOf } from "./instrument";
import type { Plan } from "./runFlow";
import type { OptimizeRequest, ParamAxis, RunConfig } from "./types";

/** What a version with no run yet starts with (the owner changes it in the panel). */
export const DEFAULTS = { instrument: "CONT:NQ", bar: "5m", capital: "100000", fees: "ibkr_futures", contracts: "1", slippage: "1", spanDays: 365 };
/** The most ticks of slippage a run asks for. */
export const MAX_SLIPPAGE = 100;
/** The source of the NinjaTrader 8 data that Hokma saved: the one a futures run reads by default when it is in the list. */
export const NT8_SOURCE = "nt8";
/** The source a future starts on: the NinjaTrader 8 saved data when the list has it, else the first one whose futures history answers (Yahoo), else none. */
export const futuresSourceOf = (list: { id: string; futures?: boolean }[] | undefined): string => list?.find((s) => s.id === NT8_SOURCE)?.id ?? list?.find((s) => s.futures)?.id ?? "";
/** Whether an instrument id is a future (a continuous root or an exact contract). */
export const isFuture = (instrument: string): boolean => /^(CONT|FUT):/.test(instrument.trim().toUpperCase());
/** The most contracts a run asks for (the hard cap of the sizers of the factory). */
export const MAX_CONTRACTS = 10_000;
/** The parameters that the field Contratos writes: they are never a row of the table, and an optimization leaves them fixed. */
const SIZER_KEYS = ["sizer", "sizer_n"];
/** Why a time frame cannot be run: the sources of bars give time intervals from a minute up, never ranges or seconds. */
export type BarProblem = "range" | "seconds" | "invalid";

export function barProblem(bar: string): BarProblem | null {
  if (!parseInterval(bar).ok) return "invalid";
  if (isRange(bar)) return "range";
  return isSeconds(bar) ? "seconds" : null;
}

type Value = number | string | boolean;

/** One line of the table of parameters: the axis (min, max, step) and the value of a plain run. A `fixed` line is a value of the last run of a strategy that has no PARAMS. */
export interface ParamRow {
  name: string;
  kind: "int" | "float" | "choice" | "fixed";
  choices: (number | string)[];
  value: string;
  low: string;
  high: string;
  step: string;
}

export interface FormState {
  mode: "run" | "optimize";
  /** The canonical id of the instrument (CONT:NQ, EQ:AAPL), or "" while the asset picked cannot be run. */
  instrument: string;
  /** The chart symbol that was picked when it cannot be run (the panel says why). */
  unsupported: string | null;
  bar: string;
  from: string;
  to: string;
  capital: string;
  fees: string;
  /** Whole contracts of every entry: the sizer fixed_contracts with this n. */
  contracts: string;
  /** Ticks of slippage against the trader on every market and stop fill (a whole number from 0). */
  slippage: string;
  /** The id of the one source of bars; "" is the one in use today (the first of the list). */
  dataSource: string;
  rows: ParamRow[];
}

const DAY = 86_400_000;

const toNumber = (text: string): number | null => {
  const n = Number(text);
  return text.trim() !== "" && Number.isFinite(n) ? n : null;
};

const clean = (n: number): string => String(Number(n.toFixed(10)));

/**
 * The ranges the panel proposes to optimize: PARAMS gives the whole range of each parameter. Each axis keeps up to 5 values around the value of the run (same step), so
 * pressing Optimizar with nothing touched is a quick first look; there is no limit, the owner widens any range and the grid runs as long as it takes.
 */
export function narrowRows(rows: ParamRow[]): ParamRow[] {
  return rows.map((row) => {
    if (row.kind !== "int" && row.kind !== "float") return row;
    const value = toNumber(row.value), low = toNumber(row.low), high = toNumber(row.high), step = toNumber(row.step);
    if (value === null || low === null || high === null || step === null || step <= 0) return row;
    const start = Math.max(low, Math.min(value - 2 * step, high - 4 * step));
    return { ...row, low: clean(start), high: clean(Math.min(high, start + 4 * step)) };
  });
}

export function today(): string {
  return new Date().toISOString().slice(0, 10);
}

function shift(day: string, days: number): string {
  return new Date(Date.parse(`${day}T00:00:00Z`) + days * DAY).toISOString().slice(0, 10);
}

/** The first look of the panel: the setup of the last run, ending today with the same length, or a year back for a version with no run. */
export function initialForm(config: RunConfig | null, axes: ParamAxis[]): FormState {
  const to = today();
  const length = config ? Math.max(1, Math.round((Date.parse(config.end.slice(0, 10)) - Date.parse(config.start.slice(0, 10))) / DAY)) : DEFAULTS.spanDays;
  const last = config?.params ?? {};
  const lastSize = Number(last.sizer_n);
  const own = axes.filter((a) => !SIZER_KEYS.includes(a.name));
  const rows: ParamRow[] = own.length
    ? own.map((a) => ({
        name: a.name,
        kind: a.kind,
        choices: a.choices,
        value: String(last[a.name] ?? a.default ?? a.low ?? a.choices[0] ?? ""),
        low: a.low === null ? "" : String(a.low),
        high: a.high === null ? "" : String(a.high),
        step: a.step === null ? "" : String(a.step),
      }))
    : Object.entries(last).filter(([name]) => !SIZER_KEYS.includes(name)).map(([name, value]) => ({ name, kind: "fixed" as const, choices: [], value: String(value), low: "", high: "", step: "" }));
  return {
    mode: "run",
    instrument: config?.instruments[0] ?? DEFAULTS.instrument,
    unsupported: null,
    bar: config?.bar ?? DEFAULTS.bar,
    from: shift(to, -length),
    to,
    capital: String(config?.capital_usd ?? DEFAULTS.capital),
    fees: config?.fee_table ?? DEFAULTS.fees,
    contracts: Number.isInteger(lastSize) && lastSize >= 1 ? String(lastSize) : DEFAULTS.contracts,
    slippage: config?.slippage_ticks !== undefined && config.slippage_ticks !== null ? String(config.slippage_ticks) : DEFAULTS.slippage,
    dataSource: config?.data_source ?? "",
    rows: narrowRows(rows),
  };
}

function number(text: string): number | null {
  const n = Number(text);
  return text.trim() !== "" && Number.isFinite(n) ? n : null;
}

function plain(text: string): Value {
  if (text === "true") return true;
  if (text === "false") return false;
  return number(text) ?? text;
}

export interface ConfigForm {
  state: FormState;
  set: (patch: Partial<FormState>) => void;
  /** Takes the asset the chart search picked: its canonical id when the engine can run it, else the panel says it cannot. */
  pickSymbol: (symbol: string) => void;
  /** Why the time frame cannot be run, or null. */
  barProblem: BarProblem | null;
  /** The contracts as a whole number from 1, or null when the field is not one. */
  contracts: number | null;
  /** The slippage as a whole number of ticks from 0, or null when the field is not one. */
  slippage: number | null;
  /** The source a run takes when the owner picked none: the NinjaTrader 8 data for a future when it is in the list, else the one in use today. */
  source: string;
  setRow: (name: string, patch: Partial<ParamRow>) => void;
  /** The plan of Run with the panel as it is, or null when a number is not one. */
  plan: () => Plan | null;
  /** The plan of a plain run of this panel at one point of the grid (the button "Correr este punto"). */
  pointPlan: (params: Record<string, Value>) => Plan | null;
}

/**
 * The state of the panel Configuration. It starts again when the version changes or when its parameters arrive, never when the list of strategies is read again, so what the
 * owner typed is not lost when a run finishes.
 */
export function useConfigForm(
  version: { strategy: string; version: number } | null,
  config: RunConfig | null,
  axes: ParamAxis[] | null,
  /** The source in use today (the one of the list marked as default), which a run takes when the owner picked none. */
  defaultSource = "",
  /** The source a future starts on when the owner picked none (NinjaTrader 8 saved data, else Yahoo); "" when the list has none of them. */
  futuresSource = "",
): ConfigForm {
  const [state, setState] = useState<FormState>(() => initialForm(config, axes ?? []));
  const seed = `${version?.strategy}@${version?.version}|${axes === null ? "loading" : axes.map((a) => a.name).join(",")}|${config ? "last" : "none"}`;
  useEffect(() => {
    if (axes !== null) setState(initialForm(config, axes));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seed]);

  const set = useCallback((patch: Partial<FormState>) => setState((s) => ({ ...s, ...patch })), []);
  const setRow = useCallback((name: string, patch: Partial<ParamRow>) => setState((s) => ({ ...s, rows: s.rows.map((r) => (r.name === name ? { ...r, ...patch } : r)) })), []);

  const pickSymbol = useCallback((symbol: string) => {
    const id = instrumentOf(symbol);
    setState((s) => ({ ...s, instrument: id ?? "", unsupported: id ? null : symbol }));
  }, []);

  const size = number(state.contracts);
  const contracts = size !== null && Number.isInteger(size) && size >= 1 && size <= MAX_CONTRACTS ? size : null;
  const ticks = number(state.slippage);
  const slippage = ticks !== null && Number.isInteger(ticks) && ticks >= 0 && ticks <= MAX_SLIPPAGE ? ticks : null;
  const source = state.dataSource || (futuresSource && isFuture(state.instrument) ? futuresSource : defaultSource);
  const problem = barProblem(state.bar);
  // The sizer parameters exist in the strategies of the pandas and user flows (their ids start with u_); any other strategy keeps the size its own spec has.
  const sizes = version !== null && version.strategy.startsWith("u_");

  const base = (params: Record<string, Value>) => {
    const capital = number(state.capital);
    if (!version || capital === null || capital <= 0 || state.instrument.trim() === "" || state.from === "" || state.to === "" || state.from > state.to) return null;
    if (problem !== null || contracts === null || slippage === null) return null;
    return {
      strategy_id: version.strategy,
      version: version.version,
      instruments: [state.instrument.trim()],
      bar: state.bar,
      start: state.from,
      end: state.to,
      capital_usd: capital,
      fee_table: state.fees.trim(),
      params: sizes ? { ...params, sizer: "fixed_contracts", sizer_n: contracts } : params,
      slippage_ticks: slippage,
      ...(source ? { data_source: source } : {}),
    };
  };

  const values = (): Record<string, Value> | null => {
    const out: Record<string, Value> = {};
    for (const row of state.rows) {
      if (row.value.trim() === "") return null;
      out[row.name] = plain(row.value);
    }
    return out;
  };

  const plan = (): Plan | null => {
    const params = values();
    const request = params && base(params);
    if (!request) return null;
    if (state.mode === "run") return { mode: "run", base: request };
    const axesOut: NonNullable<OptimizeRequest["space"]["axes"]> = [];
    for (const row of state.rows) {
      if (row.kind === "choice") {
        axesOut.push({ name: row.name, kind: "choice", choices: row.choices });
        continue;
      }
      const low = number(row.low);
      const high = number(row.high);
      const step = number(row.step);
      if (row.kind === "fixed" || low === null || high === null || step === null || step <= 0 || low > high) return null;
      axesOut.push({ name: row.name, kind: row.kind, low, high, step });
    }
    return axesOut.length === 0 ? null : { mode: "optimize", base: request, space: { axes: axesOut } };
  };

  const pointPlan = (params: Record<string, Value>): Plan | null => {
    const request = base(params);
    return request ? { mode: "run", base: request } : null;
  };

  return { state, set, pickSymbol, barProblem: problem, contracts, slippage, source, setRow, plan, pointPlan };
}
