import { useEffect, useState } from "react";
import { Button, IconButton, Loading, Modal } from "@/design";
import { useI18n } from "@/i18n";
import { connectionErrorText, ibkrApi } from "./api";
import type { IbkrAccountEntry, IbkrAccountPanel, IbkrOrder, IbkrPosition } from "./types";

const DASH = "-";

type Format = (value: number | null | undefined, kind?: "money" | "number" | "percent") => string;

function makeFormat(locale: string): Format {
  const money = new Intl.NumberFormat(locale, { style: "currency", currency: "USD" });
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 4 });
  const percent = new Intl.NumberFormat(locale, { maximumFractionDigits: 2, signDisplay: "exceptZero" });
  return (value, kind = "money") => {
    if (value === null || value === undefined || Number.isNaN(value)) return DASH; // a value the broker did not send is a dash, never a zero
    return kind === "money" ? money.format(value) : kind === "percent" ? percent.format(value) + "%" : number.format(value);
  };
}

/** The balances IB Gateway gives: cash, equity and buying power. */
function balanceRows(account: IbkrAccountEntry, t: (key: string) => string): Array<{ key: string; label: string; value: number | null | undefined }> {
  return [
    { key: "cash", label: t("connections.ibkr.bal.cash"), value: account.cash },
    { key: "equity", label: t("connections.ibkr.bal.equity"), value: account.equity },
    { key: "buyingPower", label: t("connections.ibkr.bal.buyingPower"), value: account.buying_power },
  ];
}

/** Rows that name their account go to it; rows that do not are shown with the only account there is. */
function rowsOf<T extends { account_ref?: string }>(account: IbkrAccountEntry, panel: IbkrAccountPanel, all: T[] | undefined): T[] {
  const rows = all ?? [];
  const tagged = rows.filter((row) => row.account_ref !== undefined);
  return tagged.length > 0 ? tagged.filter((row) => row.account_ref === account.account_ref) : panel.accounts.length === 1 ? rows : [];
}

/** Panel "View account": balances, positions and open orders of each account, masked. One line says whether agents trade in it (orders switch). There is no order button. */
export function IbkrAccount() {
  const { t, locale } = useI18n();
  const [panel, setPanel] = useState<IbkrAccountPanel | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const fmt = makeFormat(locale);

  useEffect(() => {
    let alive = true;
    setError(null);
    ibkrApi.account().then(
      (data) => {
        if (alive) setPanel(data);
      },
      (cause: unknown) => {
        if (alive) setError(connectionErrorText(cause));
      },
    );
    return () => {
      alive = false;
    };
  }, [tick]);

  return (
    <div className="conn-account" data-testid="ibkr-account-panel">
      {panel ? (
        <p className="p conn-note" data-testid="ibkr-readonly">
          {t(panel.orders_enabled === true ? "connections.ibkr.acct.trading" : "connections.ibkr.acct.readOnly")}
        </p>
      ) : null}
      {error ? (
        <div className="conn-failure">
          <p className="conn-error" role="alert" data-testid="ibkr-account-error">
            {error}
          </p>
          <Button size="sm" onClick={() => setTick((n) => n + 1)}>
            {t("ui.error.retry")}
          </Button>
        </div>
      ) : panel === null ? (
        <Loading label={t("connections.loading")} />
      ) : (
        panel.accounts.map((account) => {
          const positions = rowsOf<IbkrPosition>(account, panel, panel.positions);
          const orders = rowsOf<IbkrOrder>(account, panel, panel.orders);
          return (
            <section key={account.account_ref} className="conn-account-card" aria-label={t("connections.ibkr.acct.account", { mask: account.mask })} data-testid={"ibkr-account-" + account.account_ref}>
              <h3 className="h2 mono">{t("connections.ibkr.acct.account", { mask: account.mask })}</h3>

              <div data-testid="ibkr-balances">
                <h4 className="lbl">{t("connections.ibkr.acct.balances")}</h4>
                <dl className="conn-balances">
                  {balanceRows(account, t).map((row) => (
                    <div key={row.key} className="conn-balance">
                      <dt className="p">{row.label}</dt>
                      <dd className="mono">{fmt(row.value)}</dd>
                    </div>
                  ))}
                </dl>
              </div>

              <div data-testid="ibkr-positions">
                <h4 className="lbl">{t("connections.ibkr.acct.positions")}</h4>
                {positions.length === 0 ? <p className="p">{t("connections.ibkr.acct.none")}</p> : <PositionsTable positions={positions} fmt={fmt} />}
              </div>

              <div data-testid="ibkr-orders">
                <h4 className="lbl">{t("connections.ibkr.acct.openOrders")}</h4>
                {orders.length === 0 ? <p className="p">{t("connections.ibkr.acct.none")}</p> : <OrdersTable orders={orders} fmt={fmt} />}
              </div>
            </section>
          );
        })
      )}
    </div>
  );
}

