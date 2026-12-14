import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearToken, setToken } from "@/api";
import type { StrategyTree } from "@/api/strategyBank";
import { setLocale, t } from "@/i18n";
import { BUILTIN_SCREENS, SIDEBAR_SCREENS } from "@/shell/screens";
import { mockApi } from "@/screens/system/testkit";
import type { Call } from "@/screens/system/testkit";
import { TEST_TOKEN, renderWithApp } from "@/test/utils";
import { setHub } from "../chat/hub";
import { FakeServer } from "../chat/testkit";
import { resetOwnerGate } from "../backtest/api";
import { AXES, backtestRoutes, fail, makeVerdict } from "../backtest/testkit";
import { StrategiesScreen, TREE_POLL_MS } from "./StrategiesScreen";

const V1 = { version: 1, strategy_id: "u_str005_v1", spec_version: null, display_name: "Cruce VWAP v1", on_desks: [] };
const V2 = { version: 2, strategy_id: "u_str005_v2", spec_version: null, display_name: "Cruce VWAP v2", on_desks: [] };
const TREE: StrategyTree = {
  folders: [
    { id: 1, name: "Futuros", parent_id: null, asset_type: "futures" },
    { id: 2, name: "Opciones", parent_id: null, asset_type: "options" },
    { id: 3, name: "Mis pruebas", parent_id: 1, asset_type: null },
  ],
  strategies: [
    { bank_id: 5, title: "Cruce VWAP", asset_type: "futures", folder_id: 1, status: "draft", versions: [V1, V2] },
    { bank_id: 6, title: "Rompimiento apertura", asset_type: "futures", folder_id: 1, status: "draft", versions: [{ version: 1, strategy_id: "u_str006_v1", spec_version: null, display_name: "Rompimiento apertura v1", on_desks: [] }] },
    { bank_id: 7, title: "Media 20", asset_type: null, folder_id: 3, status: "draft", versions: [{ version: 1, strategy_id: "u_str007_v1", spec_version: null, display_name: "Media 20 v1", on_desks: [{ desk_id: 1, desk_name: "Mesa NQ" }] }] },
    { bank_id: 8, title: "Vieja", asset_type: null, folder_id: null, status: "draft", versions: [{ version: 1, strategy_id: "u_str008_v1", spec_version: null, display_name: "Vieja v1", on_desks: [] }] },
  ],
};
const CONVERSATION = { conversation_id: 77, agent_slug: "hokma", model: "sonnet", title: "Estrategias: nueva", created: true };
const PROPS = { tabKey: "strategies", params: {}, active: true };
let server: FakeServer;

function routes(extra: Record<string, unknown> = {}) {
  return backtestRoutes({
    "GET /api/strategy-bank/tree": TREE,
    "POST /api/strategy-bank/conversation": CONVERSATION,
    "GET /api/strategy-code": { rows: [V1, V2].map((v) => ({ registry_id: v.strategy_id, version: v.version, stage: "generated" })) },
    "GET /api/verdict/strategies/u_str005_v1/params": AXES,
    "GET /api/verdict/strategies/u_str005_v2/params": AXES,
    "GET /api/verdict/u_str005_v1/1": () => fail(404, "no_run", "none"),
    "GET /api/verdict/u_str005_v2/1": () => fail(404, "no_run", "none"),
    ...extra,
  });
}

const row = (name: string) => screen.getByRole("treeitem", { name: new RegExp(`^${name}`) });
const begin = async (extra: Record<string, unknown> = {}) => {
  const calls = mockApi(routes(extra));
  renderWithApp(<StrategiesScreen {...PROPS} />);
  await screen.findByRole("tree", { name: t("strategies.tree.label") });
  return calls;
};
const writes = (calls: Call[]) => calls.filter((c) => c.method !== "GET" && !c.path.endsWith("/conversation"));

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
  vi.useRealTimers();
  setHub(null);
});

