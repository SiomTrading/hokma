import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { renderWithApp, TEST_TOKEN } from "@/test/utils";
import { LiveStrategies } from "./LiveStrategies";

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });
const SIM = { id: 1, name: "Sim A", status: "active", kind: "sim", real: false, orders_enabled: true };
const NAME = "Cruce VWAP v1";

function stub(failOn = false) {
  const calls: Array<{ method: string; url: string; body: unknown }> = [];
  let running = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const path = String(url);
      calls.push({ method, url: path, body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined });
      if (path === "/api/strategy-bank/live")
        return json({
          strategies: [
            {
              registry_id: "u1", bank_id: 1, version: 1, display_name: NAME, state: running ? "running" : "off",
              live: running ? [{ desk_id: 7, desk_name: "Futuros NQ", registry_id: "u1", account_id: 1, account_name: "Sim A", state: "running" }] : [],
              runs: running ? [{ desk_id: 7, desk_name: "Futuros NQ", registry_id: "u1", account_id: 1, state: "running" }] : [],
              desks: [{ desk_id: 7, desk_name: "Futuros NQ", linked: running, accounts: [SIM] }],
            },
          ],
        });
      if (path === "/api/strategy-bank/live/u1/on" && method === "POST") {
        if (failOn) return json({ detail: { code: "strategy_run_refused", message: "orders_off" } }, 409);
        running = true;
        return json({ state: "running" });
      }
      if (path.startsWith("/api/desks/7/strategy-versions/u1/run?") && method === "DELETE") {
        running = false;
        return json({ state: "stopped" });
      }
      return json({});
    }),
  );
  return calls;
}

beforeEach(() => {
  setLocale("es");
  setToken(TEST_TOKEN);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("The Live tab of Estrategias (SPEC-046)", () => {
  it("turns on through the one step of the global zone and off through the desk's own call", async () => {
    const calls = stub();
    renderWithApp(<LiveStrategies />);
    const toggle = await screen.findByRole("switch", { name: t("desks.run.switch", { name: NAME, account: "Sim A" }) });
    expect(toggle).not.toBeChecked();
    await userEvent.click(toggle);
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url === "/api/strategy-bank/live/u1/on")).toBe(true));
    expect(calls.find((c) => c.url.endsWith("/on"))?.body).toEqual({ desk_id: 7, account_id: 1 });
    expect(calls.some((c) => c.url.endsWith("/run") && c.method === "POST")).toBe(false);
    await waitFor(() => expect(screen.getByRole("switch", { name: t("desks.run.switch", { name: NAME, account: "Sim A" }) })).toBeChecked());
    await userEvent.click(screen.getByRole("switch", { name: t("desks.run.switch", { name: NAME, account: "Sim A" }) }));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.url === "/api/desks/7/strategy-versions/u1/run?account_id=1&flatten=false")).toBe(true));
    expect(calls.some((c) => c.method === "PUT")).toBe(false);                                        // turning off never unlinks
  });

  it("shows the refusal and stays off", async () => {
    stub(true);
    renderWithApp(<LiveStrategies />);
    await userEvent.click(await screen.findByRole("switch", { name: t("desks.run.switch", { name: NAME, account: "Sim A" }) }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: t("desks.run.switch", { name: NAME, account: "Sim A" }) })).not.toBeChecked();
  });
});
