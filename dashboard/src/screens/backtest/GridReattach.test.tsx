import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocale, t } from "@/i18n";
import { mockApi } from "@/screens/system/testkit";
import { renderWithApp } from "@/test/utils";
import { BacktestScreen } from "./BacktestScreen";
import { resetOwnerGate } from "./api";
import { backtestRoutes } from "./testkit";

beforeEach(() => {
  setLocale("es");
  resetOwnerGate();
});
afterEach(() => vi.unstubAllGlobals());

const PROPS = { tabKey: "backtest", params: { strategy: "ema_cross_nq", version: "3" }, active: true };
const RUNNING = { running: true, run_id: "rabc123", done: 12, total: 81, seconds: 75.2, cancelling: false, last: null };
const ENDED = { running: false, run_id: null, done: 0, total: 0, seconds: 0, cancelling: false, last: { run_id: "rabc123", status: "done", optimization_id: 818, best: { fast: 8, slow: 20 } } };

describe("A grid that is running while the screen is opened (task 3435, bug 1310)", () => {
  it("builds the state again from the server: it says optimizing with its progress, shows Cancel, follows its log, and shows the result when it ends", async () => {
    let asked = 0;
    const calls = mockApi(
      backtestRoutes({
        "GET /api/verdict/progress/ema_cross_nq": () => (++asked <= 2 ? RUNNING : ENDED),
        "GET /api/verdict/log": { lines: [], last: 0 },
        "POST /api/verdict/cancel/ema_cross_nq": { cancelled: true },
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} />);
    expect(await screen.findByText(t("verdict.screen.optimizingProgress", { k: 12, n: 81, m: 1 }))).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("value", "12");
    expect(screen.getByRole("button", { name: t("verdict.screen.cancel") })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
    await waitFor(() => expect(calls.some((c) => c.path.startsWith("/api/verdict/log?token=rabc123"))).toBe(true));
    await waitFor(() => expect(screen.queryByRole("button", { name: t("verdict.screen.cancel") })).toBeNull(), { timeout: 8000 });
    expect(screen.getByRole("tab", { name: t("verdict.tab.optimization") })).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(calls.some((c) => c.path === "/api/verdict/optimizations/818/trials")).toBe(true));
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeEnabled();
  }, 15000);

  it("Cancel stops the grid of that run, not the one of another screen", async () => {
    const calls = mockApi(
      backtestRoutes({
        "GET /api/verdict/progress/ema_cross_nq": RUNNING,
        "GET /api/verdict/log": { lines: [], last: 0 },
        "POST /api/verdict/cancel/ema_cross_nq": { cancelled: true },
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} />);
    await userEvent.click(await screen.findByRole("button", { name: t("verdict.screen.cancel") }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path === "/api/verdict/cancel/ema_cross_nq?run_id=rabc123")).toBe(true));
  });

  it("with no grid running it opens as always", async () => {
    mockApi(backtestRoutes({ "GET /api/verdict/progress/ema_cross_nq": { running: false, run_id: null, done: 0, total: 0, seconds: 0, last: null } }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await screen.findByRole("button", { name: t("verdict.cfg.execute") });
    expect(screen.queryByRole("button", { name: t("verdict.screen.cancel") })).toBeNull();
    expect(screen.getByRole("tab", { name: t("verdict.tab.summary") })).toHaveAttribute("aria-selected", "true");
  });
});
