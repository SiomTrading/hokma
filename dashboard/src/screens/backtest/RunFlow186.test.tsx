import { describe, expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import { verdictApi } from "./api";
import { LogTab } from "./LogTab";
import { execute } from "./runFlow";
import type { Plan } from "./runFlow";
import { renderWithApp } from "@/test/utils";

const base = { strategy_id: "s", version: 1, instruments: ["CONT:NQ"], bar: "5m", start: "2025-01-02", end: "2026-11-30", capital_usd: 1e5, fee_table: "ibkr_futures", params: { a: 1 }, run_token: "rx" };
const plan: Plan = { mode: "run", base };
const hooks = () => ({ phase: vi.fn(), optimized: vi.fn(), ran: vi.fn(), blown: vi.fn() });

describe("Run of 1.8.6", () => {
  it("a run that failed says why and never evaluates an older run", async () => {
    vi.spyOn(verdictApi, "run").mockResolvedValue({ run_id: 5, status: "failed", message: "La corrida 5 falló" });
    const evaluate = vi.spyOn(verdictApi, "evaluate");
    const h = hooks();
    await expect(execute(plan, h)).rejects.toMatchObject({ code: "run_failed", message: "La corrida 5 falló" });
    expect(evaluate).not.toHaveBeenCalled();
    expect(h.ran).not.toHaveBeenCalled();
  });

  it("a run whose account went to zero shows its results and is not evaluated", async () => {
    vi.spyOn(verdictApi, "run").mockResolvedValue({ run_id: 6, status: "account_blown" });
    const evaluate = vi.spyOn(verdictApi, "evaluate");
    const h = hooks();
    expect(await execute(plan, h)).toBeNull();
    expect(h.ran).toHaveBeenCalledWith(6);
    expect(h.blown).toHaveBeenCalled();
    expect(evaluate).not.toHaveBeenCalled();
  });

  it("the tab Registro lists the lines of the run, errors marked", () => {
    renderWithApp(
        <LogTab busy={false} lines={[{ seq: 1, at: 1, token: "rx", level: "info", text: "Contratos cosidos (8)" }, { seq: 2, at: 2, token: "rx", level: "error", text: "Error (no_data)" }]} />
    );
    expect(screen.getByText("Contratos cosidos (8)")).toBeInTheDocument();
    expect(screen.getByText("Error (no_data)").closest("li")).toHaveAttribute("data-level", "error");
  });
});
