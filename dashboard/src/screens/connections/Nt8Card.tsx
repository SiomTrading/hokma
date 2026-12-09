import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError, getToken } from "@/api";
import { Button, Dot, Field, Input, Pill, Toggle } from "@/design";
import { useI18n } from "@/i18n";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** One NinjaTrader PC: a token made by Hokma and, when its AddOn is connected, the session. The token itself is never in this object. */
export interface Nt8Team {
  id: string;
  name: string;
  last4: string;
  created_at: string | null;
  connected: boolean;
  ip: string | null;
  version: string | null;
  outdated: boolean;
  accounts: number;
  /** The accounts of this PC, already masked by the engine (four dots and the last four characters). */
  account_masks: string[];
  last_seen: string | null;
}

/** Who may reach the AddOn port (47651) and what it has seen. The engine listens only on this computer unless "Permitir otros PCs" is on. */
export interface Nt8Network {
  allow_others: boolean;
  ips: string[];
  listening: boolean;
  /** "port_busy": another program has the port. */
  listen_error: string | null;
  port: number | null;
  /** The addresses of this computer that another PC could use. */
  local_ips: string[];
  rejected: number;
  last_ip: string | null;
  blocked_ips: string[];
}

/** SPEC-041: what the SiomTrading Futures card shows. It comes from the local engine, never from the portal. The server never sends the password back. */
export interface Nt8Status {
  membership: "active" | "expired" | "no_membership" | "no_session" | "blocked";
  activation_expires_at: string | null;
  /** When the engine may ask the portal again after a failed ask (membership "no_membership" or "expired"); the owner can skip the wait with the retry button. */
  next_attempt_at?: string | null;
  /** connected: at least one NinjaTrader PC is connected now. */
  addon: { connected: boolean; version: string | null; outdated: boolean };
  teams: Nt8Team[];
  network: Nt8Network;
  accounts: number;
  /** The accounts the AddOns see, already masked by the engine (four dots and the last four characters). */
  account_masks?: string[];
  last_data_age_s: number | null;
  /** The subtitle the engine sends ("via NinjaTrader 8"); the operating system of this machine is `os`. */
  platform: string;
  os: "windows" | "macos" | "linux";
}

/** What creating a token answers: the full token travels in this answer ONCE; the engine keeps only tk and the last four characters. */
export interface Nt8NewToken {
  id: string;
  name: string;
  last4: string;
  created_at: string | null;
  token: string;
}

const BASE = "/api/nt8";
/** Right after a token is made the card looks often: the AddOn is about to connect. */
export const FAST_MS = 2000;
/** At rest the card asks the local engine every 10 s. */
export const SLOW_MS = 10000;

export const nt8Api = {
  status: () => api.get<Nt8Status>(BASE + "/status"),
  createToken: (name: string) => api.post<Nt8NewToken>(BASE + "/tokens", name === "" ? {} : { name }),
  revokeToken: (id: string) => api.delete<{ status: string }>(BASE + "/tokens/" + encodeURIComponent(id)),
  applyNetwork: (allowOthers: boolean, ips: string[]) => api.put<Nt8Network>(BASE + "/network", { allow_others: allowOthers, ips }),
  login: (email: string, password: string) => api.post<{ status: string }>(BASE + "/portal/login", { email, password }, { timeoutMs: 30_000 }),
  logout: () => api.post<{ status: string }>(BASE + "/portal/logout", {}),
  /** The owner asks for a new activation now: the only way, besides signing in, to skip the wait. */
  retry: () => api.post<{ status: string }>(BASE + "/portal/retry", {}, { timeoutMs: 30_000 }),
  /** The browser downloads the zip from the local engine; the session token travels in the address like the other local downloads. */
  downloadUrl: () => BASE + "/addon.zip?token=" + encodeURIComponent(getToken() ?? ""),
};

const KNOWN_ERRORS = ["invalid_credentials", "portal_unreachable", "rate_limited", "bad_request", "bad_ips", "name_taken", "bad_name", "too_many", "store_unavailable"];

function errorText(cause: unknown, t: Translate): string {
  if (cause instanceof ApiError && KNOWN_ERRORS.includes(cause.code ?? "")) return t("nt8.err." + cause.code);
  return t("nt8.err.unreachable");
}

