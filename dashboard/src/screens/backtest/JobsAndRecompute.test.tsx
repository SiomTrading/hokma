import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocale, t } from "@/i18n";
import { mockApi } from "@/screens/system/testkit";
import { renderWithApp } from "@/test/utils";
import { BacktestScreen, POLL_MS } from "./BacktestScreen";
import { resetOwnerGate, verdictApi } from "./api";
import { QUESTIONS, SUMMARY, TRADES, backtestRoutes, makeVerdict } from "./testkit";
import type { JobStatus } from "./types";

beforeEach(() => {
  setLocale("es");
  resetOwnerGate();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const PROPS = { tabKey: "backtest", params: { strategy: "ema_cross_nq", version: "3" }, active: true };

const job = (over: Partial<JobStatus>): JobStatus => ({
  job_id: 9,
  kind: "verdict",
  strategy_id: "ema_cross_nq",
  version: 3,
  state: "running",
  done: 0,
  total: 0,
  verdict_id: null,
  error: null,
  ...over,
});

const suggestion = () => t("verdict.variant.no_go") + ". " + t("verdict.questions.open.one");

/** The routes of the version with a run and an evaluation, plus what Run calls. */
function routes(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return backtestRoutes({
    "POST /api/verdict/run": { run_id: 913, status: "done" },
    "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" },
    ...extra,
  });
}

const execute = async (user: ReturnType<typeof userEvent.setup>) => user.click(await screen.findByRole("button", { name: t("verdict.cfg.execute") }));
const tick = async () => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS + 100);
  });
};

describe("An evaluation that fails or has not counted its neighbors yet", () => {
  it("a failed job stops the wait and shows the classified error in words", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockApi(routes({ "GET /api/verdict/jobs/9": job({ state: "failed", error: { code: "data_changed", message: "data_changed: the bars changed" } }) }));
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderWithApp(<BacktestScreen {...PROPS} />);
    await screen.findByText(suggestion());
    await execute(user);
    await tick();
    expect(await screen.findByText(t("verdict.error.code.data_changed"), { exact: false })).toHaveAttribute("role", "alert");   // the sentence of the code, then the cause that the server gave
    expect(screen.queryByText(t("verdict.screen.evaluating"))).toBeNull();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeEnabled();
  });

  it("an error code the screen does not know falls back to the generic sentence", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockApi(routes({ "GET /api/verdict/jobs/9": job({ state: "failed", error: { code: "something_new", message: "something_new: x" } }) }));
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderWithApp(<BacktestScreen {...PROPS} />);
    await screen.findByText(suggestion());
    await execute(user);
    await tick();
    expect(await screen.findByText(t("verdict.error.generic"), { exact: false })).toHaveAttribute("role", "alert");
  });

  it("with total 0 it says it is preparing, never 0 of 0, and then shows the count", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let current = job({ state: "running", done: 0, total: 0 });
    mockApi(routes({ "GET /api/verdict/jobs/9": () => current }));
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderWithApp(<BacktestScreen {...PROPS} />);
    await screen.findByText(suggestion());
    await execute(user);
    await tick();
    expect(await screen.findByText(t("verdict.screen.preparing"))).toBeInTheDocument();
    expect(screen.queryByText(t("verdict.screen.progress", { k: 0, n: 0 }))).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    current = job({ state: "running", done: 2, total: 8 });
    await tick();
    expect(await screen.findByText(t("verdict.screen.progress", { k: 2, n: 8 }))).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("value", "2");
  });

  it("Run says it is running the backtest while it runs, evaluates that run and shows it when the verdict is done", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let step = 0;
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const calls = mockApi(
      routes({
        "GET /api/verdict/ema_cross_nq/3": () => (step === 0 ? makeVerdict() : makeVerdict({ verdict_id: 78, runs: { run: 913, walkforward: null, optimize: null, montecarlo: null } })),
        "POST /api/verdict/run": async () => {
          await gate;
          step = 1;
          return { run_id: 913, status: "done" };
        },
        "GET /api/verdict/jobs/9": () => (step === 1 ? job({ state: "running" }) : job({ state: "done", verdict_id: 78 })),
        "GET /api/verdict/runs/913/summary": SUMMARY,
        "GET /api/verdict/runs/913/trades": { ...TRADES, run_id: 913 },
      }),
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderWithApp(<BacktestScreen {...PROPS} />);
    await screen.findByText(suggestion());
    await execute(user);
    expect(await screen.findByText(t("verdict.screen.running"))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
    expect(screen.getByText(suggestion())).toBeInTheDocument();                         // the old evaluation stays in view
    release?.();
    expect(await screen.findByText(t("verdict.screen.evaluating"))).toBeInTheDocument();
    await waitFor(() => expect(calls.some((c) => c.path === "/api/verdict/runs/913/trades")).toBe(true));        // the new run is on screen before its verdict
    step = 2;
    await tick();
    await waitFor(() => expect(screen.queryByText(t("verdict.screen.evaluating"))).toBeNull());
    expect(calls.filter((c) => c.method === "POST" && !c.path.endsWith("/conversation")).map((c) => c.path)).toEqual(["/api/verdict/run", "/api/verdict/ema_cross_nq/3/evaluate"]);
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(screen.getByRole("tab", { name: t("verdict.tab.reviews") }));
    const fold = document.querySelector('[data-fold="verdict"]') as HTMLElement;
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(fold.querySelector("summary") as HTMLElement);
    expect(await screen.findByText(new RegExp(t("verdict.header.run", { run: 913 })))).toBeInTheDocument();
  });

  it("a done job brings the new verdict in", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let step = 0;
    mockApi(
      routes({
        "GET /api/verdict/ema_cross_nq/3": () => (step === 0 ? makeVerdict() : makeVerdict({ verdict_id: 77, verdict: "go" })),
        "POST /api/verdict/run": () => {
          step = 1;
          return { run_id: 913, status: "done" };
        },
        "GET /api/verdict/jobs/9": job({ state: "done", done: 8, total: 8, verdict_id: 77 }),
        "GET /api/verdict/runs/913/summary": SUMMARY,
        "GET /api/verdict/runs/913/trades": { ...TRADES, run_id: 913 },
      }),
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderWithApp(<BacktestScreen {...PROPS} />);
    await screen.findByText(suggestion());
    await execute(user);
    await tick();
    await screen.findByText(new RegExp(t("verdict.variant.go")));
    expect(screen.queryByText(t("verdict.screen.evaluating"))).toBeNull();
  });
});