describe("One module with two tabs", () => {
  it("the side menu has Estrategias and no Backtest, and the module has its two tabs with the first active", async () => {
    expect(SIDEBAR_SCREENS).toContain("strategies");
    expect(SIDEBAR_SCREENS).not.toContain("backtest");
    expect(BUILTIN_SCREENS.strategies).toMatchObject({ titleKey: "screen.strategies", navKey: "nav.strategies" });
    await begin();
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual(["Estrategias", "Optimizador", "En vivo"]);
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
  });

  it("has every text in both languages", () => {
    for (const key of ["strategies.tab.optimizer", "strategies.menu.move", "strategies.delete.ask", "strategies.optimizer.pick", "strategies.type.crypto"]) {
      setLocale("en");
      const english = t(key, { name: "x" });
      setLocale("es");
      expect(t(key, { name: "x" }), key).not.toBe(english);
    }
  });

  it("a tab saved as Backtest restores the module on the Optimizador with that version", async () => {
    const registry = await import("@/shell/registry");
    await import("../backtest/register");
    const Tab = registry.getScreen("backtest")!.component;
    mockApi(routes());
    renderWithApp(<Tab tabKey="backtest" params={{ strategy: "u_str005_v2", version: "1" }} active />);
    expect(await screen.findByRole("tab", { name: "Optimizador", selected: true })).toBeInTheDocument();
    const select = await screen.findByRole("combobox", { name: t("verdict.select.label") });
    await waitFor(() => expect(select).toHaveValue("u_str005_v2@1"));
    expect(within(select).getByRole("option", { name: "Cruce VWAP v2 (sin corrida)" })).toBeInTheDocument();
  });
});

describe("The tree", () => {
  it("shows the types, the strategies with their versions, the folders of the owner and Sin clasificar, and never a code", async () => {
    await begin();
    expect(row("Futuros")).toHaveAttribute("aria-expanded", "true");
    expect(row("Mis pruebas")).toBeInTheDocument();
    expect(row("Opciones")).toBeInTheDocument();
    expect(row("Sin clasificar")).toBeInTheDocument();
    expect(row("Cruce VWAP")).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("treeitem", { name: /^Cruce VWAP v1/ })).toBeNull();
    await userEvent.click(row("Cruce VWAP"));
    expect(row("Cruce VWAP v1")).toBeInTheDocument();
    expect(row("Cruce VWAP v2")).toBeInTheDocument();
    expect(row("Media 20")).toHaveTextContent(t("strategies.on.short"));
    const dom = document.body.textContent ?? "";
    expect(dom).not.toMatch(/u_str|STR-|strategy_id/);
  });

  it("with nothing it says what to do and still has the chat", async () => {
    mockApi(routes({ "GET /api/strategy-bank/tree": { folders: [], strategies: [] } }));
    renderWithApp(<StrategiesScreen {...PROPS} />);
    expect(await screen.findByText(t("strategies.tree.empty"))).toBeInTheDocument();
    expect(await screen.findByRole("textbox", { name: t("strategies.chat.input") })).toBeInTheDocument();
  });

  it("a version the creator saves shows up on its own within the time of the polling", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let tree = TREE;
    mockApi(routes({ "GET /api/strategy-bank/tree": () => tree }));
    renderWithApp(<StrategiesScreen {...PROPS} />);
    await screen.findByRole("tree", { name: t("strategies.tree.label") });
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(row("Cruce VWAP"));
    expect(screen.queryByRole("treeitem", { name: /^Cruce VWAP v3/ })).toBeNull();
    tree = { ...TREE, strategies: [{ ...TREE.strategies[0]!, versions: [V1, V2, { ...V2, version: 3, strategy_id: "u_str005_v3", display_name: "Cruce VWAP v3" }] }, ...TREE.strategies.slice(1)] };
    await vi.advanceTimersByTimeAsync(TREE_POLL_MS + 50);
    expect(await screen.findByRole("treeitem", { name: /^Cruce VWAP v3/ })).toBeInTheDocument();
  });

  it("a click on the empty part of the tree deselects", async () => {
    await begin();
    await userEvent.click(row("Futuros"));
    expect(row("Futuros")).toHaveAttribute("aria-selected", "true");
    await userEvent.click(screen.getByRole("tree"));
    expect(row("Futuros")).toHaveAttribute("aria-selected", "false");
  });

  it("works with the keyboard: arrows move, Enter selects, F2 renames, Supr deletes a folder", async () => {
    const calls = await begin({ "PATCH /api/strategy-bank/6": { bank_id: 6, title: "Rompimiento 2" }, "DELETE /api/strategy-folders/2": { deleted: 2 } });
    const user = userEvent.setup();
    row("Futuros").focus();
    await user.keyboard("{ArrowDown}");
    expect(document.activeElement).toBe(row("Mis pruebas"));
    await user.keyboard("{ArrowRight}");
    await user.keyboard("{Enter}");
    expect(row("Mis pruebas")).toHaveAttribute("aria-selected", "true");
    row("Rompimiento apertura").focus();
    await user.keyboard("{F2}");
    const box = screen.getByRole("textbox", { name: t("strategies.menu.rename") });
    await user.clear(box);
    await user.type(box, "Rompimiento 2{Enter}");
    await waitFor(() => expect(writes(calls)).toContainEqual({ method: "PATCH", path: "/api/strategy-bank/6", body: { title: "Rompimiento 2" } }));
    row("Opciones").focus();
    await user.keyboard("{Delete}");
    await waitFor(() => expect(writes(calls).map((c) => `${c.method} ${c.path}`)).toContain("DELETE /api/strategy-folders/2"));
  });
});

