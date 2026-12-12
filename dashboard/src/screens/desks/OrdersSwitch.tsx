import { useState } from "react";
import { ApiError } from "@/api";
import { Toggle } from "@/design";
import { useI18n } from "@/i18n";
import { accountsApi } from "./accountsApi";
import type { Broker } from "./accountsApi";

/** Switch of the orders of a real broker (SPEC-015 18.2 point 13). On when the broker is connected (1.8.9); the owner turns it off here, in Connections and in the Broker tab. One line of risk under it, no extra step. */
export function OrdersSwitch({ broker, onChanged }: { broker: Broker; onChanged: (next: Broker) => void }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const on = broker.orders_enabled === true;
  const change = async (enabled: boolean) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await accountsApi.setOrdersEnabled(broker.id, enabled);
      onChanged({ ...broker, ...updated, orders_enabled: updated.orders_enabled ?? enabled });
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : t("desks.accounts.error"));
    }
    setBusy(false);
  };
  return (
    <div className="brk-orders">
      <div className="brk-orders-row">
        <span className="lbl">{t("desks.broker.schwab.ordersToggle")}</span>
        <Toggle checked={on} disabled={busy} label={t("desks.broker.schwab.ordersToggle")} onChange={(next) => void change(next)} />
      </div>
      <p className="brk-cost-note" data-testid="orders-risk">{t("desks.broker.schwab.ordersRisk")}</p>
      {error ? <span className="err" role="alert">{error}</span> : null}
    </div>
  );
}

