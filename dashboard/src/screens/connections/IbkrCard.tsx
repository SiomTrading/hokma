import { useCallback, useEffect, useRef, useState } from "react";
import { Button, Dot, Modal, Pill } from "@/design";
import { useI18n } from "@/i18n";
import { connectionErrorText, ibkrApi, isStoreUnavailable } from "./api";
import type { IbkrGateway, IbkrMode } from "./types";

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** While a step waits for something the owner does outside Hokma (the installer, the sign-in), the card asks the local engine this often. */
export const GATEWAY_POLL_MS = 3000;

/** The last digits of a mask such as ••••1234, or "" when there is no mask. */
export function last4(mask: string | null | undefined): string {
  return mask ? mask.replace(/^[^0-9A-Za-z]+/, "") : "";
}

export function modeLabel(t: Translate, mode: string | null | undefined): string {
  if (mode === "paper") return t("connections.ibkr.mode.paper");
  if (mode === "live") return t("connections.ibkr.mode.live");
  return mode ?? "";
}

/** The sentence for each state of IB Gateway. Never has the username or the full account: only the mask the engine sends. */
export function gatewayText(gateway: IbkrGateway, t: Translate): string {
  const tail = last4(gateway.account_mask);
  const mode = modeLabel(t, gateway.mode);
  switch (gateway.status) {
    case "not_installed":
      return t("connections.ibkr.gateway.notInstalled");
    case "closed":
      return t("connections.ibkr.gateway.closed");
    case "api_off":
      return t("connections.ibkr.gateway.apiOff", { port: gateway.port });
    case "read_only":
      return t("connections.ibkr.gateway.readOnly");
    case "wrong_mode":
      return t("connections.ibkr.gateway.wrongMode", { other: modeLabel(t, gateway.other_mode), mode });
    case "wrong_account":
      return tail ? t("connections.ibkr.gateway.wrongAccount", { last4: tail }) : t("connections.ibkr.gateway.wrongAccountAny");
    default:
      return tail ? t("connections.ibkr.connected", { mode, last4: tail }) : t("connections.ibkr.connectedNoAccount", { mode });
  }
}

interface HookOptions {
  /** False: nothing is asked (the row of a provider that is not IB Gateway). */
  enabled?: boolean;
  /** True: asks again every `pollMs` while the window is visible. */
  watch?: boolean;
  pollMs?: number;
}

/** The state of IB Gateway from the local engine. One read on mount, one on `refresh()`, and a slow one while `watch` is on. */
export function useIbkrGateway({ enabled = true, watch = false, pollMs = GATEWAY_POLL_MS }: HookOptions = {}) {
  const [gateway, setGateway] = useState<IbkrGateway | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);

  const refresh = useCallback(async (): Promise<IbkrGateway | null> => {
    try {
      const value = await ibkrApi.gateway();
      if (alive.current) {
        setGateway(value);
        setError(null);
      }
      return value;
    } catch (cause) {
      if (alive.current) setError(connectionErrorText(cause));
      return null;
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    if (!enabled) return () => { alive.current = false; };
    void refresh();
    const timer = watch
      ? window.setInterval(() => {
          if (typeof document !== "undefined" && document.visibilityState === "hidden") return; // nobody is looking
          void refresh();
        }, pollMs)
      : null;
    return () => {
      alive.current = false;
      if (timer !== null) window.clearInterval(timer);
    };
  }, [enabled, watch, pollMs, refresh]);

  return { gateway, error, refresh };
}

interface CardProps {
  /** What the engine said last, or null while the first answer is coming. */
  gateway: IbkrGateway | null;
  /** The error of reading the state, already in words. */
  readError?: string | null;
  /** "install": the card of step 1. "open": the card of step 4 and of the check. */
  part?: "install" | "open";
  /** Asks the engine again (after the installer or IB Gateway was started from here). */
  onRefresh: () => void;
  onStoreMissing?: () => void;
}

