import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, ApiError, getToken } from "@/api";
import { Button, Dot, Field, Input, Pill } from "@/design";
import { useI18n } from "@/i18n";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** SPEC-038: what the SiomTrading Futures card shows. It comes from the local engine, never from the portal. The server never sends the password back. */
export interface Nt8Status {
  membership: "active" | "expired" | "no_membership" | "no_session" | "blocked";
  activation_expires_at: string | null;
  /** When the engine may ask the portal again after a failed ask (membership "no_membership" or "expired"); the owner can skip the wait with the retry button. */
  next_attempt_at?: string | null;
  addon: { connected: boolean; version: string | null; outdated: boolean };
  paired: boolean;
  accounts: number;
  last_data_age_s: number | null;
  /** The subtitle the engine sends ("via NinjaTrader 8"); the operating system of this machine is `os`. */
  platform: string;
  os: "windows" | "macos" | "linux";
}

/** The pairing the owner started (GET /api/nt8/pair/state): the code is shown in Hokma and typed in the AddOn window. `reason` says why the last one failed;
 * a client that Hokma refused leaves the code waiting with `reason: "peer_refused"` and a `hint`. */
export type Nt8PairReason = "bad_code" | "rejected" | "expired" | "cancelled" | "peer_refused" | "store_failed";
export interface Nt8Pair {
  state: "idle" | "waiting_addon" | "confirm" | "waiting_proof" | "paired" | "failed";
  code: string | null;
  fingerprint: string | null;
  expires_in: number | null;
  reason: Nt8PairReason | null;
  detail: string | null;
  hint: string | null;
}

const BASE = "/api/nt8";
/** The pairing is under way: the code lives 5 minutes and the AddOn answers in seconds. */
export const FAST_MS = 2000;
/** At rest the card asks the local engine every 10 s. */
export const SLOW_MS = 10000;

export const nt8Api = {
  status: () => api.get<Nt8Status>(BASE + "/status"),
  pair: () => api.get<Nt8Pair>(BASE + "/pair/state"),
  pairStart: () => api.post<{ state: string; code: string; expires_in: number }>(BASE + "/pair/start", {}),
  /** The answer is tied to the AddOn that waits: it carries the fingerprint the card is showing. */
  pairConfirm: (fingerprint: string) => api.post<{ status: string }>(BASE + "/pair/confirm", { fingerprint }),
  pairReject: (fingerprint: string) => api.post<{ status: string }>(BASE + "/pair/reject", { fingerprint }),
  pairCancel: () => api.post<{ status: string }>(BASE + "/pair/cancel", {}),
  login: (email: string, password: string) => api.post<{ status: string }>(BASE + "/portal/login", { email, password }, { timeoutMs: 30_000 }),
  logout: () => api.post<{ status: string }>(BASE + "/portal/logout", {}),
  /** The owner asks for a new activation now: the only way, besides signing in, to skip the wait. */
  retry: () => api.post<{ status: string }>(BASE + "/portal/retry", {}, { timeoutMs: 30_000 }),
  /** The browser downloads the zip from the local engine; the session token travels in the address like the other local downloads. */
  downloadUrl: () => BASE + "/addon.zip?token=" + encodeURIComponent(getToken() ?? ""),
};

const KNOWN_ERRORS = ["invalid_credentials", "portal_unreachable", "rate_limited", "bad_request"];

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

/** 299 -> "4:59". */
export function clock(seconds: number): string {
  const left = Math.max(0, Math.floor(seconds));
  return Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
}

/** The code in two groups of four so it is easy to read aloud and to type: "ABCD EFGH". */
function spaced(code: string): string {
  return code.length === 8 ? code.slice(0, 4) + " " + code.slice(4) : code;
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
  return status.addon.connected ? t("nt8.addon.connected", { version: status.addon.version ?? "?" }) : t("nt8.addon.off");
}

