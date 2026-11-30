import { screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import type { QueryState } from "@/api";
import { setLocale, t } from "@/i18n";
import { renderWithApp } from "@/test/utils";
import { ChartTab, underwater } from "./ChartTab";
import { TRADES } from "./testkit";
import type { RunTrades } from "./types";

beforeEach(() => setLocale("es"));

const state = (data: RunTrades | undefined): QueryState<RunTrades> => ({ data, error: undefined, loading: false, reload: () => undefined });

describe("Grafico", () => {
  it("draws the curve of the account and, under it, the fall", () => {
    renderWithApp(<ChartTab trades={state(TRADES)} />);
    expect(screen.getByRole("img", { name: t("verdict.chart.equity") }).querySelector("polyline")?.getAttribute("points")?.split(" ")).toHaveLength(4);
    expect(screen.getByRole("img", { name: t("verdict.chart.drawdown") }).querySelector("polyline")).not.toBeNull();
  });

  it("the lowest point of the fall is the maximum drawdown in USD that the server sent", () => {
    const curve = TRADES.equity.equity_usd.map(Number);
    expect(Math.min(...underwater(curve))).toBe(Number(TRADES.max_drawdown_usd));
    expect(underwater([5, 7, 6, 9, 3])).toEqual([0, 0, -1, 0, -6]);
    renderWithApp(<ChartTab trades={state(TRADES)} />);
    expect(document.querySelector('[data-chart="deepest"]')?.textContent).toContain("-3120");
  });

  it("with fewer than two points it says there is no curve", () => {
    renderWithApp(<ChartTab trades={state({ ...TRADES, equity: { timestamps: [], equity_usd: [] } })} />);
    expect(screen.getByText(t("verdict.chart.empty"))).toBeInTheDocument();
  });
});