/** Last data age as text: seconds under a minute, minutes after that. */
export function ageText(seconds: number | null, t: Translate): string {
  if (seconds === null) return t("nt8.lastData.none");
  if (seconds < 60) return t("nt8.lastData.seconds", { seconds });
  return t("nt8.lastData.minutes", { minutes: Math.floor(seconds / 60) });
}

/** The IPs the owner typed: separated by commas, spaces or semicolons. The engine checks them again. */
export function parseIps(text: string): string[] {
  return text.split(/[\s,;]+/).filter(Boolean);
}

/** "••••4821" -> "•••• 4821". */
function maskText(mask: string): string {
  return mask.replace(/^([^A-Za-z0-9]+)/, "$1 ");
}

function activationText(status: Nt8Status | null, t: Translate, locale: string): string {
  if (status === null) return "…";
  if (status.membership === "active") {
    const until = status.activation_expires_at ? new Date(status.activation_expires_at) : null;
    const day = until && !Number.isNaN(until.getTime()) ? until.toLocaleDateString(locale, { day: "numeric", month: "short", year: "numeric" }) : "?";
    return t("nt8.activation.active", { date: day });
  }
  if (status.membership === "blocked") return t(status.addon.outdated ? "nt8.activation.outdated" : "nt8.activation.blocked");
  const next = status.next_attempt_at ? new Date(status.next_attempt_at) : null;
  if ((status.membership === "no_membership" || status.membership === "expired") && next && !Number.isNaN(next.getTime())) {
    const time = next.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
    return t("nt8.activation." + status.membership + "_retry", { time });
  }
  return t("nt8.activation." + status.membership);
}

function addonText(status: Nt8Status | null, t: Translate): string {
  if (status === null) return "…";
  if (status.addon.outdated) return t("nt8.addon.outdated");
  const live = status.teams.filter((team) => team.connected).length;
  if (live > 1) return t("nt8.addon.many", { count: live });
  return status.addon.connected ? t("nt8.addon.connected", { version: status.addon.version ?? "?" }) : t("nt8.addon.off");
}

function teamText(team: Nt8Team, t: Translate): string {
  if (team.connected) return t("nt8.team.connected", { ip: team.ip ?? "?", count: team.accounts });
  if (team.outdated) return t("nt8.team.outdated");
  return team.last_seen ? t("nt8.team.disconnected") : t("nt8.team.never");
}

function listeningText(network: Nt8Network, t: Translate): string {
  if (network.listen_error === "port_busy") return t("nt8.net.busy", { port: network.port ?? 47651 });
  if (!network.listening) return "…";
  return network.allow_others ? t("nt8.net.listening.network", { port: network.port ?? 47651 }) : t("nt8.net.listening.local", { port: network.port ?? 47651 });
}

function attemptsText(network: Nt8Network, t: Translate): string | null {
  if (network.blocked_ips.length > 0) return t("nt8.net.blocked", { ip: network.blocked_ips[0] });
  if (network.rejected > 0) return t("nt8.net.attempts", { count: network.rejected, ip: network.last_ip ?? "?" });
  return null;
}