/** SiomTrading Futures (via NinjaTrader 8): download of the Hokma AddOn, sign-in with the portal account, pairing and the state of the link. */
export function Nt8Card() {
  const { t, locale } = useI18n();
  const formId = useId();
  const [status, setStatus] = useState<Nt8Status | null>(null);
  const [pair, setPair] = useState<Nt8Pair | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [seenAt, setSeenAt] = useState(() => Date.now());
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);

  const load = useCallback(() => {
    if (typeof document !== "undefined" && document.visibilityState === "hidden") return; // nobody is looking: no need to ask
    nt8Api.status().then((value) => alive.current && setStatus(value), () => undefined);
    nt8Api.pair().then(
      (value) => {
        if (!alive.current) return;
        setPair(value);
        setSeenAt(Date.now());
        setNow(Date.now());
      },
      () => undefined,
    );
  }, []);

  const pairing = pair !== null && (pair.state === "waiting_addon" || pair.state === "confirm" || pair.state === "waiting_proof");
  const delay = pairing ? FAST_MS : SLOW_MS;
  useEffect(() => {
    alive.current = true;
    load();
    const timer = window.setInterval(load, delay);
    return () => {
      alive.current = false;
      window.clearInterval(timer);
    };
  }, [load, delay]);

  // The countdown ticks on its own between two answers of the engine.
  useEffect(() => {
    if (!pairing) return undefined;
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(tick);
  }, [pairing]);

  const signedIn = status !== null && status.membership !== "no_session";
  const filled = email.trim() !== "" && password !== "";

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

  const failed = !pairing && pair?.state === "failed" && pair.reason !== "cancelled";
  const paired = !pairing && !failed && (status?.paired === true || pair?.state === "paired");
  const refused = pair?.state === "waiting_addon" && pair.reason === "peer_refused" ? pair.hint : null;
  const linked = status?.membership === "active" && status.addon.connected && status.paired;
  const secondsLeft = pair && pair.expires_in !== null ? Math.max(0, pair.expires_in - (now - seenAt) / 1000) : 0;
  const failedText = pair?.reason === "peer_refused" ? t("nt8.pair.peer_refused") : pair?.reason === "store_failed" ? t("nt8.pair.store_failed") : t("nt8.pair.failed");
  const pairingText = paired ? t("nt8.pairing.paired") : pairing ? t("nt8.pairing.under_way") : t("nt8.pairing.unpaired");

  return (
    <article className="pane conn-card" aria-label={t("nt8.title")} data-testid="nt8-card" data-nt8={linked ? "linked" : "off"}>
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
      <p className="p">{t("nt8.help")}</p>
      {status !== null && status.os !== "windows" ? (
        <p className="p" data-testid="nt8-platform">
          {t("nt8.platform")}
        </p>
      ) : null}

      <div className="conn-actions">
        <a className="btn pri sm" href={nt8Api.downloadUrl()} download="Hokma-NT8-AddOn.zip" data-testid="nt8-download">
          {t("nt8.download")}
        </a>
      </div>

      {signedIn ? (
        <div className="conn-actions">
          {status.membership === "no_membership" || status.membership === "expired" ? (
            <Button size="sm" variant="primary" disabled={busy} onClick={() => void act(nt8Api.retry)} data-testid="nt8-retry">
              {t("nt8.retry")}
            </Button>
          ) : null}
          <Button size="sm" variant="danger" disabled={busy} onClick={() => void act(nt8Api.logout)} data-testid="nt8-logout">
            {t("nt8.logout")}
          </Button>
        </div>
      ) : (
        <>
          <form id={formId} className="conn-key" onSubmit={signIn} aria-label={t("nt8.login")}>
            <div className="conn-fields">
              <Field label={t("nt8.field.email")}>
                {(control) => (
                  <Input {...control} type="email" autoComplete="off" spellCheck={false} data-field="email" disabled={busy} value={email} onChange={(event) => setEmail(event.target.value)} />
                )}
              </Field>
              <Field label={t("nt8.field.password")}>
                {(control) => (
                  <Input {...control} type="password" autoComplete="off" spellCheck={false} data-field="password" disabled={busy} value={password} onChange={(event) => setPassword(event.target.value)} />
                )}
              </Field>
            </div>
          </form>
          <div className="conn-actions">
            <Button type="submit" form={formId} size="sm" variant="primary" disabled={!filled || busy} data-testid="nt8-login">
              {busy ? t("nt8.logging") : t("nt8.login")}
            </Button>
          </div>
        </>
      )}

      <section className="nt8-pair" aria-label={t("nt8.pair")} data-testid="nt8-pair" data-pair={paired ? "paired" : (pair?.state ?? "idle")}>
        {paired ? (
          <p className="nt8-paired" data-testid="nt8-paired">
            {t("nt8.pairing.paired")}
          </p>
        ) : null}
        {pairing && pair?.code && pair.state !== "confirm" ? (
          <>
            <div className="nt8-code" data-testid="nt8-code" aria-label={t("nt8.code.label")}>
              {spaced(pair.code)}
            </div>
            <p className="nt8-countdown" data-testid="nt8-countdown">
              {t("nt8.code.expires", { time: clock(secondsLeft) })}
            </p>
            <p className="p" data-testid="nt8-instruction">
              {t("nt8.code.instruction")}
            </p>
            {refused ? (
              <p className="conn-error" role="alert" data-testid="nt8-refused">
                {refused}
              </p>
            ) : null}
          </>
        ) : null}
        {pair?.state === "confirm" ? (
          <div className="nt8-confirm" data-testid="nt8-confirm">
            <p className="p">{t("nt8.confirm.text", { fingerprint: pair.fingerprint ?? "" })}</p>
            <div className="conn-actions">
              <Button size="sm" variant="primary" disabled={busy} onClick={() => void act(() => nt8Api.pairConfirm(pair.fingerprint ?? ""))} data-testid="nt8-confirm-yes">
                {t("nt8.confirm.yes")}
              </Button>
              <Button size="sm" variant="danger" disabled={busy} onClick={() => void act(() => nt8Api.pairReject(pair.fingerprint ?? ""))} data-testid="nt8-confirm-no">
                {t("nt8.confirm.no")}
              </Button>
            </div>
          </div>
        ) : null}
        {failed ? (
          <p className="conn-error" role="alert" data-testid="nt8-pair-failed">
            {failedText}
          </p>
        ) : null}
        {!paired ? (
          <div className="conn-actions">
            {pairing ? (
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => void act(nt8Api.pairStart)} data-testid="nt8-pair-new">
                {t("nt8.pair.new")}
              </Button>
            ) : (
              <Button size="sm" variant="primary" disabled={busy} onClick={() => void act(nt8Api.pairStart)} data-testid="nt8-pair-start">
                {failed ? t("nt8.pair.new") : t("nt8.pair")}
              </Button>
            )}
          </div>
        ) : null}
      </section>

      <dl className="nt8-status" data-testid="nt8-status">
        <dt>{t("nt8.line.activation")}</dt>
        <dd data-testid="nt8-activation" data-value={status?.membership ?? ""}>
          {activationText(status, t, locale)}
        </dd>
        <dt>{t("nt8.line.pairing")}</dt>
        <dd data-testid="nt8-pairing">{pairingText}</dd>
        <dt>{t("nt8.line.addon")}</dt>
        <dd data-testid="nt8-addon">{addonText(status, t)}</dd>
        <dt>{t("nt8.line.accounts")}</dt>
        <dd data-testid="nt8-accounts">{status?.accounts ?? 0}</dd>
        <dt>{t("nt8.line.lastData")}</dt>
        <dd data-testid="nt8-last-data">{ageText(status?.last_data_age_s ?? null, t)}</dd>
      </dl>

      {error ? (
        <p className="conn-error" role="alert" data-testid="nt8-error">
          {error}
        </p>
      ) : null}
    </article>
  );
}
