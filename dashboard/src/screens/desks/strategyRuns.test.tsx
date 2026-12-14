import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { renderWithApp, TEST_TOKEN } from "@/test/utils";
import { DesksScreen } from "./DesksScreen";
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
      versions: [
        { version: 1, strategy_id: "u_str001_v1", spec_version: 1, display_name: "Cruce VWAP v1", on_desks: [{ desk_id: 7, desk_name: "Futuros NQ" }] },
        { version: 2, strategy_id: "u_str001_v2", spec_version: 1, display_name: "Cruce VWAP v2", on_desks: [] },
      ],
    },
  ],
};
const SIM = { id: 1, name: "Sim A", status: "active", kind: "sim", real: false, orders_enabled: true };
const REAL = { id: 2, name: "NT Real", status: "active", kind: "ninjatrader", real: true, orders_enabled: true };

interface Call {
  method: string;
  url: string;
  body: unknown;
}

function stub(accounts = [SIM, REAL], failRun = false) {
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
      if (path === "/api/strategy-bank/tree") return json(TREE);
      if (path === "/api/desks/7/strategy-versions" && method === "GET") return json({ strategies: [{ registry_id: "u_str001_v1", bank_id: 1, version: 1, display_name: "Cruce VWAP v1", usable: true }] });
      if (path === "/api/desks/7/runs") return json({ accounts, runs: [...running].map((account_id) => ({ desk_id: 7, registry_id: "u_str001_v1", account_id, state: "running", last_event: "no_signal" })) });
      if (path === "/api/desks/7/strategy-versions/u_str001_v1/run" && method === "POST") {
        if (failRun) return json({ detail: { code: "strategy_run_refused", message: "orders_off: the orders switch of the broker is off" } }, 409);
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

async function openSection() {
  setToken(TEST_TOKEN);
  renderWithApp(<DesksScreen tabKey="desks:7" params={{ desk: "7", tab: "config" }} active />);
  await userEvent.click(await screen.findByRole("button", { name: t("desks.cfg.section.strategies") }));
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

describe("Settings: the live switch of a strategy version (SPEC-044)", () => {
  it("shows Linked for a version the desk uses, one switch per account with its kind, and no switch for a version that is not linked", async () => {
    stub();
    await openSection();
    const sim = await switchOf("Sim A");
    expect(sim).not.toBeChecked();
    expect(await switchOf("NT Real")).not.toBeChecked();
    expect(screen.getByText(t("desks.run.linked"))).toBeInTheDocument();
    expect(screen.queryByText(t("desks.run.live"))).not.toBeInTheDocument();
    expect(screen.getByText(t("desks.run.kind.sim"))).toBeInTheDocument();
    expect(screen.getByText(t("desks.run.kind.real"))).toBeInTheDocument();
    expect(screen.queryByRole("switch", { name: t("desks.run.switch", { name: "Cruce VWAP v2", account: "Sim A" }) })).not.toBeInTheDocument();
  });

  it("turns on in the Sim, shows Live and the running state, and turns off leaving the position (flatten=false) by default", async () => {
    const calls = stub();
    await openSection();
    await userEvent.click(await switchOf("Sim A"));
    await waitFor(() => expect(calls.find((c) => c.method === "POST" && c.url.endsWith("/run"))?.body).toEqual({ account_id: 1 }));
    expect(await screen.findByText(t("desks.run.live"))).toBeInTheDocument();
    expect(await screen.findByText(t("desks.run.state.running"))).toBeInTheDocument();
    await userEvent.click(await switchOf("Sim A"));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("run?account_id=1&flatten=false"))).toBe(true));
    await waitFor(() => expect(screen.queryByText(t("desks.run.live"))).not.toBeInTheDocument());
  });

  it("closes the account only when the box is checked, and the box is off by default", async () => {
    const calls = stub();
    await openSection();
    await userEvent.click(await switchOf("Sim A"));
    const box = await screen.findByRole("checkbox", { name: t("desks.run.flatten") });
    expect(box).not.toBeChecked();
    await userEvent.click(box);
    await userEvent.click(await switchOf("Sim A"));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("run?account_id=1&flatten=true"))).toBe(true));
  });

  it("asks before running on a real account and does nothing if the owner says no", async () => {
    const calls = stub();
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await openSection();
    await userEvent.click(await switchOf("NT Real"));
    expect(confirm).toHaveBeenCalledWith(t("desks.run.confirmReal", { name: "Cruce VWAP v1", account: "NT Real" }));
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/run"))).toBe(false);
    confirm.mockReturnValue(true);
    await userEvent.click(await switchOf("NT Real"));
    await waitFor(() => expect(calls.find((c) => c.method === "POST" && c.url.endsWith("/run"))?.body).toEqual({ account_id: 2 }));
  });

  it("does not let an account with its orders switch off be turned on, and says the reason the server gave when it refuses", async () => {
    stub([{ ...SIM, orders_enabled: false }, REAL]);
    await openSection();
    expect(await switchOf("Sim A")).toBeDisabled();
    cleanup();
    vi.unstubAllGlobals();
    stub([SIM], true);
    await openSection();
    await userEvent.click(await switchOf("Sim A"));
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText(/orders_off/)).toBeInTheDocument();
    expect(await switchOf("Sim A")).not.toBeChecked();
  });
});
