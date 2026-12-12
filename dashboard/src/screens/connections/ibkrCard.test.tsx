import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearToken, setToken } from "@/api";
import { getCatalog, setLocale, t } from "@/i18n";
import { installFakeSockets } from "@/test/fakeSocket";
import { ACCOUNT, FakeIbkr, MASK, USERNAME } from "@/test/ibkrBackend";
import { TEST_TOKEN, renderWithApp } from "@/test/utils";
import { ConnectionsScreen } from "./ConnectionsScreen";
import { IbkrAccount } from "./IbkrAccount";
import { IbkrCard, gatewayText } from "./IbkrCard";
import type { IbkrGateway } from "./types";

let backend: FakeIbkr;

/** Words that must not reach the screen: a reference to where the design came from, another broker, or a console. */
const FORBIDDEN = new RegExp(["\\bspec\\b", "sch" + "wab", "alpa" + "ca", "powershell", "terminal", "console"].join("|"), "i");

const gw = (over: Partial<IbkrGateway>): IbkrGateway => ({ status: "ready", mode: "paper", account_mask: MASK, port: 4002, ...over });

beforeEach(() => {
  backend = new FakeIbkr();
  clearToken();
  setToken(TEST_TOKEN);
  setLocale("en");
  installFakeSockets();
  vi.stubGlobal("fetch", vi.fn(backend.handle));
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function showWithIbkr(over: Partial<FakeIbkr["gateway"]> = {}) {
  Object.assign(backend.find("ibkr"), { added: true, state: "connected", enabled: true });
  backend.gateway = { ...backend.gateway, status: "ready", account_mask: MASK, ...over };
  renderWithApp(<ConnectionsScreen />);
  return await screen.findByTestId("connection-ibkr");
}

describe("the IB Gateway card", () => {
  it("not installed: says so and the button installs, then asks to follow the installer", async () => {
    const onRefresh = vi.fn();
    render(<IbkrCard gateway={gw({ status: "not_installed", account_mask: null })} part="install" onRefresh={onRefresh} />);
    expect(screen.getByTestId("ibkr-gateway-text")).toHaveTextContent("IB Gateway is not installed on this computer.");
    await userEvent.click(screen.getByRole("button", { name: "Install IB Gateway" }));
    await waitFor(() => expect(backend.sent("POST", "/ibkr/gateway/install")).toHaveLength(1));
    expect(await screen.findByTestId("ibkr-follow")).toHaveTextContent("Follow the installer and come back.");
    expect(onRefresh).toHaveBeenCalled();
  });

  it("installed: step 1 says so and offers no Open button", () => {
    render(<IbkrCard gateway={gw({ status: "closed", account_mask: null })} part="install" onRefresh={vi.fn()} />);
    expect(screen.getByTestId("ibkr-gateway-text")).toHaveTextContent(t("connections.ibkr.installed"));
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("Open IB Gateway asks the engine to open it and asks the state again", async () => {
    const onRefresh = vi.fn();
    render(<IbkrCard gateway={gw({ status: "closed" })} onRefresh={onRefresh} />);
    expect(screen.getByTestId("ibkr-openhelp")).toHaveTextContent("Sign in with your IBKR username, password and phone approval.");
    await userEvent.click(screen.getByRole("button", { name: "Open IB Gateway" }));
    await waitFor(() => expect(backend.sent("POST", "/ibkr/gateway/open")).toHaveLength(1));
    await waitFor(() => expect(onRefresh).toHaveBeenCalled());
  });

  it("a failed install shows the error in words", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: { code: "connections.ibkr_gateway_closed", message: "x" } }), { status: 502, headers: { "Content-Type": "application/json" } })));
    render(<IbkrCard gateway={gw({ status: "not_installed", account_mask: null })} part="install" onRefresh={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "Install IB Gateway" }));
    expect(await screen.findByTestId("ibkr-card-error")).toHaveTextContent(t("connections.err.ibkr_gateway_closed"));
  });
});

