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
        { version: 1, strategy_id: "u_str001_v1", spec_version: 1, display_name: "Cruce VWAP v1", on_desks: [{ desk_id: 8, desk_name: "Swing acciones" }] },
        { version: 2, strategy_id: "u_str001_v2", spec_version: 1, display_name: "Cruce VWAP v2", on_desks: [] },
      ],
    },
  ],
};

interface Call {
  method: string;
  url: string;
  body: unknown;
}

function stub(on: string[], failOn?: string) {
  const calls: Call[] = [];
  const current = new Set(on);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      calls.push({ method, url: String(url), body });
      const path = String(url);
      if (path === "/api/desks") return json({ desks: [{ id: 7, project_id: 10, name: "Futuros NQ", focus: "x", capital: 10000, currency: "USD", status: "active", template: "standard", today: 0, drawdown: null, agents_total: 7, agents_working: 0, tokens_week: 0, token_budget: null, budget_state: "ok" }] });
      if (path === "/api/strategy-bank/tree") return json(TREE);
      if (path === "/api/desks/7/strategy-versions" && method === "GET") return json({ strategies: [...current].map((registry_id) => ({ registry_id, bank_id: 1, version: 1, display_name: registry_id, usable: true })) });
      if (path.startsWith("/api/desks/7/strategy-versions/") && method === "PUT") {
        const id = decodeURIComponent(path.split("/").pop()!);
        if (id === failOn) return json({ detail: { code: "strategy_version_unavailable", message: "That version cannot be turned on." } }, 409);
        if ((body as { enabled: boolean }).enabled) current.add(id);
        else current.delete(id);
        return json({ registry_id: id, enabled: (body as { enabled: boolean }).enabled });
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

beforeEach(() => {
  setLocale("es");
  resetDesksStore();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Settings: strategies of the desk", () => {
  it("lists the strategies of the module by folder and version, shows what is on here and where else, and turns an exact version on and off", async () => {
    const calls = stub(["u_str001_v1"]);
    await openSection();
    const group = await screen.findByRole("region", { name: "Futuros" });
    const v1 = within(group).getByRole("switch", { name: t("desks.cfg.strategies.use", { name: "Cruce VWAP v1" }) });
    const v2 = within(group).getByRole("switch", { name: t("desks.cfg.strategies.use", { name: "Cruce VWAP v2" }) });
    expect(v1).toBeChecked();
    expect(v2).not.toBeChecked();
    expect(within(group).getByText(t("desks.cfg.strategies.also", { desks: "Swing acciones" }))).toBeInTheDocument();
    await userEvent.click(v2);
    await waitFor(() => expect(v2).toBeChecked());
    await userEvent.click(v1);
    await waitFor(() => expect(v1).not.toBeChecked());
    const puts = calls.filter((c) => c.method === "PUT");
    expect(puts.map((c) => [c.url, c.body])).toEqual([
      ["/api/desks/7/strategy-versions/u_str001_v2", { enabled: true }],
      ["/api/desks/7/strategy-versions/u_str001_v1", { enabled: false }],
    ]);
    expect(screen.getByText(t("desks.cfg.strategies.note"))).toBeInTheDocument();
  });

  it("says why when the server refuses to turn one on, and leaves the switch as it was", async () => {
    stub([], "u_str001_v2");
    await openSection();
    const v2 = await screen.findByRole("switch", { name: t("desks.cfg.strategies.use", { name: "Cruce VWAP v2" }) });
    await userEvent.click(v2);
    expect(await screen.findByRole("alert")).toHaveTextContent("That version cannot be turned on.");
    expect(v2).not.toBeChecked();
  });
});
