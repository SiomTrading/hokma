import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearToken, setToken } from "@/api";
import { setLocale, t } from "@/i18n";
import { TEST_TOKEN, renderWithApp } from "@/test/utils";
import { FAST_MS, Nt8Card, SLOW_MS, parseIps } from "./Nt8Card";
import type { Nt8Network, Nt8Status, Nt8Team } from "./Nt8Card";

const PASSWORD = "portal-pass-123";
const TOKEN = "hk3_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_AbCd";
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const NET: Nt8Network = { allow_others: false, ips: [], listening: true, listen_error: null, port: 47651, local_ips: ["192.168.1.30"], rejected: 0, last_ip: null, blocked_ips: [] };
const team = (over: Partial<Nt8Team> = {}): Nt8Team => ({
  id: "0123456789abcdef",
  name: "NinjaTrader 1",
  last4: "zA9k",
  created_at: "2026-12-08T10:00:00Z",
  connected: false,
  ip: null,
  version: null,
  outdated: false,
  accounts: 0,
  last_seen: null,
  ...over,
});
let status: Nt8Status;
let loginAnswer: Response | null;
let createAnswer: Response | null;
let networkAnswer: Response | null;
let addonAnswer: Response | null;
let calls: Array<{ url: string; method: string; body: unknown }>;

const handle = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = String(input);
  const method = init?.method ?? "GET";
  const body = init?.body ? JSON.parse(String(init.body)) : undefined;
  calls.push({ url, method, body });
  if (url.endsWith("/api/nt8/portal/login")) {
    if (loginAnswer) return loginAnswer.clone();
    status = { ...status, membership: "active" };
    return reply({ status: "ok" });
  }
  if (url.endsWith("/api/nt8/addon/download")) {
    if (addonAnswer) return addonAnswer.clone();
    return reply({ path: "C:\\Users\\ana\\Downloads\\Hokma-NT8-AddOn.zip", newtonsoft: { status: "ok", path: "C:\\Docs\\Newtonsoft.Json.dll" } });
  }
  if (url.endsWith("/api/nt8/portal/logout")) {
    status = { ...status, membership: "no_session" };
    return reply({ status: "ok" });
  }
  if (url.endsWith("/api/nt8/tokens") && method === "POST") {
    if (createAnswer) return createAnswer.clone();
    const made = team({ id: "fedcba9876543210", name: body?.name || "NinjaTrader 1", last4: TOKEN.slice(-4) });
    status = { ...status, teams: [...status.teams, made] };
    return reply({ id: made.id, name: made.name, last4: made.last4, created_at: made.created_at, token: TOKEN });
  }
  if (url.includes("/api/nt8/tokens/") && method === "DELETE") {
    const id = decodeURIComponent(url.split("/api/nt8/tokens/")[1]);
    status = { ...status, teams: status.teams.filter((item) => item.id !== id) };
    return reply({ status: "ok" });
  }
  if (url.endsWith("/api/nt8/network") && method === "PUT") {
    if (networkAnswer) return networkAnswer.clone();
    status = { ...status, network: { ...status.network, allow_others: body.allow_others, ips: body.ips } };
    return reply(status.network);
  }
  return reply(status);
};

