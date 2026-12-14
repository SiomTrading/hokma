import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearToken, setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { renderWithApp, TEST_TOKEN } from "@/test/utils";
import { setHub } from "../chat/hub";
import { FakeServer } from "../chat/testkit";
import { DeskChat } from "./DeskChat";
import { resetDesksStore } from "./store";
import type { DeskSummary } from "./types";

function desk(): DeskSummary {
  return {
    id: 7, project_id: 10, name: "Futuros NQ", focus: "Intraday futures", capital: 10000, currency: "USD", status: "active", template: "standard",
    today: 0, drawdown: null, agents_total: 3, agents_working: 1, tokens_week: 1200, token_budget: 300000, budget_state: "ok",
  };
}

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });
let calls: { url: string; method: string }[];
let server: FakeServer;

function stubBackend(newStatus = 200) {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), method: init?.method ?? "GET" });
      if (url === "/api/desks/7/conversation") return json({ conversation_id: 11, agent_slug: "desk-chief", model: "sonnet" });
      if (url === "/api/desks/7/conversation/new") {
        return newStatus === 200 ? json({ conversation_id: 12, agent_slug: "desk-chief", model: "sonnet" }) : json({ detail: { code: "chief_required", message: "x" } }, newStatus);
      }
      if (url === "/api/desks") return json({ desks: [desk()] });
      if (String(url).startsWith("/api/engines")) return json({ connections: [], store_available: true, active: null });
      return json({});
    }),
  );
}

beforeEach(() => {
  clearToken();
  setToken(TEST_TOKEN);
  setLocale("es");
  resetDesksStore();
  server = new FakeServer();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  setHub(null);
});

describe("new session of the desk chat (SPEC-045)", () => {
  it("CA6: the button is in the chat of a desk and not in a chat that has no desk", async () => {
    stubBackend();
    renderWithApp(<DeskChat desk={desk()} />);
    expect(await screen.findByRole("button", { name: t("desks.chat.newSession") })).toHaveAttribute("title", t("desks.chat.newSession.hint"));
    cleanup();
    renderWithApp(<DeskChat label="Backtest" open={async () => ({ id: "99", agent: null, model: "sonnet" })} />);
    await screen.findByRole("textbox");
    expect(screen.queryByRole("button", { name: t("desks.chat.newSession") })).toBeNull();
  });

  it("asks first, and cancelling calls nothing", async () => {
    stubBackend();
    renderWithApp(<DeskChat desk={desk()} />);
    await userEvent.click(await screen.findByRole("button", { name: t("desks.chat.newSession") }));
    expect(screen.getByText(t("desks.chat.newSession.body"))).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: t("desks.chat.newSession.cancel") }));
    expect(calls.filter((c) => c.url.endsWith("/conversation/new"))).toHaveLength(0);
  });

  it("CA7: confirming loads the new conversation clean, asking for the history of the new id", async () => {
    stubBackend();
    renderWithApp(<DeskChat desk={desk()} />);
    await userEvent.click(await screen.findByRole("button", { name: t("desks.chat.newSession") }));
    await userEvent.click(screen.getByRole("button", { name: t("desks.chat.newSession.ok") }));
    await waitFor(() => expect(calls.filter((c) => c.url === "/api/desks/7/conversation/new" && c.method === "POST")).toHaveLength(1));
    server.open();
    await waitFor(() => expect(server.last("open")).toEqual({ type: "open", conversation_id: "12" }));
    server.emit({ type: "history", conversation_id: "12", messages: [] });
    expect(await screen.findByText(t("desks.chat.empty.title"))).toBeInTheDocument();
    expect(calls.filter((c) => c.url === "/api/desks/7/conversation")).toHaveLength(1);
  });

  it("a refusal of the server keeps the current session and says so", async () => {
    stubBackend(409);
    renderWithApp(<DeskChat desk={desk()} />);
    await userEvent.click(await screen.findByRole("button", { name: t("desks.chat.newSession") }));
    await userEvent.click(screen.getByRole("button", { name: t("desks.chat.newSession.ok") }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/conversation/new"))).toBe(true));
    expect(await screen.findByRole("textbox", { name: t("desks.chat.input") })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("desks.chat.newSession") })).toBeEnabled();
  });
});
