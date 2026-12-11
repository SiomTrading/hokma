import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Button, Field, Input, Pill } from "@/design";
import { useI18n } from "@/i18n";
import { codeText, connectionErrorText, connectionsApi, ibkrApi, isStoreUnavailable } from "./api";
import { IbkrCard, IbkrLiveConfirm, applyMode, last4, useIbkrGateway } from "./IbkrCard";
import { GuideFail, ProviderGuide } from "./ProviderGuide";
import type { ConnectionCard, IbkrMode, TestResult } from "./types";

export type IbkrStep = 1 | 2 | 3 | 4 | 5;
type Busy = "save" | "mode" | "test" | null;

/** The data the test waits for. */
const TEST_SYMBOL = "SPY";

interface Props {
  card: ConnectionCard;
  start: IbkrStep;
  /** "Back" of step 1: to the list of providers, or closes the dialog when it did not start there. */
  onBack: () => void;
  onClose: () => void;
  onCard: (card: ConnectionCard) => void;
  onReload: () => void;
  onStoreMissing: () => void;
  /** How often the steps that wait for the installer or the sign-in ask the engine. */
  pollMs?: number;
}

/** The reason of a failed test, in the words of the screen. */
export function testFailText(test: TestResult, t: (key: string, values?: Record<string, string | number>) => string): string {
  const code = (test.error_code ?? "").replace(/^(market|connections)\./, "");
  if (code === "not_entitled") return t("connections.ibkr.noData", { symbol: test.symbol ?? TEST_SYMBOL });
  if (code === "ibkr_competing_session") return t("connections.ibkr.competing");
  // the sentence ends with its own period: a reason that already ends in one does not get a second
  return t("connections.ibkr.test.fail", { reason: codeText(test.error_code, test.message).replace(/\.$/, "") });
}

