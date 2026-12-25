import { useEffect, useState } from "react";
import { Dot, Pill, Toggle } from "@/design";
import { useI18n } from "@/i18n";
import { deskConfigApi, failText } from "../../configApi";
import type { RunAccount, RunRisk, RunSize, SizeDefaults, StrategyRun } from "../../configTypes";

const SYMBOL = /^[A-Z]{1,6}$/;

/** What the owner typed, as the call needs it. Empty fields are "the default of the version" and are left out. */
export function sizeOf(symbol: string, contracts: string): { size: RunSize; valid: boolean } {
  const root = symbol.trim().toUpperCase();
  const count = contracts.trim();
  const symbolOk = root === "" || SYMBOL.test(root);
  const contractsOk = count === "" || /^[1-9][0-9]{0,4}$/.test(count);
  return { size: { ...(root ? { symbol: root } : {}), ...(count && contractsOk ? { contracts: Number(count) } : {}) }, valid: symbolOk && contractsOk };
}

const usd = (n: number) => n.toFixed(2);

/** The risk of one trade of one account for what is typed (SPEC-050 R13): the server works it out, here it is only asked again when a field or the account changes. */
function useRisk(deskId: number, registryId: string, accountId: number, size: RunSize, enabled: boolean) {
  const [risk, setRisk] = useState<RunRisk | null>(null);
  const symbol = size.symbol;
  const contracts = size.contracts;
  useEffect(() => {
    setRisk(null);
    if (!enabled || !symbol || !contracts) return;
    let stale = false;
    const timer = setTimeout(() => {
      deskConfigApi
        .runRisk(deskId, registryId, accountId, symbol, contracts)
        .then((next) => {
          if (!stale) setRisk(next);
        })
        .catch(() => {
          if (!stale) setRisk(null);
        });
    }, 250);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [deskId, registryId, accountId, symbol, contracts, enabled]);
  return risk;
}

interface Props {
  deskId: number;
  registryId: string;
  name: string;
  accounts: RunAccount[];
  runs: StrategyRun[];
  /** Called after every change, so the section reads the state again. */
  onChanged: () => void;
  /** The global zone turns on through its own step (link + account + live); the desk leaves it empty and uses its own door. Turning off is always the same call. */
  turnOn?: (account: RunAccount, size: RunSize) => Promise<unknown>;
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
  const [defaults, setDefaults] = useState<SizeDefaults | null>(null);
  const [symbol, setSymbol] = useState("");
  const [contracts, setContracts] = useState("");
  const mine = runs.filter((r) => r.registry_id === registryId);
  const stateOf = (accountId: number) => mine.find((r) => r.account_id === accountId);
  const anyLive = mine.some((r) => r.state === "running");
  const typed = sizeOf(symbol, contracts);
  const fixed = defaults?.fixed_size_in_code === true;

  // R12: the fields start with the symbol and the contracts of the version.
  useEffect(() => {
    let stale = false;
    deskConfigApi
      .versionDefaults(registryId)
      .then((next) => {
        if (stale) return;
        setDefaults(next);
        setSymbol(next.default_symbol ?? "");
        setContracts(next.default_contracts ? String(next.default_contracts) : "");
      })
      .catch(() => undefined);
    return () => {
      stale = true;
    };
  }, [registryId]);

  const change = async (account: RunAccount, next: boolean) => {
    if (next && account.real && !window.confirm(t("desks.run.confirmReal", { name, account: account.name }))) return;
    setBusy(account.id);
    setError(null);
    try {
      if (next) await (turnOn ? turnOn(account, typed.size) : deskConfigApi.runOn(deskId, registryId, account.id, typed.size));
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
      {accounts.length > 0 && !anyLive ? (
        <div className="desk-run-size">
          <label>
            <span>{t("desks.run.symbol")}</span>
            <input value={symbol} disabled={fixed} maxLength={6} aria-label={t("desks.run.symbolFor", { name })} onChange={(e) => setSymbol(e.target.value.toUpperCase())} />
          </label>
          <label>
            <span>{t("desks.run.contracts")}</span>
            <input
              value={contracts}
              disabled={fixed}
              inputMode="numeric"
              maxLength={5}
              aria-label={t("desks.run.contractsFor", { name })}
              onChange={(e) => setContracts(e.target.value.replace(/[^0-9]/g, ""))}
            />
          </label>
          {fixed ? (
            <p className="hint">{t("desks.run.fixedSize", { contracts: defaults?.default_contracts ?? 0, symbol: defaults?.default_symbol ?? "" })}</p>
          ) : null}
        </div>
      ) : null}
      {accounts.map((account) => (
        <AccountRow
          key={account.id}
          deskId={deskId}
          registryId={registryId}
          name={name}
          account={account}
          run={stateOf(account.id)}
          size={typed.size}
          sizeValid={typed.valid}
          busy={busy === account.id}
          flatten={flatten.has(account.id)}
          onFlatten={(on) =>
            setFlatten((now) => {
              const copy = new Set(now);
              if (on) copy.add(account.id);
              else copy.delete(account.id);
              return copy;
            })
          }
          onChange={(next) => void change(account, next)}
        />
      ))}
      {error ? (
        <p className="err" role="alert">
          {error}
        </p>
      ) : null}
    </li>
  );
}

interface RowProps {
  deskId: number;
  registryId: string;
  name: string;
  account: RunAccount;
  run: StrategyRun | undefined;
  size: RunSize;
  sizeValid: boolean;
  busy: boolean;
  flatten: boolean;
  onFlatten: (on: boolean) => void;
  onChange: (next: boolean) => void;
}

function AccountRow({ deskId, registryId, name, account, run, size, sizeValid, busy, flatten, onFlatten, onChange }: RowProps) {
  const { t } = useI18n();
  const state = run?.state ?? "stopped";
  const blocked = !account.orders_enabled || account.status !== "active";
  const detail = state === "error" ? (run?.error_detail ?? "") : (run?.last_event ?? "");
  const risk = useRisk(deskId, registryId, account.id, size, state !== "running" && sizeValid);
  const over = risk !== null && risk.ok === false && risk.cap_usd !== null && risk.risk_usd !== null;
  const turningOnBlocked = state !== "running" && (blocked || !sizeValid || over);
  const capText =
    over && risk.cap_source
      ? t(`desks.run.cap.${risk.cap_source}` as "desks.run.cap.max_risk_usd", { cap: usd(risk.cap_usd ?? 0), base: usd(risk.cap_base_usd ?? 0) })
      : "";
  return (
    <div className="desk-run-row" data-state={state}>
      <span className="desk-run-account">{account.name}</span>
      <Pill tone={account.real ? "warn" : "default"}>{account.real ? t("desks.run.kind.real") : t("desks.run.kind.sim")}</Pill>
      <span className="desk-run-state" title={detail || undefined}>
        <Dot live={state === "running"} color={state === "running" ? "var(--ok)" : state === "error" ? "var(--bad)" : "var(--t3)"} />
        <span>{t(`desks.run.state.${state}` as "desks.run.state.running")}</span>
      </span>
      {state === "running" ? (
        <label className="desk-run-flatten">
          <input type="checkbox" checked={flatten} onChange={(e) => onFlatten(e.target.checked)} />
          <span>{t("desks.run.flatten")}</span>
        </label>
      ) : null}
      <Toggle
        checked={state === "running"}
        disabled={busy || turningOnBlocked}
        title={blocked && state !== "running" ? t("desks.run.ordersOff") : over ? t("desks.run.riskBlocked") : undefined}
        label={t("desks.run.switch", { name, account: account.name })}
        onChange={onChange}
      />
      {state !== "running" && sizeValid && size.symbol && size.contracts ? (
        <p className="desk-run-risk hint" data-over={over ? "true" : "false"} style={over ? { color: "var(--bad)" } : undefined} role={over ? "alert" : undefined}>
          {risk === null || risk.risk_usd === null
            ? t("desks.run.riskNone")
            : over
              ? t("desks.run.riskOver", { usd: usd(risk.risk_usd), cap: capText })
              : t("desks.run.risk", { usd: usd(risk.risk_usd) })}
        </p>
      ) : null}
    </div>
  );
}
