import { useState } from "react";
import type { QueryState } from "@/api";
import { Button } from "@/design";
import { useI18n } from "@/i18n";
import { Empty, QueryView } from "./Block";
import { figure, formatDate, formatNumber, formatShare, formatUsd, readFigures, toNumber } from "./format";
import { ReportBlock } from "./ReportBlock";
import type { DataSource, RunSummary, RunTrades, SideStats } from "./types";

const SOURCE = "data_source:";

/** The provider of the bars of a run: the warning `data_source:{name}` that the engine saves with it, or null in a run that was made before it was saved. */
export function sourceOf(summary: RunSummary | undefined): string | null {
  const found = summary?.warnings?.find((w) => w.startsWith(SOURCE));
  return found ? found.slice(SOURCE.length) : null;
}

/** The id of the service that served the bars of runs made before they saved the provider (`hokma_market`). */
const SERVICE_ID = "hokma_market";

/** What the line of the data names: the name of the connected source, the provider as the run saved it, or the chart for the internal service id. */
export function sourceLabel(source: string, sources: DataSource[], chartLabel: string): string {
  const key = source.toLowerCase();
  const known = sources.find((s) => s.id.toLowerCase() === key || s.name.toLowerCase() === key);
  if (known) return known.name;
  return key === SERVICE_ID ? chartLabel : capital(source);
}

const capital = (word: string) => (word ? word[0]!.toUpperCase() + word.slice(1) : word);

interface Props {
  summary: QueryState<RunSummary>;
  trades: QueryState<RunTrades>;
  runId: number;
  /** The sources of bars connected now: the name the owner knows each one by. */
  sources?: DataSource[] | null;
}

type Cell = (stats: NonNullable<SideStats>) => string;

