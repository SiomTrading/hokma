import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocale, t } from "@/i18n";
import { mockApi } from "@/screens/system/testkit";
import type { Call } from "@/screens/system/testkit";
import { renderWithApp } from "@/test/utils";
import { BacktestScreen } from "./BacktestScreen";
import { resetOwnerGate } from "./api";
import { CONFIG_WIDTH_DEFAULT } from "./configPrefs";
import { AXES, FEE_TABLES, STRATEGIES, backtestRoutes, fail, makeVerdict } from "./testkit";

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

describe("Settings panel", () => {
  it("shows a line per PARAM of the strategy with the value of its last run, and min, max and step when the mode is Optimizar", async () => {
    mockApi(backtestRoutes());
    renderWithApp(<BacktestScreen {...PROPS} />);
    expect(await ready()).toHaveValue("12");
    expect(screen.getByRole("textbox", { name: "slow " + t("verdict.cfg.param.value") })).toHaveValue("40");
    expect(screen.getByText("NQ (cont.)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "5m" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByLabelText(t("verdict.cfg.to"))).toHaveValue(DAY);
    expect((document.querySelector(".bt-config-adv") as HTMLDetailsElement).open).toBe(false);
    await userEvent.click(screen.getByRole("radio", { name: t("verdict.cfg.mode.optimize") }));
    for (const [name, low, high, step] of [["fast", "10", "14", "1"], ["slow", "30", "50", "5"]] as const) {
      expect(screen.getByRole("textbox", { name: name + " " + t("verdict.cfg.param.min") })).toHaveValue(low);
      expect(screen.getByRole("textbox", { name: name + " " + t("verdict.cfg.param.max") })).toHaveValue(high);
      expect(screen.getByRole("textbox", { name: name + " " + t("verdict.cfg.param.step") })).toHaveValue(step);
    }
  });

  it("Run in Backtest runs a NEW backtest with the panel and only then evaluates, in that order", async () => {
    const calls = mockApi(backtestRoutes({ "POST /api/verdict/run": { run_id: 913, status: "done" }, "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" } }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await userEvent.clear(await ready());
    await userEvent.type(await ready(), "14");
    await waitFor(() => expect(screen.getByRole("combobox", { name: t("verdict.cfg.source") })).toHaveValue("schwab"));
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls).map((c) => c.path)).toEqual(["/api/verdict/run", "/api/verdict/ema_cross_nq/3/evaluate"]));
    expect(writes(calls)[0]?.body).toEqual({
      strategy_id: "ema_cross_nq", version: 3, instruments: ["CONT:NQ"], bar: "5m", start: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), end: DAY, capital_usd: 100000, fee_table: "ibkr_futures",
      params: { fast: 14, slow: 40 }, data_source: "schwab", slippage_ticks: 1, run_token: expect.stringMatching(/^r[a-z0-9]+$/),
    });
    expect(calls.some((c) => c.path.endsWith("/rerun") || c.path.endsWith("/recompute"))).toBe(false);
    expect(await screen.findByText(t("verdict.screen.evaluating"))).toBeInTheDocument();
  });

  it("sends the slippage of the field (zero is allowed) and refuses a field that is not a whole number of ticks", async () => {
    const calls = mockApi(backtestRoutes({ "POST /api/verdict/run": { run_id: 915, status: "done" }, "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" } }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    const field = screen.getByLabelText(t("verdict.cfg.slippage"));
    expect(field).toHaveValue(1);
    await userEvent.clear(field);
    await userEvent.type(field, "-1");
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
    await userEvent.clear(field);
    await userEvent.type(field, "0");
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls)[0]?.body).toMatchObject({ slippage_ticks: 0 }));
  });

  it("a future starts on a source whose futures answer, never on the crypto one that is the first of the list", async () => {
    const sources = [{ id: "coinbase", name: "Coinbase", default: true }, { id: "yahoo", name: "Yahoo Finance", default: false, futures: true }];
    mockApi(backtestRoutes({ "GET /api/verdict/data-sources": sources }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    await waitFor(() => expect(screen.getByRole("combobox", { name: t("verdict.cfg.source") })).toHaveValue("yahoo"));
  });

  it("a future reads the NinjaTrader 8 data that Hokma saved when the list has it, and a share keeps the source in use today", async () => {
    const sources = [{ id: "schwab", name: "Charles Schwab", default: true }, { id: "yahoo", name: "Yahoo Finance", default: false, futures: true }, { id: "nt8", name: "NinjaTrader 8 (saved data)", default: false, futures: true }];
    const calls = mockApi(backtestRoutes({ "GET /api/verdict/data-sources": sources, "POST /api/verdict/run": { run_id: 916, status: "done" }, "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" } }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    await waitFor(() => expect(screen.getByRole("combobox", { name: t("verdict.cfg.source") })).toHaveValue("nt8"));
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls)[0]?.body).toMatchObject({ instruments: ["CONT:NQ"], data_source: "nt8" }));
  });

  it("Optimizar proposes five values of each parameter around the one of the run, and any range the owner types runs: there is no cap", async () => {
    const { narrowRows } = await import("./useConfigForm");
    const row = (name: string, value: string, low: string, high: string, step: string) => ({ name, kind: "int" as const, choices: [], value, low, high, step });
    const proposed = narrowRows([row("fast", "9", "5", "20", "1"), row("slow", "34", "21", "60", "1"), row("stop_ticks", "100", "40", "160", "20"), row("target_ticks", "200", "80", "320", "40")]);
    expect(proposed.map((r) => [r.low, r.high])).toEqual([["7", "11"], ["32", "36"], ["60", "140"], ["120", "280"]]);
    mockApi(backtestRoutes());
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    await userEvent.click(screen.getByRole("radio", { name: t("verdict.cfg.mode.optimize") }));
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeEnabled();
    const high = screen.getByRole("textbox", { name: "fast " + t("verdict.cfg.param.max") });
    await userEvent.clear(high);
    await userEvent.type(high, "100000");
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeEnabled();      // a grid of 100,000 points is a long run, not a refusal
  });

  it("Run in Optimizar sends the grid, then runs the BEST point and then evaluates", async () => {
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
        { name: "fast", kind: "int", low: 10, high: 14, step: 1 },
        { name: "slow", kind: "int", low: 30, high: 50, step: 5 },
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

  it("a number that is not one turns Run off and says what to check", async () => {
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
    expect(screen.getByText("NQ (cont.)")).toBeInTheDocument();
    expect(screen.getByLabelText(t("verdict.cfg.capital"))).toHaveValue("100000");
  });

  it("the panel widens by dragging its edge or with the arrow keys, and the next visit remembers the width", async () => {
    mockApi(backtestRoutes());
    localStorage.removeItem("hokma.backtest.configWidth");
    const first = renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    const layout = () => document.querySelector(".bt-layout") as HTMLElement;
    expect(layout().style.getPropertyValue("--cfg-w")).toBe(`${CONFIG_WIDTH_DEFAULT}px`);
    const bar = screen.getByRole("separator", { name: t("verdict.cfg.resize") });
    bar.focus();
    await userEvent.keyboard("{ArrowRight}{ArrowRight}");
    expect(layout().style.getPropertyValue("--cfg-w")).toBe(`${CONFIG_WIDTH_DEFAULT + 40}px`);
    expect(localStorage.getItem("hokma.backtest.configWidth")).toBe(String(CONFIG_WIDTH_DEFAULT + 40));
    first.unmount();
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    expect(layout().style.getPropertyValue("--cfg-w")).toBe(`${CONFIG_WIDTH_DEFAULT + 40}px`);
    localStorage.removeItem("hokma.backtest.configWidth");
  });

  it("Desde and Hasta are two fields one under the other, both reachable", async () => {
    mockApi(backtestRoutes());
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    const dates = document.querySelector(".bt-config-dates") as HTMLElement;
    expect(within(dates).getByLabelText(t("verdict.cfg.from"))).toBeInTheDocument();
    expect(within(dates).getByLabelText(t("verdict.cfg.to"))).toBeInTheDocument();
  });

  it("the instrument is picked with the search of the chart, one asset, and the run names it by its canonical id", async () => {
    const calls = mockApi(
      backtestRoutes({
        "GET /api/market/symbols": { items: [{ symbol: "AAPL", name: "Apple Inc.", kind: "equity", exchange: "NASDAQ", asset_class: "equity" }, { symbol: "^GSPC", name: "S&P 500", kind: "index", exchange: "SNP" }], suggested: true, live_classes: [] },
        "POST /api/verdict/run": { run_id: 915, status: "done" },
        "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" },
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    await userEvent.click(screen.getByText("NQ (cont.)"));
    await userEvent.click(await screen.findByText("^GSPC"));
    expect(await screen.findByText(t("verdict.cfg.instrument.unsupported", { symbol: "^GSPC" }))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
    await userEvent.click(screen.getByText(t("verdict.cfg.instrument.pick")));
    await userEvent.click(await screen.findByText("AAPL"));
    expect(screen.queryByText(t("verdict.cfg.instrument.unsupported", { symbol: "^GSPC" }))).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls)[0]?.body).toMatchObject({ instruments: ["EQ:AAPL"] }));
  });

  it("the time frame is the one of the chart with 4h and the + box; a range says that the source gives none and turns Run off", async () => {
    const calls = mockApi(backtestRoutes({ "POST /api/verdict/run": { run_id: 916, status: "done" }, "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" } }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    await userEvent.click(screen.getByRole("button", { name: "4h" }));
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls)[0]?.body).toMatchObject({ bar: "4h" }));
    await userEvent.click(screen.getByTestId("interval-more"));
    await userEvent.type(await screen.findByRole("combobox", { name: t("chart.interval.label") }), "2.5rp{Enter}");
    expect(await screen.findByText(t("verdict.cfg.bar.range"))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
  });

  it("the commissions are a list with every table of the server, readable name and its short reference", async () => {
    const calls = mockApi(backtestRoutes({ "POST /api/verdict/run": { run_id: 917, status: "done" }, "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" } }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    await userEvent.click(screen.getByText(t("verdict.cfg.advanced")));
    const select = await screen.findByRole("combobox", { name: t("verdict.cfg.fees") });
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(FEE_TABLES.map((row) => row.name));
    expect(screen.getByText("Interactive Brokers, US futures, per contract per side, all in")).toBeInTheDocument();
    await userEvent.selectOptions(select, "schwab");
    expect(screen.getByText("Public price list of the broker, per side")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls)[0]?.body).toMatchObject({ fee_table: "schwab" }));
  });

  it("the data source is a list of the connected ones with the one in use first; the run carries it and only it", async () => {
    const calls = mockApi(backtestRoutes({ "POST /api/verdict/run": { run_id: 918, status: "done" }, "POST /api/verdict/ema_cross_nq/3/evaluate": { job_id: 9, state: "queued" } }));
    renderWithApp(<BacktestScreen {...PROPS} />);
    await ready();
    const select = await screen.findByRole("combobox", { name: t("verdict.cfg.source") });
    await waitFor(() => expect(select).toHaveValue("schwab"));
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual(["Charles Schwab", "Alpaca Trading", "Yahoo Finance"]);
    await userEvent.selectOptions(select, "alpaca");
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls)[0]?.body).toMatchObject({ data_source: "alpaca" }));
  });

  it("the contracts go to the run as the sizer fixed_contracts, stay fixed when optimizing, and must be a whole number from 1", async () => {
    const calls = mockApi(
      backtestRoutes({
        "GET /api/verdict/strategies": [{ ...STRATEGIES[0]!, strategy_id: "u_str001_v1" }],
        "GET /api/verdict/strategies/u_str001_v1/params": AXES,
        "GET /api/verdict/u_str001_v1/3": makeVerdict({ strategy_id: "u_str001_v1" }),
        "POST /api/verdict/optimize": { run_id: 819, status: "done", best: { params: { fast: 8, slow: 20 }, status: "done", objective: 1, run_id: 5, source: "run", error: null } },
        "POST /api/verdict/run": { run_id: 914, status: "done" },
        "POST /api/verdict/u_str001_v1/3/evaluate": { job_id: 9, state: "queued" },
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "u_str001_v1", version: "3" }} />);
    await ready();
    const field = screen.getByLabelText(t("verdict.cfg.contracts"));
    expect(field).toHaveValue(1);
    await userEvent.clear(field);
    await userEvent.type(field, "0");
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
    await userEvent.clear(field);
    await userEvent.type(field, "3");
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls)[0]?.body).toMatchObject({ params: { fast: 12, slow: 40, sizer: "fixed_contracts", sizer_n: 3 } }));
  });

  it("an optimization leaves the contracts fixed: they are not an axis, they go with the grid and with the final run", async () => {
    const calls = mockApi(
      backtestRoutes({
        "GET /api/verdict/strategies": [{ ...STRATEGIES[0]!, strategy_id: "u_str001_v1" }],
        "GET /api/verdict/strategies/u_str001_v1/params": AXES,
        "GET /api/verdict/u_str001_v1/3": makeVerdict({ strategy_id: "u_str001_v1" }),
        "POST /api/verdict/optimize": { run_id: 819, status: "done", best: { params: { fast: 8, slow: 20 }, status: "done", objective: 1, run_id: 5, source: "run", error: null } },
        "POST /api/verdict/run": { run_id: 914, status: "done" },
        "POST /api/verdict/u_str001_v1/3/evaluate": { job_id: 9, state: "queued" },
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "u_str001_v1", version: "3" }} />);
    await ready();
    const field = screen.getByLabelText(t("verdict.cfg.contracts"));
    await userEvent.clear(field);
    await userEvent.type(field, "3");
    await userEvent.click(screen.getByRole("radio", { name: t("verdict.cfg.mode.optimize") }));
    expect(screen.queryByRole("textbox", { name: /sizer_n/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.cfg.execute") }));
    await waitFor(() => expect(writes(calls).map((c) => c.path)).toEqual(["/api/verdict/optimize", "/api/verdict/run", "/api/verdict/u_str001_v1/3/evaluate"]));
    const grid = writes(calls).find((c) => c.path === "/api/verdict/optimize");
    expect((grid?.body as { params: unknown }).params).toMatchObject({ sizer: "fixed_contracts", sizer_n: 3 });
    expect(((grid?.body as { space: { axes: { name: string }[] } }).space.axes).map((a) => a.name)).toEqual(["fast", "slow"]);
    const final = writes(calls).filter((c) => c.path === "/api/verdict/run").at(-1);
    expect((final?.body as { params: unknown }).params).toEqual({ fast: 8, slow: 20, sizer: "fixed_contracts", sizer_n: 3 });
  });
});