/** Interactive Brokers in five steps inside the "Add" dialog: IB Gateway, your account, Paper or Live, open IB Gateway, test. No step asks for a console. */
export function IbkrSteps({ card, start, onBack, onClose, onCard, onReload, onStoreMissing, pollMs }: Props) {
  const { t, locale } = useI18n();
  const [step, setStep] = useState<IbkrStep>(start);
  const { gateway, error: readError, refresh } = useIbkrGateway({ watch: step === 1 || step === 4, pollMs });
  const [username, setUsername] = useState("");
  const [account, setAccount] = useState("");
  const [savedMask, setSavedMask] = useState<string | null>(null);
  const [confirmLive, setConfirmLive] = useState(false);
  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<TestResult | null>(null);
  const skipped = useRef(false);

  const mask = savedMask ?? gateway?.account_mask ?? null;
  const filled = username.trim() !== "" && account.trim() !== "";
  const mode: IbkrMode | null = gateway?.mode ?? null;

  // Once IB Gateway is on this computer the card moves by itself from step 1 to step 2 (only once: Back stays where it is).
  useEffect(() => {
    if (step === 1 && gateway && gateway.status !== "not_installed" && !skipped.current) {
      skipped.current = true;
      setStep(2);
    }
  }, [gateway, step]);

  const fail = (cause: unknown) => {
    if (isStoreUnavailable(cause)) onStoreMissing();
    setError(connectionErrorText(cause));
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!filled || busy) return;
    setBusy("save");
    setError(null);
    try {
      const answer = await ibkrApi.login(username.trim(), account.trim());
      setSavedMask(answer.account_mask);
    } catch (cause) {
      fail(cause);
    } finally {
      // the username and the account leave the panel as soon as they are sent, saved or not
      setUsername("");
      setAccount("");
      setBusy(null);
    }
  };

  const chooseMode = async (next: IbkrMode) => {
    if (busy || next === mode) return;
    if (next === "live") {
      setError(null);
      setConfirmLive(true); // Live asks first
      return;
    }
    await switchTo(next);
  };

  const switchTo = async (next: IbkrMode) => {
    setBusy("mode");
    setError(null);
    try {
      await applyMode(next);
      setConfirmLive(false);
      onReload();
      await refresh();
    } catch (cause) {
      fail(cause);
    } finally {
      setBusy(null);
    }
  };

  const runTest = async () => {
    if (busy) return;
    setBusy("test");
    setError(null);
    setResult(null);
    try {
      const test = await connectionsApi.test(card.id);
      if (test.ok && !card.added) {
        const answer = await connectionsApi.add(card.id, {});
        onCard(answer.card);
        onReload();
        setResult(answer.added ? test : answer.test);
      } else {
        setResult(test);
      }
    } catch (cause) {
      fail(cause);
    } finally {
      setBusy(null);
    }
  };

  const price = (value: number) => new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 4 }).format(value);
  const clock = (value: string | null | undefined) => {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? new Intl.DateTimeFormat(locale, { timeStyle: "medium" }).format(date) : null;
  };
  const okText = (test: TestResult) => {
    const symbol = test.symbol ?? TEST_SYMBOL;
    const time = clock(test.at);
    if (typeof test.price === "number" && time) return t("connections.ibkr.test.ok", { symbol, price: price(test.price), time });
    if (typeof test.price === "number") return t("connections.ibkr.test.okPrice", { symbol, price: price(test.price) });
    return t("connections.ibkr.test.okNoPrice", { symbol });
  };

  const failed = result !== null && !result.ok;
  const back = (to: IbkrStep) => () => {
    setError(null);
    setStep(to);
  };

  return (
    <div className="conn-steps" data-testid="ibkr-steps" data-step={step}>
      {step === 1 ? (
        <div className="conn-key">
          <h3 className="h2">{t("connections.ibkr.step1")}</h3>
          <ProviderGuide id={card.id} foldable open />
          <IbkrCard gateway={gateway} readError={readError} part="install" onRefresh={() => void refresh()} onStoreMissing={onStoreMissing} />
          <div className="conn-actions conn-end">
            <Button onClick={onBack}>{t("connections.add.back")}</Button>
            <Button variant="primary" disabled={!gateway || gateway.status === "not_installed"} onClick={() => setStep(2)}>
              {t("connections.ibkr.next")}
            </Button>
          </div>
        </div>
      ) : null}

      {step === 2 ? (
        <form className="conn-key" onSubmit={(event) => void save(event)} aria-label={t("connections.ibkr.step2")}>
          <h3 className="h2">{t("connections.ibkr.step2")}</h3>
          <div className="conn-fields">
            <Field label={t("connections.ibkr.field.username")}>
              {(control) => (
                <Input {...control} type="password" autoComplete="off" spellCheck={false} data-field="username" disabled={busy === "save"} value={username} onChange={(event) => setUsername(event.target.value)} />
              )}
            </Field>
            <Field label={t("connections.ibkr.field.account")}>
              {(control) => (
                <Input {...control} type="password" autoComplete="off" spellCheck={false} data-field="account" disabled={busy === "save"} value={account} onChange={(event) => setAccount(event.target.value)} />
              )}
            </Field>
          </div>
          <p className="p">{t("connections.ibkr.login.help")}</p>
          {mask ? (
            <p className="p mono" role="status" data-testid="ibkr-saved">
              {t("connections.ibkr.saved", { last4: last4(mask) })}
            </p>
          ) : null}
          <div className="conn-actions conn-end">
            <Button onClick={back(1)} disabled={busy !== null}>
              {t("connections.add.back")}
            </Button>
            <Button type="submit" disabled={!filled || busy !== null}>
              {t("connections.ibkr.save")}
            </Button>
            <Button variant="primary" disabled={!mask || busy !== null} onClick={() => setStep(3)}>
              {t("connections.ibkr.next")}
            </Button>
          </div>
        </form>
      ) : null}

      {step === 3 ? (
        <div className="conn-key">
          <h3 className="h2">{t("connections.ibkr.step3")}</h3>
          <div role="radiogroup" aria-label={t("connections.ibkr.step3")} className="conn-key">
            {(["paper", "live"] as const).map((option) => (
              <label key={option} className="p">
                <input type="radio" name="ibkr-mode" value={option} checked={mode === option} disabled={busy !== null || gateway === null} onChange={() => void chooseMode(option)} />{" "}
                {t("connections.ibkr.modeOption." + option)}
              </label>
            ))}
          </div>
          <p className="p">{t("connections.ibkr.modeHelp")}</p>
          <div className="conn-actions conn-end">
            <Button onClick={back(2)} disabled={busy !== null}>
              {t("connections.add.back")}
            </Button>
            <Button variant="primary" disabled={busy !== null || gateway === null} onClick={() => setStep(4)}>
              {t("connections.ibkr.next")}
            </Button>
          </div>
          {confirmLive ? <IbkrLiveConfirm mask={mask} busy={busy === "mode"} error={error} onConfirm={() => void switchTo("live")} onCancel={() => { setConfirmLive(false); setError(null); }} /> : null}
        </div>
      ) : null}

      {step === 4 ? (
        <div className="conn-key">
          <h3 className="h2">{t("connections.ibkr.step4")}</h3>
          <ProviderGuide id={card.id} foldable open={false} />
          <IbkrCard gateway={gateway} readError={readError} part="open" onRefresh={() => void refresh()} onStoreMissing={onStoreMissing} />
          <div className="conn-actions conn-end">
            <Button onClick={back(3)}>{t("connections.add.back")}</Button>
            <Button variant="primary" disabled={gateway?.status !== "ready"} onClick={() => setStep(5)}>
              {t("connections.ibkr.next")}
            </Button>
          </div>
        </div>
      ) : null}

      {step === 5 ? (
        <div className="conn-key" role="status" aria-live="polite">
          <h3 className="h2">{t("connections.ibkr.step5")}</h3>
          {busy === "test" ? (
            <p className="p" data-testid="ibkr-testing">
              {t("connections.ibkr.testing", { symbol: TEST_SYMBOL })}
            </p>
          ) : null}
          {result?.ok ? (
            <>
              <p className="p">
                <Pill tone="ok" data-testid="ibkr-test-state">
                  {okText(result)}
                </Pill>
              </p>
              <p className="p" data-testid="ibkr-added">
                {t("connections.add.added", { name: card.name })}
              </p>
            </>
          ) : null}
          {failed && result ? (
            <p className="conn-error" data-testid="ibkr-test-failed">
              {testFailText(result, t)}
            </p>
          ) : null}
          <div className="conn-actions conn-end">
            <Button onClick={back(4)} disabled={busy !== null}>
              {t("connections.add.back")}
            </Button>
            {result?.ok ? (
              <Button variant="primary" onClick={onClose}>
                {t("connections.add.done")}
              </Button>
            ) : (
              <Button variant="primary" disabled={busy !== null} onClick={() => void runTest()}>
                {t("connections.ibkr.test")}
              </Button>
            )}
          </div>
        </div>
      ) : null}

      {error && !confirmLive ? (
        <div className="conn-failure">
          <p className="conn-error" role="alert" data-testid="ibkr-error">
            {error}
          </p>
          <GuideFail id={card.id} />
        </div>
      ) : null}
      {failed ? <GuideFail id={card.id} /> : null}
    </div>
  );
}