function PositionsTable({ positions, fmt }: { positions: IbkrPosition[]; fmt: Format }) {
  const { t } = useI18n();
  return (
    <div className="conn-table-wrap">
      <table className="conn-table">
        <thead>
          <tr>
            <th scope="col">{t("connections.ibkr.col.symbol")}</th>
            <th scope="col">{t("connections.ibkr.col.type")}</th>
            <th scope="col">{t("connections.ibkr.col.long")}</th>
            <th scope="col">{t("connections.ibkr.col.short")}</th>
            <th scope="col">{t("connections.ibkr.col.avgPrice")}</th>
            <th scope="col">{t("connections.ibkr.col.marketValue")}</th>
            <th scope="col">{t("connections.ibkr.col.dayPl")}</th>
            <th scope="col">{t("connections.ibkr.col.dayPlPct")}</th>
          </tr>
        </thead>
        <tbody>
          {positions.map((position, index) => (
            <tr key={(position.instrument?.symbol ?? "") + index}>
              <th scope="row" className="mono">
                {position.instrument?.symbol ?? DASH}
              </th>
              <td>{position.instrument?.assetType ?? DASH}</td>
              <td className="mono">{fmt(position.longQuantity, "number")}</td>
              <td className="mono">{fmt(position.shortQuantity, "number")}</td>
              <td className="mono">{fmt(position.averagePrice)}</td>
              <td className="mono">{fmt(position.marketValue)}</td>
              <td className="mono">{fmt(position.currentDayProfitLoss)}</td>
              <td className="mono">{fmt(position.currentDayProfitLossPercentage, "percent")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function OrdersTable({ orders, fmt }: { orders: IbkrOrder[]; fmt: Format }) {
  const { t, locale } = useI18n();
  const when = (value: string | undefined) => {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "short" }).format(date) : DASH;
  };
  return (
    <div className="conn-table-wrap">
      <table className="conn-table">
        <thead>
          <tr>
            <th scope="col">{t("connections.ibkr.col.symbol")}</th>
            <th scope="col">{t("connections.ibkr.col.instruction")}</th>
            <th scope="col">{t("connections.ibkr.col.quantity")}</th>
            <th scope="col">{t("connections.ibkr.col.orderType")}</th>
            <th scope="col">{t("connections.ibkr.col.price")}</th>
            <th scope="col">{t("connections.ibkr.col.stopPrice")}</th>
            <th scope="col">{t("connections.ibkr.col.duration")}</th>
            <th scope="col">{t("connections.ibkr.col.status")}</th>
            <th scope="col">{t("connections.ibkr.col.filled")}</th>
            <th scope="col">{t("connections.ibkr.col.remaining")}</th>
            <th scope="col">{t("connections.ibkr.col.entered")}</th>
          </tr>
        </thead>
        <tbody>
          {orders.map((order, index) => {
            const leg = order.orderLegCollection?.[0];
            return (
              <tr key={index}>
                <th scope="row" className="mono">
                  {order.orderLegCollection?.map((l) => l.instrument?.symbol).filter(Boolean).join(", ") || DASH}
                </th>
                <td>{leg?.instruction ?? DASH}</td>
                <td className="mono">{fmt(leg?.quantity, "number")}</td>
                <td>{order.orderType ?? DASH}</td>
                <td className="mono">{fmt(order.price)}</td>
                <td className="mono">{fmt(order.stopPrice)}</td>
                <td>{order.duration ?? DASH}</td>
                <td>{order.status ?? DASH}</td>
                <td className="mono">{fmt(order.filledQuantity, "number")}</td>
                <td className="mono">{fmt(order.remainingQuantity, "number")}</td>
                <td>{when(order.enteredTime)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** The panel in its own dialog, opened from the menu of the Interactive Brokers row. */
export function IbkrAccountDialog({ onClose }: { onClose: () => void }) {
  const { t } = useI18n();
  return (
    <Modal label={t("connections.ibkr.viewAccount")} onClose={onClose} className="conn-dialog">
      <div className="conn-dialog-body">
        <header className="conn-dialog-head">
          <h2 className="h1">{t("connections.ibkr.viewAccount")}</h2>
          <IconButton icon="close" label={t("connections.add.close")} onClick={onClose} />
        </header>
        <IbkrAccount />
      </div>
    </Modal>
  );
}