describe("what each state of IB Gateway says", () => {
  it("API off gives the route and the exact boxes with the mode port", () => {
    const text = gatewayText(gw({ status: "api_off", port: 4001, mode: "live" }), t);
    expect(text).toBe(
      'IB Gateway is open but Hokma cannot reach it. In IB Gateway open Configure, Settings, API, Settings: check "Enable ActiveX and Socket Clients", uncheck "Read-Only API", Socket port 4001, Trusted IPs 127.0.0.1.',
    );
  });

  it("read only, other mode, other account, connected", () => {
    expect(gatewayText(gw({ status: "read_only" }), t)).toBe('IB Gateway is in Read-Only API mode: data works, orders are refused. Uncheck "Read-Only API" in IB Gateway.');
    expect(gatewayText(gw({ status: "wrong_mode", other_mode: "live" }), t)).toBe("IB Gateway is open in Live mode. Close it and sign in to Paper.");
    expect(gatewayText(gw({ status: "wrong_account" }), t)).toBe("IB Gateway is signed in to another account. Sign in to ••••0001.");
    expect(gatewayText(gw({ status: "ready" }), t)).toBe("Connected to Interactive Brokers (Paper) ••••0001.");
  });

  it("every state has its text in both languages and none shows the username or the account", () => {
    for (const locale of ["en", "es"] as const) {
      setLocale(locale);
      for (const status of ["not_installed", "closed", "api_off", "read_only", "wrong_mode", "wrong_account", "ready"] as const) {
        const text = gatewayText(gw({ status, other_mode: "live" }), t);
        expect(text, status).not.toMatch(/connections\.ibkr/);
        expect(text).not.toContain(USERNAME);
        expect(text).not.toContain(ACCOUNT);
      }
    }
  });

  it("the texts of the card have no reference to where the design came from, no other broker and no long dash", () => {
    for (const locale of ["en", "es"] as const) {
      const catalog = getCatalog(locale);
      for (const [key, text] of Object.entries(catalog)) {
        if (!/^connections\.(ibkr|guide\.ibkr|add\.what\.ibkr|err\.ibkr)/.test(key)) continue;
        expect(text, key).not.toMatch(FORBIDDEN);
        expect(text, key).not.toContain("\u2014");
      }
    }
  });

  it("the steps of the API panel keep the route and the boxes in the guide too", () => {
    const guide = getCatalog("en")["connections.guide.ibkr.steps.6"]!;
    expect(guide).toContain("Configure, Settings, API, Settings");
    expect(guide).toContain('"Enable ActiveX and Socket Clients"');
    expect(guide).toContain('"Read-Only API"');
    expect(guide).toContain("Trusted IPs");
  });
});

