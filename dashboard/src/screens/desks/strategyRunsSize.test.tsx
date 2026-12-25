import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { renderWithApp, TEST_TOKEN } from "@/test/utils";
import { DesksScreen } from "./DesksScreen";
import { sizeOf } from "./tabs/config/StrategyRuns";
import { resetDesksStore } from "./store";

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

const TREE = {
  folders: [{ id: 1, name: "Futuros", parent_id: null, asset_type: "futures" }],
  strategies: [
    {
      bank_id: 1,
      title: "Cruce VWAP",
      asset_type: "futures",
      folder_id: 1,
      status: "draft",
      versions: [{ version: 1, strategy_id: "u_str001_v1", spec_version: 1, display_name: "Cruce VWAP v1", on_desks: [{ desk_id: 7, desk_name: "Futuros NQ" }] }],
    },
  ],
};
const SIM = { id: 1, name: "Sim A", status: "active", kind: "sim", real: false, orders_enabled: true };

interface Call {
  method: string;
  url: string;
  body: unknown;
}

const DEFAULTS = { default_symbol: "MNQ", default_contracts: 4, fixed_size_in_code: false };

function stub(opts: { defaults?: unknown; risk?: (url: URL) => unknown } = {}) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      const path = String(url);
      calls.push({ method, url: path, body });
      if (path === "/api/desks") return json({ desks: [{ id: 7, project_id: 10, name: "Futuros NQ", focus: "x", capital: 10000, currency: "USD", status: "active", template: "standard", today: 0, drawdown: null, agents_total: 0, agents_working: 0, assets: [] }] });
      if (path === "/api/strategy-bank/tree") return json(TREE);
      if (path === "/api/desks/7/strategy-versions" && method === "GET") return json({ strategies: [{ registry_id: "u_str001_v1", bank_id: 1, version: 1, display_name: "Cruce VWAP v1", usable: true }] });
      if (path === "/api/desks/7/runs") return json({ accounts: [SIM], runs: [] });
      if (path === "/api/verdict/strategies/u_str001_v1/defaults") return json(opts.defaults ?? DEFAULTS);
      if (path.startsWith("/api/desks/7/strategy-versions/u_str001_v1/risk?")) return json((opts.risk ?? (() => ({ risk_usd: 250, cap_usd: 300, cap_base_usd: 600, cap_source: "daily_account", ok: true })))(new URL(path, "http://x")));
      if (path === "/api/desks/7/strategy-versions/u_str001_v1/run" && method === "POST") return json({ state: "running" });
      return json({});
    }),
  );
  return calls;
}

async function openSection() {
  setToken(TEST_TOKEN);
  renderWithApp(<DesksScreen tabKey="desks:7" params={{ desk: "7", tab: "config" }} active />);
  await userEvent.click(await screen.findByRole("button", { name: t("desks.cfg.section.strategies") }));
}

const symbolBox = () => screen.findByRole("textbox", { name: t("desks.run.symbolFor", { name: "Cruce VWAP v1" }) });
const contractsBox = () => screen.findByRole("textbox", { name: t("desks.run.contractsFor", { name: "Cruce VWAP v1" }) });
const toggle = () => screen.findByRole("switch", { name: t("desks.run.switch", { name: "Cruce VWAP v1", account: "Sim A" }) });

