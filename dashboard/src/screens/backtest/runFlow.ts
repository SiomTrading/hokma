import { ApiError } from "@/api";
import { verdictApi } from "./api";
import type { OptimizeRequest, RunRequest } from "./types";

/** What Run asks for (SPEC-064 2.1): a plain backtest, or a grid first. */
export interface Plan {
  mode: "run" | "optimize";
  base: RunRequest;
  /** The axes of the grid; only with `optimize`. */
  space?: OptimizeRequest["space"];
}

export type Phase = "optimizing" | "running";

export interface Hooks {
  phase: (phase: Phase) => void;
  /** The grid was saved: its id. */
  optimized: (optId: number) => void;
  /** The new run was saved: its id. */
  ran: (runId: number) => void;
  /** The account went to zero in the run: its results are shown, but a run like that cannot be audited, so it is not evaluated. */
  blown: () => void;
}

/**
 * The order of Run. Always a NEW backtest, with the data asked again, and only after it the evaluation of the version, which reads the latest run, so it is the one just made.
 * A grid goes first when asked: the new run then uses the best point of the grid. Nothing here evaluates an old run. Answers the id of the evaluation job.
 */
export async function execute(plan: Plan, hooks: Hooks): Promise<number | null> {
  let params = plan.base.params;
  if (plan.mode === "optimize" && plan.space) {
    hooks.phase("optimizing");
    const found = await verdictApi.optimize({ ...plan.base, space: plan.space });
    if (!found.best) throw new ApiError(400, "no_valid_trial", "");
    hooks.optimized(found.run_id);
    params = { ...plan.base.params, ...found.best.params };       // what the grid leaves fixed (the contracts) stays with the best point
  }
  hooks.phase("running");
  const ran = await verdictApi.run({ ...plan.base, params });
  // A run that did not finish says why and stops here: evaluating then would judge an older run and show its results as if they were this one (1.8.6).
  if (ran.status !== "done" && ran.status !== "account_blown") throw new ApiError(422, "run_failed", ran.message ?? "");
  hooks.ran(ran.run_id);
  if (ran.status === "account_blown") {
    hooks.blown();
    return null;
  }
  const started = await verdictApi.evaluate(plan.base.strategy_id, plan.base.version);
  return typeof started?.job_id === "number" ? started.job_id : null;
}
