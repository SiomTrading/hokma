import { useEffect, useState } from "react";
import { useI18n } from "@/i18n";
import { deskConfigApi } from "../configApi";
import type { DeskStrategyVersion } from "../configTypes";
import { useDeskRuns } from "../useDeskRuns";
import { StrategyRuns } from "./config/StrategyRuns";

interface Props {
  deskId: number;
}

/**
 * The live switch of the strategies of a desk, on the desk itself (SPEC-046, desk part). It lists the versions the desk uses and, for each, the same switch per
 * account as Settings (same component, same endpoints, same state from `useDeskRuns`). It does not link versions (that stays in Settings) and it draws nothing
 * when the desk has none linked. The Sim-first rule (ADR-003) and the confirmation for a real account are the server's and the component's, unchanged.
 */
export function DeskLiveStrategies({ deskId }: Props) {
  const { t } = useI18n();
  const { runs, accounts, reload } = useDeskRuns(deskId);
  const [versions, setVersions] = useState<DeskStrategyVersion[]>([]);

  useEffect(() => {
    let alive = true;
    setVersions([]);
    deskConfigApi
      .strategyVersions(deskId)
      .then((rows) => alive && setVersions(Array.isArray(rows) ? rows : []))
      .catch(() => alive && setVersions([]));
    return () => {
      alive = false;
    };
  }, [deskId]);

  if (versions.length === 0) return null;
  return (
    <section className="desk-cfg-form desk-ops-live" aria-label={t("desks.ops.live.title")}>
      <div className="lbl">{t("desks.ops.live.title")}</div>
      <p className="hint">{t("desks.ops.live.sub")}</p>
      <ul className="desk-conn-list">
        {versions.map((v) => (
          <StrategyRuns key={v.registry_id} deskId={deskId} registryId={v.registry_id} name={v.display_name} accounts={accounts} runs={runs} onChanged={reload} />
        ))}
      </ul>
      <p className="hint desk-cfg-note">{t("desks.run.note")}</p>
    </section>
  );
}