describe("A recompute that takes longer than 30 seconds", () => {
  it("the request is made with no timeout, so the client never cuts it short", async () => {
    vi.useFakeTimers();
    let signal: AbortSignal | undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        signal = init?.signal ?? undefined;
        await new Promise((resolve) => setTimeout(resolve, 90_000));
        return new Response(JSON.stringify(makeVerdict()), { status: 200, headers: { "Content-Type": "application/json" } });
      }),
    );
    const pending = verdictApi.recompute(41, "thresholds");
    await vi.advanceTimersByTimeAsync(31_000);
    expect(signal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(60_000);
    await expect(pending).resolves.toMatchObject({ verdict_id: 41 });
  });

  it("the sheet of questions shows that it is recomputing while the server works, then the new verdict", async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    mockApi(
      routes({
        "GET /api/verdict/ema_cross_nq/3/questions": QUESTIONS,
        "POST /api/verdict/ema_cross_nq/3/answers": { saved: 1 },
        "POST /api/verdict/41/recompute": async () => {
          await gate;
          return makeVerdict({ verdict: "review", verdict_id: 42 });
        },
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} />);
    await screen.findByText(suggestion());
    await userEvent.click(screen.getAllByRole("button", { name: t("verdict.questions.answer") })[0] as HTMLElement);
    await userEvent.click(await screen.findByRole("button", { name: t("verdict.q.confirm") }));
    expect(await screen.findByText(t("verdict.recomputing"))).toBeInTheDocument();
    expect(within(document.querySelector(".bt-center") as HTMLElement).queryByRole("alert")).toBeNull();      // the chat on the right has its own state
    release?.();
    await screen.findByText(new RegExp(t("verdict.variant.review")));
    expect(screen.queryByText(t("verdict.recomputing"))).toBeNull();
  });
});