beforeEach(() => {
  setLocale("es");
  resetDesksStore();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Symbol and Contracts when turning a version on (bug 1359, SPEC-050 R11 to R14)", () => {
  it("the fields start with the defaults of the version and show the risk of one trade", async () => {
    const calls = stub();
    await openSection();
    await waitFor(async () => expect(await symbolBox()).toHaveValue("MNQ"));
    expect(await contractsBox()).toHaveValue("4");
    expect(await screen.findByText(t("desks.run.risk", { usd: "250.00" }))).toBeInTheDocument();
    expect(calls.some((c) => c.url === "/api/verdict/strategies/u_str001_v1/defaults")).toBe(true);
    expect(calls.some((c) => c.url.includes("/risk?account_id=1&symbol=MNQ&contracts=4"))).toBe(true);
  });

  it("changing the contracts asks the risk again and turning on sends the symbol and the contracts", async () => {
    const calls = stub({ risk: (url) => ({ risk_usd: 62.5 * Number(url.searchParams.get("contracts")), cap_usd: 300, cap_base_usd: 600, cap_source: "daily_account", ok: true }) });
    await openSection();
    const box = await contractsBox();
    await waitFor(() => expect(box).toHaveValue("4"));
    await userEvent.clear(box);
    await userEvent.type(box, "2");
    expect(await screen.findByText(t("desks.run.risk", { usd: "125.00" }))).toBeInTheDocument();
    await userEvent.click(await toggle());
    await waitFor(() => expect(calls.find((c) => c.method === "POST" && c.url.endsWith("/run"))?.body).toEqual({ account_id: 1, symbol: "MNQ", contracts: 2 }));
  });

  it("a risk over the cap is shown in red with its cap and its base, and the switch does not turn on", async () => {
    const calls = stub({ risk: () => ({ risk_usd: 250, cap_usd: 200, cap_base_usd: 400, cap_source: "daily_account", ok: false }) });
    await openSection();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(t("desks.run.riskOver", { usd: "250.00", cap: t("desks.run.cap.daily_account", { cap: "200.00", base: "400.00" }) }));
    expect(alert).toHaveTextContent("200.00 USD");
    expect(alert).toHaveTextContent("400.00 USD");
    expect(alert).toHaveAttribute("data-over", "true");
    const sw = await toggle();
    expect(sw).toBeDisabled();
    await userEvent.click(sw);
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/run"))).toBe(false);
  });

  it("the cap of max_risk_usd is told without the half", async () => {
    stub({ risk: () => ({ risk_usd: 250, cap_usd: 200, cap_base_usd: 200, cap_source: "max_risk_usd", ok: false }) });
    await openSection();
    expect(await screen.findByRole("alert")).toHaveTextContent(t("desks.run.cap.max_risk_usd", { cap: "200.00", base: "200.00" }));
  });

  it("without a figure it says there is no data and does not block", async () => {
    stub({ risk: () => ({ risk_usd: null, cap_usd: null, cap_base_usd: null, cap_source: null, ok: true }) });
    await openSection();
    expect(await screen.findByText(t("desks.run.riskNone"))).toBeInTheDocument();
    expect(await toggle()).not.toBeDisabled();
  });

  it("a version that fixes its size in the code has the fields locked with the reason", async () => {
    stub({ defaults: { default_symbol: "MNQ", default_contracts: 4, fixed_size_in_code: true } });
    await openSection();
    await waitFor(async () => expect(await symbolBox()).toBeDisabled());
    expect(await contractsBox()).toBeDisabled();
    expect(await screen.findByText(t("desks.run.fixedSize", { contracts: 4, symbol: "MNQ" }))).toBeInTheDocument();
  });

  it("a bad symbol or contracts does not turn on", async () => {
    stub();
    await openSection();
    const box = await contractsBox();
    await waitFor(() => expect(box).toHaveValue("4"));
    await userEvent.clear(box);
    await userEvent.type(box, "0");
    expect(await toggle()).toBeDisabled();
  });

  it("the texts exist in English", () => {
    setLocale("en");
    expect(t("desks.run.risk", { usd: "250.00" })).toBe("Risk per trade: 250.00 USD");
    expect(t("desks.run.symbol")).toBe("Symbol");
    expect(t("desks.run.contracts")).toBe("Contracts");
  });
});

describe("sizeOf", () => {
  it("leaves empty fields out and checks the rest", () => {
    expect(sizeOf("", "")).toEqual({ size: {}, valid: true });
    expect(sizeOf(" mnq ", "3")).toEqual({ size: { symbol: "MNQ", contracts: 3 }, valid: true });
    expect(sizeOf("MNQ", "0").valid).toBe(false);
    expect(sizeOf("M N", "1").valid).toBe(false);
  });
});
