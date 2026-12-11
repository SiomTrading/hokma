import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocale, t } from "@/i18n";
import { resetRegistry } from "@/shell/registry";
import { BUILTIN_SCREENS, SIDEBAR_SCREENS, screenMeta } from "@/shell/screens";
import { mockApi } from "@/screens/system/testkit";
import type { Call } from "@/screens/system/testkit";
import { renderShell, renderWithApp } from "@/test/utils";
import { BacktestScreen } from "./BacktestScreen";
import { resetOwnerGate } from "./api";
import { QUESTIONS, STRATEGIES, THRESHOLDS_V4, backtestRoutes, fail, json, makeChecks, makeVerdict } from "./testkit";

beforeEach(() => {
  setLocale("es");
  resetOwnerGate();
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const PROPS = { tabKey: "backtest", params: {}, active: true };

const routes = backtestRoutes;
const tabNames = () => screen.getAllByRole("tab").map((tab) => tab.textContent);
const blocks = () => Array.from(document.querySelectorAll("[data-block]")).map((el) => (el as HTMLElement).dataset.block);
const openFold = async (name: string) => {
  const fold = document.querySelector(`[data-fold="${name}"]`) as HTMLElement;
  await userEvent.click(fold.querySelector("summary") as HTMLElement);
  return fold;
};
const goReviews = () => userEvent.click(screen.getByRole("tab", { name: t("verdict.tab.reviews") }));
/** The writes the screen made, without the one that opens the chat of the version. */
const posts = (calls: Call[]) => calls.filter((c) => c.method === "POST" && !c.path.endsWith("/conversation")).map((c) => c.path);
const suggestion = () => `${t("verdict.variant.no_go")}. ${t("verdict.questions.open.one")}`;

describe("Registration and navigation (OPT-21, 1.5.0)", () => {
  it("the Backtest has no entry of its own in the side menu: it is the tab Optimizador of Estrategias, and the id only restores an old tab", () => {
    expect(SIDEBAR_SCREENS).not.toContain("backtest");
    expect(SIDEBAR_SCREENS.indexOf("strategies")).toBe(SIDEBAR_SCREENS.indexOf("desks") + 1);
    expect(BUILTIN_SCREENS.backtest).toMatchObject({ titleKey: "screen.strategies", navKey: "nav.strategies" });
    expect(screenMeta("backtest")?.icon).toBe("strategies");
    expect(t("nav.strategies")).toBe("Estrategias");
  });

  it("the side menu shows Estrategias after Money desks and no Backtest", () => {
    resetRegistry();
    renderShell();
    const menu = screen.getByRole("complementary", { name: t("nav.menu") });
    const names = within(menu).getAllByRole("button").map((b) => b.getAttribute("aria-label") ?? b.textContent ?? "");
    const desks = names.findIndex((n) => n.includes(t("nav.desks")));
    expect(desks).toBeGreaterThanOrEqual(0);
    expect(names[desks + 1]).toContain(t("nav.strategies"));
    expect(names.some((n) => n.includes("Backtest"))).toBe(false);
  });

  it("registers the id backtest for the tabs that an older Hokma saved, with the title of the module and never the id of the strategy", async () => {
    vi.resetModules();
    const registry = await import("@/shell/registry");
    await import("./register");
    const registration = registry.getScreen("backtest");
    expect(registration?.component).toBeTypeOf("function");
    expect(registration?.title?.({}, t)).toBe("Estrategias");
    expect(registration?.title?.({ strategy: "u_str012_v3", version: "3" }, t)).toBe("Estrategias");
  });

  it("without parameters it shows the selector with the strategies that have a finished run and nothing else", async () => {
    mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} />);
    const select = await screen.findByRole("combobox", { name: t("verdict.select.label") });
    await waitFor(() => expect(within(select).getAllByRole("option")).toHaveLength(1 + STRATEGIES.length));
    expect(within(select).getByRole("option", { name: "ema_cross_nq v3 (DT)" })).toBeInTheDocument();
    expect(screen.getByText(t("verdict.screen.pick"))).toBeInTheDocument();
    expect(screen.queryAllByRole("tab")).toHaveLength(0);
    expect(blocks()).toEqual([]);
  });

  it("choosing a strategy loads its suggestion line and the six tabs, with the summary open", async () => {
    mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} />);
    const select = await screen.findByRole("combobox", { name: t("verdict.select.label") });
    await waitFor(() => expect(within(select).getAllByRole("option").length).toBeGreaterThan(1));
    await userEvent.selectOptions(select, "ema_cross_nq@3");
    expect(await screen.findByText(suggestion())).toBeInTheDocument();
    expect(tabNames()).toEqual(["summary", "trades", "chart", "optimization", "reviews", "log"].map((k) => t(`verdict.tab.${k}`)));
    expect(screen.getByRole("tab", { name: t("verdict.tab.summary") })).toHaveAttribute("aria-selected", "true");
    expect(await screen.findByRole("table", { name: t("verdict.tab.summary") })).toBeInTheDocument();
  });

  it("opens straight on {strategy, version} from the tab parameters", async () => {
    const calls = mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    expect(calls.some((c) => c.path === "/api/verdict/ema_cross_nq/3")).toBe(true);
    expect(screen.getByRole("combobox", { name: t("verdict.select.label") })).toHaveValue("ema_cross_nq@3");
  });

  it("says there are no strategies with a run when the list is empty", async () => {
    mockApi({ "GET /api/verdict/strategies": [] });
    renderWithApp(<BacktestScreen {...PROPS} />);
    expect(await screen.findByText(t("verdict.screen.noStrategies"))).toBeInTheDocument();
  });
});

