import { useCallback, useEffect, useState } from "react";
import { ErrorState, Loading, Pill } from "@/design";
import { useI18n } from "@/i18n";
import { strategyLiveApi } from "@/api/strategyBank";
import type { LiveVersion } from "@/api/strategyBank";
import { failText } from "../desks/configApi";
import { StrategyRuns } from "../desks/tabs/config/StrategyRuns";

/** How often the list asks the server for the live state (ms). */
export const LIVE_POLL_MS = 5000;

function Row({ version, onChanged }: { version: LiveVersion; onChanged: () => void }) {
  const { t } = useI18n();
  const running = version.live[0]?.desk_id;
  const [picked, setPicked] = useState<number | null>(null);
  const deskId = picked ?? running ?? version.desks.find((d) => d.linked)?.desk_id ?? version.desks[0]?.desk_id ?? null;
  const desk = version.desks.find((d) => d.desk_id === deskId);
  return (
    <section className="pane strm-live-row" aria-label={version.display_name}>
      <div className="strm-live-head">
        <b>{version.display_name}</b>
        <Pill tone={version.state === "running" ? "ok" : "default"}>{version.state === "running" ? t("desks.run.live") : t("strategies.live.off")}</Pill>
      </div>
      {version.live.map((r) => (
        <span key={`${r.desk_id}-${r.account_id}`} className="hint">
          {t("strategies.live.runsOn", { desk: r.desk_name, account: r.account_name ?? String(r.account_id) })}
        </span>
      ))}
      {desk === undefined ? (
        <p className="hint">{t("strategies.live.noDesks")}</p>
      ) : (
        <>
          <label className="strm-live-desk">
            <span>{t("strategies.live.desk")}</span>
            <select value={desk.desk_id} onChange={(e) => setPicked(Number(e.target.value))} aria-label={t("strategies.live.deskFor", { name: version.display_name })}>
              {version.desks.map((d) => (
                <option key={d.desk_id} value={d.desk_id}>
                  {d.desk_name}
                </option>
              ))}
            </select>
          </label>
          <ul className="desk-conn-list">
            <StrategyRuns
              deskId={desk.desk_id}
              registryId={version.registry_id}
              name={version.display_name}
              accounts={desk.accounts}
              runs={version.runs.filter((r) => r.desk_id === desk.desk_id)}
              linked={desk.linked}
              onChanged={onChanged}
              turnOn={(account, size) => strategyLiveApi.on(version.registry_id, desk.desk_id, account.id, size)}
            />
          </ul>
        </>
      )}
    </section>
  );
}

/**
 * The on/off of the approved versions from the global zone (SPEC-046, option A). The same switch of the desk (StrategyRuns): turning on links the version to the desk, ties the account and runs
 * in one step, all or nothing; turning off is the same call of the desk and it does not unlink. Only the owner, here. The chat and the agents have no way to do it.
 */
export function LiveStrategies({ active = true }: { active?: boolean }) {
  const { t } = useI18n();
  const [rows, setRows] = useState<LiveVersion[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const read = useCallback(() => {
    strategyLiveApi
      .list()
      .then((next) => {
        setRows(next);
        setError(null);
      })
      .catch((cause: unknown) => setError(failText(cause, t("strategies.live.error"))));
  }, [t]);
  useEffect(read, [read]);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => {
      if (document.visibilityState !== "hidden") read();
    }, LIVE_POLL_MS);
    return () => clearInterval(timer);
  }, [active, read]);
  if (error && rows === null) return <ErrorState message={error} onRetry={read} />;
  if (rows === null) return <Loading />;
  return (
    <div className="strm-live" data-testid="strategies-live">
      {rows.length === 0 ? <p className="hint">{t("strategies.live.empty")}</p> : null}
      {rows.map((v) => (
        <Row key={v.registry_id} version={v} onChanged={read} />
      ))}
      <p className="hint desk-cfg-note">{t("desks.run.note")}</p>
    </div>
  );
}
