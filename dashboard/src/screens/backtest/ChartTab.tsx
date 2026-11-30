import type { QueryState } from "@/api";
import { useI18n } from "@/i18n";
import { Empty, QueryView } from "./Block";
import { formatUsd, toNumber } from "./format";
import type { RunTrades } from "./types";

const WIDTH = 800;

/** The points of a series laid on a box: x in order, y between the lowest and the highest value. Display only: nothing here is a statistic. */
function line(values: number[], height: number, low: number, high: number): string {
  const span = high - low || 1;
  const last = Math.max(1, values.length - 1);
  return values.map((v, i) => `${((i / last) * WIDTH).toFixed(1)},${(height - ((v - low) / span) * height).toFixed(1)}`).join(" ");
}

/** The curve of the account and, under it, how far it is below its own highest point (SPEC-064 2.4). The fall is read from the curve in the browser. */
export function underwater(curve: number[]): number[] {
  let peak = -Infinity;
  return curve.map((v) => {
    peak = Math.max(peak, v);
    return v - peak;
  });
}

export function ChartTab({ trades }: { trades: QueryState<RunTrades> }) {
  const { t, locale } = useI18n();
  return (
    <QueryView state={trades} empty={<Empty>{t("verdict.chart.empty")}</Empty>}>
      {(data) => {
        const curve = data.equity.equity_usd.map((v) => toNumber(v)).filter((v): v is number => v !== null);
        if (curve.length < 2) return <Empty>{t("verdict.chart.empty")}</Empty>;
        const fall = underwater(curve);
        const low = Math.min(...curve);
        const high = Math.max(...curve);
        const deepest = Math.min(...fall);
        return (
          <div className="bt-chart">
            <p className="lbl">{t("verdict.chart.equity")}</p>
            <svg viewBox={`0 0 ${WIDTH} 240`} className="bt-chart-svg" role="img" aria-label={t("verdict.chart.equity")} preserveAspectRatio="none">
              <polyline className="bt-line-equity" points={line(curve, 240, low, high)} />
            </svg>
            <p className="p bt-hint">
              {formatUsd(low, locale)} / {formatUsd(high, locale)}
            </p>
            <p className="lbl">{t("verdict.chart.drawdown")}</p>
            <svg viewBox={`0 0 ${WIDTH} 120`} className="bt-chart-svg" role="img" aria-label={t("verdict.chart.drawdown")} preserveAspectRatio="none">
              <polyline className="bt-line-fall" points={line(fall, 120, deepest, 0)} />
            </svg>
            <p className="p bt-hint" data-chart="deepest">
              {t("verdict.chart.deepest", { value: formatUsd(deepest, locale) ?? "", max: formatUsd(toNumber(data.max_drawdown_usd), locale) ?? "" })}
            </p>
          </div>
        );
      }}
    </QueryView>
  );
}
