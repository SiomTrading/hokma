import { screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import type { QueryState } from "@/api";
import { setLocale, t } from "@/i18n";
import { renderWithApp } from "@/test/utils";
import { TradesTab } from "./TradesTab";
import { TRADES } from "./testkit";
import type { RunTrades } from "./types";

beforeEach(() => setLocale("es"));

const state = (data: RunTrades | undefined): QueryState<RunTrades> => ({ data, error: undefined, loading: false, reload: () => undefined });

describe("Operaciones", () => {
  it("lists as many rows as trades the run saved, with the twelve columns and MAE and MFE in USD", () => {
    renderWithApp(<TradesTab trades={state(TRADES)} />);
    const table = screen.getByRole("table", { name: t("verdict.tab.trades") });
    expect(within(table).getAllByRole("columnheader")).toHaveLength(12);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(TRADES.trades.length);
    const first = within(rows[0] as HTMLElement).getAllByRole("cell").map((c) => c.textContent);
    expect(first.slice(2)).toEqual(["Largo", "1", "21.000,25", "21.050,50", "1005,00", "4,20", "-120,00", "1100,00", "up", "down"]);
  });

  it("an operation still open at the end has no exit, no exit price and no result", () => {
    renderWithApp(<TradesTab trades={state(TRADES)} />);
    const open = within(screen.getByRole("table")).getAllByRole("row")[2] as HTMLElement;
    const cells = within(open).getAllByRole("cell").map((c) => c.textContent);
    expect([cells[1], cells[5], cells[6], cells[8], cells[9]]).toEqual(["", "", "", "", ""]);
    expect(cells[2]).toBe("Corto");
  });

  it("says when the run made no trades and when the list was cut", () => {
    const { unmount } = renderWithApp(<TradesTab trades={state({ ...TRADES, trades: [] })} />);
    expect(screen.getByText(t("verdict.trades.none"))).toBeInTheDocument();
    unmount();
    renderWithApp(<TradesTab trades={state({ ...TRADES, truncated: true })} />);
    expect(screen.getByText(t("verdict.trades.truncated", { n: 2 }))).toBeInTheDocument();
  });
});
