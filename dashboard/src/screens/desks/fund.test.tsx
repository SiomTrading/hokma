import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocale, t } from "@/i18n";
import { setChatStart, takeChatStart } from "@/screens/chat/start";
import { renderShell } from "@/test/utils";
import { resetDesksStore } from "./store";
import { TODAY_EMPTY } from "./todayFixture";
import type { DeskSummary } from "./types";

function desk(patch: Partial<DeskSummary>): DeskSummary {
  return {
    id: 1, project_id: 10, name: "Mesa A", focus: null, capital: 10000, currency: "USD", status: "active", template: "standard",
    today: 0, drawdown: null, agents_total: 7, agents_working: 0, tokens_week: 0, token_budget: null, budget_state: "ok",
    ...patch,
  };
}

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });
/** The long dash, built by code so this file stays free of it. */
const DASH = String.fromCharCode(0x2014);

interface Call { url: string; method: string; body: unknown }

function stubApi(desks: DeskSummary[]) {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      calls.push({ url: String(url), method, body });
      if (url === "/api/desks") return json({ desks });
      if (url === "/api/today") return json(TODAY_EMPTY);
      return json({});
    }),
  );
  return calls;
}

const menu = () => screen.getByRole("complementary", { name: t("nav.menu") });
const openFund = async () => {
  await userEvent.click(within(menu()).getByRole("button", { name: /Mesas de dinero/ }));
  await screen.findByRole("heading", { name: "Fondo" });
};

