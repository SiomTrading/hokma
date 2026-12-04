import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "@/api";
import { Button, Dot, Input, Loading, Pill } from "@/design";
import { useI18n } from "@/i18n";
import { setupApi } from "./api";
import type { ClaudeDto } from "./types";

const INSTALL_MAC = "curl -fsSL https://claude.ai/install.sh | bash";
const INSTALL_WIN = "irm https://claude.ai/install.ps1 | iex";

function safeLink(url: string | null): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

/**
 * The Claude sign-in. `compact` drops the title, the lead text and the status pills (Settings > Engines already shows the
 * status in its own card). `onState` is called whenever a check finds a state other than the last one it reported
 * (`known` is the one the caller already shows), so the caller can refresh its own status. `relogin` is a counter: each
 * increase (and a value above zero on mount) closes Hokma's own Claude session and starts a new sign-in (bug 1281).
 */
export function ClaudeStep({
  pollMs = 3000,
  compact = false,
  known,
  onState,
  relogin = 0,
}: {
  pollMs?: number;
  compact?: boolean;
  known?: ClaudeDto["state"];
  onState?: (state: ClaudeDto["state"]) => void;
  relogin?: number;
}) {
  const { t } = useI18n();
  const [claude, setClaude] = useState<ClaudeDto | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [waiting, setWaiting] = useState(false);
  const [code, setCode] = useState("");
  const [codeSent, setCodeSent] = useState(false);
  const [notClosed, setNotClosed] = useState(false);
  const alive = useRef(true);
  const reported = useRef<ClaudeDto["state"] | undefined>(known);

  const check = useCallback(async (verify = false) => {
    try {
      const next = await setupApi.claude(verify);
      if (!alive.current) return;
      setClaude(next);
      setError(null);
      if (next.state === "connected") setWaiting(false);
      // A refreshed page with the login still running keeps waiting; a login that ended with an error stops waiting.
      else if (next.login.error && !next.login.running) {
        setWaiting(false);
        setCodeSent(false);
      } else if (next.login.running) setWaiting(true);
      if (next.state !== reported.current) {
        reported.current = next.state;
        onState?.(next.state);
      }
    } catch (cause) {
      if (alive.current) setError(cause instanceof ApiError ? cause.message : String(cause));
    }
  }, [onState]);

  useEffect(() => {
    alive.current = true;
    void check();
    return () => {
      alive.current = false;
    };
  }, [check]);

  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => void check(), pollMs);
    return () => clearInterval(timer);
  }, [waiting, pollMs, check]);

  const login = async () => {
    setError(null);
    setCodeSent(false);
    try {
      const info = await setupApi.login();
      setWaiting(true);
      setClaude((prev) => (prev ? { ...prev, login: info } : prev));
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : String(cause));
    }
  };

  // Sign in again: close Hokma's own session and open a new sign-in, whatever state the card showed (bug 1281).
  const signInAgain = useCallback(async () => {
    setError(null);
    setCodeSent(false);
    setNotClosed(false);
    try {
      const info = await setupApi.relogin();
      setWaiting(true);
      setNotClosed(info.closed === false);
      setClaude((prev) => (prev ? { ...prev, login: info } : prev));
      await check();
    } catch (cause) {
      if (alive.current) setError(cause instanceof ApiError ? cause.message : String(cause));
    }
  }, [check]);
  const latestSignIn = useRef(signInAgain);
  latestSignIn.current = signInAgain;
  useEffect(() => {
    if (relogin > 0) void latestSignIn.current();
  }, [relogin]);

  const sendCode = async () => {
    setError(null);
    try {
      await setupApi.sendCode(code.trim());
      setCodeSent(true);
      setCode("");
      setTimeout(() => void check(), 800);
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : String(cause));
    }
  };

  const link = safeLink(claude?.login.url ?? null);

  return (
    <div className="fade" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      {compact ? null : <h2 className="h1">{t("firstrun.claude.title")}</h2>}
      {compact ? null : <p className="p">{t("firstrun.claude.body")}</p>}

      {claude === null && !error ? <Loading inline label={t("firstrun.claude.checking")} /> : null}

      {claude?.state === "connected" && !compact ? (
        <Pill tone="ok" style={{ alignSelf: "flex-start" }} role="status">
          <Dot live />
          {claude.plan ? t("firstrun.claude.connectedPlan", { plan: claude.plan }) : t("firstrun.claude.connected")}
        </Pill>
      ) : null}
      {claude?.state === "connected" && !compact && !waiting ? (
        <Button size="sm" variant="ghost" style={{ alignSelf: "flex-start" }} onClick={() => void signInAgain()}>
          {t("eng.claude.relogin")}
        </Button>
      ) : null}

      {claude?.state === "no_session" ? (
        <>
          {compact ? null : (
            <Pill tone="warn" style={{ alignSelf: "flex-start" }} role="status">
              {t("firstrun.claude.noSession")}
            </Pill>
          )}
          <Button style={{ alignSelf: "flex-start" }} variant="primary" onClick={() => void login()}>
            {t("firstrun.claude.login")}
          </Button>
        </>
      ) : null}

      {waiting && claude !== null && claude.state !== "no_cli" ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {notClosed ? (
            <p className="err" role="status" style={{ font: "500 12px Montserrat, sans-serif", color: "var(--warn)" }}>
              {t("eng.claude.reloginNotClosed")}
            </p>
          ) : null}
          <p className="p">{t("firstrun.claude.loginWaiting")}</p>
          {link ? (
            <a href={link} target="_blank" rel="noopener noreferrer" style={{ color: "var(--acc)", fontSize: 13 }}>
              {t("firstrun.claude.loginLink")}
            </a>
          ) : null}
          <label htmlFor="hk-claude-code" className="lbl">
            {t("firstrun.claude.codeLabel")}
          </label>
          <div style={{ display: "flex", gap: 8 }}>
            <Input id="hk-claude-code" className="mono" autoComplete="off" spellCheck={false} value={code} onChange={(e) => setCode(e.target.value)} />
            <Button size="sm" disabled={!code.trim()} onClick={() => void sendCode()}>
              {t("firstrun.claude.codeSend")}
            </Button>
          </div>
          {codeSent ? <Loading inline label={t("firstrun.claude.checking")} /> : null}
        </div>
      ) : null}

      {claude?.state === "no_cli" ? (
        <>
          {compact ? null : (
            <Pill tone="warn" style={{ alignSelf: "flex-start" }} role="status">
              {t("firstrun.claude.noCli")}
            </Pill>
          )}
          <p className="h2">{t("firstrun.claude.installTitle")}</p>
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <span className="lbl">{t("firstrun.claude.installMac")}</span>
            <code className="mono" style={{ fontSize: 12 }}>{INSTALL_MAC}</code>
            <span className="lbl">{t("firstrun.claude.installWin")}</span>
            <code className="mono" style={{ fontSize: 12 }}>{INSTALL_WIN}</code>
          </div>
        </>
      ) : null}

      {claude !== null && claude.state !== "connected" ? (
        <>
          {compact ? null : (
            <p className="p" style={{ fontSize: 12 }}>
              {t("firstrun.claude.skipWarn")}
            </p>
          )}
          <Button size="sm" style={{ alignSelf: "flex-start" }} onClick={() => void check(true)}>
            {t("firstrun.claude.recheck")}
          </Button>
        </>
      ) : null}

      {!error && claude?.state === "no_session" && claude.login.error ? (
        <p className="err" role="alert" style={{ font: "500 12px Montserrat, sans-serif", color: "var(--bad)" }}>
          {claude.login.error}
        </p>
      ) : null}

      {error ? (
        <p className="err" role="alert" style={{ font: "500 12px Montserrat, sans-serif", color: "var(--bad)" }}>
          {error}
        </p>
      ) : null}
    </div>
  );
}