describe("the row of Interactive Brokers", () => {
  it("shows Connected to Interactive Brokers (Paper) with the mask and the menu of the card", async () => {
    const row = await showWithIbkr();
    await waitFor(() => expect(within(row).getByTestId("conn-detail")).toHaveTextContent("Connected to Interactive Brokers (Paper) ••••0001."));
    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["View account", "Check IBKR", "Open IB Gateway", "Switch to Live", "Remove"]);
  });

  it("in Live the menu offers Switch to Paper instead", async () => {
    const row = await showWithIbkr({ mode: "live", port: 4001 });
    await waitFor(() => expect(within(row).getByTestId("conn-detail")).toHaveTextContent("Connected to Interactive Brokers"));
    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["View account", "Check IBKR", "Open IB Gateway", "Switch to Paper", "Remove"]);
  });

  it("Check IBKR says what IB Gateway answers", async () => {
    const row = await showWithIbkr({ status: "api_off" });
    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Check IBKR" }));
    const result = await within(row).findByTestId("ibkr-check-result");
    expect(result).toHaveTextContent("Configure, Settings, API, Settings");
    expect(result).toHaveAttribute("data-ok", "false");
  });

  it("Switch to Live asks first, says Orders stay on, and only then sends confirm", async () => {
    const row = await showWithIbkr();
    await waitFor(() => expect(within(row).getByTestId("conn-detail")).toHaveTextContent("Connected to Interactive Brokers"));
    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Switch to Live" }));
    const ask = await screen.findByRole("alertdialog");
    expect(within(ask).getByTestId("ibkr-live-confirm")).toHaveTextContent("Live sends real orders to account ••••0001. Orders stay on; you turn them off on this screen, on the account card.");
    expect(backend.sent("PUT", "/ibkr/mode")).toHaveLength(0);
    await userEvent.click(within(ask).getByRole("button", { name: t("connections.row.cancel") }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(backend.sent("PUT", "/ibkr/mode")).toHaveLength(0);

    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Switch to Live" }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Switch to Live" }));
    await waitFor(() => expect(backend.sent("PUT", "/ibkr/mode")).toHaveLength(1));
    expect(backend.sent("PUT", "/ibkr/mode")[0]!.body).toEqual({ mode: "live", confirm: true });
    await waitFor(() => expect(within(row).getByTestId("conn-detail")).toHaveTextContent("Connected to Interactive Brokers (Live) ••••0001."));
  });

  it("Switch to Paper needs no confirmation", async () => {
    const row = await showWithIbkr({ mode: "live", port: 4001 });
    await waitFor(() => expect(within(row).getByTestId("conn-detail")).toHaveTextContent("Connected to Interactive Brokers"));
    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Switch to Paper" }));
    await waitFor(() => expect(backend.sent("PUT", "/ibkr/mode")).toHaveLength(1));
    expect(backend.sent("PUT", "/ibkr/mode")[0]!.body).toEqual({ mode: "paper" });
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("Open IB Gateway from the menu calls the engine", async () => {
    const row = await showWithIbkr({ status: "closed" });
    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Open IB Gateway" }));
    await waitFor(() => expect(backend.sent("POST", "/ibkr/gateway/open")).toHaveLength(1));
  });

  it("View account opens the panel of the account, masked", async () => {
    const row = await showWithIbkr();
    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    await userEvent.click(screen.getByRole("menuitem", { name: "View account" }));
    const dialog = await screen.findByRole("dialog", { name: "View account" });
    expect(await within(dialog).findByRole("heading", { name: "Account ••••0001" })).toBeInTheDocument();
  });

  it("Remove asks first and then removes the connection", async () => {
    const row = await showWithIbkr();
    await userEvent.click(within(row).getByRole("button", { name: t("connections.row.menu", { name: "Interactive Brokers" }) }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Remove" }));
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(backend.sent("POST", "/ibkr/remove")).toHaveLength(1));
  });
});

describe("View account", () => {
  it("shows the balances the broker gave, a dash where it gave none, positions and orders, and no order button", async () => {
    renderWithApp(<IbkrAccount />);
    const account = await screen.findByTestId("ibkr-account-A1");
    expect(within(account).getByRole("heading", { name: "Account ••••0001" })).toBeInTheDocument();
    const balances = within(screen.getByTestId("ibkr-balances"));
    expect(balances.getByText("Cash").nextElementSibling).toHaveTextContent("$50,000.25");
    expect(balances.getByText("Equity").nextElementSibling).toHaveTextContent("$101,234.50");
    expect(balances.getByText("Buying power").nextElementSibling).toHaveTextContent("-"); // never 0
    expect(balances.getByText("Buying power").nextElementSibling).not.toHaveTextContent("$0");
    const positions = within(screen.getByTestId("ibkr-positions"));
    expect(positions.getByRole("rowheader", { name: "SPY" })).toBeInTheDocument();
    expect(positions.getByText("$5,123.40")).toBeInTheDocument();
    const orders = within(screen.getByTestId("ibkr-orders"));
    expect(orders.getByRole("rowheader", { name: "QQQ" })).toBeInTheDocument();
    expect(orders.getByText("WORKING")).toBeInTheDocument();
    const holder = await screen.findByTestId("conn-orders-ibkr");
    expect(within(holder).getByRole("switch", { name: t("desks.broker.schwab.ordersToggle") })).toHaveAttribute("aria-checked", "true");
    expect(within(screen.getByTestId("ibkr-account-panel")).queryAllByRole("button")).toHaveLength(0);
    expect(document.body.innerHTML).not.toContain(ACCOUNT);
  });

  it("an error shows its text and Retry", async () => {
    backend.panel = { status: 502, code: "connections.ibkr_gateway_closed" };
    renderWithApp(<IbkrAccount />);
    expect(await screen.findByTestId("ibkr-account-error")).toHaveTextContent(t("connections.err.ibkr_gateway_closed"));
    expect(screen.getByRole("button", { name: t("ui.error.retry") })).toBeInTheDocument();
  });
});
