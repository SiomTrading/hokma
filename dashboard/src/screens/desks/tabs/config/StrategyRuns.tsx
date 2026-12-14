import { useState } from "react";
import { Dot, Pill, Toggle } from "@/design";
import { useI18n } from "@/i18n";
import { deskConfigApi, failText } from "../../configApi";
import type { RunAccount, StrategyRun } from "../../configTypes";

interface Props {
  deskId: number;
  registryId: string;
  name: string;
  accounts: RunAccount[];
  runs: StrategyRun[];
  /** Called after every change, so the section reads the state again. */
  onChanged: () => void;
  /** The global zone turns on through its own step (link + account + live); the desk leaves it empty and uses its own door. Turning off is always the same call. */
  turnOn?: (account: RunAccount) => Promise<unknown>;
  /** False when the desk does not use the version yet (the global zone offers it): the pill says so. */
  linked?: boolean;
}

/**
 * The live switch of one linked version (SPEC-044): one switch per account of the desk. "Linked" (the desk uses the version) is not "Live" (it runs and takes its entries); the kind of
 * the account says whether it is the Sim or a real NinjaTrader account. Only the owner, here. Turning off leaves the position and the orders where they are unless the box is checked.
 */
export function StrategyRuns({ deskId, registryId, name, accounts, runs, onChanged, turnOn, linked = true }: Props) {
  const { t } = useI18n();
  const [busy, setBusy] = useState<number | null>(null);
  const [flatten, setFlatten] = useState<Set<number>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const mine = runs.filter((r) => r.registry_id === registryId);
  const stateOf = (accountId: number) => mine.find((r) => r.account_id === accountId);
  const anyLive = mine.some((r) => r.state === "running");

  const change = async (account: RunAccount, next: boolean) => {
    if (next && account.real && !window.confirm(t("desks.run.confirmReal", { name, account: account.name }))) return;
    setBusy(account.id);
    setError(null);
    try {
      if (next) await (turnOn ? turnOn(account) : deskConfigApi.runOn(deskId, registryId, account.id));
      else await deskConfigApi.runOff(deskId, registryId, account.id, flatten.has(account.id));
      setFlatten((now) => {
        const copy = new Set(now);
        copy.delete(account.id);
        return copy;
      });
      onChanged();
    } catch (cause) {
      setError(failText(cause, t("desks.run.error")));
      onChanged();
    } finally {
      setBusy(null);
    }
  };

  return (
    <li className="pane desk-run" aria-label={name}>
      <div className="desk-run-head">
        {linked ? <Pill tone="acc">{t("desks.run.linked")}</Pill> : null}
        {anyLive ? <Pill tone="ok">{t("desks.run.live")}</Pill> : null}
      </div>
      {accounts.length === 0 ? <p className="hint">{t("desks.run.noAccounts")}</p> : null}
      {accounts.map((account) => {
        const run = stateOf(account.id);
        const state = run?.state ?? "stopped";
        const blocked = !account.orders_enabled || account.status !== "active";
        const detail = state === "error" ? (run?.error_detail ?? "") : (run?.last_event ?? "");
        return (
          <div key={account.id} className="desk-run-row" data-state={state}>
            <span className="desk-run-account">{account.name}</span>
            <Pill tone={account.real ? "warn" : "default"}>{account.real ? t("desks.run.kind.real") : t("desks.run.kind.sim")}</Pill>
            <span className="desk-run-state" title={detail || undefined}>
              <Dot live={state === "running"} color={state === "running" ? "var(--ok)" : state === "error" ? "var(--bad)" : "var(--t3)"} />
              <span>{t(`desks.run.state.${state}` as "desks.run.state.running")}</span>
            </span>
            {state === "running" ? (
              <label className="desk-run-flatten">
                <input
                  type="checkbox"
                  checked={flatten.has(account.id)}
                  onChange={(e) =>
                    setFlatten((now) => {
                      const copy = new Set(now);
                      if (e.target.checked) copy.add(account.id);
                      else copy.delete(account.id);
                      return copy;
                    })
                  }
                />
                <span>{t("desks.run.flatten")}</span>
              </label>
            ) : null}
            <Toggle
              checked={state === "running"}
              disabled={busy === account.id || (blocked && state !== "running")}
              title={blocked && state !== "running" ? t("desks.run.ordersOff") : undefined}
              label={t("desks.run.switch", { name, account: account.name })}
              onChange={(next) => void change(account, next)}
            />
          </div>
        );
      })}
      {error ? (
        <p className="err" role="alert">
          {error}
        </p>
      ) : null}
    </li>
  );
}