/** IB Gateway on this computer: its state in one sentence and the one button that fits (Install IB Gateway, or Open IB Gateway). */
export function IbkrCard({ gateway, readError = null, part = "open", onRefresh, onStoreMissing }: CardProps) {
  const { t } = useI18n();
  const [busy, setBusy] = useState<"install" | "open" | null>(null);
  const [installing, setInstalling] = useState(false);
  const [followUp, setFollowUp] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fail = (cause: unknown) => {
    if (isStoreUnavailable(cause)) onStoreMissing?.();
    setError(connectionErrorText(cause));
  };

  const install = async () => {
    if (busy) return;
    setBusy("install");
    setInstalling(true);
    setFollowUp(false);
    setError(null);
    try {
      await ibkrApi.install();
      setFollowUp(true); // the window of the installer is open now
    } catch (cause) {
      fail(cause);
    } finally {
      setInstalling(false);
      setBusy(null);
      onRefresh();
    }
  };

  const open = async () => {
    if (busy) return;
    setBusy("open");
    setError(null);
    try {
      await ibkrApi.open();
    } catch (cause) {
      fail(cause);
    } finally {
      setBusy(null);
      onRefresh();
    }
  };

  const ready = gateway?.status === "ready";
  const missing = gateway?.status === "not_installed";
  const installPart = part === "install";
  const text = gateway ? (installPart && !missing ? t("connections.ibkr.installed") : gatewayText(gateway, t)) : null;

  return (
    <section className="conn-key" aria-label={t("connections.ibkr.title")} data-testid="ibkr-card" data-gateway={gateway?.status ?? "loading"}>
      <div className="conn-line">
        <span className="h2">{t("connections.ibkr.title")}</span>
        {gateway && !installPart ? (
          <Pill tone={ready ? "ok" : "default"} data-testid="ibkr-gateway-state">
            <Dot live={ready} />
            {ready ? t("connections.state.connected") : t("connections.state.notConnected")}
          </Pill>
        ) : null}
      </div>
      {text ? (
        <p className="p" role="status" data-testid="ibkr-gateway-text">
          {text}
        </p>
      ) : null}
      {installing ? (
        <p className="p" role="status" data-testid="ibkr-installing">
          {t("connections.ibkr.installing")}
        </p>
      ) : null}
      {followUp && missing ? (
        <p className="p" role="status" data-testid="ibkr-follow">
          {t("connections.ibkr.follow")}
        </p>
      ) : null}
      {gateway && !missing && !installPart ? (
        <p className="p" data-testid="ibkr-openhelp">
          {t("connections.ibkr.openHelp")}
        </p>
      ) : null}
      {error || readError ? (
        <p className="conn-error" role="alert" data-testid="ibkr-card-error">
          {error ?? readError}
        </p>
      ) : null}
      {gateway && (missing || !installPart) ? (
        <div className="conn-actions">
          {missing ? (
            <Button variant="primary" disabled={busy !== null} onClick={() => void install()}>
              {t("connections.ibkr.install")}
            </Button>
          ) : (
            <Button variant={ready ? undefined : "primary"} disabled={busy !== null} onClick={() => void open()}>
              {t("connections.ibkr.open")}
            </Button>
          )}
        </div>
      ) : null}
    </section>
  );
}

interface ConfirmProps {
  /** The mask of the saved account, so the owner sees which account will get real orders. */
  mask: string | null;
  busy: boolean;
  error: string | null;
  onConfirm: () => void;
  onCancel: () => void;
}

/** "Switch to Live": says what Live does and asks first. The orders switch stays as it is (on by default). */
export function IbkrLiveConfirm({ mask, busy, error, onConfirm, onCancel }: ConfirmProps) {
  const { t } = useI18n();
  const tail = last4(mask);
  return (
    <Modal label={t("connections.ibkr.switchLive")} role="alertdialog" onClose={onCancel} className="conn-confirm">
      <div className="conn-dialog-body">
        <p className="p" data-testid="ibkr-live-confirm">
          {tail ? t("connections.ibkr.liveConfirm", { last4: tail }) : t("connections.ibkr.liveConfirmAny")}
        </p>
        {error ? (
          <p className="conn-error" role="alert" data-testid="ibkr-live-error">
            {error}
          </p>
        ) : null}
        <div className="conn-actions conn-end">
          <Button onClick={onCancel} disabled={busy}>
            {t("connections.row.cancel")}
          </Button>
          <Button variant="danger" onClick={onConfirm} disabled={busy}>
            {t("connections.ibkr.switchLive")}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

/** Changes the mode. Live needs `confirm: true`; the engine does not touch the orders switch. */
export async function applyMode(mode: IbkrMode): Promise<IbkrMode> {
  const answer = await ibkrApi.setMode(mode, mode === "live" ? true : undefined);
  return answer.mode;
}
