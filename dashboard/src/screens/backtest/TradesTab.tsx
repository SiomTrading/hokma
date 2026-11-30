import type { QueryState } from "@/api";
import { useI18n } from "@/i18n";
import { Empty, QueryView } from "./Block";
import { formatDateTime, formatNumber, toNumber } from "./format";
import type { RunTrades } from "./types";

/** The tab Operaciones (SPEC-064 2.3): one row per trade, as the run saved it. An operation still open at the end has no exit. */
export function TradesTab({ trades }: { trades: QueryState<RunTrades> }) {
  const { t, locale } = useI18n();
  const number = (value: string | null) => formatNumber(toNumber(value), locale) ?? "";
  return (
    <QueryView state={trades} empty={<Empty>{t("verdict.trades.empty")}</Empty>}>
      {(data) =>
        data.trades.length === 0 ? (
          <Empty>{t("verdict.trades.none")}</Empty>
        ) : (
          <>
            {data.truncated ? <p className="p bt-hint">{t("verdict.trades.truncated", { n: data.trades.length })}</p> : null}
            <div className="bt-scroll">
              <table className="bt-table bt-trades" aria-label={t("verdict.tab.trades")}>
                <thead>
                  <tr>
                    <th scope="col">{t("verdict.trades.col.entry")}</th>
                    <th scope="col">{t("verdict.trades.col.exit")}</th>
                    <th scope="col">{t("verdict.trades.col.side")}</th>
                    <th scope="col">{t("verdict.trades.col.qty")}</th>
                    <th scope="col">{t("verdict.trades.col.entryPrice")}</th>
                    <th scope="col">{t("verdict.trades.col.exitPrice")}</th>
                    <th scope="col">{t("verdict.trades.col.pnl")}</th>
                    <th scope="col">{t("verdict.trades.col.costs")}</th>
                    <th scope="col">{t("verdict.trades.col.mae")}</th>
                    <th scope="col">{t("verdict.trades.col.mfe")}</th>
                    <th scope="col">{t("verdict.trades.col.entryTag")}</th>
                    <th scope="col">{t("verdict.trades.col.exitTag")}</th>
                  </tr>
                </thead>
                <tbody>
                  {data.trades.map((trade, index) => (
                    <tr key={index} data-side={trade.side}>
                      <td>{formatDateTime(trade.entry_at, locale)}</td>
                      <td>{trade.exit_at ? formatDateTime(trade.exit_at, locale) : ""}</td>
                      <td>{t(`verdict.trades.side.${trade.side}`)}</td>
                      <td>{toNumber(trade.qty)?.toLocaleString(locale) ?? trade.qty}</td>
                      <td>{number(trade.entry_price)}</td>
                      <td>{number(trade.exit_price)}</td>
                      <td className={toNumber(trade.pnl_usd) !== null && (toNumber(trade.pnl_usd) as number) < 0 ? "down" : "up"}>{number(trade.pnl_usd)}</td>
                      <td>{number(trade.costs_usd)}</td>
                      <td>{number(trade.mae_usd)}</td>
                      <td>{number(trade.mfe_usd)}</td>
                      <td>{trade.entry_tag ?? ""}</td>
                      <td>{trade.exit_tag ?? ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )
      }
    </QueryView>
  );
}
