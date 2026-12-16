import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { ShellProvider } from "@/shell/store";
import { renderWithApp, TEST_TOKEN } from "@/test/utils";
import { Nt8LocalNotice } from "./Nt8LocalNotice";
import { ConnectionsSection } from "./tabs/config/ConnectionsSection";
import type { Nt8LocalStatus } from "./configTypes";

const wrapped = (symbol: string) => (
  <ShellProvider>
    <div className="hk">
      <Nt8LocalNotice deskId={7} symbol={symbol} />
    </div>
  </ShellProvider>
);

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });

function status(patch: Partial<Nt8LocalStatus>): Nt8LocalStatus {
  return { provider_id: "ninjatrader_local", symbol: "NQ=F", available: true, used: true, ok: false, code: "no_contract", contract: null, live: false, reason: "No hay datos locales de este contrato.", ...patch };
}

function stub(answer: Nt8LocalStatus | number) {
  const urls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      urls.push(String(url));
      if (String(url).startsWith("/api/desks/7/nt8-local")) return typeof answer === "number" ? json({}, answer) : json(answer);
      return json({});
    }),
  );
  return urls;
}

beforeEach(() => {
  setLocale("es");
  setToken(TEST_TOKEN);
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("NinjaTrader (local data) notice in the desk", () => {
  it("says why there is nothing to read when the desk uses the source", async () => {
    const urls = stub(status({}));
    renderWithApp(<Nt8LocalNotice deskId={7} symbol="NQ=F" />);
    const notice = await screen.findByTestId("nt8-local-notice");
    expect(notice).toHaveAttribute("data-code", "no_contract");
    expect(notice).toHaveTextContent(t("desks.nt8local.no_contract"));
    expect(urls).toEqual(["/api/desks/7/nt8-local?symbol=NQ%3DF"]);
  });

  it("shows the reason of every code the server sends, in both languages", async () => {
    for (const locale of ["es", "en"] as const) {
      for (const code of ["no_store", "no_contract", "no_bars"] as const) {
        setLocale(locale);
        stub(status({ code }));
        renderWithApp(<Nt8LocalNotice deskId={7} symbol="NQ=F" />);
        expect(await screen.findByTestId("nt8-local-notice")).toHaveTextContent(t(`desks.nt8local.${code}`));
        cleanup();
      }
    }
    expect(t("desks.nt8local.no_store")).not.toBe("desks.nt8local.no_store");
  });

  it("falls back to the text of the server for a code it does not know", async () => {
    stub(status({ code: "other" as never, reason: "Motivo nuevo del servidor." }));
    renderWithApp(<Nt8LocalNotice deskId={7} symbol="NQ=F" />);
    expect(await screen.findByTestId("nt8-local-notice")).toHaveTextContent("Motivo nuevo del servidor.");
  });

  it("is silent when the desk does not use the source, when the data is there or when the query fails", async () => {
    for (const answer of [status({ used: false }), status({ ok: true, code: null, contract: "NQ 12-26" }), 500] as const) {
      const urls = stub(answer);
      renderWithApp(<Nt8LocalNotice deskId={7} symbol="NQ=F" />);
      await waitFor(() => expect(urls).toHaveLength(1));
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(screen.queryByTestId("nt8-local-notice")).not.toBeInTheDocument();
      cleanup();
    }
  });

  it("does not ask for a symbol that is not a future", async () => {
    const urls = stub(status({ code: "not_a_future" }));
    renderWithApp(<Nt8LocalNotice deskId={7} symbol="AAPL" />);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(urls).toHaveLength(0);
    expect(screen.queryByTestId("nt8-local-notice")).not.toBeInTheDocument();
  });

  it("asks once per symbol: a new symbol asks again, a re-render does not", async () => {
    const urls = stub(status({}));
    const view = renderWithApp(<Nt8LocalNotice deskId={7} symbol="NQ=F" />);
    await screen.findByTestId("nt8-local-notice");
    view.rerender(wrapped("NQ=F"));
    expect(urls).toHaveLength(1);
    view.rerender(wrapped("ES=F"));
    await waitFor(() => expect(urls).toHaveLength(2));
    expect(urls[1]).toBe("/api/desks/7/nt8-local?symbol=ES%3DF");
  });
});

describe("NinjaTrader (local data) as a source in the desk settings", () => {
  it("appears with the other sources and the desk can turn it on", async () => {
    const puts: Array<{ url: string; body: unknown }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url) === "/api/desks/7/connections" && (init?.method ?? "GET") === "GET") {
          return json({ connections: [{ provider_id: "ninjatrader_local", name: "NinjaTrader (datos locales)", enabled: false, asset_classes: ["future"] }] });
        }
        if (init?.method === "PUT") puts.push({ url: String(url), body: JSON.parse(String(init.body)) });
        return json({ ok: true });
      }),
    );
    renderWithApp(<ConnectionsSection deskId={7} />);
    const toggle = await screen.findByRole("switch", { name: "Usar NinjaTrader (datos locales)" });
    expect(screen.getByText("Futuros")).toBeInTheDocument();
    await userEvent.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
    expect(puts).toEqual([{ url: "/api/desks/7/connections/ninjatrader_local", body: { enabled: true } }]);
  });

  it("is not listed when the server does not offer it (no local data)", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ connections: [{ provider_id: "finnhub", name: "Finnhub", enabled: true, asset_classes: ["equity"] }] })));
    renderWithApp(<ConnectionsSection deskId={7} />);
    await screen.findByRole("switch", { name: "Usar Finnhub" });
    expect(screen.queryByRole("switch", { name: /NinjaTrader/ })).not.toBeInTheDocument();
  });
});