/** SiomTrading Futures (via NinjaTrader 8): download of the Hokma AddOn, sign-in with the portal account, the NinjaTrader PCs (one token each), who may connect and the state of the link. */
export function Nt8Card() {
  const { t, locale } = useI18n();
  const formId = useId();
  const [status, setStatus] = useState<Nt8Status | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [teamName, setTeamName] = useState("");
  const [created, setCreated] = useState<Nt8NewToken | null>(null);
  const [copied, setCopied] = useState(false);
  const [revoking, setRevoking] = useState<string | null>(null);
  const [others, setOthers] = useState(false);
  const [ipsText, setIpsText] = useState("");
  const [netDirty, setNetDirty] = useState(false);
  const [netNote, setNetNote] = useState<string | null>(null);
  const alive = useRef(true);
  const netDirtyRef = useRef(false);

  const load = useCallback(() => {
    if (typeof document !== "undefined" && document.visibilityState === "hidden") return; // nobody is looking: no need to ask
    nt8Api.status().then(
      (value) => {
        if (!alive.current) return;
        setStatus(value);
        if (!netDirtyRef.current) {
          setOthers(value.network.allow_others); // what the engine has, until the owner starts to type
          setIpsText(value.network.ips.join(", "));
        }
      },
      () => undefined,
    );
  }, []);

  const fast = created !== null;
  const delay = fast ? FAST_MS : SLOW_MS;
  useEffect(() => {
    alive.current = true;
    load();
    const timer = window.setInterval(load, delay);
    return () => {
      alive.current = false;
      window.clearInterval(timer);
    };
  }, [load, delay]);

  const signedIn = status !== null && status.membership !== "no_session";
  const filled = email.trim() !== "" && password !== "";
  const teams = status?.teams ?? [];
  const network = status?.network ?? null;
  const linked = status?.membership === "active" && status.addon.connected;

  const act = async (run: () => Promise<unknown>, afterLogin = false) => {
    setBusy(true);
    setError(null);
    try {
      await run();
      if (afterLogin) {
        setEmail("");
        setPassword(""); // the password leaves the panel as soon as it is sent
      }
      load();
    } catch (cause) {
      if (afterLogin) setPassword("");
      setError(errorText(cause, t));
    } finally {
      setBusy(false);
    }
  };

  const signIn = (event: FormEvent) => {
    event.preventDefault();
    if (filled && !busy) void act(() => nt8Api.login(email.trim(), password), true);
  };

  const createToken = (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    void act(async () => {
      const made = await nt8Api.createToken(teamName.trim());
      setCreated(made);
      setCopied(false);
      setAdding(false);
      setTeamName("");
    });
  };

  const copyToken = async () => {
    if (!created) return;
    try {
      await navigator.clipboard.writeText(created.token);
      setCopied(true);
    } catch {
      setCopied(false); // the token stays on screen, selectable: the owner can copy it by hand
    }
  };

  const revoke = (id: string) => {
    setRevoking(null);
    void act(() => nt8Api.revokeToken(id));
  };

  const editNetwork = (nextOthers: boolean, nextIps: string) => {
    setOthers(nextOthers);
    setIpsText(nextIps);
    netDirtyRef.current = true;
    setNetDirty(true);
    setNetNote(null);
  };

  const applyNetwork = () => {
    void act(async () => {
      await nt8Api.applyNetwork(others, others ? parseIps(ipsText) : (network?.ips ?? []));
      netDirtyRef.current = false;
      setNetDirty(false);
      setNetNote(t("nt8.net.saved"));
    });
  };

  const signOut = (
    <Button size="sm" variant="ghost" className="nt8-quiet" disabled={busy} onClick={() => void act(nt8Api.logout)} data-testid="nt8-logout">
      {t("nt8.logout")}
    </Button>
  );
  const retry =
    signedIn && (status?.membership === "no_membership" || status?.membership === "expired") ? (
      <Button size="sm" variant="primary" disabled={busy} onClick={() => void act(nt8Api.retry)} data-testid="nt8-retry">
        {t("nt8.retry")}
      </Button>
    ) : null;
  const masks = status?.account_masks ?? [];

  const statusList = (
    <dl className="nt8-status" data-testid="nt8-status">
      <dt>{t("nt8.line.activation")}</dt>
      <dd data-testid="nt8-activation" data-value={status?.membership ?? ""}>
        {activationText(status, t, locale)}
      </dd>
      <dt>{t("nt8.line.addon")}</dt>
      <dd data-testid="nt8-addon">{addonText(status, t)}</dd>
      <dt>{t("nt8.line.accounts")}</dt>
      <dd data-testid="nt8-accounts">
        {masks.length > 0 ? (
          <span className="nt8-chips">
            {masks.map((mask, index) => (
              <span className="nt8-chip" key={mask + index}>
                {maskText(mask)}
              </span>
            ))}
          </span>
        ) : (
          (status?.accounts ?? 0)
        )}
      </dd>
      <dt>{t("nt8.line.lastData")}</dt>
      <dd data-testid="nt8-last-data">{ageText(status?.last_data_age_s ?? null, t)}</dd>
    </dl>
  );

  const errorLine = error ? (
    <p className="conn-error" role="alert" data-testid="nt8-error">
      {error}
    </p>
  ) : null;

  const downloadBlock = (
    <div className="nt8-block">
      <div className="nt8-line">
        <span>
          <strong className="nt8-strong">{t("nt8.addon.title")}</strong>
          <br />
          <span className="nt8-small">{t("nt8.addon.once")}</span>
        </span>
        <a className="btn sm" href={nt8Api.downloadUrl()} download="Hokma-NT8-AddOn.zip" data-testid="nt8-download">
          {t("nt8.download")}
        </a>
      </div>
      <details>
        <summary>{t("nt8.install.title")}</summary>
        <ol>
          <li>{t("nt8.install.step1")}</li>
          <li>{t("nt8.install.step2")}</li>
          <li>{t("nt8.install.step3")}</li>
        </ol>
      </details>
    </div>
  );

  const teamsBlock = (
    <section className="nt8-block" aria-label={t("nt8.teams")} data-testid="nt8-teams">
      <div className="nt8-line">
        <strong className="nt8-strong">{t("nt8.teams")}</strong>
        {!adding ? (
          <Button size="sm" variant="primary" disabled={busy} onClick={() => setAdding(true)} data-testid="nt8-add">
            {t("nt8.add")}
          </Button>
        ) : null}
      </div>
      {adding ? (
        <form className="nt8-block" onSubmit={createToken} aria-label={t("nt8.add")} data-testid="nt8-add-form">
          <Field label={t("nt8.add.name")}>
            {(control) => (
              <Input {...control} autoComplete="off" spellCheck={false} data-field="team" placeholder={t("nt8.add.placeholder", { n: teams.length + 1 })} disabled={busy} value={teamName} onChange={(event) => setTeamName(event.target.value)} />
            )}
          </Field>
          <div className="nt8-actions">
            <Button type="submit" size="sm" variant="primary" disabled={busy} data-testid="nt8-add-create">
              {t("nt8.add.create")}
            </Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => setAdding(false)} data-testid="nt8-add-cancel">
              {t("nt8.add.cancel")}
            </Button>
          </div>
        </form>
      ) : null}
      {created ? (
        <div className="nt8-created" data-testid="nt8-created">
          <span className="lbl">{created.name}</span>
          <div className="nt8-token" data-testid="nt8-token">
            {created.token}
          </div>
          <p className="p">{t("nt8.token.created")}</p>
          <div className="nt8-actions">
            <Button size="sm" variant="primary" onClick={() => void copyToken()} data-testid="nt8-token-copy">
              {t("nt8.token.copy")}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setCreated(null)} data-testid="nt8-token-done">
              {t("nt8.token.done")}
            </Button>
            {copied ? (
              <span className="nt8-small" role="status" data-testid="nt8-token-copied">
                {t("nt8.token.copied")}
              </span>
            ) : null}
          </div>
        </div>
      ) : null}
      {teams.length === 0 && !created ? (
        <p className="p" data-testid="nt8-teams-empty">
          {t("nt8.teams.empty")}
        </p>
      ) : (
        <ul className="nt8-teams">
          {teams.map((team) => (
            <li key={team.id} className="nt8-team" data-testid={"nt8-team-" + team.id} data-connected={team.connected ? "yes" : "no"}>
              <span className="nt8-team-main">
                <Dot live={team.connected} />
                <strong className="nt8-strong">{team.name}</strong>
                <span className="nt8-small" data-testid={"nt8-team-state-" + team.id}>
                  {teamText(team, t)}
                </span>
                <span className="nt8-small">{t("nt8.team.token", { last4: team.last4 })}</span>
                {team.connected && team.account_masks.length > 0 ? (
                  <span className="nt8-chips">
                    {team.account_masks.map((mask, index) => (
                      <span className="nt8-chip" key={mask + index}>
                        {maskText(mask)}
                      </span>
                    ))}
                  </span>
                ) : null}
              </span>
              {revoking === team.id ? (
                <span className="nt8-actions" data-testid={"nt8-revoke-confirm-" + team.id}>
                  <span className="nt8-small">{t("nt8.revoke.confirm", { name: team.name })}</span>
                  <Button size="sm" variant="danger" disabled={busy} onClick={() => revoke(team.id)} data-testid={"nt8-revoke-yes-" + team.id}>
                    {t("nt8.revoke.yes")}
                  </Button>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => setRevoking(null)} data-testid={"nt8-revoke-no-" + team.id}>
                    {t("nt8.revoke.no")}
                  </Button>
                </span>
              ) : (
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => setRevoking(team.id)} data-testid={"nt8-revoke-" + team.id}>
                  {t("nt8.revoke")}
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );

  const attempts = network ? attemptsText(network, t) : null;
  const networkBlock = network ? (
    <section className="nt8-block" aria-label={t("nt8.net.title")} data-testid="nt8-network">
      <p className="nt8-small" role="status" data-testid="nt8-listening" data-error={network.listen_error ?? ""}>
        {listeningText(network, t)}
      </p>
      <div className="nt8-line">
        <span className="nt8-strong">{t("nt8.net.others")}</span>
        <Toggle checked={others} label={t("nt8.net.others")} onChange={(next) => editNetwork(next, ipsText)} disabled={busy} data-testid="nt8-net-others" />
      </div>
      {others ? (
        <>
          <Field label={t("nt8.net.ips")}>
            {(control) => (
              <Input {...control} autoComplete="off" spellCheck={false} data-field="ips" placeholder="192.168.1.20" disabled={busy} value={ipsText} onChange={(event) => editNetwork(others, event.target.value)} />
            )}
          </Field>
          {network.local_ips.length > 0 ? (
            <p className="nt8-small" data-testid="nt8-localip">
              {t("nt8.net.localIp", { ip: network.local_ips.join(", ") })}
            </p>
          ) : null}
          <p className="nt8-small">{t("nt8.net.firewall")}</p>
        </>
      ) : null}
      <div className="nt8-actions">
        <Button size="sm" variant="primary" disabled={busy || !netDirty} onClick={applyNetwork} data-testid="nt8-net-apply">
          {t("nt8.net.apply")}
        </Button>
        {netNote ? (
          <span className="nt8-small" role="status" data-testid="nt8-net-note">
            {netNote}
          </span>
        ) : null}
      </div>
      {attempts ? (
        <p className="nt8-small" data-testid="nt8-attempts">
          {attempts}
        </p>
      ) : null}
    </section>
  ) : null;

  const loginForm = (
    <form id={formId} className="nt8-block" onSubmit={signIn} aria-label={t("nt8.login")}>
      <div className="nt8-fields">
        <Field label={t("nt8.field.email")}>
          {(control) => (
            <Input {...control} type="email" autoComplete="off" spellCheck={false} data-field="email" placeholder={t("nt8.field.email.placeholder")} disabled={busy} value={email} onChange={(event) => setEmail(event.target.value)} />
          )}
        </Field>
        <Field label={t("nt8.field.password")}>
          {(control) => (
            <Input {...control} type="password" autoComplete="off" spellCheck={false} data-field="password" placeholder={t("nt8.field.password.placeholder")} disabled={busy} value={password} onChange={(event) => setPassword(event.target.value)} />
          )}
        </Field>
      </div>
      <div className="nt8-actions">
        <Button type="submit" size="sm" variant="primary" disabled={!filled || busy} data-testid="nt8-login">
          {busy ? t("nt8.logging") : t("nt8.login")}
        </Button>
        <span className="nt8-small">{t("nt8.password.note")}</span>
      </div>
    </form>
  );

  return (
    <article className="pane conn-card nt8-card" aria-label={t("nt8.title")} data-testid="nt8-card" data-nt8={linked ? "linked" : "off"}>
      <header className="conn-head">
        <span>
          <span className="h2">{t("nt8.title")}</span>
          <small className="nt8-sub" data-testid="nt8-subtitle">
            {t("nt8.subtitle")}
          </small>
        </span>
        <Pill tone={linked ? "ok" : "default"} data-testid="nt8-state">
          <Dot live={linked} />
          {linked ? t("connections.state.connected") : t("connections.state.notConnected")}
        </Pill>
      </header>
      {signedIn ? statusList : <p className="p">{t("nt8.help")}</p>}
      <div className="nt8-body">
        {downloadBlock}
        <hr className="nt8-split" />
        {teamsBlock}
        <hr className="nt8-split" />
        {networkBlock}
        {!signedIn ? (
          <>
            <hr className="nt8-split" />
            {loginForm}
          </>
        ) : null}
        {errorLine}
      </div>
      {signedIn ? (
        <div className="nt8-foot">
          {retry ?? <span />}
          {signOut}
        </div>
      ) : null}
    </article>
  );
}
