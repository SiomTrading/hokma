import { useCallback, useEffect, useState } from "react";
import { deskConfigApi } from "./configApi";
import type { RunAccount, StrategyRun } from "./configTypes";

const POLL_MS = 5000;

/**
 * The live state of the strategies of a desk (`desk_strategy_runs` through `GET /api/desks/{id}/runs`). One hook for every place that shows or changes it
 * (the Settings section and the Operations panel), so the state has a single source and the two never disagree: both read the server, and both read it again
 * after every change and every few seconds.
 */
export function useDeskRuns(deskId: number) {
  const [runs, setRuns] = useState<StrategyRun[]>([]);
  const [accounts, setAccounts] = useState<RunAccount[]>([]);

  const reload = useCallback(() => {
    deskConfigApi
      .runs(deskId)
      .then((body) => {
        setRuns(body.runs ?? []);
        setAccounts(body.accounts ?? []);
      })
      .catch(() => undefined);
  }, [deskId]);

  useEffect(() => {
    reload();
    const timer = window.setInterval(reload, POLL_MS);
    return () => window.clearInterval(timer);
  }, [reload]);

  return { runs, accounts, reload };
}
