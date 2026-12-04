import { afterEach, describe, expect, it, vi } from "vitest";
import { deskAgentsApi } from "./agentsApi";
import { desksApi } from "./api";
import { deskChatApi } from "./deskChatApi";
import { accountsOf } from "./types";

const json = (data: unknown) => new Response(JSON.stringify(data), { status: 200, headers: { "content-type": "application/json" } });

function answer(body: unknown) {
  vi.stubGlobal("fetch", vi.fn(async () => json(body)));
}

afterEach(() => vi.unstubAllGlobals());

/** What the real server sends (backend/hokma/desks), read as the screens need it. */
describe("the shapes the desks server really sends", () => {
  it("catalog: GET /api/desks/catalog with the line, the variant, the desk and the query", async () => {
    const body = { line: "SWO", variant: "pead", styles: [], templates: [], base_plantel: [{ code: "A23", slug: "earnings-drift", name: "Drew", role: "signals", model: "sonnet", in_desk: false }], teams: [], agents: [], agents_total: 0 };
    const seen: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      seen.push(String(url));
      return json(body);
    }));
    expect(await desksApi.catalog({ line: "SWO", variant: "pead", desk: 7, query: "drift" })).toEqual(body);
    expect(seen).toEqual(["/api/desks/catalog?line=SWO&variant=pead&desk_id=7&query=drift"]);
  });

  it("agents: agent_slug and status are read, and the server's own role keys are not shown as text", async () => {
    answer([
      { agent_slug: "desk-chief", name: "Desk chief", role: "chief", model: "sonnet", active: true, status: "working", can: "desks.role.chief.can", cannot: "desks.role.chief.cannot", tokens_week: 5, last_action: null, activity: [] },
      { agent_slug: "hugo", name: "Hugo", role: "data", model: "haiku", active: false, status: "off", can: "desks.role.data.can", cannot: "desks.role.data.cannot", tokens_week: 0, last_action: null, activity: [] },
    ]);
    const team = await deskAgentsApi.list(7);
    expect(team.map((a) => [a.slug, a.state])).toEqual([
      ["desk-chief", "working"],
      ["hugo", "off"],
    ]);
    expect(team[0]!.can).toEqual([]);
    expect(team[0]!.cannot).toEqual([]);
  });

  it("desks: the accounts arrive with their balance and what they share, and an old answer without them still reads", async () => {
    const base = { id: 7, project_id: 3, name: "Futuros", capital: 10000, currency: "USD", status: "active", template: "minimal" };
    const account = { id: 2, name: "Swing", broker: "Hokma Simulated", balance: { cash: 25000, equity: 25000, currency: "USD" }, as_of: "2026-11-18T12:00:00Z", shared_with: [8], strategies: ["principal"] };
    answer({ desks: [{ ...base, accounts: [account], strategies: { principal: 2 } }, { ...base, id: 8, capital: null, accounts: [] }, { ...base, id: 9 }] });
    const desks = await desksApi.list();
    expect(desks.map((d) => accountsOf(d))).toEqual([[account], [], []]);
    expect(desks[0]!.accounts![0]!.balance.cash).toBe(25000);
    expect(desks[1]!.capital).toBeNull();
  });

  it("conversation: the numeric id of the database is sent to the chat socket as text", async () => {
    answer({ conversation_id: 12, desk_id: 7, project_id: 3, agent_slug: "desk-chief", model: "sonnet", engine: "claude_code", title: "Futuros", created: true });
    expect(await deskChatApi.conversation(7)).toEqual({ id: "12", agent: "desk-chief", model: "sonnet" });
  });
});
