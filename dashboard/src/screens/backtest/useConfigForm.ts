import { useCallback, useEffect, useState } from "react";
import type { Plan } from "./runFlow";
import type { OptimizeRequest, ParamAxis, RunConfig } from "./types";

/** The time frames of the select (the ones the engine serves); the one of the last run is added when it is another. */
export const BARS = ["1m", "2m", "5m", "15m", "1h", "4h", "1d"];
/** What a version with no run yet starts with (the owner changes it in the panel). */
export const DEFAULTS = { instrument: "CONT:NQ", bar: "5m", capital: "100000", fees: "ibkr_futures", spanDays: 365 };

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
  instrument: string;
  bar: string;
  from: string;
  to: string;
  capital: string;
  fees: string;
  rows: ParamRow[];
}

const DAY = 86_400_000;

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
  const rows: ParamRow[] = axes.length
    ? axes.map((a) => ({
        name: a.name,
        kind: a.kind,
        choices: a.choices,
        value: String(last[a.name] ?? a.default ?? a.low ?? a.choices[0] ?? ""),
        low: a.low === null ? "" : String(a.low),
        high: a.high === null ? "" : String(a.high),
        step: a.step === null ? "" : String(a.step),
      }))
    : Object.entries(last).map(([name, value]) => ({ name, kind: "fixed" as const, choices: [], value: String(value), low: "", high: "", step: "" }));
  return {
    mode: "run",
    instrument: config?.instruments[0] ?? DEFAULTS.instrument,
    bar: config?.bar ?? DEFAULTS.bar,
    from: shift(to, -length),
    to,
    capital: String(config?.capital_usd ?? DEFAULTS.capital),
    fees: config?.fee_table ?? DEFAULTS.fees,
    rows,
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
  setRow: (name: string, patch: Partial<ParamRow>) => void;
  /** The plan of Ejecutar with the panel as it is, or null when a number is not one. */
  plan: () => Plan | null;
  /** The plan of a plain run of this panel at one point of the grid (the button "Correr este punto"). */
  pointPlan: (params: Record<string, Value>) => Plan | null;
}

/**
 * The state of the panel Configuration. It starts again when the version changes or when its parameters arrive, never when the list of strategies is read again, so what the
 * owner typed is not lost when a run finishes.
 */
export function useConfigForm(version: { strategy: string; version: number } | null, config: RunConfig | null, axes: ParamAxis[] | null): ConfigForm {
  const [state, setState] = useState<FormState>(() => initialForm(config, axes ?? []));
  const seed = `${version?.strategy}@${version?.version}|${axes === null ? "loading" : axes.map((a) => a.name).join(",")}|${config ? "last" : "none"}`;
  useEffect(() => {
    if (axes !== null) setState(initialForm(config, axes));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seed]);

  const set = useCallback((patch: Partial<FormState>) => setState((s) => ({ ...s, ...patch })), []);
  const setRow = useCallback((name: string, patch: Partial<ParamRow>) => setState((s) => ({ ...s, rows: s.rows.map((r) => (r.name === name ? { ...r, ...patch } : r)) })), []);

  const base = (params: Record<string, Value>) => {
    const capital = number(state.capital);
    if (!version || capital === null || capital <= 0 || state.instrument.trim() === "" || state.from === "" || state.to === "" || state.from > state.to) return null;
    return {
      strategy_id: version.strategy,
      version: version.version,
      instruments: [state.instrument.trim()],
      bar: state.bar,
      start: state.from,
      end: state.to,
      capital_usd: capital,
      fee_table: state.fees.trim(),
      params,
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

  return { state, set, setRow, plan, pointPlan };
}