/** The tab Resumen (SPEC-064 2.2): the line of the data, then the figures of NinjaTrader's Strategy Analyzer in three columns: all, long and short trades. */
export function SummaryTab({ summary, trades, runId, sources }: Props) {
  const { t, locale } = useI18n();
  const [report, setReport] = useState(false);
  const none = t("verdict.sum.na");

  return (
    <QueryView state={trades} empty={<Empty>{t("verdict.sum.empty")}</Empty>}>
      {(data) => {
        const all: SideStats = data.by_side.all;
        const stats = summary.data?.stats;
        const figures = summary.data ? readFigures(summary.data) : null;
        const usd = (v: unknown) => formatUsd(toNumber(v), locale);
        const usd2 = (v: unknown) => {
          const n = formatNumber(toNumber(v), locale);
          return n === null ? null : `${n} USD`;
        };
        const pick = (key: string, format: (v: unknown) => string | null): Cell => (s) => format(s[key]) ?? none;
        const count = (v: unknown) => {
          const n = toNumber(v);
          return n === null ? null : n.toLocaleString(locale);
        };
        const ratio = (v: unknown) => formatNumber(toNumber(v), locale);
        const rows: [string, string, Cell][] = [
          ["net", t("verdict.sum.row.net"), pick("total_pnl_usd", usd)],
          ["gross", t("verdict.sum.row.gross"), (s) => `${usd(s.gross_profit_usd) ?? none} / ${usd(s.gross_loss_usd) ?? none}`],
          ["pf", t("verdict.sum.row.pf"), pick("profit_factor", ratio)],
          ["trades", t("verdict.sum.row.trades"), (s) => `${count(s.n_trades) ?? none} / ${formatShare(toNumber(s.win_rate), locale, 0) ?? none}`],
          ["avg", t("verdict.sum.row.avg"), pick("avg_pnl_usd", usd2)],
          ["avgWin", t("verdict.sum.row.avgWin"), pick("avg_win_usd", usd2)],
          ["avgLoss", t("verdict.sum.row.avgLoss"), pick("avg_loss_usd", usd2)],
          ["bigWin", t("verdict.sum.row.bigWin"), pick("largest_win_usd", usd)],
          ["bigLoss", t("verdict.sum.row.bigLoss"), pick("largest_loss_usd", usd)],
          ["streakWin", t("verdict.sum.row.streakWin"), pick("max_consecutive_wins", count)],
          ["streakLoss", t("verdict.sum.row.streakLoss"), pick("max_consecutive_losses", count)],
          ["costs", t("verdict.sum.row.costs"), pick("total_costs_usd", usd)],
          ["mae", t("verdict.sum.row.mae"), pick("avg_mae_usd", usd)],
          ["mfe", t("verdict.sum.row.mfe"), pick("avg_mfe_usd", usd)],
        ];
        const side = (s: SideStats, cell: Cell) => (s ? cell(s) : none);
        const fall = usd(data.max_drawdown_usd);
        const fallShare = formatShare(figures?.maxDrawdown ?? null, locale);
        const alone: [string, string, string][] = [
          ["sharpe", t("verdict.sum.row.sharpe"), formatNumber(figures?.sharpe, locale) ?? none],
          ["sortino", t("verdict.sum.row.sortino"), formatNumber(figures?.sortino, locale) ?? none],
          ["calmar", t("verdict.sum.row.calmar"), formatNumber(figures?.calmar, locale) ?? none],
          ["sqn", t("verdict.sum.row.sqn"), formatNumber(figure(stats, "sqn"), locale) ?? none],
        ];
        const source = sourceOf(summary.data);
        const spec = data.spec;
        return (
          <>
            <p className="p bt-dataline" data-line="data">
              {t("verdict.line.data", {
                source: source ? sourceLabel(source, sources ?? [], t("verdict.line.sourceChart")) : t("verdict.line.sourceUnknown"),
                contract: spec.instruments.join(", "),
                bar: spec.bar,
                from: formatDate(spec.start.slice(0, 10), locale),
                to: formatDate(spec.end.slice(0, 10), locale),
              })}
            </p>
            <table className="bt-table bt-sum" aria-label={t("verdict.tab.summary")}>
              <thead>
                <tr>
                  <th scope="col">{t("verdict.sum.col.figure")}</th>
                  <th scope="col">{t("verdict.sum.col.all")}</th>
                  <th scope="col">{t("verdict.sum.col.long")}</th>
                  <th scope="col">{t("verdict.sum.col.short")}</th>
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, 3).map(([key, label, cell]) => (
                  <tr key={key} data-row={key}>
                    <th scope="row">{label}</th>
                    <td>{side(all, cell)}</td>
                    <td>{side(data.by_side.long, cell)}</td>
                    <td>{side(data.by_side.short, cell)}</td>
                  </tr>
                ))}
                <tr data-row="drawdown">
                  <th scope="row">{t("verdict.sum.row.drawdown")}</th>
                  <td>{fall ? `${fall}${fallShare ? ` (${fallShare})` : ""}` : none}</td>
                  <td>{none}</td>
                  <td>{none}</td>
                </tr>
                {rows.slice(3).map(([key, label, cell]) => (
                  <tr key={key} data-row={key}>
                    <th scope="row">{label}</th>
                    <td>{side(all, cell)}</td>
                    <td>{side(data.by_side.long, cell)}</td>
                    <td>{side(data.by_side.short, cell)}</td>
                  </tr>
                ))}
                {alone.map(([key, label, value]) => (
                  <tr key={key} data-row={key}>
                    <th scope="row">{label}</th>
                    <td>{value}</td>
                    <td>{none}</td>
                    <td>{none}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="bt-report-link">
              <Button size="sm" onClick={() => setReport((open) => !open)} aria-expanded={report}>
                {report ? t("verdict.sum.reportHide") : t("verdict.sum.report")}
              </Button>
            </p>
            {report ? <ReportBlock runId={runId} /> : null}
          </>
        );
      }}
    </QueryView>
  );
}
