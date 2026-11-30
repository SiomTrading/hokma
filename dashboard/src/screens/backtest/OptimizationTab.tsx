import { useMemo, useState } from "react";
import { useApiQuery } from "@/api";
import { Button } from "@/design";
import { useI18n } from "@/i18n";
import { paths } from "./api";
import { Empty, QueryView } from "./Block";
import { describeParams, formatNumber, toNumber } from "./format";
import { OptimizationBlock } from "./OptimizationBlock";
import { SummaryTab } from "./SummaryTab";
import type { Ideal, RunSummary, RunTrades, TrialRow, TrialsResponse } from "./types";

type Column = { kind: "param"; name: string } | { kind: "objective" } | { kind: "status" } | { kind: "source" };

const same = (a: Column, b: Column) => a.kind === b.kind && (a.kind !== "param" || (b.kind === "param" && a.name === b.name));

function valueOf(trial: TrialRow, column: Column): number | string | null {
  if (column.kind === "param") {
    const v = trial.params[column.name];
    return typeof v === "boolean" ? String(v) : (v ?? null);
  }
  if (column.kind === "objective") return trial.objective;
  return column.kind === "status" ? trial.status : trial.source;
}

/** What the saved run of a row shows: the same table Todas, Largos y Cortos as the main summary. */
function TrialSummary({ runId }: { runId: number }) {
  const summary = useApiQuery<RunSummary>(paths.summary(runId));
  const trades = useApiQuery<RunTrades>(paths.trades(runId));
  return <SummaryTab summary={summary} trades={trades} runId={runId} />;
}

interface Props {
  /** The optimization the screen shows (null when the version has none). */
  optId: number | null;
  ideal: Ideal;
  /** The row the owner has open, for the chat: its run and its parameters (null when none). */
  onPick: (pick: { runId: number | null; params: Record<string, number | string | boolean> } | null) => void;
  /** Runs a plain backtest at this point (the button of a row that has no saved run). */
  onRunPoint: (params: Record<string, number | string | boolean>) => void;
  busy: boolean;
}

/** The tab Optimizacion (SPEC-064 2.5): every combination in a table that sorts by any column, the map under it, and the summary of the row that is open. */
export function OptimizationTab({ optId, ideal, onPick, onRunPoint, busy }: Props) {
  const { t, locale } = useI18n();
  const trials = useApiQuery<TrialsResponse>(optId === null ? null : paths.trials(optId));
  const [sort, setSort] = useState<{ column: Column; dir: "asc" | "desc" } | null>(null);
  const [open, setOpen] = useState<number | null>(null);

  const rows = useMemo(() => {
    const list = (trials.data?.trials ?? []).map((trial, index) => ({ trial, index }));
    if (!sort) return list;
    const sign = sort.dir === "asc" ? 1 : -1;
    return [...list].sort((a, b) => {
      const x = valueOf(a.trial, sort.column);
      const y = valueOf(b.trial, sort.column);
      if (x === y) return a.index - b.index;
      if (x === null) return 1;
      if (y === null) return -1;
      return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y))) * sign;
    });
  }, [trials.data, sort]);

  const click = (column: Column) => setSort((now) => (now && same(now.column, column) ? { column, dir: now.dir === "asc" ? "desc" : "asc" } : { column, dir: "asc" }));
  const ariaSort = (column: Column) => (sort && same(sort.column, column) ? (sort.dir === "asc" ? ("ascending" as const) : ("descending" as const)) : undefined);
  const head = (column: Column, label: string) => (
    <th key={label} scope="col" aria-sort={ariaSort(column)}>
      <button type="button" className="bt-sort" onClick={() => click(column)}>
        {label}
      </button>
    </th>
  );
  const pick = (index: number | null) => {
    setOpen(index);
    const trial = index === null ? null : trials.data?.trials[index];
    onPick(trial ? { runId: trial.run_id, params: trial.params } : null);
  };

  return (
    <>
      {optId !== null ? (
        <QueryView state={trials} empty={<Empty>{t("verdict.opt.empty")}</Empty>}>
          {(data) => {
            const chosen = open === null ? null : data.trials[open];
            const columns: [Column, string][] = [
              ...data.axes.map((a): [Column, string] => [{ kind: "param", name: a.name }, a.name]),
              [{ kind: "objective" }, t("verdict.optTab.objective")],
              [{ kind: "status" }, t("verdict.optTab.status")],
              [{ kind: "source" }, t("verdict.optTab.source")],
            ];
            return (
              <>
                <div className="bt-scroll">
                  <table className="bt-table bt-trials" aria-label={t("verdict.optTab.table")}>
                    <thead>
                      <tr>
                        {columns.map(([column, label]) => head(column, label))}
                        <th scope="col">
                          <span className="bt-sr">{t("verdict.optTab.open")}</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map(({ trial, index }) => (
                        <tr key={index} data-trial={index} className={index === open ? "on" : undefined} aria-selected={index === open} onClick={() => pick(index === open ? null : index)}>
                          {data.axes.map((a) => (
                            <td key={a.name}>{String(trial.params[a.name] ?? "")}</td>
                          ))}
                          <td>{formatNumber(toNumber(trial.objective), locale) ?? ""}</td>
                          <td>{trial.status}</td>
                          <td>{trial.source ?? ""}</td>
                          <td className="bt-trial-open">
                            <Button size="sm" aria-expanded={index === open} aria-label={`${t("verdict.optTab.open")}: ${describeParams(trial.params, locale)}`}>
                              {t("verdict.optTab.open")}
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {chosen ? (
                  chosen.run_id !== null ? (
                    <TrialSummary runId={chosen.run_id} />
                  ) : (
                    <div className="bt-trial-nosave">
                      <p className="p">{t("verdict.optTab.noRun")}</p>
                      <Button variant="primary" disabled={busy} onClick={() => onRunPoint(chosen.params)}>
                        {t("verdict.optTab.runPoint")}
                      </Button>
                    </div>
                  )
                ) : null}
              </>
            );
          }}
        </QueryView>
      ) : null}
      <OptimizationBlock optId={optId} ideal={ideal} />
    </>
  );
}

