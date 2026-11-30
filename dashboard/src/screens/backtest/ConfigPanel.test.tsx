import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocale, t } from "@/i18n";
import { mockApi } from "@/screens/system/testkit";
import type { Call } from "@/screens/system/testkit";
import { renderWithApp } from "@/test/utils";
import { BacktestScreen } from "./BacktestScreen";
import { resetOwnerGate } from "./api";
import { backtestRoutes, fail } from "./testkit";

beforeEach(() => {
  setLocale("es");
  resetOwnerGate();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const PROPS = { tabKey: "backtest", params: { strategy: "ema_cross_nq", version: "3" }, active: true };
const DAY = new Date().toISOString().slice(0, 10);
const writes = (calls: Call[]) => calls.filter((c) => c.method === "POST" && !c.path.endsWith("/conversation"));
const ready = async () => screen.findByRole("textbox", { name: "fast " + t("verdict.cfg.param.value") });

describe("Panel Configuracion", () => {
  it("shows a line per PARAM of the strategy with the value of its last run, and min, max and step when the mode is Optimizar", async () => {
    mockApi(backtestRoutes());
    renderWithApp(<BacktestScreen {...PROPS} />);
    expect(await ready()).toHaveValue("12");
    expect(screen.getByRole("textbox", { name: "slow " + t("verdict.cfg.param.value") })).toHaveValue("40");
    expect(screen.getByRole("textbox", { name: t("verdict.cfg.instrument") })).toHaveValue("CONT:NQ");
    expect(screen.getByRole("combobox", { name: t("verdict.cfg.bar") })).toHaveValue("5m");
    expect(screen.getByLabelText(t("verdict.cfg.to"))).toHaveValue(DAY);
    expect((document.querySelector(".bt-config-adv") as HTMLDetailsElement).open).toBe(false);
    await userEvent.click(screen.getByRole("radio", { name: t("verdict.cfg.mode.optimize") }));
    for (const [name, low, high, step] of [["fast", "5", "20", "1"], ["slow", "20", "60", "5"]] as const) {
      expect(screen.getByRole("textbox", { name: name + " " + t("verdict.cfg.param.min") })).toHaveValue(low);
      expect(screen.getByRole("textbox", { name: name + " " + t("verdict.cfg.param.max") })).toHaveValue(high);
      expect(screen.getByRole("textbox", { name: name + " " + t("verdict.cfg.param.step") })).toHaveValue(step);
    }
  });

  it("Ejecutar in Backtest runs a NEW backtest with the panel and only then evaluates, in that order", async () => {
    const calls = mockApi(backtestRoutes({ "POST /api/verdict/run": { run_id: 913, status: "done" }, "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" } }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await userEvent.clear(await ready());
    await userEvent.type(await ready(), "14");
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls).map((c) => c.path)).toEqual(["/api/verdict/run", "/api/verdict/ema_cross_nq/3/evaluate"]));
    expect(writes(calls)[0]?.body).toEqual({
      strategy_id: "ema_cross_nq", version: 3, instruments: ["CONT:NQ"], bar: "5m", start: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), end: DAY, capital_usd: 100000, fee_table: "ibkr_futures",
      params: { fast: 14, slow: 40 },
    });
    expect(calls.some((c) => c.path.endsWith("/rerun") || c.path.endsWith("/recompute"))).toBe(false);
    expect(await screen.findByText(t("verdict.screen.evaluating"))).toBeInTheDocument();
  });

  it("Ejecutar in Optimizar sends the grid, then runs the BEST point and then evaluates", async () => {
    const calls = mockApi(
      backtestRoutes({
        "POST /api/verdict/optimize": { run_id: 819, status: "done", best: { params: { fast: 8, slow: 20 }, status: "done", objective: 1, run_id: 5, source: "run", error: null } },
        "POST /api/verdict/run": { run_id: 914, status: "done" },
        "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" },
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    await userEvent.click(screen.getByRole("radio", { name: t("verdict.cfg.mode.optimize") }));
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls).map((c) => c.path)).toEqual(["/api/verdict/optimize", "/api/verdict/run", "/api/verdict/ema_cross_nq/3/evaluate"]));
    const [grid, ran] = writes(calls);
    expect((grid?.body as { space: unknown }).space).toEqual({
      axes: [
        { name: "fast", kind: "int", low: 5, high: 20, step: 1 },
        { name: "slow", kind: "int", low: 20, high: 60, step: 5 },
      ],
    });
    expect((ran?.body as { params: unknown }).params).toEqual({ fast: 8, slow: 20 });
  });

  it("when the run fails it says why and never evaluates", async () => {
    const calls = mockApi(backtestRoutes({ "POST /api/verdict/run": () => fail(400, "bad_input", "instrument: not a contract") }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    expect(await screen.findByText("instrument: not a contract")).toHaveAttribute("role", "alert");
    expect(writes(calls).map((c) => c.path)).toEqual(["/api/verdict/run"]);
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeEnabled();
  });

  it("a number that is not one turns Ejecutar off and says what to check", async () => {
    mockApi(backtestRoutes());
    renderWithApp(<BacktestScreen {...PROPS} />);
    await userEvent.clear(await screen.findByRole("textbox", { name: "Capital (USD)" }).catch(() => screen.getByLabelText(t("verdict.cfg.capital"))));
    await userEvent.type(screen.getByLabelText(t("verdict.cfg.capital")), "abc");
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
    expect(screen.getByText(t("verdict.cfg.invalid"))).toBeInTheDocument();
  });

  it("a strategy with no PARAMS shows the values of its last run, fixed, and cannot be optimized", async () => {
    mockApi(backtestRoutes({ "GET /api/verdict/strategies/ema_cross_nq/params": [] }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    expect(await ready()).toHaveValue("12");
    expect(screen.getByText(t("verdict.cfg.params.last"))).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: t("verdict.cfg.mode.optimize") })).toBeDisabled();
  });

  it("an approved strategy that never ran is in the selector, as version 1, with nothing from a last run", async () => {
    const calls = mockApi(
      backtestRoutes({
        "GET /api/strategy-code": { rows: [{ registry_id: "u_str012_v3", version: 3, stage: "owner_reviewed" }] },
        "GET /api/verdict/strategies/u_str012_v3/params": [{ name: "length", kind: "int", low: 5, high: 50, step: 5, choices: [], default: 20 }],
        "GET /api/verdict/u_str012_v3/1": () => fail(404, "no_run", "none"),
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} params={{}} />);
    const select = await screen.findByRole("combobox", { name: t("verdict.select.label") });
    await waitFor(() => expect(within(select).getByRole("option", { name: "u_str012_v3 v1 (sin corrida)" })).toBeInTheDocument());
    expect(calls.some((c) => c.path === "/api/strategy-code?stage=owner_reviewed")).toBe(true);
    await userEvent.selectOptions(select, "u_str012_v3@1");
    expect(await screen.findByRole("textbox", { name: "length " + t("verdict.cfg.param.value") })).toHaveValue("20");
    expect(screen.getByRole("textbox", { name: t("verdict.cfg.instrument") })).toHaveValue("CONT:NQ");
    expect(screen.getByLabelText(t("verdict.cfg.capital"))).toHaveValue("100000");
  });
});