describe("Organize", () => {
  it("creates a folder inside the selected folder and in the root", async () => {
    const calls = await begin({ "POST /api/strategy-folders": { id: 9, name: "Nueva", parent_id: 2, asset_type: null } });
    const user = userEvent.setup();
    await user.click(row("Opciones"));
    await user.click(screen.getByRole("button", { name: t("strategies.tree.add") }));
    await user.type(screen.getByRole("textbox", { name: t("strategies.tree.folderName") }), "Nueva{Enter}");
    await waitFor(() => expect(writes(calls)).toContainEqual({ method: "POST", path: "/api/strategy-folders", body: { name: "Nueva", parent_id: 2 } }));
    await user.click(screen.getByRole("tree"));
    await user.click(screen.getByRole("button", { name: t("strategies.tree.add") }));
    await user.type(screen.getByRole("textbox", { name: t("strategies.tree.folderName") }), "Raiz{Enter}");
    await waitFor(() => expect(writes(calls)).toContainEqual({ method: "POST", path: "/api/strategy-folders", body: { name: "Raiz" } }));
  });

  it("moves a strategy and a folder with Mover a..., the root and Sin clasificar included, never a folder into its own", async () => {
    const calls = await begin({ "PATCH /api/strategy-bank/6": { bank_id: 6 }, "PATCH /api/strategy-folders/3": { id: 3 } });
    const user = userEvent.setup();
    await user.click(within(row("Rompimiento apertura")).getByRole("button", { name: t("strategies.menu.of", { name: "Rompimiento apertura" }) }));
    await user.click(await screen.findByRole("menuitem", { name: t("strategies.menu.move") }));
    const dialog = await screen.findByRole("dialog");
    const places = within(dialog).getByRole("combobox", { name: t("strategies.move.to") });
    expect(within(places).getAllByRole("option").map((o) => o.textContent)).toEqual(["Sin clasificar", "Futuros", "Futuros / Mis pruebas", "Opciones"]);
    await user.selectOptions(places, "2");
    await user.click(within(dialog).getByRole("button", { name: t("strategies.move.do") }));
    await waitFor(() => expect(writes(calls)).toContainEqual({ method: "PATCH", path: "/api/strategy-bank/6", body: { folder_id: 2 } }));
    await user.click(within(row("Mis pruebas")).getByRole("button", { name: t("strategies.menu.of", { name: "Mis pruebas" }) }));
    await user.click(await screen.findByRole("menuitem", { name: t("strategies.menu.move") }));
    const second = within(await screen.findByRole("dialog")).getByRole("combobox", { name: t("strategies.move.to") });
    expect(within(second).getAllByRole("option").map((o) => o.textContent)).toEqual([t("strategies.move.root"), "Futuros", "Opciones"]);
    await user.selectOptions(second, "");
    await user.click(screen.getByRole("button", { name: t("strategies.move.do") }));
    await waitFor(() => expect(writes(calls)).toContainEqual({ method: "PATCH", path: "/api/strategy-folders/3", body: { parent_id: null } }));
  });

  it("renames a strategy from the right click menu", async () => {
    const calls = await begin({ "PATCH /api/strategy-bank/5": { bank_id: 5 } });
    const user = userEvent.setup();
    const { fireEvent } = await import("@testing-library/react");
    fireEvent.contextMenu(row("Cruce VWAP"));
    await user.click(await screen.findByRole("menuitem", { name: t("strategies.menu.rename") }));
    const box = screen.getByRole("textbox", { name: t("strategies.menu.rename") });
    await user.clear(box);
    await user.type(box, "Cruce nuevo{Enter}");
    await waitFor(() => expect(writes(calls)).toContainEqual({ method: "PATCH", path: "/api/strategy-bank/5", body: { title: "Cruce nuevo" } }));
  });

  it("asks before it deletes a version, and when the server says it is on in a desk it shows that text and keeps the tree", async () => {
    const calls = await begin({
      "DELETE /api/strategy-bank/7/versions/1": () => new Response(JSON.stringify({ detail: { code: "blocked", message: "It is on in the desk Desk NQ. Turn it off first." } }), { status: 409 }),
    });
    const user = userEvent.setup();
    await user.click(row("Media 20"));
    await user.click(within(row("Media 20 v1")).getByRole("button", { name: t("strategies.menu.of", { name: "Media 20 v1" }) }));
    await user.click(await screen.findByRole("menuitem", { name: t("strategies.menu.delete") }));
    expect(await screen.findByRole("alertdialog", { name: t("strategies.delete.ask", { name: "Media 20 v1" }) })).toBeInTheDocument();
    expect(writes(calls)).toEqual([]);
    await user.click(screen.getByRole("button", { name: t("strategies.delete.yes") }));
    expect(await screen.findByRole("alert")).toHaveTextContent("It is on in the desk Desk NQ. Turn it off first.");
    expect(row("Media 20 v1")).toBeInTheDocument();
  });

  it("shows the text of the server when a folder is not empty", async () => {
    await begin({ "DELETE /api/strategy-folders/1": () => new Response(JSON.stringify({ detail: { code: "blocked", message: "Empty the folder before deleting it." } }), { status: 409 }) });
    await userEvent.click(row("Futuros"));
    await userEvent.keyboard("{Delete}");
    expect(await screen.findByRole("alert")).toHaveTextContent("Empty the folder before deleting it.");
  });
});