describe("Nothing recalculates by itself and the reviews are closed (SPEC-064 2.6)", () => {
  it("there is no Evaluar button on the screen: the only way to a verdict is Run", async () => {
    mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    for (const name of [/evaluar/i, /recalcular/i]) expect(screen.queryByRole("button", { name })).toBeNull();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeEnabled();
  });

  it("the Reviews tab opens with every drawer closed, the editor of the limits is not mounted and the suggestion stays on top", async () => {
    mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    await goReviews();
    const folds = Array.from(document.querySelectorAll("details.bt-fold"));
    expect(folds.map((f) => (f as HTMLElement).dataset.fold)).toEqual(["verdict", "checks", "thresholds", "walkforward", "montecarlo", "suggestions", "notices"]);
    expect(folds.every((f) => !(f as HTMLDetailsElement).open)).toBe(true);
    expect(blocks()).toEqual([]);
    expect(screen.queryByRole("region", { name: t("verdict.th.title", { line: "DT", version: 4 }) })).toBeNull();
    expect(screen.getByText(suggestion())).toBeInTheDocument();
  });

  it("the drawer of the limits opens the editor and the close button of the editor closes the drawer", async () => {
    mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    await goReviews();
    await openFold("thresholds");
    expect(await screen.findByRole("region", { name: t("verdict.th.title", { line: "DT", version: 4 }) })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.th.close") }));
    expect(screen.queryByRole("region", { name: t("verdict.th.title", { line: "DT", version: 4 }) })).toBeNull();
    expect((document.querySelector('[data-fold="thresholds"]') as HTMLDetailsElement).open).toBe(false);
  });

  it("the old header line (last evaluation, run, limits, removed checks) is the top of the Verdict drawer", async () => {
    const verdict = makeVerdict({
      excluded: [{ key: "holdout_untouched", reason: null, by: "owner", at: "2026-11-25T10:00:00Z" }],
      checks: makeChecks({ holdout_untouched: { status: "unknown", excluded: true } }),
    });
    mockApi(routes({ "GET /api/verdict/ema_cross_nq/3": verdict }));
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    await goReviews();
    await openFold("verdict");
    const meta = document.querySelector(".bt-meta")?.textContent ?? "";
    expect(meta).toContain(t("verdict.header.last", { when: "" }).trim());
    expect(meta).toContain(t("verdict.header.run", { run: 812 }));
    expect(meta).toContain(t("verdict.header.thresholds", { line: "DT", version: 4 }));
    expect(meta).toContain(t("verdict.header.removed.one"));
    expect(screen.getByText(t("verdict.header.inherited.one"))).toBeInTheDocument();
    expect(blocks()).toEqual(["verdict"]);
  });

  it("a verdict whose only exclusion is the system's says nothing about removed checks", async () => {
    mockApi(
      routes({
        "GET /api/verdict/ema_cross_nq/3": makeVerdict({
          checks: makeChecks({ survivorship_free: { status: "unknown", excluded: true } }),
          excluded: [{ key: "survivorship_free", reason: "not_applicable:single_instrument", by: "system", at: "2026-11-25T10:00:00Z" }],
        }),
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    await goReviews();
    await openFold("verdict");
    expect(document.querySelector(".bt-meta")?.textContent).not.toContain(t("verdict.header.removed.one"));
    expect(document.querySelector(".bt-inherited")).toBeNull();
  });

  it("Remove recalculates: the screen shows the verdict that comes back and the row struck", async () => {
    const after = makeVerdict({
      verdict: "needs_evidence",
      sentences: ["Suggestion: data is missing.", "Most solid: the deflated Sharpe.", "Suggested next step: answer."],
      excluded: [{ key: "pbo", reason: null, by: "owner", at: "2026-11-25T21:00:00Z" }],
      checks: makeChecks({ pbo: { status: "fail", excluded: true } }),
    });
    const calls = mockApi(routes({ "POST /api/verdict/41/exclude": after }));
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    await goReviews();
    await openFold("checks");
    await userEvent.click(await screen.findByRole("button", { name: new RegExp("^" + t("verdict.row.exclude") + ": " + t("verdict.check.pbo")) }));
    await userEvent.click(screen.getByRole("button", { name: t("verdict.row.confirmExclude") }));
    await screen.findByText(new RegExp(t("verdict.variant.needs_evidence")));
    expect(posts(calls)).toEqual(["/api/verdict/41/exclude"]);
    expect(document.querySelector('[data-check="pbo"]')).toHaveAttribute("data-status", "excluded");
  });

  it("answering from the sheet updates the suggestion in the same view", async () => {
    const after = makeVerdict({ verdict: "review", open_questions: [], sentences: ["Suggestion: review.", "Most solid.", "Next step."] });
    let questions = QUESTIONS;
    const calls = mockApi(
      routes({
        "GET /api/verdict/ema_cross_nq/3/questions": () => questions,
        "POST /api/verdict/ema_cross_nq/3/answers": () => {
          questions = questions.map((q) => ({ ...q, status: "answered" as const, answer: "yes" as const }));
          return { saved: 1 };
        },
        "POST /api/verdict/41/recompute": after,
      }),
    );
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    await userEvent.click(screen.getByRole("button", { name: t("verdict.questions.answer") }));
    await screen.findByRole("region", { name: t("verdict.q.title", { n: 3 }) });
    await userEvent.click(await screen.findByRole("button", { name: t("verdict.q.confirm") }));
    await screen.findByText(t("verdict.variant.review"));
    expect(posts(calls)).toEqual(["/api/verdict/ema_cross_nq/3/answers", "/api/verdict/41/recompute"]);
  });
});

describe("States of the screen (7.3)", () => {
  it("a version with no run says so and can still be run", async () => {
    mockApi(routes({ "GET /api/verdict/nothing/1": () => fail(404, "no_run", "no finished run"), "GET /api/verdict/strategies/nothing/params": [] }));
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "nothing", version: "1" }} />);
    expect(await screen.findByText(t("verdict.screen.noRun"))).toBeInTheDocument();
    expect(screen.getByText(t("verdict.line.none"))).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: t("verdict.tab.summary") })).toBeNull();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeEnabled();
  });

  it("a version that was never evaluated still shows its last run and says it has no suggestion yet", async () => {
    mockApi(routes({ "GET /api/verdict/ema_cross_nq/3": () => fail(404, "no_verdict", "none") }));
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    expect(await screen.findByText(t("verdict.line.noEval"))).toBeInTheDocument();
    expect(await screen.findByRole("table", { name: t("verdict.tab.summary") })).toBeInTheDocument();
    expect(screen.queryByText(t("verdict.line.none"))).toBeNull();
  });

  it("a run that has no readable trades says there is no run, as the tab Resumen does", async () => {
    mockApi(routes({ "GET /api/verdict/ema_cross_nq/3": () => fail(404, "no_verdict", "none"), "GET /api/verdict/runs/812/trades": () => fail(404, "no_run", "no run") }));
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    expect(await screen.findByText(t("verdict.line.none"))).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(t("verdict.line.noEval"))).toBeNull());
  });

  it("a run with its suggestion shows the suggestion, never the lines of no run or no evaluation", async () => {
    mockApi(routes());
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    expect(await screen.findByRole("table", { name: t("verdict.tab.summary") })).toBeInTheDocument();
    expect(screen.queryByText(t("verdict.line.none"))).toBeNull();
    expect(screen.queryByText(t("verdict.line.noEval"))).toBeNull();
  });

  it("a run with no walk-forward says it in the drawer of the verdict and leaves the map empty with its reason", async () => {
    const verdict = makeVerdict({
      verdict: "needs_evidence",
      runs: { run: 812, walkforward: null, optimize: null, montecarlo: null },
      ideal: { status: "not_found", params: null, plateau_size: null, run_id: null, reason: "no_optimization" },
    });
    mockApi(routes({ "GET /api/verdict/ema_cross_nq/3": verdict }));
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(new RegExp(t("verdict.variant.needs_evidence")));
    await userEvent.click(screen.getByRole("tab", { name: t("verdict.tab.optimization") }));
    expect(within(document.querySelector('[data-block="optimization"]') as HTMLElement).getByText(t("verdict.opt.empty"))).toBeInTheDocument();
    await goReviews();
    await openFold("verdict");
    expect(screen.getByText(t("verdict.screen.noWalkForward"))).toBeInTheDocument();
    await openFold("montecarlo");
    expect(within(document.querySelector('[data-block="montecarlo"]') as HTMLElement).getByRole("button", { name: t("verdict.mc.run") })).toBeInTheDocument();
    await openFold("notices");
    expect(within(document.querySelector('[data-block="notices"]') as HTMLElement).getByText(t("verdict.notice.monte_carlo_missing"))).toBeInTheDocument();
  });

  it("while the server evaluates it shows the progress of the neighbors and keeps the previous suggestion in view", async () => {
    mockApi(routes({ "GET /api/verdict/ema_cross_nq/3": makeVerdict({ evaluating: { done: 3, total: 12 } }) }));
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    expect(await screen.findByText(t("verdict.screen.progress", { k: 3, n: 12 }))).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("value", "3");
    expect(screen.getByText(suggestion())).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
  });

  it("a line with no thresholds shows the notice in the Reviews tab and creates them copying SWC", async () => {
    const calls: Call[] = mockApi({
      "GET /api/verdict/strategies": STRATEGIES,
      "GET /api/verdict/strategies/lp_core/params": [],
      "GET /api/verdict/lp_core/2": () => fail(404, "no_verdict", "none"),
      "GET /api/verdict/thresholds/LP": () => json({ code: "bad_input", reason: "no_thresholds", detail: "no thresholds" }, 400),
      "GET /api/verdict/runs/701/summary": () => fail(404, "no_run", "none"),
      "GET /api/verdict/runs/701/trades": () => fail(404, "no_run", "none"),
      "POST /api/verdict/thresholds/LP/copy-from/SWC": { ...THRESHOLDS_V4, line: "LP", version: 1 },
    });
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "lp_core", version: "2" }} />);
    await screen.findByText(t("verdict.line.none"));
    await goReviews();
    expect(await screen.findByText(t("verdict.screen.noThresholds", { line: "LP" }))).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.screen.copyThresholds") }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path.endsWith("/copy-from/SWC"))).toBe(true));
  });

  it("without the owner confirmation everything is visible but Remove, Save, Answer and Run are off, with the notice", async () => {
    mockApi(routes({ "POST /api/verdict/41/exclude": () => json({ code: "owner_confirmation_required", detail: "owner confirmation required" }, 403) }));
    renderWithApp(<BacktestScreen {...PROPS} params={{ strategy: "ema_cross_nq", version: "3" }} />);
    await screen.findByText(suggestion());
    expect(screen.queryByText(t("verdict.owner.missing"))).toBeNull();
    await goReviews();
    await openFold("checks");
    await userEvent.click(await screen.findByRole("button", { name: new RegExp("^" + t("verdict.row.exclude") + ": " + t("verdict.check.pbo")) }));
    await userEvent.click(screen.getByRole("button", { name: t("verdict.row.confirmExclude") }));
    expect(await screen.findByText(t("verdict.owner.missing"))).toBeInTheDocument();
    for (const button of screen.getAllByRole("button", { name: new RegExp("^" + t("verdict.row.exclude") + ": ") })) expect(button).toBeDisabled();
    for (const button of screen.getAllByRole("button", { name: t("verdict.questions.answer") })) expect(button).toBeDisabled();
    expect(screen.getByRole("button", { name: t("verdict.cfg.execute") })).toBeDisabled();
    await openFold("thresholds");
    expect(await screen.findByRole("button", { name: t("verdict.th.save") })).toBeDisabled();
  });
});
