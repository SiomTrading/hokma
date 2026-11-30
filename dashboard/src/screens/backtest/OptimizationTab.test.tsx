import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLocale, t } from "@/i18n";
import { mockApi } from "@/screens/system/testkit";
import { renderWithApp } from "@/test/utils";
import { OptimizationTab } from "./OptimizationTab";
import { HEATMAP, SUMMARY, TRADES, TRIALS, makeVerdict } from "./testkit";

beforeEach(() => setLocale("es"));
afterEach(() => vi.unstubAllGlobals());

const ideal = makeVerdict().ideal;
const routes = {
  "GET /api/verdict/optimizations/818/trials": TRIALS,
  "GET /api/verdict/optimizations/818/heatmap": HEATMAP,
  "GET /api/verdict/runs/902/summary": SUMMARY,
  "GET /api/verdict/runs/902/trades": { ...TRADES, run_id: 902 },
};
const order = () => Array.from(document.querySelectorAll("tr[data-trial]")).map((r) => (r as HTMLElement).dataset.trial);

async function mount(onPick = vi.fn(), onRunPoint = vi.fn()) {
  mockApi(routes);
  renderWithApp(<OptimizationTab optId={818} ideal={ideal} onPick={onPick} onRunPoint={onRunPoint} busy={false} />);
  await screen.findByRole("table", { name: t("verdict.optTab.table") });
  return { onPick, onRunPoint };
}

describe("Optimizacion", () => {
  it("lists every combination and sorts by any column with a click, ascending and then descending", async () => {
    await mount();
    expect(order()).toEqual(["0", "1", "2"]);
    const objective = screen.getByRole("button", { name: t("verdict.optTab.objective") });
    await userEvent.click(objective);
    expect(order()).toEqual(["0", "2", "1"]);
    expect(objective.closest("th")).toHaveAttribute("aria-sort", "ascending");
    await userEvent.click(objective);
    expect(order()).toEqual(["1", "2", "0"]);
    expect(objective.closest("th")).toHaveAttribute("aria-sort", "descending");
    await userEvent.click(screen.getByRole("button", { name: "fast" }));
    expect(order()).toEqual(["0", "2", "1"]);
  });

  it("a click on a row that has a saved run shows its summary in the same three columns, and tells the chat which row it is", async () => {
    const { onPick } = await mount();
    await userEvent.click(document.querySelector('tr[data-trial="1"]') as HTMLElement);
    expect(await screen.findAllByRole("columnheader", { name: t("verdict.sum.col.long") })).toHaveLength(1);
    expect(onPick).toHaveBeenLastCalledWith({ runId: 902, params: { fast: 12, slow: 40 } });
    await userEvent.click(document.querySelector('tr[data-trial="1"]') as HTMLElement);
    expect(onPick).toHaveBeenLastCalledWith(null);
  });

  it("a row of the quick sweep says there is no saved run and offers to run that point", async () => {
    const { onRunPoint } = await mount();
    await userEvent.click(document.querySelector('tr[data-trial="2"]') as HTMLElement);
    expect(screen.getByText(t("verdict.optTab.noRun"))).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: t("verdict.optTab.runPoint") }));
    expect(onRunPoint).toHaveBeenCalledWith({ fast: 10, slow: 30 });
  });

  it("the map of the optimization stays under the table, and without an optimization only the map block says it is empty", async () => {
    await mount();
    expect(within(document.querySelector('[data-block="optimization"]') as HTMLElement).getByRole("img")).toBeInTheDocument();
  });

  it("without an optimization there is no table", () => {
    mockApi({});
    renderWithApp(<OptimizationTab optId={null} ideal={ideal} onPick={vi.fn()} onRunPoint={vi.fn()} busy={false} />);
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByText(t("verdict.opt.empty"))).toBeInTheDocument();
  });
});