beforeEach(() => {
  status = {
    membership: "no_session",
    activation_expires_at: null,
    addon: { connected: false, version: null, outdated: false },
    teams: [],
    network: NET,
    accounts: 0,
    last_data_age_s: null,
    platform: "via NinjaTrader 8",
    os: "windows",
  };
  loginAnswer = null;
  createAnswer = null;
  networkAnswer = null;
  addonAnswer = null;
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

describe("SPEC-041: SiomTrading Futures card (via NinjaTrader 8)", () => {
  it("without a session: title, subtitle, the AddOn card with its steps, the teams and the network, and the sign-in form; the two lines say so", async () => {
    renderWithApp(<Nt8Card />);
    const card = await screen.findByTestId("nt8-card");
    expect(within(card).getByText("SiomTrading Futures")).toBeInTheDocument();
    expect(screen.getByTestId("nt8-subtitle")).toHaveTextContent("via NinjaTrader 8");
    expect(screen.getByTestId("nt8-connection")).toHaveTextContent("NinjaTrader desconectado");
    expect(screen.getByTestId("nt8-activation")).toHaveTextContent("Inicia sesión en SiomTrading");
    expect(card.querySelector("details")).not.toBeNull();
    expect(within(card).getByText(t("nt8.install.step1"))).toBeInTheDocument();
    expect(within(card).getByText(t("nt8.install.step3"))).toBeInTheDocument();
    expect(within(card).getByText(t("nt8.install.step4"))).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "Descargar AddOn" })).toBeEnabled();
    expect(within(card).queryByRole("link", { name: /Descargar AddOn/ })).toBeNull();
    expect(within(card).getByRole("button", { name: t("nt8.login") })).toBeDisabled();
    expect(screen.getByTestId("nt8-add")).toHaveTextContent("Agregar NinjaTrader");
    expect(screen.getByTestId("nt8-teams-empty")).toBeInTheDocument();
    expect(screen.getByTestId("nt8-network")).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: t("nt8.logout") })).toBeNull();
    expect(card.textContent).not.toMatch(/Emparejar|huella|c\u00f3digo/i);
  });

  it("criterion 9: with 3 live accounts it says NinjaTrader conectado · 3 cuentas and lists no account name anywhere", async () => {
    status = {
      ...status,
      membership: "active",
      activation_expires_at: "2026-12-13T12:00:00Z",
      addon: { connected: true, version: "2.0.0", outdated: false },
      teams: [team({ connected: true, ip: "127.0.0.1", version: "2.0.0", accounts: 3 })],
      accounts: 3,
      last_data_age_s: 4,
    };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByText("NinjaTrader conectado · 3 cuentas")).toBeInTheDocument();
    expect(screen.getByTestId("nt8-activation").textContent).toMatch(/^Activa hasta /);
    const card = screen.getByTestId("nt8-card");
    expect(card.textContent).not.toMatch(/Sim101|Demo|APEX|Fund/i); // no account names (the only mask is the one of the token)
    expect(card.querySelector(".nt8-chip")).toBeNull();
    expect(screen.queryByRole("button", { name: /Reintentar/ })).toBeNull();
    expect(card.textContent).not.toMatch(/pr\u00f3ximo intento|Reintentar/i);
    expect(screen.getByTestId("nt8-team-0123456789abcdef")).toHaveTextContent("Revocar"); // the list of computers with its token and Revocar stays
    expect(screen.getByTestId("nt8-team-state-0123456789abcdef")).toHaveTextContent("Conectado desde 127.0.0.1, 3 cuentas");
    expect(screen.getByTestId("nt8-state")).toHaveTextContent(t("connections.state.connected"));
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "linked");
  });

  it("an AddOn that is connected shows Conectado in the pill even when the membership is not active; the activation line says why", async () => {
    status = {
      ...status,
      membership: "no_session",
      addon: { connected: true, version: "2.0.0", outdated: false },
      teams: [team({ connected: true, ip: "127.0.0.1", version: "2.0.0", accounts: 2 })],
      accounts: 2,
    };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-connection")).toHaveTextContent("NinjaTrader conectado · 2 cuentas");
    expect(screen.getByTestId("nt8-state")).toHaveTextContent(t("connections.state.connected"));
    expect(screen.getByTestId("nt8-state")).not.toHaveTextContent(t("connections.state.notConnected"));
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "linked");
    expect(screen.getByTestId("nt8-activation")).toHaveTextContent("Inicia sesión en SiomTrading");
  });

  it("two computers connected at once: the line sums their accounts and each one is in the list with its own state", async () => {
    status = {
      ...status,
      membership: "active",
      addon: { connected: true, version: "2.0.0", outdated: false },
      teams: [
        team({ id: "aaaaaaaaaaaaaaaa", name: "Windows", connected: true, ip: "127.0.0.1", version: "2.0.0", accounts: 1, last4: "aaaa" }),
        team({ id: "bbbbbbbbbbbbbbbb", name: "Parallels", connected: true, ip: "192.168.1.40", version: "2.0.0", accounts: 2, last4: "bbbb" }),
        team({ id: "cccccccccccccccc", name: "Port\u00e1til", last_seen: "2026-12-08T09:00:00Z", last4: "cccc" }),
        team({ id: "dddddddddddddddd", name: "Nuevo", last4: "dddd" }),
      ],
      accounts: 3,
    };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-connection")).toHaveTextContent("NinjaTrader conectado · 3 cuentas");
    expect(screen.getByTestId("nt8-team-state-aaaaaaaaaaaaaaaa")).toHaveTextContent("Conectado desde 127.0.0.1, 1 cuentas");
    expect(screen.getByTestId("nt8-team-state-bbbbbbbbbbbbbbbb")).toHaveTextContent("Conectado desde 192.168.1.40, 2 cuentas");
    expect(screen.getByTestId("nt8-team-state-cccccccccccccccc")).toHaveTextContent("Desconectado");
    expect(screen.getByTestId("nt8-team-state-dddddddddddddddd")).toHaveTextContent("Nunca conectado");
    expect(screen.getByTestId("nt8-team-aaaaaaaaaaaaaaaa")).toHaveTextContent("Token hk3_••••aaaa");
    expect(screen.getByTestId("nt8-team-cccccccccccccccc").getAttribute("data-connected")).toBe("no");
  });

  it("an outdated AddOn of a computer says to download the new one", async () => {
    status = { ...status, membership: "active", teams: [team({ outdated: true })] };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-team-state-0123456789abcdef")).toHaveTextContent("AddOn desactualizado. Descarga el AddOn nuevo.");
  });

  it.each([
    ["expired", t("nt8.activation.expired")],
    ["no_membership", t("nt8.activation.no_membership")],
  ] as const)("%s is said as such and the sign out stays available", async (membership, text) => {
    status = { ...status, membership };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "off");
    expect(screen.getByRole("button", { name: t("nt8.logout") })).toBeInTheDocument();
  });

  it("a signed in account without membership says so and there is no next attempt and no retry button", async () => {
    status = { ...status, membership: "no_membership" };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-activation")).toHaveTextContent("Sin membresía activa");
    expect(screen.queryByTestId("nt8-retry")).toBeNull();
    expect(screen.getByTestId("nt8-card").textContent).not.toMatch(/pr\u00f3ximo intento|Reintentar/i);
    expect(calls.some((call) => call.url.endsWith("/api/nt8/portal/retry"))).toBe(false);
  });

  it("blocked with an outdated AddOn tells the owner to update it from Hokma > Conexiones", async () => {
    status = { ...status, membership: "blocked", addon: { connected: true, version: "0.9.0", outdated: true } };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-activation")).toHaveTextContent("Actualiza el AddOn");
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "linked");
  });

  it("a connected AddOn that is out of date keeps the pill on Conectado and says to update it", async () => {
    status = { ...status, membership: "active", activation_expires_at: "2026-12-13T12:00:00Z", addon: { connected: true, version: "0.9.0", outdated: true } };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByTestId("nt8-activation")).toHaveTextContent("Actualiza el AddOn");
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "linked");
    expect(screen.getByTestId("nt8-state")).toHaveTextContent("Conectado");
  });

  it("does not warn about the operating system: Hokma may run on a Mac and NinjaTrader on another PC", async () => {
    status = { ...status, os: "macos" };
    renderWithApp(<Nt8Card />);
    await screen.findByTestId("nt8-card");
    expect(screen.queryByTestId("nt8-platform")).toBeNull();
    expect(screen.getByTestId("nt8-add")).toBeInTheDocument();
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

  it("order, top to bottom: status, sign-in with its button together, teams, AddOn, network; signed in, Cerrar sesion takes the place of the form", async () => {
    const before = (a: HTMLElement, b: HTMLElement) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const { unmount } = renderWithApp(<Nt8Card />);
    const card = await screen.findByTestId("nt8-card");
    const form = within(card).getByRole("form", { name: t("nt8.login") });
    const login = screen.getByTestId("nt8-login");
    expect(form.contains(login)).toBe(true);
    expect(before(screen.getByTestId("nt8-status"), form)).toBe(true);
    expect(before(form, screen.getByTestId("nt8-teams"))).toBe(true);
    expect(before(screen.getByTestId("nt8-teams"), card.querySelector("details") as HTMLElement)).toBe(true);
    expect(before(card.querySelector("details") as HTMLElement, screen.getByTestId("nt8-network"))).toBe(true);
    unmount();
    status = { ...status, membership: "active" };
    renderWithApp(<Nt8Card />);
    const out = await screen.findByTestId("nt8-logout");
    expect(before(screen.getByTestId("nt8-status"), out)).toBe(true);
    expect(before(out, screen.getByTestId("nt8-teams"))).toBe(true);
  });

  describe("Descargar AddOn (tarea 3789)", () => {
    it("the steps say: download, delete the loose files, import the zip", async () => {
      renderWithApp(<Nt8Card />);
      const card = await screen.findByTestId("nt8-card");
      expect(within(card).getByText("Pulsa Descargar AddOn.")).toBeInTheDocument();
      expect(within(card).getByText(/borra la carpeta Documents\\NinjaTrader 8\\bin\\Custom\\AddOns\\HKHokma y reinicia NinjaTrader/)).toBeInTheDocument();
      expect(within(card).getByText("En NinjaTrader: Tools > Import > NinjaScript Add-On y elige el zip.")).toBeInTheDocument();
      expect(card.textContent).not.toMatch(/\u2014/);
    });

    it("the button asks the engine and shows where the zip was saved", async () => {
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-addon-download"));
      expect(await screen.findByTestId("nt8-addon-saved")).toHaveTextContent("Guardado en C:\\Users\\ana\\Downloads\\Hokma-NT8-AddOn.zip");
      expect(calls.filter((call) => call.url.endsWith("/api/nt8/addon/download") && call.method === "POST")).toHaveLength(1);
      expect(screen.getByTestId("nt8-addon-saved").textContent).not.toMatch(/Newtonsoft/);
    });

    it("says when Newtonsoft.Json.dll was copied", async () => {
      addonAnswer = reply({ path: "C:\\D\\Hokma-NT8-AddOn.zip", newtonsoft: { status: "copied", path: "C:\\Docs\\Newtonsoft.Json.dll" } });
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-addon-download"));
      expect(await screen.findByTestId("nt8-addon-saved")).toHaveTextContent("Newtonsoft.Json.dll copiado a C:\\Docs\\Newtonsoft.Json.dll.");
    });

    it("gives the manual step when NinjaTrader has no Newtonsoft.Json.dll to copy", async () => {
      addonAnswer = reply({ path: "C:\\D\\Hokma-NT8-AddOn.zip", newtonsoft: { status: "source_missing", path: "C:\\Docs\\Newtonsoft.Json.dll" } });
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-addon-download"));
      const saved = await screen.findByTestId("nt8-addon-saved");
      expect(saved).toHaveTextContent("Guardado en C:\\D\\Hokma-NT8-AddOn.zip");
      expect(saved).toHaveTextContent("Falta Newtonsoft.Json.dll");
      expect(saved).toHaveTextContent("C:\\Docs\\Newtonsoft.Json.dll");
    });

    it("an engine error shows its own message and no 'Guardado'", async () => {
      addonAnswer = reply({ detail: { code: "addon_not_saved", message: "x" } }, 500);
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-addon-download"));
      expect(await screen.findByTestId("nt8-addon-error")).toHaveTextContent("No se pudo guardar el AddOn en Descargas.");
      expect(screen.queryByTestId("nt8-addon-saved")).toBeNull();
    });

    it("in English", async () => {
      setLocale("en");
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByRole("button", { name: "Download AddOn" }));
      expect(await screen.findByTestId("nt8-addon-saved")).toHaveTextContent("Saved in C:\\Users\\ana\\Downloads\\Hokma-NT8-AddOn.zip");
    });
  });

  it("sign out returns to the form", async () => {
    status = { ...status, membership: "active" };
    renderWithApp(<Nt8Card />);
    await userEvent.click(await screen.findByRole("button", { name: t("nt8.logout") }));
    expect(await screen.findByRole("button", { name: t("nt8.login") })).toBeInTheDocument();
    expect(calls.some((c) => c.url.endsWith("/portal/logout") && c.method === "POST")).toBe(true);
  });

  describe("tokens: one per NinjaTrader computer", () => {
    it("Agregar NinjaTrader asks for a name, makes the token and shows it once with Copiar", async () => {
      const user = userEvent.setup(); // it installs its own clipboard: the one of the test goes after it
      const writeText = vi.fn(async () => undefined);
      Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-add"));
      const form = screen.getByTestId("nt8-add-form");
      expect(within(form).getByPlaceholderText("NinjaTrader 1")).toBeInTheDocument();
      await user.type(form.querySelector('[data-field="team"]')!, "Mi VM");
      await user.click(screen.getByTestId("nt8-add-create"));
      expect(await screen.findByTestId("nt8-token")).toHaveTextContent(TOKEN);
      expect(calls.filter((c) => c.url.endsWith("/api/nt8/tokens") && c.method === "POST")).toEqual([expect.objectContaining({ body: { name: "Mi VM" } })]);
      expect(screen.getByTestId("nt8-created")).toHaveTextContent(t("nt8.token.created"));
      expect(screen.queryByTestId("nt8-add-form")).toBeNull();
      await user.click(screen.getByTestId("nt8-token-copy"));
      expect(writeText).toHaveBeenCalledWith(TOKEN);
      expect(await screen.findByTestId("nt8-token-copied")).toHaveTextContent("Token copiado.");
      expect(screen.getByTestId("nt8-team-fedcba9876543210")).toHaveTextContent("Mi VM");
      // once it is dismissed the token is gone from the page and no later answer carries it
      await user.click(screen.getByTestId("nt8-token-done"));
      expect(screen.queryByTestId("nt8-token")).toBeNull();
      expect(document.body.textContent).not.toContain(TOKEN);
      expect(JSON.stringify(Object.entries(window.localStorage)) + JSON.stringify(Object.entries(window.sessionStorage))).not.toContain(TOKEN);
    });

    it("an empty name lets the engine choose the default one", async () => {
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-add"));
      await user.click(screen.getByTestId("nt8-add-create"));
      expect(await screen.findByTestId("nt8-token")).toBeInTheDocument();
      expect(calls.filter((c) => c.url.endsWith("/api/nt8/tokens") && c.method === "POST")[0].body).toEqual({});
    });

    it("when the clipboard is not available the token stays on screen to copy by hand and no 'copied' is said", async () => {
      const user = userEvent.setup();
      Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-add"));
      await user.click(screen.getByTestId("nt8-add-create"));
      await screen.findByTestId("nt8-token");
      await user.click(screen.getByTestId("nt8-token-copy"));
      expect(screen.queryByTestId("nt8-token-copied")).toBeNull();
      expect(screen.getByTestId("nt8-token")).toHaveTextContent(TOKEN);
    });

    it("a name that is taken shows its message and no token", async () => {
      createAnswer = reply({ detail: { code: "name_taken", message: "x" } }, 409);
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-add"));
      await user.click(screen.getByTestId("nt8-add-create"));
      expect(await screen.findByTestId("nt8-error")).toHaveTextContent(t("nt8.err.name_taken"));
      expect(screen.queryByTestId("nt8-token")).toBeNull();
    });

    it("Cancelar closes the form without asking for anything", async () => {
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-add"));
      await user.click(screen.getByTestId("nt8-add-cancel"));
      expect(screen.queryByTestId("nt8-add-form")).toBeNull();
      expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/nt8/tokens"))).toBe(false);
    });

    it("Revocar asks first and then removes only that computer", async () => {
      status = { ...status, teams: [team({ id: "aaaaaaaaaaaaaaaa", name: "Windows", last4: "aaaa" }), team({ id: "bbbbbbbbbbbbbbbb", name: "Parallels", last4: "bbbb" })] };
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-revoke-bbbbbbbbbbbbbbbb"));
      expect(screen.getByTestId("nt8-revoke-confirm-bbbbbbbbbbbbbbbb")).toHaveTextContent(t("nt8.revoke.confirm", { name: "Parallels" }));
      await user.click(screen.getByTestId("nt8-revoke-no-bbbbbbbbbbbbbbbb"));
      expect(calls.some((c) => c.method === "DELETE")).toBe(false);
      await user.click(screen.getByTestId("nt8-revoke-bbbbbbbbbbbbbbbb"));
      await user.click(screen.getByTestId("nt8-revoke-yes-bbbbbbbbbbbbbbbb"));
      await act(async () => undefined);
      expect(calls.filter((c) => c.method === "DELETE").map((c) => c.url)).toEqual(["/api/nt8/tokens/bbbbbbbbbbbbbbbb"]);
      expect(await screen.findByTestId("nt8-team-aaaaaaaaaaaaaaaa")).toBeInTheDocument();
      await vi.waitFor(() => expect(screen.queryByTestId("nt8-team-bbbbbbbbbbbbbbbb")).toBeNull());
    });
  });

  describe("network: who may connect", () => {
    it("the switch is off at first: only this computer, the port is said and there is no list of IPs", async () => {
      renderWithApp(<Nt8Card />);
      expect(await screen.findByTestId("nt8-listening")).toHaveTextContent("Esperando NinjaTrader en 127.0.0.1:47651");
      expect(screen.getByTestId("nt8-net-others")).toHaveAttribute("aria-checked", "false");
      expect(screen.queryByTestId("nt8-localip")).toBeNull();
      expect(screen.getByTestId("nt8-net-apply")).toBeDisabled();
    });

    it("turning it on shows the IPs, the IP of this computer and the firewall hint; Aplicar sends the list", async () => {
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-net-others"));
      expect(screen.getByTestId("nt8-localip")).toHaveTextContent("IP de este equipo: 192.168.1.30");
      expect(screen.getByText(t("nt8.net.firewall"))).toBeInTheDocument();
      expect(screen.getByTestId("nt8-net-apply")).toBeEnabled();
      await user.type(screen.getByTestId("nt8-network").querySelector('[data-field="ips"]')!, "192.168.1.20, 10.0.0.5");
      await user.click(screen.getByTestId("nt8-net-apply"));
      expect(await screen.findByTestId("nt8-net-note")).toHaveTextContent("Aplicado.");
      expect(calls.filter((c) => c.method === "PUT")).toEqual([expect.objectContaining({ url: "/api/nt8/network", body: { allow_others: true, ips: ["192.168.1.20", "10.0.0.5"] } })]);
    });

    it("wrong IPs show the message of the engine", async () => {
      networkAnswer = reply({ detail: { code: "bad_ips", message: "x" } }, 400);
      const user = userEvent.setup();
      renderWithApp(<Nt8Card />);
      await user.click(await screen.findByTestId("nt8-net-others"));
      await user.type(screen.getByTestId("nt8-network").querySelector('[data-field="ips"]')!, "banana");
      await user.click(screen.getByTestId("nt8-net-apply"));
      expect(await screen.findByTestId("nt8-error")).toHaveTextContent(t("nt8.err.bad_ips"));
    });

    it("what the engine has is shown and what the owner types is not overwritten by a refresh", async () => {
      status = { ...status, network: { ...NET, allow_others: true, ips: ["192.168.1.20"], listening: true } };
      renderWithApp(<Nt8Card />);
      expect(await screen.findByTestId("nt8-listening")).toHaveTextContent(t("nt8.net.listening.network", { port: 47651 }));
      const field = screen.getByTestId("nt8-network").querySelector('[data-field="ips"]') as HTMLInputElement;
      expect(field.value).toBe("192.168.1.20");
      await userEvent.type(field, ", 10.0.0.9");
      status = { ...status, network: { ...status.network, ips: ["something else"] } };
      await vi.waitFor(() => expect(field.value).toBe("192.168.1.20, 10.0.0.9"));
    });

    it("a busy port says so", async () => {
      status = { ...status, network: { ...NET, listening: false, listen_error: "port_busy" } };
      renderWithApp(<Nt8Card />);
      expect(await screen.findByTestId("nt8-listening")).toHaveTextContent(t("nt8.net.busy", { port: 47651 }));
    });

    it("rejected attempts and a blocked IP are shown", async () => {
      status = { ...status, network: { ...NET, rejected: 3, last_ip: "192.168.1.77" } };
      const view = renderWithApp(<Nt8Card />);
      expect(await screen.findByTestId("nt8-attempts")).toHaveTextContent(t("nt8.net.attempts", { count: 3, ip: "192.168.1.77" }));
      view.unmount();
      status = { ...status, network: { ...NET, rejected: 5, last_ip: "192.168.1.77", blocked_ips: ["192.168.1.77"] } };
      renderWithApp(<Nt8Card />);
      expect(await screen.findByTestId("nt8-attempts")).toHaveTextContent("IP 192.168.1.77 bloqueada 15 minutos");
    });

    it("nothing about attempts when there were none", async () => {
      renderWithApp(<Nt8Card />);
      await screen.findByTestId("nt8-listening");
      expect(screen.queryByTestId("nt8-attempts")).toBeNull();
    });
  });

  it("polls every 10 s at rest and every 2 s while a new token is on screen", async () => {
    const spy = vi.spyOn(window, "setInterval");
    const user = userEvent.setup();
    renderWithApp(<Nt8Card />);
    await user.click(await screen.findByTestId("nt8-add"));
    expect(spy.mock.calls.map((c) => c[1])).toContain(SLOW_MS);
    expect(spy.mock.calls.map((c) => c[1])).not.toContain(FAST_MS);
    await user.click(screen.getByTestId("nt8-add-create"));
    await screen.findByTestId("nt8-token");
    expect(spy.mock.calls.map((c) => c[1])).toContain(FAST_MS);
  });

  it("speaks English when the language is English", async () => {
    setLocale("en");
    status = {
      ...status,
      membership: "active",
      activation_expires_at: "2026-12-13T12:00:00Z",
      addon: { connected: true, version: "2.0.0", outdated: false },
      teams: [team({ connected: true, ip: "127.0.0.1", version: "2.0.0", accounts: 1 })],
      accounts: 1,
      last_data_age_s: 130,
    };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByText("NinjaTrader connected · 1 accounts")).toBeInTheDocument();
    expect(screen.getByTestId("nt8-activation").textContent).toMatch(/^Active until /);
    expect(screen.getByTestId("nt8-add")).toHaveTextContent("Add NinjaTrader");
    expect(screen.getByTestId("nt8-team-state-0123456789abcdef")).toHaveTextContent("Connected from 127.0.0.1, 1 accounts");
    expect(screen.getByTestId("nt8-listening")).toHaveTextContent("Waiting for NinjaTrader on 127.0.0.1:47651");
  });

  it("signed out in English: the steps speak English", async () => {
    setLocale("en");
    renderWithApp(<Nt8Card />);
    expect(await screen.findByText(t("nt8.install.title"))).toBeInTheDocument();
    expect(screen.getByText(t("nt8.install.step1"))).toBeInTheDocument();
    expect(screen.getByText("The password is not stored.")).toBeInTheDocument();
  });

  it("disconnected: one line says so and the activation line is the only other line", async () => {
    status = { ...status, membership: "active", activation_expires_at: "2026-12-13T12:00:00Z" };
    renderWithApp(<Nt8Card />);
    expect(await screen.findByText("NinjaTrader desconectado")).toBeInTheDocument();
    expect(screen.getByTestId("nt8-status").querySelectorAll("p")).toHaveLength(2);
    expect(screen.getByTestId("nt8-card")).toHaveAttribute("data-nt8", "off");
  });
});

describe("helpers", () => {
  it("parseIps splits on commas, spaces and semicolons and drops the empty ones", () => {
    expect(parseIps("192.168.1.20, 10.0.0.5;1.1.1.1  ,")).toEqual(["192.168.1.20", "10.0.0.5", "1.1.1.1"]);
    expect(parseIps("")).toEqual([]);
  });
});