beforeEach(() => {
  setLocale("es");
  resetDesksStore();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the Fund", () => {
  it("shows one card per desk with its state, capital, result of the day, drawdown and agents working", async () => {
    stubApi([
      desk({ id: 1, name: "Futuros NQ", focus: "Intraday futures", capital: 10000, agents_working: 2 }),
      desk({ id: 2, name: "Swing", capital: 25000, status: "paused", token_budget: 1000, tokens_week: 850, budget_state: "warn" }),
    ]);
    renderShell();
    await openFund();
    const first = await screen.findByRole("button", { name: "Abrir la mesa Futuros NQ" });
    expect(first).toHaveTextContent("Intraday futures");
    expect(first).toHaveTextContent("Activa");
    expect(first).toHaveTextContent("10.000");
    expect(first).toHaveTextContent("0,00");
    expect(first).toHaveTextContent("Sin datos");
    expect(first).toHaveTextContent("2 de 7 agentes trabajando");
    const second = screen.getByRole("button", { name: "Abrir la mesa Swing" });
    expect(second).toHaveTextContent("En pausa");
    expect(second).toHaveTextContent("Presupuesto al 80%");
  });

  it("adds up the capital, the day and the equity of the DIFFERENT accounts of the desks (a shared one counts once)", async () => {
    const account = (id: number, initial: number, equity: number | null) => ({
      id, name: "Cuenta " + id, broker: "Hokma Simulated", initial_capital: initial, balance: { cash: equity, equity, currency: "USD" }, as_of: "2026-11-19T12:00:00Z",
    });
    stubApi([
      desk({ id: 1, today: 150, accounts: [account(1, 10000, 10150), account(3, 5000, 5000)] }),
      desk({ id: 2, name: "B", today: -50, accounts: [account(2, 25000, 24950), { ...account(3, 5000, 5000), shared_with: [1] }] }),
      desk({ id: 3, name: "C", capital: 99999 }),
    ]);
    renderShell();
    await openFund();
    await screen.findByRole("button", { name: "Abrir la mesa Mesa A" });
    expect(screen.getByText("40.000")).toBeInTheDocument();
    expect(screen.getByText("+100,00")).toBeInTheDocument();
    expect(screen.getByText("40.100,00")).toBeInTheDocument();
    expect(screen.getByText(t("desks.kpi.capitalOf", { n: "3" }))).toBeInTheDocument();
    expect(screen.getAllByText(t("desks.accounts.shared.one")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("region", { name: "Curva del fondo" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Actividad de las mesas" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Abrir la mesa Mesa A" })).toHaveTextContent("Hokma Simulated");
  });

  it("says the equity is not available instead of inventing it", async () => {
    stubApi([desk({ id: 1, accounts: [{ id: 1, name: "X", broker: "Hokma Simulated", initial_capital: 1000, balance: { cash: null, equity: null, currency: "USD" }, as_of: "" }] })]);
    renderShell();
    await openFund();
    await screen.findByRole("button", { name: "Abrir la mesa Mesa A" });
    expect(screen.getAllByText(t("desks.accounts.unavailable")).length).toBeGreaterThan(0);
  });

  it("keeps 'Lecciones del fondo' disabled and shows no step label", async () => {
    stubApi([]);
    renderShell();
    await openFund();
    const lessons = await screen.findByRole("tab", { name: "Lecciones del fondo" });
    expect(lessons).toBeDisabled();
    expect(screen.queryByText(/paso \d/i)).not.toBeInTheDocument();
  });

  it("opens a desk when its card is clicked", async () => {
    stubApi([desk({ id: 5, name: "Futuros NQ" })]);
    renderShell();
    await openFund();
    await userEvent.click(await screen.findByRole("button", { name: "Abrir la mesa Futuros NQ" }));
    expect(await screen.findByRole("tablist", { name: "Secciones de la mesa" })).toBeInTheDocument();
  });
});

describe("creating a desk", () => {
  it("'+ Crear mesa' opens the chat with the first message, shows no form and creates nothing", async () => {
    const calls = stubApi([]);
    renderShell();
    await openFund();
    await userEvent.click(await screen.findByRole("button", { name: "+ Crear mesa" }));
    await waitFor(() => {
      const boxes = screen.getAllByPlaceholderText(t("chat.composer.placeholder")) as HTMLTextAreaElement[];
      expect(boxes.some((box) => box.value === t("desks.hokma.start"))).toBe(true);
    });
    expect(t("desks.hokma.start")).toContain("Pregúntame qué quiero operar");
    expect(await screen.findByText(t("desks.hokma.toast"))).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("has one button to create, and the empty fund goes to the chat too", async () => {
    stubApi([]);
    renderShell();
    await openFund();
    expect(await screen.findAllByRole("button", { name: "+ Crear mesa" })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Pedirle a Hokma que cree una" })).not.toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: t("desks.fund.empty.button") }));
    await waitFor(() => {
      const boxes = screen.getAllByPlaceholderText(t("chat.composer.placeholder")) as HTMLTextAreaElement[];
      expect(boxes.some((box) => box.value === t("desks.hokma.start"))).toBe(true);
    });
  });

  it("opens the chat right away when the menu asks for a new desk", async () => {
    stubApi([desk({ id: 1 })]);
    renderShell();
    await userEvent.click(await within(menu()).findByRole("button", { name: "Nueva mesa" }));
    await waitFor(() => {
      const boxes = screen.getAllByPlaceholderText(t("chat.composer.placeholder")) as HTMLTextAreaElement[];
      expect(boxes.some((box) => box.value === t("desks.hokma.start"))).toBe(true);
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("reads in English too", async () => {
    setLocale("en");
    stubApi([]);
    renderShell();
    await userEvent.click(within(menu()).getByRole("button", { name: /Money desks/ }));
    await userEvent.click(await screen.findByRole("button", { name: "+ Create desk" }));
    await waitFor(() => {
      const boxes = screen.getAllByPlaceholderText(t("chat.composer.placeholder")) as HTMLTextAreaElement[];
      expect(boxes.some((box) => box.value === "I want to create a money desk. Ask me what I want to trade, the style, the agents and the rules, and show me the summary before you create it.")).toBe(true);
    });
  });
});

describe("handing a first message to a new chat", () => {
  it("gives the text once to its own draft and to nobody else", () => {
    setChatStart("d1", "hello");
    expect(takeChatStart("other")).toBeNull();
    expect(takeChatStart("d1")).toBe("hello");
    expect(takeChatStart("d1")).toBeNull();
    expect(takeChatStart(null)).toBeNull();
  });

  it("has no long dash in the texts of the creation flow", async () => {
    const { getCatalog } = await import("@/i18n");
    for (const locale of ["es", "en"] as const) {
      const catalog = getCatalog(locale);
      for (const key of Object.keys(catalog).filter((k) => k.startsWith("desks."))) expect(catalog[key]!.includes(DASH), key).toBe(false);
    }
  });
});
