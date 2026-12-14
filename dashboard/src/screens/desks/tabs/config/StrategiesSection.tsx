import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { ErrorState, Loading, Toggle } from "@/design";
import { strategyBankApi } from "@/api/strategyBank";
import type { StrategyTree, TreeStrategy } from "@/api/strategyBank";
import type { RunAccount, StrategyRun } from "../../configTypes";
import { StrategyRuns } from "./StrategyRuns";
import { useI18n } from "@/i18n";
import { folderName, folderPath } from "../../../strategies/treeModel";
import { deskConfigApi, failText } from "../../configApi";

interface Props {
  deskId: number;
}

/**
 * The strategies this desk uses (1.5.0). The owner picks one or many, by strategy and version, from the same tree of the Strategies module; the desk is tied to those exact
 * versions. Turning one on or off is the owner's decision alone, here. Ben and the chat never do it.
 */
export function StrategiesSection({ deskId }: Props) {
  const { t } = useI18n();
  const [tree, setTree] = useState<StrategyTree | null>(null);
  const [on, setOn] = useState<Set<string> | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [runs, setRuns] = useState<StrategyRun[]>([]);
  const [accounts, setAccounts] = useState<RunAccount[]>([]);

  const loadRuns = useCallback(() => {
    deskConfigApi
      .runs(deskId)
      .then((body) => {
        setRuns(body.runs ?? []);
        setAccounts(body.accounts ?? []);
      })
      .catch(() => undefined);
  }, [deskId]);
  useEffect(() => {
    loadRuns();
    const timer = window.setInterval(loadRuns, 5000);
    return () => window.clearInterval(timer);
  }, [loadRuns]);

  const load = useCallback(() => {
    setLoadError(null);
    Promise.all([strategyBankApi.tree(), deskConfigApi.strategyVersions(deskId)])
      .then(([treeNow, rows]) => {
        setTree(treeNow);
        setOn(new Set(rows.map((r) => r.registry_id)));
      })
      .catch((cause: unknown) => setLoadError(failText(cause, t("desks.cfg.error.load"))));
  }, [deskId, t]);
  useEffect(load, [load]);

  const groups = useMemo(() => {
    if (!tree) return [];
    const name = (f: StrategyTree["folders"][number]) => folderName(f, t);
    const out = new Map<string, TreeStrategy[]>();
    for (const strategy of tree.strategies) {
      const place = strategy.folder_id === null ? t("strategies.unclassified") : folderPath(tree.folders, strategy.folder_id, name);
      out.set(place, [...(out.get(place) ?? []), strategy]);
    }
    return [...out.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([place, strategies]) => ({ place, strategies }));
  }, [tree, t]);

  const toggle = async (registryId: string, enabled: boolean) => {
    setBusy(registryId);
    setError(null);
    try {
      await deskConfigApi.setStrategyVersion(deskId, registryId, enabled);
      setOn((now) => {
        const next = new Set(now ?? []);
        if (enabled) next.add(registryId);
        else next.delete(registryId);
        return next;
      });
      strategyBankApi.tree().then(setTree).catch(() => undefined);
      loadRuns();
    } catch (cause) {
      setError(failText(cause, t("desks.cfg.error.strategy")));
    } finally {
      setBusy(null);
    }
  };

  if (loadError) return <ErrorState message={loadError} onRetry={load} />;
  if (tree === null || on === null) return <Loading label={t("desks.cfg.loading")} />;

  return (
    <div className="desk-cfg-form">
      <div className="lbl">{t("desks.cfg.strategies.title")}</div>
      <p className="hint">{t("desks.cfg.strategies.sub")}</p>
      {groups.length === 0 ? <p className="hint">{t("desks.cfg.strategies.empty")}</p> : null}
      {groups.map(({ place, strategies }) => (
        <section key={place} className="desk-strat-group" aria-label={place}>
          <h4 className="lbl">{place}</h4>
          <ul className="desk-conn-list">
            {strategies.flatMap((strategy) =>
              strategy.versions
                .filter((v) => v.strategy_id)
                .map((v) => {
                  const id = v.strategy_id as string;
                  const others = v.on_desks.filter((d) => d.desk_id !== deskId);
                  return (
                    <Fragment key={id}>
                      <li className="pane desk-conn">
                        <div className="desk-conn-text">
                          <b>{v.display_name}</b>
                          {others.length > 0 ? <span className="hint">{t("desks.cfg.strategies.also", { desks: others.map((d) => d.desk_name).join(", ") })}</span> : null}
                        </div>
                        <Toggle
                          checked={on.has(id)}
                          disabled={busy === id}
                          label={t("desks.cfg.strategies.use", { name: v.display_name })}
                          onChange={(next) => void toggle(id, next)}
                        />
                      </li>
                      {on.has(id) ? <StrategyRuns deskId={deskId} registryId={id} name={v.display_name} accounts={accounts} runs={runs} onChanged={loadRuns} /> : null}
                    </Fragment>
                  );
                }),
            )}
          </ul>
        </section>
      ))}
      {error ? (
        <p className="err" role="alert">
          {error}
        </p>
      ) : null}
      <p className="hint desk-cfg-note">{t("desks.cfg.strategies.note")}</p>
      <p className="hint desk-cfg-note">{t("desks.run.note")}</p>
    </div>
  );
}