describe("The one chat", () => {
  async function chat(extra: Record<string, unknown> = {}) {
    const calls = await begin(extra);
    const box = await screen.findByRole("textbox", { name: t("strategies.chat.input") });
    server.open();
    server.emit({ type: "history", conversation_id: "77", messages: [] });
    return { calls, box };
  }

  it("with nothing selected it is the chat of a new strategy and the message goes without a Sobre line", async () => {
    const { calls } = await chat();
    expect(calls.filter((c) => c.path === "/api/strategy-bank/conversation").map((c) => c.body)).toEqual([{}]);
    await userEvent.setup().type(screen.getByRole("textbox", { name: t("strategies.chat.input") }), "quiero un cruce de medias{Enter}");
    expect(server.last("send")).toMatchObject({ conversation_id: "77", text: "quiero un cruce de medias" });
    expect(screen.getByText("quiero un cruce de medias")).toBeInTheDocument();
  });

  it("with a folder selected it behaves as with nothing", async () => {
    const { calls } = await chat();
    await userEvent.click(row("Futuros"));
    await userEvent.setup().type(screen.getByRole("textbox", { name: t("strategies.chat.input") }), "otra{Enter}");
    expect(server.last("send")).toMatchObject({ text: "otra" });
    expect(calls.filter((c) => c.path === "/api/strategy-bank/conversation")).toHaveLength(1);
  });

  it("with a version selected the message names it, goes to the conversation of that strategy and the line is not shown", async () => {
    const { calls } = await chat();
    const user = userEvent.setup();
    await user.click(row("Cruce VWAP"));
    await user.click(row("Cruce VWAP v2"));
    await waitFor(() => expect(calls.filter((c) => c.path === "/api/strategy-bank/conversation").map((c) => c.body)).toEqual([{}, { bank_id: 5 }]));
    server.open();
    server.emit({ type: "history", conversation_id: "77", messages: [] });
    await user.type(await screen.findByRole("textbox", { name: t("strategies.chat.input") }), "sube el stop{Enter}");
    expect(server.last("send")).toMatchObject({ text: "Sobre: Cruce VWAP v2 (bank_id 5)\nsube el stop" });
    expect(screen.getByText("sube el stop")).toBeInTheDocument();
    expect(screen.queryByText(/bank_id/)).toBeNull();
  });

  it("with a strategy selected and no version it is about its last version", async () => {
    await chat();
    const user = userEvent.setup();
    await user.click(row("Cruce VWAP"));
    server.open();
    server.emit({ type: "history", conversation_id: "77", messages: [] });
    await user.type(await screen.findByRole("textbox", { name: t("strategies.chat.input") }), "hola{Enter}");
    expect(server.last("send")).toMatchObject({ text: "Sobre: Cruce VWAP v2 (bank_id 5)\nhola" });
  });

  it("has the splitter and the hide button of the other chats, and remembers them", async () => {
    await chat();
    const bar = screen.getByRole("separator", { name: t("desks.terminal.resize") });
    bar.focus();
    await userEvent.setup().keyboard("{ArrowLeft}");
    expect(localStorage.getItem("hokma.desk.strategies.chatWidth")).not.toBeNull();
    await userEvent.click(screen.getByRole("button", { name: t("desks.chat.hide") }));
    expect(localStorage.getItem("hokma.desk.strategies.chatHidden")).toBe("1");
    expect(await screen.findByRole("button", { name: t("strategies.chat.show") })).toBeInTheDocument();
  });
});

