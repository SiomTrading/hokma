import { FakeConnections, apiError, card, reply } from "@/test/connectionsBackend";
import type { ConnectionCard, IbkrAccountPanel, IbkrGateway } from "@/screens/connections/types";

/** Invented values: the account and the username below belong to no one. */
export const USERNAME = "synthuser";
export const ACCOUNT = "DU0000001";
export const MASK = "••••0001";

export function ibkrCard(over: Partial<ConnectionCard> = {}): ConnectionCard {
  return card({
    id: "ibkr", name: "Interactive Brokers", asset_classes: ["equity", "future"], needs_key: false, key_fields: [], key_state: "not_required",
    auth: "gateway", role: "broker", max_symbols: 100, uses: ["equity", "bars", "options", "future"], ...over,
  });
}

export const IBKR_PANEL: IbkrAccountPanel = {
  accounts: [{ account_ref: "A1", mask: MASK, cash: 50000.25, equity: 101234.5, buying_power: null }],
  positions: [
    { account_ref: "A1", instrument: { symbol: "SPY", assetType: "STK" }, longQuantity: 10, shortQuantity: 0, averagePrice: 500.1, marketValue: 5123.4, currentDayProfitLoss: null, currentDayProfitLossPercentage: null },
  ],
  orders: [
    { account_ref: "A1", orderLegCollection: [{ instruction: "BUY", quantity: 5, instrument: { symbol: "QQQ" } }], orderType: "LMT", price: 400.25, duration: "DAY", status: "WORKING", filledQuantity: 0, remainingQuantity: 5, enteredTime: "2026-12-10T15:00:00Z" },
  ],
  orders_enabled: false,
};

/** FakeConnections plus the routes of IB Gateway. What it keeps from the login is only the mask, like the engine. */
export class FakeIbkr extends FakeConnections {
  gateway: IbkrGateway = { status: "not_installed", mode: "paper", account_mask: null, port: 4002 };
  /** The state IB Gateway reaches after "Open IB Gateway". */
  afterOpen: IbkrGateway["status"] = "ready";
  panel: IbkrAccountPanel | { status: number; code: string } = IBKR_PANEL;

  constructor() {
    super();
    this.cards.push(ibkrCard());
    this.testAnswer = { ok: true, state: "connected", data_state: "live", latency_ms: 90, symbol: "SPY", first_data: true, error_code: null, message: "", price: 512.34, at: "2026-12-10T15:30:05Z" };
    const base = this.handle;
    this.handle = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const url = new URL(String(input), "http://localhost");
      if (!url.pathname.startsWith("/api/connections/ibkr/")) return base(input, init);
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      this.calls.push({ method, path: url.pathname, body });
      const route = url.pathname.slice("/api/connections/ibkr/".length);
      if (route === "gateway" && method === "GET") return reply(this.gateway);
      if (route === "gateway/install") {
        this.gateway = { ...this.gateway, status: "closed" };
        return reply({ status: "started", message: "" });
      }
      if (route === "gateway/open") {
        this.gateway = { ...this.gateway, status: this.afterOpen };
        return reply({ opened: true });
      }
      if (route === "login" && method === "PUT") {
        this.gateway = { ...this.gateway, account_mask: MASK };
        return reply({ account_mask: MASK });
      }
      if (route === "mode" && method === "PUT") {
        if (body.mode === "live" && body.confirm !== true) return apiError(422, "connections.confirm_required");
        this.gateway = { ...this.gateway, mode: body.mode, port: body.mode === "live" ? 4001 : 4002 };
        return reply({ mode: body.mode });
      }
      if (route === "account") return "accounts" in this.panel ? reply(this.panel) : apiError(this.panel.status, this.panel.code);
      this.calls.pop(); // not a route of IB Gateway: the base routes (test, add, remove...) answer and note it
      return base(input, init);
    };
  }
}
