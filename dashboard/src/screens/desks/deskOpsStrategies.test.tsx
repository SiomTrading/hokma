import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { renderWithApp, TEST_TOKEN } from "@/test/utils";
import { DesksScreen } from "./DesksScreen";
import { resetDesksStore } from "./store";

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

const SIM = { id: 1, name: "Sim A", status: "active", kind: "sim", real: false, orders_enabled: true };
const REAL = { id: 2, name: "NT Real", status: "active", kind: "ninjatrader", real: true, orders_enabled: true };
const LINKED = [{ registry_id: "u_str001_v1", bank_id: 1, version: 1, display_name: "Cruce VWAP v1", usable: true }];

interface Call {
  method: string;
  url: string;
  body: unknown;
}

/** The server of the desk: one source of truth for the runs, read by the Operations panel and by Settings. */
function stub(linked = LINKED, failRun = false) {
  const calls: Call[] = [];
  const running = new Set<number>();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      const path = String(url);
      calls.push({ method, url: path, body });
      if (path === "/api/desks") return json({ desks: [{ id: 7, project_id: 10, name: "Futuros NQ", focus: "x", capital: 10000, currency: "USD", status: "active", template: "standard", today: 0, drawdown: null, agents_total: 7, agents_working: 0, tokens_week: 0, token_budget: null, budget_state: "ok" }] });
      if (path === "/api/strategy-bank/tree") return json({ folders: [{ id: 1, name: "Futuros", parent_id: null, asset_type: "futures" }], strategies: [{ bank_id: 1, title: "Cruce VWAP", asset_type: "futures", folder_id: 1, status: "draft", versions: [{ version: 1, strategy_id: "u_str001_v1", spec_version: 1, display_name: "Cruce VWAP v1", on_desks: [{ desk_id: 7, desk_name: "Futuros NQ" }] }] }] });
      if (path === "/api/desks/7/strategy-versions" && method === "GET") return json({ strategies: linked });
      if (path === "/api/desks/7/runs") return json({ accounts: [SIM, REAL], runs: [...running].map((account_id) => ({ desk_id: 7, registry_id: "u_str001_v1", account_id, state: "running", last_event: "no_signal" })) });
      if (path === "/api/desks/7/strategy-versions/u_str001_v1/run" && method === "POST") {
        if (failRun) return json({ detail: { code: "strategy_run_refused", message: "sim_first: it has not run in the Sim yet" } }, 409);
        running.add((body as { account_id: number }).account_id);
        return json({ state: "running" });
      }
      if (path.startsWith("/api/desks/7/strategy-versions/u_str001_v1/run?") && method === "DELETE") {
        running.delete(Number(new URL(path, "http://x").searchParams.get("account_id")));
        return json({ state: "stopped" });
      }
      return json({});
    }),
  );
  return calls;
}

function open(tab: string) {
  setToken(TEST_TOKEN);
  renderWithApp(<DesksScreen tabKey="desks:7" params={{ desk: "7", tab }} active />);
}

const switchOf = (account: string) => screen.findByRole("switch", { name: t("desks.run.switch", { name: "Cruce VWAP v1", account }) });

beforeEach(() => {
  setLocale("es");
  resetDesksStore();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Operations panel: the live switch of the strategies of the desk (SPEC-046)", () => {
  it("lists the linked strategies with one switch per account and its kind, without opening Settings", async () => {
    stub();
    open("operations");
    expect(await screen.findByRole("region", { name: t("desks.ops.live.title") })).toBeInTheDocument();
    expect(await switchOf("Sim A")).not.toBeChecked();
    expect(await switchOf("NT Real")).not.toBeChecked();
    expect(screen.getByText(t("desks.run.kind.sim"))).toBeInTheDocument();
    expect(screen.getByText(t("desks.run.kind.real"))).toBeInTheDocument();
    expect(screen.queryByText(t("desks.run.live"))).not.toBeInTheDocument();
  });

  it("turns on with the existing endpoint, shows Live, and turns off with DELETE leaving the position by default", async () => {
    const calls = stub();
    open("operations");
    await userEvent.click(await switchOf("Sim A"));
    await waitFor(() => expect(calls.find((c) => c.method === "POST" && c.url.endsWith("/run"))?.body).toEqual({ account_id: 1 }));
    expect(await screen.findByText(t("desks.run.live"))).toBeInTheDocument();
    expect(await switchOf("Sim A")).toBeChecked();
    await userEvent.click(await switchOf("Sim A"));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("run?account_id=1&flatten=false"))).toBe(true));
    await waitFor(() => expect(screen.queryByText(t("desks.run.live"))).not.toBeInTheDocument());
  });

  it("asks before running on a real account and does nothing if the owner says no", async () => {
    const calls = stub();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    open("operations");
    await userEvent.click(await switchOf("NT Real"));
    expect(confirm).toHaveBeenCalledWith(t("desks.run.confirmReal", { name: "Cruce VWAP v1", account: "NT Real" }));
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/run"))).toBe(false);
  });

  it("shows the reason the server gave when it refuses (Sim first, ADR-003) and stays off", async () => {
    stub(LINKED, true);
    open("operations");
    await userEvent.click(await switchOf("Sim A"));
    expect(await screen.findByRole("alert")).toHaveTextContent(/sim_first/);
    expect(await switchOf("Sim A")).not.toBeChecked();
  });

  it("draws nothing extra when the desk has no linked strategy, and keeps the empty message", async () => {
    stub([]);
    open("operations");
    expect(await screen.findByText(t("desks.operations.text"))).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: t("desks.ops.live.title") })).not.toBeInTheDocument();
  });

  it("is the same state as Settings: what was turned on in Operations is Live in the Settings section", async () => {
    stub();
    open("operations");
    await userEvent.click(await switchOf("Sim A"));
    await screen.findByText(t("desks.run.live"));
    await userEvent.click(screen.getByRole("tab", { name: t("desks.tab.config") }));
    await userEvent.click(await screen.findByRole("button", { name: t("desks.cfg.section.strategies") }));
    expect(await screen.findByText(t("desks.run.live"))).toBeInTheDocument();
    expect(await switchOf("Sim A")).toBeChecked();
  });
});
