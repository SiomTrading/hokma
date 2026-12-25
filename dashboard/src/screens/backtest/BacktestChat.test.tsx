import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearToken, setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { mockApi } from "@/screens/system/testkit";
import { renderWithApp, TEST_TOKEN } from "@/test/utils";
import { setHub } from "../chat/hub";
import { FakeServer } from "../chat/testkit";
import { BacktestScreen } from "./BacktestScreen";
import { resetOwnerGate } from "./api";
import { SUMMARY, TRADES, backtestRoutes } from "./testkit";

const PROPS = { tabKey: "backtest", params: { strategy: "ema_cross_nq", version: "3" }, active: true };
const CONVERSATION = { conversation_id: 77, agent_slug: "hokma", model: "sonnet", title: "Backtest ema_cross_nq v3", created: true };
let server: FakeServer;

beforeEach(() => {
  clearToken();
  setToken(TEST_TOKEN);
  setLocale("es");
  resetOwnerGate();
  localStorage.clear();
  server = new FakeServer();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  setHub(null);
});

function routes(extra: Record<string, unknown> = {}) {
  return backtestRoutes({
    "POST /api/verdict/ema_cross_nq/3/conversation": CONVERSATION,
    "GET /api/verdict/runs/902/summary": SUMMARY,
    "GET /api/verdict/runs/902/trades": { ...TRADES, run_id: 902 },
    ...extra,
  });
}

async function mount(extra: Record<string, unknown> = {}) {
  const calls = mockApi(routes(extra));
  renderWithApp(<BacktestScreen {...PROPS} />);
  const box = await screen.findByRole("textbox", { name: t("desks.chat.input") });
  server.open();
  server.emit({ type: "history", conversation_id: "77", messages: [] });
  return { calls, box };
}

describe("Chat fijo de Backtest", () => {
  it("opens the conversation of the version and puts the line of the open run before every message, without showing it", async () => {
    const { calls } = await mount();
    expect(calls.filter((c) => c.path === "/api/verdict/ema_cross_nq/3/conversation")).toHaveLength(1);
    expect(server.last("open")).toEqual({ type: "open", conversation_id: "77" });
    await userEvent.setup().type(screen.getByRole("textbox", { name: t("desks.chat.input") }), "por que cae?{Enter}");
    expect(server.last("send")).toMatchObject({ conversation_id: "77", text: "Sobre ema_cross_nq v3, corrida 812:\npor que cae?" });
    expect(screen.getByText("por que cae?")).toBeInTheDocument();
    expect(screen.queryByText(/corrida 812/)).toBeNull();
  });

  it("in the Optimizacion tab the line also names the optimization and the row that is open", async () => {
    await mount();
    await userEvent.click(screen.getByRole("tab", { name: t("verdict.tab.optimization") }));
    await userEvent.click(await screen.findByRole("table", { name: t("verdict.optTab.table") }).then(() => document.querySelector('tr[data-trial="1"]') as HTMLElement));
    await userEvent.setup().type(screen.getByRole("textbox", { name: t("desks.chat.input") }), "y esta fila?{Enter}");
    expect(server.last("send")).toMatchObject({ text: `${t("verdict.chat.about", { strategy: "ema_cross_nq", version: "3" })}${t("verdict.chat.run", { run: 902 })}${t("verdict.chat.opt", { opt: 818 })}${t("verdict.chat.row", { params: "fast 12, slow 40" })}:\ny esta fila?` });
  });

  it("the splitter makes the chat wider with the arrow keys and the width is remembered after a reload", async () => {
    await mount();
    const bar = screen.getByRole("separator", { name: t("desks.terminal.resize") });
    expect(bar).toHaveAttribute("aria-valuenow", "380");
    bar.focus();
    await userEvent.setup().keyboard("{ArrowLeft}");
    expect(bar).toHaveAttribute("aria-valuenow", "400");
    expect(localStorage.getItem("hokma.desk.backtest.chatWidth")).toBe("400");
    cleanup();
    await mount();
    expect(screen.getByRole("separator", { name: t("desks.terminal.resize") })).toHaveAttribute("aria-valuenow", "400");
    expect(document.querySelector(".bt-layout")).toHaveStyle({ "--chat-w": "400px" });
  });

  it("hides the chat, leaves a Chat tab at the edge, remembers it after a reload and brings it back", async () => {
    await mount();
    await userEvent.setup().click(screen.getByRole("button", { name: t("desks.chat.hide") }));
    expect(screen.queryByRole("textbox", { name: t("desks.chat.input") })).toBeNull();
    expect(screen.queryByRole("separator", { name: t("desks.terminal.resize") })).toBeNull();
    expect(localStorage.getItem("hokma.desk.backtest.chatHidden")).toBe("1");
    cleanup();
    mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} />);
    const tab = await screen.findByRole("button", { name: t("verdict.chat.show") });
    expect(screen.queryByRole("textbox", { name: t("desks.chat.input") })).toBeNull();
    await userEvent.setup().click(tab);
    await screen.findByRole("textbox", { name: t("desks.chat.input") });
    expect(localStorage.getItem("hokma.desk.backtest.chatHidden")).toBe("0");
    await waitFor(() => expect(screen.queryByRole("button", { name: t("verdict.chat.show") })).toBeNull());
  });

  it("without a strategy the chat asks to pick one and calls nothing", async () => {
    const calls = mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} params={{}} />);
    expect(await screen.findByText(t("verdict.chat.pick"))).toBeInTheDocument();
    expect(calls.some((c) => c.path.endsWith("/conversation"))).toBe(false);
  });
});
