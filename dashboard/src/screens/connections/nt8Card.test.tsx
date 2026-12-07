import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearToken, setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { TEST_TOKEN, renderWithApp } from "@/test/utils";
import { FAST_MS, Nt8Card, SLOW_MS, ageText, clock } from "./Nt8Card";
import type { Nt8Pair, Nt8Status } from "./Nt8Card";

const PASSWORD = "portal-pass-123";
const CODE = "ABCD2345";
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const IDLE: Nt8Pair = { state: "idle", code: null, fingerprint: null, expires_in: null, reason: null, detail: null, hint: null };
const FP = "AB12-CD34-EF56";
let status: Nt8Status;
let pairState: Nt8Pair;
let loginAnswer: Response | null;
let calls: Array<{ url: string; method: string; body: unknown }>;

const handle = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = String(input);
  const method = init?.method ?? "GET";
  calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
  if (url.endsWith("/api/nt8/portal/login")) {
    if (loginAnswer) return loginAnswer.clone();
    status = { ...status, membership: "active" };
    return reply({ status: "ok" });
  }
  if (url.endsWith("/api/nt8/portal/logout")) {
    status = { ...status, membership: "no_session" };
    return reply({ status: "ok" });
  }
  if (url.endsWith("/api/nt8/portal/retry")) {
    status = { ...status, membership: "active", next_attempt_at: null };
    return reply({ status: "active" });
  }
  if (url.endsWith("/api/nt8/pair/start")) {
    pairState = { ...IDLE, state: "waiting_addon", code: CODE, expires_in: 300 };
    return reply({ state: "waiting_addon", code: CODE, expires_in: 300 });
  }
  if (url.endsWith("/api/nt8/pair/confirm")) {
    // The engine ties the answer to the AddOn that waits: no fingerprint, or another one, is refused.
    const sent = (init?.body ? JSON.parse(String(init.body)) : {}) as { fingerprint?: string };
    if (typeof sent.fingerprint !== "string") return reply({ detail: { code: "bad_request", message: "x" } }, 400);
    if (pairState.state !== "confirm" || sent.fingerprint !== pairState.fingerprint) return reply({ detail: { code: "fingerprint_mismatch", message: "x" } }, 409);
    pairState = { ...pairState, state: "waiting_proof" };
    return reply({ status: "ok" });
  }
  if (url.endsWith("/api/nt8/pair/reject")) {
    pairState = { ...IDLE, state: "failed", reason: "rejected" };
    return reply({ status: "ok" });
  }
  if (url.endsWith("/api/nt8/pair/cancel")) return reply({ status: "ok" });
  if (url.endsWith("/api/nt8/pair/state")) return reply(pairState);
  return reply(status);
};

beforeEach(() => {
  status = {
    membership: "no_session",
    activation_expires_at: null,
    addon: { connected: false, version: null, outdated: false },
    paired: false,
    accounts: 0,
    last_data_age_s: null,
    platform: "via NinjaTrader 8",
    os: "windows",
  };
  pairState = IDLE;
  loginAnswer = null;
  calls = [];
  clearToken();
  setToken(TEST_TOKEN);
  setLocale("es");
  vi.stubGlobal("fetch", vi.fn(handle));
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
  setLocale("es");
});

