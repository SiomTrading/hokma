import { cleanup, screen, waitFor, within } from "@testing-library/react";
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
import { QUESTIONS, SUMMARY, TRADES, backtestRoutes, fail, makeVerdict } from "./testkit";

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

  it("asks the open questions as a message of the creator in the chat, with no Answer button and no sheet (SPEC-049)", async () => {
    await mount({ "GET /api/verdict/ema_cross_nq/3/questions": QUESTIONS });
    const log = screen.getByRole("log", { name: t("chat.messages") });
    expect(await within(log).findByText(t("verdict.questions.chat.intro.many", { n: 3 }))).toBeInTheDocument();
    expect(log.textContent).toContain(t("verdict.question.survivorship_free"));
    expect(log.textContent).toContain(t("verdict.question.gaps_checked"));
    expect(log.textContent).toContain(t("verdict.question.holdout_untouched"));
    expect(log.textContent).not.toContain(t("verdict.question.point_in_time"));      // the answered one is not asked again
    expect(log.textContent).toContain(t("verdict.questions.chat.how"));
    expect(screen.queryByRole("button", { name: "Responder" })).toBeNull();
    expect(document.querySelector(".bt-questions")).toBeNull();
  });

  it("the owner answers by writing: the answers are saved, the suggestion is recomputed and nothing goes to the creator", async () => {
    const after = makeVerdict({ verdict: "review", open_questions: [], sentences: ["Suggestion: review.", "Most solid.", "Next step."] });
    let questions = QUESTIONS;
    const { calls, box } = await mount({
      "GET /api/verdict/ema_cross_nq/3/questions": () => questions,
      "POST /api/verdict/ema_cross_nq/3/answers": () => {
        questions = questions.map((q) => ({ ...q, status: "answered" as const, answer: "yes" as const }));
        return { saved: 3 };
      },
      "POST /api/verdict/41/recompute": after,
    });
    await screen.findByText(t("verdict.questions.chat.intro.many", { n: 3 }));
    await userEvent.setup().type(box, "1 si{Shift>}{Enter}{/Shift}2 no: sin revisar{Shift>}{Enter}{/Shift}3 no aplica{Enter}");
    await screen.findByText(t("verdict.questions.saved"));
    const answers = calls.find((c) => c.path.endsWith("/answers"));
    expect(answers?.body).toEqual({
      answers: [
        { key: "survivorship_free", value: "yes" },
        { key: "gaps_checked", value: "no", note: "sin revisar" },
        { key: "holdout_untouched", value: "na" },
      ],
    });
    expect(calls.find((c) => c.path === "/api/verdict/41/recompute")?.body).toEqual({ cause: "answers" });
    expect(calls.filter((c) => c.method === "POST" && !c.path.endsWith("/conversation")).map((c) => c.path)).toEqual(["/api/verdict/ema_cross_nq/3/answers", "/api/verdict/41/recompute"]);
    expect(server.last("send")).toBeUndefined();
    await screen.findByText(new RegExp(t("verdict.variant.review")));
    // everything is answered: the creator has nothing left to ask
    await waitFor(() => expect(screen.queryByText(t("verdict.questions.chat.intro.many", { n: 3 }))).toBeNull());
    expect(screen.queryByText(t("verdict.recomputing"))).toBeNull();
  });

  it("shows that it is recomputing while the server works", async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const { box } = await mount({
      "GET /api/verdict/ema_cross_nq/3/questions": QUESTIONS,
      "POST /api/verdict/ema_cross_nq/3/answers": { saved: 1 },
      "POST /api/verdict/41/recompute": async () => {
        await gate;
        return makeVerdict({ verdict: "review", verdict_id: 42 });
      },
    });
    await screen.findByText(t("verdict.questions.chat.intro.many", { n: 3 }));
    await userEvent.setup().type(box, "1 si{Enter}");
    expect(await screen.findByText(t("verdict.recomputing"))).toBeInTheDocument();
    expect(within(document.querySelector(".bt-center") as HTMLElement).queryByRole("alert")).toBeNull();
    release?.();
    await screen.findByText(new RegExp(t("verdict.variant.review")));
    expect(screen.queryByText(t("verdict.recomputing"))).toBeNull();
  });

  it("a message that is not an answer still goes to the creator while there are open questions", async () => {
    const { calls, box } = await mount({ "GET /api/verdict/ema_cross_nq/3/questions": QUESTIONS });
    await screen.findByText(t("verdict.questions.chat.intro.many", { n: 3 }));
    await userEvent.setup().type(box, "por que cae?{Enter}");
    expect(server.last("send")).toMatchObject({ conversation_id: "77", text: "Sobre ema_cross_nq v3, corrida 812:\npor que cae?" });
    expect(calls.some((c) => c.path.endsWith("/answers"))).toBe(false);
  });

  it("when saving the answers fails it says so and the questions stay open", async () => {
    const { box } = await mount({
      "GET /api/verdict/ema_cross_nq/3/questions": QUESTIONS,
      "POST /api/verdict/ema_cross_nq/3/answers": () => fail(500, "boom", "boom"),
    });
    await screen.findByText(t("verdict.questions.chat.intro.many", { n: 3 }));
    await userEvent.setup().type(box, "1 si{Enter}");
    expect(await within(document.querySelector(".bt-center") as HTMLElement).findByRole("alert")).toBeInTheDocument();
    expect(screen.getByText(t("verdict.questions.chat.intro.many", { n: 3 }))).toBeInTheDocument();
  });

  it("does not ask when the version has no open questions", async () => {
    await mount({ "GET /api/verdict/ema_cross_nq/3": makeVerdict({ open_questions: [] }) });
    await screen.findByRole("textbox", { name: t("desks.chat.input") });
    expect(screen.queryByText(t("verdict.questions.chat.how"))).toBeNull();
  });
});
