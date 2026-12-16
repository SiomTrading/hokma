import { useEffect, useState } from "react";
import { useI18n } from "@/i18n";
import { deskConfigApi } from "./configApi";
import type { Nt8LocalStatus } from "./configTypes";

const CODES = ["no_store", "no_contract", "no_bars", "not_a_future"] as const;
const FUTURE = /^[A-Z0-9]{1,4}=F$/;

/** The reason a desk that uses NinjaTrader (local data) has nothing to read for a symbol (SPEC-048 US-3). Silent when the desk does not use the source, when the symbol is not a future
 * or when the data is there. One query per desk and symbol, no polling; a failed query shows nothing, the chart has its own errors. */
export function Nt8LocalNotice({ deskId, symbol }: { deskId: number; symbol: string }) {
  const { t } = useI18n();
  const [state, setState] = useState<{ key: string; status: Nt8LocalStatus } | null>(null);
  const key = `${deskId}|${symbol}`;

  useEffect(() => {
    if (!FUTURE.test(symbol)) return;
    let live = true;
    deskConfigApi
      .nt8Local(deskId, symbol)
      .then((status) => {
        if (live) setState({ key, status });
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [deskId, symbol, key]);

  if (!state || state.key !== key) return null;
  const { status } = state;
  if (!status.used || status.ok || !status.code) return null;
  const known = (CODES as readonly string[]).includes(status.code);
  const text = known ? t(`desks.nt8local.${status.code}`) : (status.reason ?? t("desks.nt8local.generic"));
  return (
    <div className="live-band warn" role="status" data-testid="nt8-local-notice" data-code={status.code}>
      <span>
        <b>{t("desks.nt8local.title")}</b> {text}
      </span>
    </div>
  );
}