describe("SPEC-038: SiomTrading Futures card (via NinjaTrader 8)", () => {
  it("without a session: title, subtitle, five status lines, the download link, the sign-in form and Pair", async () => {
    renderWithApp(<Nt8Card />);
    const card = await screen.findByTestId("nt8-card");
    expect(within(card).getByText("SiomTrading Futures")).toBeInTheDocument();
    expect(screen.getByTestId("nt8-subtitle")).toHaveTextContent("via NinjaTrader 8");
    expect(await screen.findByTestId("nt8-activation")).toHaveTextContent(t("nt8.activation.no_session"));
    expect(screen.getByTestId("nt8-pairing")).toHaveTextContent(t("nt8.pairing.unpaired"));
    expect(screen.getByTestId("nt8-addon")).toHaveTextContent(t("nt8.addon.off"));
    expect(screen.getByTestId("nt8-accounts")).toHaveTextContent("0");
    expect(screen.getByTestId("nt8-last-data")).toHaveTextContent(t("nt8.lastData.none"));
    const link = within(card).getByRole("link", { name: "Descargar AddOn Hokma" });
    expect(link.getAttribute("href")).toBe("/api/nt8/addon.zip?token=" + TEST_TOKEN);
    expect(within(card).getByRole("button", { name: t("nt8.login") })).toBeDisabled();
    expect(within(card).getByRole("button", { name: "Emparejar" })).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: t("nt8.logout") })).toBeNull();
    expect(screen.queryByTestId("nt8-platform")).toBeNull();
  });

  it("active, paired and connected: the date, the version, the accounts, the age; no Pair button", async () => {
    status = {
      membership: "active",
      activation_expires_at: "2026-12-13T12:00:00Z",
      addon: { connected: true, version: "1.0.2", outdated: false },
      paired: true,
      accounts: 3,
      last_data_age_s: 4,
      platform: "via NinjaTrader 8",
    os: "windows",
    };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByText(t("nt8.addon.connected", { version: "1.0.2" }))).toBeInTheDocument();
    expect(screen.getByTestId("nt8-activation").textContent).toMatch(/^Activa hasta .*2026/);
    expect(screen.getByTestId("nt8-pairing")).toHaveTextContent("Emparejado");
    expect(screen.getByTestId("nt8-paired")).toHaveTextContent("Emparejado");
    expect(screen.getByTestId("nt8-accounts")).toHaveTextContent("3");
    expect(screen.getByTestId("nt8-last-data")).toHaveTextContent("hace 4 s");
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "linked");
    expect(screen.queryByRole("button", { name: "Emparejar" })).toBeNull();
    expect(screen.queryByRole("button", { name: t("nt8.pair.new") })).toBeNull();
    expect(screen.getByRole("button", { name: t("nt8.logout") })).toBeInTheDocument();
  });

  it.each([
    ["expired", "Vencida"],
    ["no_membership", t("nt8.activation.no_membership")],
  ] as const)("%s is said as such and the sign out stays available", async (membership, text) => {
    status = { ...status, membership };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "off");
    expect(screen.getByRole("button", { name: t("nt8.logout") })).toBeInTheDocument();
  });

  it("without a membership it says when the next attempt is and the button tries again now", async () => {
    const next = new Date(Date.now() + 5 * 60_000);
    const hhmm = next.toLocaleTimeString("es", { hour: "2-digit", minute: "2-digit" });
    status = { ...status, membership: "no_membership", next_attempt_at: next.toISOString() };
    const user = userEvent.setup();
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-activation")).toHaveTextContent(t("nt8.activation.no_membership_retry", { time: hhmm }));
    expect(screen.getByTestId("nt8-activation").textContent).toMatch(/^Sin membresía activa\. Próximo intento: /);
    await user.click(screen.getByRole("button", { name: t("nt8.retry") }));
    expect(calls.some((call) => call.url.endsWith("/api/nt8/portal/retry") && call.method === "POST")).toBe(true);
    expect(await screen.findByText(/Activa hasta|Active until/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("nt8.retry") })).toBeNull();
  });

  it("an active membership and a missing session show no retry button", async () => {
    status = { ...status, membership: "active" };
    renderWithApp(<Nt8Card />);
    await screen.findByTestId("nt8-activation");
    expect(screen.queryByTestId("nt8-retry")).toBeNull();
  });

  it("blocked with an outdated AddOn tells the owner to update it from Hokma > Conexiones", async () => {
    status = { ...status, membership: "blocked", addon: { connected: true, version: "0.9.0", outdated: true } };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-activation")).toHaveTextContent("Actualiza el AddOn Hokma desde Hokma > Conexiones");
    expect(screen.getByTestId("nt8-addon")).toHaveTextContent("Desactualizado");
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "off");
  });

  it("a plain block says Bloqueada", async () => {
    status = { ...status, membership: "blocked" };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-activation")).toHaveTextContent("Bloqueada");
    expect(screen.getByTestId("nt8-activation")).not.toHaveTextContent("Actualiza");
  });

  it("warns when the computer is not Windows", async () => {
    status = { ...status, os: "linux" };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-platform")).toHaveTextContent(t("nt8.platform"));
  });

  it("signs in, clears the password from the page and sends it once", async () => {
    renderWithApp(<Nt8Card />);
    const card = await screen.findByTestId("nt8-card");
    await userEvent.type(card.querySelector('[data-field="email"]')!, "me@siom.com");
    await userEvent.type(card.querySelector('[data-field="password"]')!, PASSWORD);
    await userEvent.click(within(card).getByRole("button", { name: t("nt8.login") }));
    expect(await screen.findByRole("button", { name: t("nt8.logout") })).toBeInTheDocument();
    const logins = calls.filter((c) => c.url.endsWith("/portal/login"));
    expect(logins).toEqual([expect.objectContaining({ method: "POST", body: { email: "me@siom.com", password: PASSWORD } })]);
    expect(document.body.textContent).not.toContain(PASSWORD);
    expect(card.querySelector('[data-field="password"]')).toBeNull();
    expect(JSON.stringify(Object.entries(window.localStorage))).not.toContain(PASSWORD);
    expect(JSON.stringify(Object.entries(window.sessionStorage))).not.toContain(PASSWORD);
  });

  it("a wrong password shows the portal message, empties the password field and stays signed out", async () => {
    loginAnswer = reply({ detail: { code: "invalid_credentials", message: "x" } }, 403);
    renderWithApp(<Nt8Card />);
    const card = await screen.findByTestId("nt8-card");
    await userEvent.type(card.querySelector('[data-field="email"]')!, "me@siom.com");
    await userEvent.type(card.querySelector('[data-field="password"]')!, PASSWORD);
    await userEvent.click(within(card).getByRole("button", { name: t("nt8.login") }));
    expect(await screen.findByTestId("nt8-error")).toHaveTextContent(t("nt8.err.invalid_credentials"));
    expect((card.querySelector('[data-field="password"]') as HTMLInputElement).value).toBe("");
    expect(document.body.textContent).not.toContain(PASSWORD);
  });

  it("sign out returns to the form", async () => {
    status = { ...status, membership: "active" };
    renderWithApp(<Nt8Card />);
    await userEvent.click(await screen.findByRole("button", { name: t("nt8.logout") }));
    expect(await screen.findByRole("button", { name: t("nt8.login") })).toBeInTheDocument();
    expect(calls.some((c) => c.url.endsWith("/portal/logout") && c.method === "POST")).toBe(true);
  });

  it("Pair shows the 8 character code big, the countdown and the instruction, with New code available", async () => {
    renderWithApp(<Nt8Card />);
    await userEvent.click(await screen.findByRole("button", { name: "Emparejar" }));
    const code = await screen.findByTestId("nt8-code");
    expect(code).toHaveTextContent("ABCD 2345");
    expect(code.textContent!.replace(/\s/g, "")).toBe(CODE);
    expect(screen.getByTestId("nt8-countdown")).toHaveTextContent(/Vence en [45]:\d\d/);
    expect(screen.getByTestId("nt8-instruction")).toHaveTextContent(t("nt8.code.instruction"));
    expect(calls.filter((c) => c.url.endsWith("/pair/start") && c.method === "POST")).toHaveLength(1);
    expect(screen.getByTestId("nt8-pairing")).toHaveTextContent(t("nt8.pairing.under_way"));
    await userEvent.click(screen.getByRole("button", { name: t("nt8.pair.new") }));
    expect(calls.filter((c) => c.url.endsWith("/pair/start"))).toHaveLength(2);
  });

  it("when the AddOn asks to pair it shows the fingerprint with Confirm and Reject; Confirm and Reject call the engine", async () => {
    pairState = { ...IDLE, state: "confirm", code: CODE, fingerprint: FP, expires_in: 200 };
    renderWithApp(<Nt8Card />);
    const box = await screen.findByTestId("nt8-confirm");
    expect(box).toHaveTextContent(t("nt8.confirm.text", { fingerprint: "AB12-CD34-EF56" }));
    expect(screen.getByRole("button", { name: t("nt8.pair.new") })).toBeInTheDocument();
    await userEvent.click(within(box).getByRole("button", { name: "Confirmar" }));
    const confirms = calls.filter((c) => c.url.endsWith("/pair/confirm") && c.method === "POST");
    expect(confirms).toEqual([expect.objectContaining({ body: { fingerprint: FP } })]); // the fingerprint on screen travels with the answer
    expect(await screen.findByTestId("nt8-code")).toBeInTheDocument();
    expect(screen.queryByTestId("nt8-confirm")).toBeNull();
  });

  it("Reject sends the rejection and the card tells the code is spent", async () => {
    pairState = { ...IDLE, state: "confirm", code: CODE, fingerprint: FP, expires_in: 200 };
    renderWithApp(<Nt8Card />);
    await userEvent.click(await screen.findByRole("button", { name: "Rechazar" }));
    expect(calls.filter((c) => c.url.endsWith("/pair/reject") && c.method === "POST")).toEqual([expect.objectContaining({ body: { fingerprint: FP } })]);
    expect(await screen.findByTestId("nt8-pair-failed")).toHaveTextContent(t("nt8.pair.failed"));
    expect(screen.queryByTestId("nt8-code")).toBeNull();
  });

  it("one attempt per code: a failed pairing says so and offers a new code", async () => {
    pairState = { ...IDLE, state: "failed", reason: "bad_code" };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-pair-failed")).toHaveTextContent(t("nt8.pair.failed"));
    expect(screen.getByRole("button", { name: t("nt8.pair.new") })).toBeInTheDocument();
    expect(screen.queryByTestId("nt8-code")).toBeNull();
  });

  it("a cancelled or finished pairing is not an error", async () => {
    pairState = { ...IDLE, state: "failed", reason: "cancelled" };
    renderWithApp(<Nt8Card />);
    await screen.findByRole("button", { name: "Emparejar" });
    expect(screen.queryByTestId("nt8-pair-failed")).toBeNull();
  });

  it("end to end with the real contract: Pair, the AddOn asks, fingerprint, Confirm with it, the owner types the code, paired", async () => {
    renderWithApp(<Nt8Card />);
    await userEvent.click(await screen.findByRole("button", { name: "Emparejar" }));
    expect(await screen.findByTestId("nt8-code")).toHaveTextContent("ABCD 2345");
    expect(calls.some((c) => c.url.endsWith("/api/nt8/pair/state"))).toBe(true);
    expect(calls.some((c) => c.url.endsWith("/api/nt8/pair") && c.method === "GET")).toBe(false); // the old route is gone
    pairState = { ...pairState, state: "confirm", fingerprint: FP }; // an AddOn asked to pair
    const box = await screen.findByTestId("nt8-confirm", undefined, { timeout: 4000 });
    expect(box).toHaveTextContent(FP);
    expect(screen.queryByTestId("nt8-code")).toBeNull(); // the code is typed only after the fingerprint is confirmed
    await userEvent.click(within(box).getByRole("button", { name: "Confirmar" }));
    expect(await screen.findByTestId("nt8-code")).toBeInTheDocument(); // waiting_proof: the owner types the code in NinjaTrader
    expect(screen.queryByTestId("nt8-error")).toBeNull();
    pairState = { ...IDLE, state: "paired" };
    status = { ...status, membership: "active", paired: true, addon: { connected: true, version: "1.0.0", outdated: false } };
    expect(await screen.findByTestId("nt8-paired", undefined, { timeout: 4000 })).toHaveTextContent("Emparejado");
    expect(screen.queryByTestId("nt8-code")).toBeNull();
    expect(screen.queryByRole("button", { name: "Emparejar" })).toBeNull();
  });

  it("a refused client leaves the code waiting and the card shows the hint", async () => {
    pairState = { ...IDLE, state: "waiting_addon", code: CODE, expires_in: 100, reason: "peer_refused", detail: "not_ninjatrader", hint: "The program is not NinjaTrader." };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-code")).toBeInTheDocument();
    expect(screen.getByTestId("nt8-refused")).toHaveTextContent("The program is not NinjaTrader.");
  });

  it("peer_refused as a failed end says so", async () => {
    pairState = { ...IDLE, state: "failed", reason: "peer_refused" };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-pair-failed")).toHaveTextContent(t("nt8.pair.peer_refused"));
  });

  it("polls every 10 s at rest and every 2 s while the pairing is under way", async () => {
    const spy = vi.spyOn(window, "setInterval");
    renderWithApp(<Nt8Card />);
    await screen.findByRole("button", { name: "Emparejar" });
    expect(spy.mock.calls.map((c) => c[1])).toContain(SLOW_MS);
    expect(spy.mock.calls.map((c) => c[1])).not.toContain(FAST_MS);
    await userEvent.click(screen.getByRole("button", { name: "Emparejar" }));
    await screen.findByTestId("nt8-code");
    expect(spy.mock.calls.map((c) => c[1])).toContain(FAST_MS);
  });

  it("speaks English when the language is English", async () => {
    setLocale("en");
    status = {
      membership: "active",
      activation_expires_at: "2026-12-13T12:00:00Z",
      addon: { connected: true, version: "1.0.0", outdated: false },
      paired: true,
      accounts: 1,
      last_data_age_s: 130,
      platform: "via NinjaTrader 8",
    os: "windows",
    };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByText("Connected v1.0.0")).toBeInTheDocument();
    expect(screen.getByTestId("nt8-last-data")).toHaveTextContent("2 min ago");
    expect(screen.getByTestId("nt8-activation").textContent).toMatch(/^Active until /);
    expect(screen.getByTestId("nt8-subtitle")).toHaveTextContent("via NinjaTrader 8");
    expect(screen.getByRole("link", { name: "Download Hokma AddOn" })).toBeInTheDocument();
    expect(screen.getByTestId("nt8-paired")).toHaveTextContent("Paired");
  });

  it("ageText and clock", () => {
    const tr = (key: string, v?: Record<string, string | number>) => key + JSON.stringify(v ?? {});
    expect(ageText(null, tr)).toBe("nt8.lastData.none{}");
    expect(ageText(59, tr)).toBe('nt8.lastData.seconds{"seconds":59}');
    expect(ageText(61, tr)).toBe('nt8.lastData.minutes{"minutes":1}');
    expect(clock(299)).toBe("4:59");
    expect(clock(300)).toBe("5:00");
    expect(clock(-3)).toBe("0:00");
  });
});
