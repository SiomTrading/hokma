import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { QueryState } from "@/api";
import { setLocale, t } from "@/i18n";
import { mockApi } from "@/screens/system/testkit";
import { renderWithApp } from "@/test/utils";
import { SummaryTab, sourceOf } from "./SummaryTab";
import { SUMMARY, TRADES, html } from "./testkit";
import type { RunSummary, RunTrades } from "./types";

beforeEach(() => setLocale("es"));
afterEach(() => vi.unstubAllGlobals());

const state = <T,>(data: T | undefined): QueryState<T> => ({ data, error: undefined, loading: false, reload: () => undefined });
const row = (key: string) => document.querySelector(`tr[data-row="${key}"]`) as HTMLElement;
const cells = (key: string) => within(row(key)).getAllByRole("cell").map((c) => c.textContent);
const digits = (text: string | null) => Number((text ?? "").replace(/[^0-9-]/g, ""));

function show(summary: RunSummary | undefined, trades: RunTrades | undefined = TRADES) {
  return renderWithApp(<SummaryTab summary={state(summary)} trades={state(trades)} runId={812} />);
}

describe("Resumen: Todas, Largos y Cortos", () => {
  it("has the three columns and the figures of the Strategy Analyzer, and long plus short is all", () => {
    show({ ...SUMMARY, warnings: ["data_source:schwab"] });
    expect(within(screen.getByRole("table")).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["Cifra", "Todas", "Largos", "Cortos"]);
    const [all, long, short] = cells("net");
    expect(digits(all ?? null)).toBe(12450);
    expect(digits(long ?? null) + digits(short ?? null)).toBe(digits(all ?? null));
    expect(cells("pf")).toEqual(["1,42", "1,61", "1,12"]);
    expect(cells("trades")).toEqual(["214 / 48%", "120 / 50%", "94 / 45%"]);
    expect(cells("mae")[0]).toContain("-210");
    expect(cells("costs")[0]).toContain("2060");
  });

  it("the deepest fall is only in Todas, in USD and with its share of the account; Sharpe, Sortino, Calmar and SQN too", () => {
    show({ ...SUMMARY, stats: { ...SUMMARY.stats, sqn: { value: 2.4 } } });
    expect(cells("drawdown")).toEqual(["-3120 USD (-9,4%)", t("verdict.sum.na"), t("verdict.sum.na")]);
    expect(cells("sharpe")).toEqual(["1,31", t("verdict.sum.na"), t("verdict.sum.na")]);
    expect(cells("sortino")[0]).toBe("1,88");
    expect(cells("calmar")[0]).toBe("0,92");
    expect(cells("sqn")[0]).toBe("2,40");
  });

  it("the data line says the source, the contract, the series and the range, and says so when the source was not recorded", () => {
    const { unmount } = show({ ...SUMMARY, warnings: ["data_source:schwab"] });
    const line = document.querySelector('[data-line="data"]')?.textContent ?? "";
    expect(line).toContain("Schwab");
    expect(line).toContain("CONT:NQ | 5m");
    expect(line).toMatch(/2025/);
    expect(sourceOf({ ...SUMMARY, warnings: ["data_source:schwab"] })).toBe("schwab");
    unmount();
    show(SUMMARY);
    expect(document.querySelector('[data-line="data"]')?.textContent).toContain(t("verdict.line.sourceUnknown"));
  });

  it("a side with no trades shows n/d, and a run with no trades saved says it", () => {
    show(SUMMARY, { ...TRADES, by_side: { ...TRADES.by_side, short: null } });
    expect(cells("net")[2]).toBe(t("verdict.sum.na"));
    expect(screen.queryByText(t("verdict.sum.empty"))).toBeNull();
  });

  it("without trades data it says there is nothing to show", () => {
    renderWithApp(<SummaryTab summary={state<RunSummary>(undefined)} trades={state<RunTrades>(undefined)} runId={0} />);
    expect(screen.getByText(t("verdict.sum.empty"))).toBeInTheDocument();
  });

  it("the link at the end brings the full report of the run and hides it again", async () => {
    mockApi({ "GET /api/verdict/runs/812/report": () => html("<html><body>report</body></html>") });
    show(SUMMARY);
    expect(document.querySelector("iframe")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.sum.report") }));
    expect(await screen.findByTitle(t("verdict.report.title", { run: 812 }))).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.sum.reportHide") }));
    expect(document.querySelector("iframe")).toBeNull();
  });
});
