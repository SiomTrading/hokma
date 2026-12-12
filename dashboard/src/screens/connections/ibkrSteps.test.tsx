import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearToken, setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { installFakeSockets } from "@/test/fakeSocket";
import { ACCOUNT, FakeIbkr, MASK, USERNAME, ibkrCard } from "@/test/ibkrBackend";
import { TEST_TOKEN, renderWithApp } from "@/test/utils";
import { ConnectionsScreen } from "./ConnectionsScreen";
import { IbkrSteps, testFailText } from "./IbkrSteps";
import type { IbkrStep } from "./IbkrSteps";
import type { TestResult } from "./types";

let backend: FakeIbkr;

const callbacks = () => ({ onBack: vi.fn(), onClose: vi.fn(), onCard: vi.fn(), onReload: vi.fn(), onStoreMissing: vi.fn() });

function steps(start: IbkrStep = 1, over: Partial<ReturnType<typeof ibkrCard>> = {}) {
  const calls = callbacks();
  renderWithApp(<IbkrSteps card={ibkrCard(over)} start={start} pollMs={20} {...calls} />);
  return calls;
}

const heading = (key: string) => screen.findByRole("heading", { name: t(key) });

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

describe("Interactive Brokers in five steps", () => {
  it("step 1 installs IB Gateway and moves by itself to step 2 when it is installed", async () => {
    steps(1);
    expect(await heading("connections.ibkr.step1")).toBeInTheDocument();
    expect(await screen.findByTestId("ibkr-gateway-text")).toHaveTextContent("IB Gateway is not installed on this computer.");
    expect(screen.getByTestId("provider-guide")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Install IB Gateway" }));
    await heading("connections.ibkr.step2");
    expect(backend.sent("POST", "/ibkr/gateway/install")).toHaveLength(1);
  });

  it("with IB Gateway already installed, step 1 goes straight to step 2", async () => {
    backend.gateway = { ...backend.gateway, status: "closed" };
    steps(1);
    await heading("connections.ibkr.step2");
  });

  it("step 2 keeps the username and the account only in the credential store: they go out once and the fields are empty after", async () => {
    backend.gateway = { ...backend.gateway, status: "closed" };
    steps(2);
    await heading("connections.ibkr.step2");
    const user = screen.getByLabelText("IBKR username");
    const account = screen.getByLabelText("Account number");
    expect(user).toHaveAttribute("type", "password");
    expect(account).toHaveAttribute("type", "password");
    expect(screen.getByText("Saved in this computer's credential store.")).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.type(user, USERNAME);
    expect(save).toBeDisabled(); // both are needed
    await userEvent.type(account, ACCOUNT);
    await userEvent.click(save);
    expect(await screen.findByTestId("ibkr-saved")).toHaveTextContent("Account ••••0001 saved.");
    expect(backend.sent("PUT", "/ibkr/login")[0]!.body).toEqual({ username: USERNAME, account: ACCOUNT });
    expect(user).toHaveValue("");
    expect(account).toHaveValue("");
    expect(document.body.innerHTML).not.toContain(USERNAME);
    expect(document.body.innerHTML).not.toContain(ACCOUNT);
    expect(screen.getByRole("button", { name: t("connections.ibkr.next") })).toBeEnabled();
  });

  it("a login that fails still empties the fields and shows the error", async () => {
    backend.gateway = { ...backend.gateway, status: "closed" };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/ibkr/login")) return new Response(JSON.stringify({ detail: { code: "connections.store_unavailable", message: "x" } }), { status: 503, headers: { "Content-Type": "application/json" } });
      return backend.handle(input, init);
    }));
    const calls = steps(2);
    await heading("connections.ibkr.step2");
    await userEvent.type(screen.getByLabelText("IBKR username"), USERNAME);
    await userEvent.type(screen.getByLabelText("Account number"), ACCOUNT);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByTestId("ibkr-error")).toHaveTextContent(t("connections.err.store_unavailable"));
    expect(calls.onStoreMissing).toHaveBeenCalled();
    expect(screen.getByLabelText("IBKR username")).toHaveValue("");
    expect(screen.getByLabelText("Account number")).toHaveValue("");
    expect(screen.queryByTestId("ibkr-saved")).toBeNull();
  });

  it("step 3 starts in Paper; Live asks first and sends confirm only after the answer", async () => {
    backend.gateway = { ...backend.gateway, status: "closed", account_mask: MASK };
    steps(3);
    await heading("connections.ibkr.step3");
    const paper = await screen.findByRole("radio", { name: "Paper (port 4002)" });
    const live = screen.getByRole("radio", { name: "Live (port 4001)" });
    await waitFor(() => expect(paper).toBeChecked());
    expect(screen.getByText("Hokma starts in Paper.")).toBeInTheDocument();

    await userEvent.click(live);
    const ask = await screen.findByRole("alertdialog");
    expect(within(ask).getByTestId("ibkr-live-confirm")).toHaveTextContent("Live sends real orders to account ••••0001. Orders stay on; you turn them off on this screen, on the account card.");
    expect(backend.sent("PUT", "/ibkr/mode")).toHaveLength(0);
    await userEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
    expect(paper).toBeChecked();
    expect(backend.sent("PUT", "/ibkr/mode")).toHaveLength(0);

    await userEvent.click(live);
    await userEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Switch to Live" }));
    await waitFor(() => expect(live).toBeChecked());
    expect(backend.sent("PUT", "/ibkr/mode")[0]!.body).toEqual({ mode: "live", confirm: true });

    await userEvent.click(paper);
    await waitFor(() => expect(paper).toBeChecked());
    expect(backend.sent("PUT", "/ibkr/mode")[1]!.body).toEqual({ mode: "paper" });
  });

  it("step 4 says what is missing in IB Gateway and moves on only when it is ready", async () => {
    backend.gateway = { ...backend.gateway, status: "api_off", account_mask: MASK };
    backend.afterOpen = "ready";
    steps(4);
    await heading("connections.ibkr.step4");
    const text = await screen.findByTestId("ibkr-gateway-text");
    await waitFor(() => expect(text).toHaveTextContent(/Configure, Settings, API, Settings/));
    expect(text).toHaveTextContent('check "Enable ActiveX and Socket Clients", uncheck "Read-Only API", Socket port 4002, Trusted IPs 127.0.0.1.');
    expect(screen.getByRole("button", { name: t("connections.ibkr.next") })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Open IB Gateway" }));
    await waitFor(() => expect(backend.sent("POST", "/ibkr/gateway/open")).toHaveLength(1));
    await waitFor(() => expect(screen.getByTestId("ibkr-gateway-text")).toHaveTextContent("Connected to Interactive Brokers (Paper) ••••0001."));
    expect(screen.getByRole("button", { name: t("connections.ibkr.next") })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: t("connections.ibkr.next") }));
    await heading("connections.ibkr.step5");
  });

  it("step 4 notices by itself that IB Gateway became ready, without a click (the card asks slowly, nothing else is polled)", async () => {
    backend.gateway = { ...backend.gateway, status: "closed", account_mask: MASK };
    steps(4);
    await heading("connections.ibkr.step4");
    await screen.findByText("IB Gateway is not open on this computer.");
    backend.gateway = { ...backend.gateway, status: "ready" };
    await waitFor(() => expect(screen.getByRole("button", { name: t("connections.ibkr.next") })).toBeEnabled());
  });

  it("step 5 tests with SPY, shows the price and the time, and adds the connection", async () => {
    const calls = steps(5);
    await heading("connections.ibkr.step5");
    await userEvent.click(screen.getByRole("button", { name: "Test with SPY" }));
    const ok = await screen.findByTestId("ibkr-test-state");
    expect(ok).toHaveTextContent(/^Live data received: SPY 512\.34 at .+\.$/);
    expect(backend.sent("POST", "/ibkr/test")).toHaveLength(1);
    expect(backend.sent("POST", "/ibkr/add")).toHaveLength(1);
    expect(calls.onCard).toHaveBeenCalled();
    expect(screen.getByTestId("ibkr-added")).toHaveTextContent("Interactive Brokers was added.");
    await userEvent.click(screen.getByRole("button", { name: t("connections.add.done") }));
    expect(calls.onClose).toHaveBeenCalled();
  });

  it("step 5 without a price in the answer says data arrived and shows no zero", async () => {
    backend.testAnswer = { ...backend.testAnswer, price: null, at: null };
    steps(5);
    await userEvent.click(await screen.findByRole("button", { name: "Test with SPY" }));
    expect(await screen.findByTestId("ibkr-test-state")).toHaveTextContent("Live data received for SPY.");
  });

  it("step 5 with no data says why and offers Back; the connection is not added", async () => {
    backend.testAnswer = { ok: false, state: "error", data_state: "live", latency_ms: null, symbol: "SPY", first_data: false, error_code: "market.not_entitled", message: "server text" };
    steps(5);
    await userEvent.click(await screen.findByRole("button", { name: "Test with SPY" }));
    expect(await screen.findByTestId("ibkr-test-failed")).toHaveTextContent("Your IBKR account has no live data for SPY. Check your market data subscriptions in IBKR.");
    expect(backend.sent("POST", "/ibkr/add")).toHaveLength(0);
    expect(screen.getByTestId("guide-fail")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: t("connections.add.back") }));
    await heading("connections.ibkr.step4");
  });

  it("the failed tests have their text in both languages", () => {
    const base: TestResult = { ok: false, state: "error", data_state: "live", latency_ms: null, symbol: "SPY", first_data: false, error_code: null, message: "server text" };
    for (const locale of ["en", "es"] as const) {
      setLocale(locale);
      expect(testFailText({ ...base, error_code: "market.not_entitled" }, t)).toBe(t("connections.ibkr.noData", { symbol: "SPY" }));
      expect(testFailText({ ...base, error_code: "connections.ibkr_competing_session" }, t)).toBe(t("connections.ibkr.competing"));
      expect(testFailText({ ...base, error_code: "connections.ibkr_gateway_closed" }, t)).toBe(t("connections.ibkr.test.fail", { reason: t("connections.err.ibkr_gateway_closed").replace(/\.$/, "") }));
      expect(t("connections.ibkr.noData", { symbol: "SPY" })).not.toContain("connections.ibkr");
    }
    setLocale("en");
    expect(testFailText({ ...base, error_code: "connections.ibkr_gateway_closed" }, t)).toBe("No data in 10 s: IB Gateway is closed. Open IB Gateway and sign in.");
  });

  it("no step asks for a console", async () => {
    backend.gateway = { ...backend.gateway, status: "closed", account_mask: MASK };
    for (const start of [1, 2, 3, 4, 5] as const) {
      const view = renderWithApp(<IbkrSteps card={ibkrCard()} start={start} pollMs={20} {...callbacks()} />);
      await screen.findByTestId("ibkr-steps");
      await waitFor(() => expect(screen.getByTestId("ibkr-steps").textContent ?? "").not.toBe(""));
      expect(screen.getByTestId("ibkr-steps").textContent ?? "").not.toMatch(/powershell|terminal|console|command|\.json|regedit/i);
      view.unmount();
    }
  });
});

describe("the dialog", () => {
  it("lists Interactive Brokers, opens its steps and the Back button of step 1 returns to the list", async () => {
    renderWithApp(<ConnectionsScreen />);
    await screen.findByTestId("connection-coinbase");
    await userEvent.click(screen.getByRole("button", { name: t("connections.add") }));
    const list = await screen.findByRole("dialog", { name: t("connections.add.title") });
    expect(within(list).getByTestId("add-ibkr")).toHaveTextContent("Price, candles, options and your account");
    await userEvent.click(within(list).getByRole("button", { name: t("connections.add.choose"), description: "Interactive Brokers" }));
    expect(await screen.findByTestId("ibkr-steps")).toHaveAttribute("data-step", "1");
    expect(await screen.findByRole("heading", { name: t("connections.ibkr.step1") })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: t("connections.add.back") }));
    expect(await screen.findByTestId("add-list")).toBeInTheDocument();
  });
});