describe("Without approval", () => {
  it("has no Approve, Reject, Approved or Rejected anywhere, in either language, and never calls the routes that decided", async () => {
    setLocale("en");
    const calls = await begin();
    await userEvent.click(row("Cruce VWAP"));
    await userEvent.click(row("Cruce VWAP v2"));
    const text = document.body.textContent ?? "";
    expect(text).not.toMatch(/Approve|Reject|View sheet|Show sheet/i);
    expect(calls.some((c) => c.path.includes("/approve") || c.path.includes("/reject"))).toBe(false);
  });
});

describe("The Optimizador", () => {
  it("opens on the version selected in the tree and, with the names of the tree, never shows a code", async () => {
    await begin();
    const user = userEvent.setup();
    await user.click(row("Cruce VWAP"));
    await user.click(row("Cruce VWAP v2"));
    await user.click(screen.getByRole("tab", { name: "Optimizador" }));
    const select = await screen.findByRole("combobox", { name: t("verdict.select.label") });
    await waitFor(() => expect(select).toHaveValue("u_str005_v2@1"));
    expect(within(select).getByRole("option", { name: "Cruce VWAP v2 (sin corrida)" })).toBeInTheDocument();
    expect(within(select).getByRole("option", { name: "Cruce VWAP v1 (sin corrida)" })).toBeInTheDocument();
    expect(await screen.findByText(t("verdict.line.none"))).toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toMatch(/u_str/);
  });

  it("opens on the last version of a strategy that is selected without a version", async () => {
    await begin();
    await userEvent.click(row("Cruce VWAP"));
    await userEvent.click(screen.getByRole("tab", { name: "Optimizador" }));
    await waitFor(() => expect(screen.getByRole("combobox", { name: t("verdict.select.label") })).toHaveValue("u_str005_v2@1"));
  });

  it("without a selection it says to pick one in the first tab, and the selector is still there", async () => {
    await begin();
    await userEvent.click(screen.getByRole("tab", { name: "Optimizador" }));
    expect(await screen.findByText(t("strategies.optimizer.pick"))).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: t("verdict.select.label") })).toHaveValue("");
  });

  it("the new strategy is offered to the optimizer although nobody approved it and it never ran, and it runs from there", async () => {
    const calls = await begin();
    await userEvent.click(screen.getByRole("tab", { name: "Optimizador" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/api/strategy-code?stage=generated")).toBe(true));
    expect(calls.some((c) => c.path === "/api/strategy-code?stage=owner_reviewed")).toBe(true);
    const select = await screen.findByRole("combobox", { name: t("verdict.select.label") });
    await waitFor(() => expect(within(select).getByRole("option", { name: "Cruce VWAP v2 (sin corrida)" })).toBeInTheDocument());
  });

  it("changing the version in its selector marks it in the tree: the selection is one for both tabs", async () => {
    await begin();
    const user = userEvent.setup();
    await user.click(row("Cruce VWAP"));
    await user.click(row("Cruce VWAP v2"));
    await user.click(screen.getByRole("tab", { name: "Optimizador" }));
    const select = await screen.findByRole("combobox", { name: t("verdict.select.label") });
    await waitFor(() => expect(within(select).getByRole("option", { name: "Cruce VWAP v1 (sin corrida)" })).toBeInTheDocument());
    await user.selectOptions(select, "u_str005_v1@1");
    await user.click(screen.getByRole("tab", { name: "Estrategias" }));
    expect(row("Cruce VWAP v1")).toHaveAttribute("aria-selected", "true");
    expect(row("Cruce VWAP v2")).toHaveAttribute("aria-selected", "false");
  });

  it("the chat of the Optimizador is titled with the name and its line names the version without showing it", async () => {
    await begin({ "POST /api/verdict/u_str005_v2/1/conversation": { ...CONVERSATION, conversation_id: 88, title: "Backtest u_str005_v2 v1" } });
    const user = userEvent.setup();
    await user.click(row("Cruce VWAP"));
    await user.click(row("Cruce VWAP v2"));
    await user.click(screen.getByRole("tab", { name: "Optimizador" }));
    const box = await screen.findByRole("textbox", { name: t("desks.chat.input") });
    server.open();
    server.emit({ type: "history", conversation_id: "88", messages: [] });
    await user.type(box, "que ves?{Enter}");
    expect(server.last("send")).toMatchObject({ conversation_id: "88", text: "Sobre Cruce VWAP v2 (u_str005_v2 v1):\nque ves?" });
    expect(screen.queryByText(/u_str005/)).toBeNull();
  });
});

void makeVerdict;
