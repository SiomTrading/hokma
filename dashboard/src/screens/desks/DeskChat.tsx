import { useCallback, useEffect, useLayoutEffect, useReducer, useRef, useState, useSyncExternalStore } from "react";
import { EmptyState, ErrorState, Input, Loading, Pane, Pill } from "@/design";
import { useI18n } from "@/i18n";
import { followConversation } from "@/shell/panelState";
import { useShell } from "@/shell/useShell";
import { OpusConfirm } from "../agents/OpusConfirm";
import { errorText } from "../chat/chatApi";
import { Composer } from "../chat/Composer";
import type { ComposerHandle } from "../chat/Composer";
import { liveCounts } from "../chat/activity";
import { getHub } from "../chat/hub";
import { useActivity } from "../chat/useActivity";
import type { HubClient } from "../chat/hub";
import { MessageItem } from "../chat/Messages";
import { WorkingLine } from "../chat/WorkingLine";
import { initialState, reducer } from "../chat/state";
import type { AttachmentChip, Item } from "../chat/state";
import type { ModelId, ServerEvent } from "../chat/types";
import "../chat/chat.css";
import { deskAgentsApi, errorCode } from "./agentsApi";
import { failText } from "./configApi";
import { BUDGET_EXHAUSTED, deskChatApi } from "./deskChatApi";
import type { DeskConversation } from "./deskChatApi";
import { NewSessionConfirm } from "./NewSessionConfirm";
import { refreshDesks } from "./store";
import type { DeskSummary } from "./types";

type Load = { state: "loading" } | { state: "error"; message: string } | { state: "blocked" } | { state: "ready"; conversation: DeskConversation };

function useHubStatus() {
  const hub = getHub();
  return useSyncExternalStore(
    (listener) => hub.onStatus(listener),
    () => hub.status,
  );
}

/** The line that names the report ("About analysis 12 of AAPL:") that the Analysis panel puts before every question; the screen shows only what the owner typed. */
const ANALYSIS_ABOUT = /^(?:Sobre el an\u00e1lisis|About analysis) \S+ (?:de|of) [^\n]*:\n/;
/** The line that names the strategy and the run that the Optimizador puts before every question: "Sobre Cruce VWAP v3 (u_str012_v3 v1), corrida 418:" (1.5.0) or, in the chats that were saved before, "Sobre u_str012 v3, corrida 418:". */
const BACKTEST_ABOUT = /^(?:Sobre|About) (?:\S+ v\d+(?:, [^\n]*)?|[^\n]*\([^()\n]* v\d+\)[^\n]*):\n/;
/** The line that names the strategy that is selected in the module Estrategias ("Sobre: Cruce VWAP v2 (bank_id 5)"). */
const STRATEGY_ABOUT = /^(?:Sobre|About): [^\n]*\(bank_id \d+\)\n/;

function aboutLine(text: string): string {
  return text.replace(ANALYSIS_ABOUT, "").replace(BACKTEST_ABOUT, "").replace(STRATEGY_ABOUT, "");
}

function withoutAbout(item: Item): Item {
  return item.kind === "user" ? { ...item, text: aboutLine(item.text) } : item;
}

/** Share of the weekly token budget of the desk already used, 0 to 100; null when the desk has no cap. */
function budgetPct(desk: DeskSummary): number | null {
  if (!desk.token_budget || desk.token_budget <= 0) return null;
  return Math.min(100, Math.round((desk.tokens_week / desk.token_budget) * 100));
}

/**
 * The conversation of the desk chief, in the narrow right column of the Terminal. It asks the server for the desk's
 * conversation and from there it is the same chat as the global one: same socket, same messages, same box. The model
 * selector shows and changes the model of the chief in this desk, never the global default.
 *
 * Without a `desk` it is the chat of another screen (Backtest, SPEC-064): `open` brings its conversation, `label` names it for the side panel, there is no token budget
 * to show and the model selector changes the model of that conversation. `onHide` adds the button that closes the panel.
 */
/** Texts of a chat that is not the chat of a desk and does not talk to the desk chief (the module Estrategias): the title of its tab, what it says when it is empty and its box. */
export interface ChatWords {
  title: string;
  emptyTitle: string;
  emptyText: string;
  placeholder: string;
  input: string;
}

/**
 * SPEC-049 (the Backtest screen): `pinned` is a message of the creator that the screen puts at the end of the chat while it has something to ask (it is not saved in the conversation),
 * and `intercept` lets the screen take a message of the owner that answers it: it returns true when it handled the text, and then nothing is sent to the creator.
 */
export interface ChatHooks {
  pinned?: string;
  intercept?: (text: string) => boolean;
}

export function DeskChat({ desk, about, open, label, onHide, words, pinned, intercept }: { desk?: DeskSummary; about?: string; open?: () => Promise<DeskConversation>; label?: string; onHide?: () => void; words?: ChatWords } & ChatHooks) {
  const { t } = useI18n();
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const deskId = desk?.id;

  const read = useCallback(() => {
    setLoad({ state: "loading" });
    (open ? open() : deskChatApi.conversation(deskId as number)).then(
      (conversation) => setLoad({ state: "ready", conversation }),
      (cause) => setLoad(errorCode(cause) === BUDGET_EXHAUSTED ? { state: "blocked" } : { state: "error", message: failText(cause, t("desks.chat.error")) }),
    );
  }, [deskId, open, t]);

  useEffect(read, [read]);

  return (
    <Pane className="dterm-chat" aria-label={words?.title ?? t("desks.terminal.chat")}>
      {load.state === "ready" ? (
        <DeskChatBody key={load.conversation.id} desk={desk} label={label} conversation={load.conversation} about={about} onHide={onHide} words={words} pinned={pinned} intercept={intercept} onNewSession={(conversation) => setLoad({ state: "ready", conversation })} />
      ) : (
        <>
          <div className="dterm-ph">
            <span className="dterm-tab on">{words?.title ?? t("desks.terminal.chat")}</span>
            {onHide ? <HideButton onHide={onHide} /> : null}
          </div>
          <div className="dterm-chat-body">
            {load.state === "loading" ? <Loading label={t("desks.chat.loading")} /> : null}
            {load.state === "error" ? <ErrorState message={load.message} onRetry={read} /> : null}
            {load.state === "blocked" ? <EmptyState icon="chat" title={t("desks.chat.budget.exhausted.title")} description={t("desks.chat.budget.exhausted")} /> : null}
          </div>
        </>
      )}
    </Pane>
  );
}

/** Closes the side panel of a screen that is not a desk; it comes back from the tab at the edge. */
function HideButton({ onHide }: { onHide: () => void }) {
  const { t } = useI18n();
  return (
    <button type="button" className="dterm-hide" aria-label={t("desks.chat.hide")} title={t("desks.chat.hide")} onClick={onHide}>
      x
    </button>
  );
}

function DeskChatBody({ desk, label, conversation, about, onHide, words, pinned, intercept, onNewSession }: { desk?: DeskSummary; label?: string; conversation: DeskConversation; about?: string; onHide?: () => void; words?: ChatWords; onNewSession?: (conversation: DeskConversation) => void } & ChatHooks) {
  const { t } = useI18n();
  const shell = useShell();
  const hub = getHub();
  const status = useHubStatus();
  const [state, dispatch] = useReducer(reducer, conversation, (conv) => ({ ...initialState(conv.id), model: conv.model }));
  const hasDesk = desk !== undefined;
  const agentsBusy = liveCounts(useActivity(state.id)).agents > 0;
  const [confirmOpus, setConfirmOpus] = useState(false);
  const [refused, setRefused] = useState(false);
  const [confirmNew, setConfirmNew] = useState(false);
  const [starting, setStarting] = useState(false);
  const composer = useRef<ComposerHandle>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const openedFor = useRef<string | number | null>(null);
  const stateRef = useRef(state);
  stateRef.current = state;
  const tRef = useRef(t);
  tRef.current = t;

  const client = useRef<HubClient | null>(null);
  if (client.current === null) {
    client.current = { id: conversation.id, ref: null, awaiting: false, onEvent: () => undefined, onOpen: () => undefined, claim: () => undefined };
  }

  const handleEvent = useCallback((event: ServerEvent) => {
    if (event.type === "error" && event.code === BUDGET_EXHAUSTED) {
      // The server refuses to start the turn: the screen says why, in its own words.
      setRefused(true);
      dispatch({ type: "event", event: { ...event, message: "" }, errorText: () => tRef.current("desks.chat.budget.exhausted") });
      if (hasDesk) void refreshDesks();
      return;
    }
    dispatch({ type: "event", event, errorText });
    // A finished turn changes the tokens of the desk: the meter and the sidebar read them again.
    if (event.type === "done" && hasDesk) void refreshDesks();
  }, [hasDesk]);

  useEffect(() => {
    const self = client.current!;
    self.onEvent = handleEvent;
    self.onOpen = () => {
      if (self.id) hub.send({ type: "open", conversation_id: self.id });
    };
    self.claim = () => undefined;
    return hub.register(self);
  }, [hub, handleEvent]);

  // The side panel follows the desk chat while it is the one in use: when it opens and every time it takes the focus.
  const name = desk?.name ?? label ?? "";
  const follow = useCallback(() => followConversation({ conversationId: conversation.id, source: "desk", label: name }), [conversation.id, name]);
  useEffect(follow, [follow]);

  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 160;
    const last = state.items[state.items.length - 1];
    // Opening a conversation lands on the last message: the first render with the loaded messages forces the bottom.
    const opening = !state.loading && state.items.length > 0 && openedFor.current !== conversation.id;
    if (opening) openedFor.current = conversation.id;
    if (opening || nearBottom || last?.kind === "user") el.scrollTop = el.scrollHeight;
  }, [state.items, state.loading, pinned]);

  // Once the budget is raised or the week turns, the box opens again.
  useEffect(() => {
    if (desk?.budget_state !== "exhausted") setRefused(false);
  }, [desk?.budget_state]);

  const send = (text: string, attachments: AttachmentChip[]): boolean => {
    // The screen can take the message as its own (an answer to the questions of the creator): it shows in the chat and no turn starts.
    if (intercept && attachments.length === 0 && intercept(text)) {
      dispatch({ type: "local_user", text });
      return true;
    }
    // `about` is the line that tells the chief which report the question is about (the Analysis panel): the chief reads it with desk_analysis_get.
    const message = { type: "send", conversation_id: conversation.id, text: about ? `${about}\n${text}` : text, attachments: attachments.map((chip) => chip.id) };
    if (!hub.send(message)) {
      shell.toast({ tone: "warn", text: t("chat.composer.notConnected") });
      return false;
    }
    dispatch({ type: "local_send", text, attachments });
    return true;
  };

  const stop = () => {
    dispatch({ type: "local_stop" });
    hub.send({ type: "stop", conversation_id: conversation.id });
  };

  const answerPermission = (requestId: string, decision: "allow" | "deny") => {
    dispatch({ type: "permission_sending", requestId });
    hub.send({ type: "permission_response", conversation_id: conversation.id, request_id: requestId, decision });
  };

  // The model belongs to the chief in this desk: it is saved there, not in Settings and not for the other desks.
  const pickModel = (model: ModelId) => {
    if (!desk) {
      // A chat that is not a desk's: the model belongs to the conversation, as in the general chat.
      dispatch({ type: "local_model", model });
      hub.send({ type: "command", conversation_id: conversation.id, name: "model", arg: model });
      return;
    }
    if (!conversation.agent) return;
    deskAgentsApi.update(desk.id, conversation.agent, { model }).then(
      () => dispatch({ type: "local_model", model }),
      (cause) => shell.toast({ tone: "bad", text: failText(cause, t("desks.chat.modelFailed")) }),
    );
  };
  const requestModel = (model: ModelId) => {
    if (model === "opus" && stateRef.current.model !== "opus") setConfirmOpus(true);
    else pickModel(model);
  };

  // SPEC-045: only the chat of a desk has it. The old conversation is archived by the server; the new one mounts clean through key={conversation.id}.
  const startNewSession = () => {
    if (!desk || !onNewSession) return;
    setConfirmNew(false);
    setStarting(true);
    deskChatApi.newConversation(desk.id).then(
      (next) => onNewSession(next),
      (cause) => {
        setStarting(false);
        shell.toast({ tone: "bad", text: failText(cause, t("desks.chat.newSession.failed")) });
      },
    );
  };

  const exhausted = desk?.budget_state === "exhausted" || refused;
  const pct = desk ? budgetPct(desk) : null;

  return (
    <div className="dterm-chat-host" onFocusCapture={follow} onPointerDownCapture={follow} style={{ display: "contents" }}>
      <div className="dterm-ph">
        <span className="dterm-tab on">{words?.title ?? t("desks.terminal.chat")}</span>
        <span className="dterm-ph-end">
          {status !== "open" ? (
            <Pill tone="warn" role="status">
              {t("chat.reconnecting")}
            </Pill>
          ) : (
            <Pill>{t(`chat.model.${state.model}`)}</Pill>
          )}
          {hasDesk ? (
            <button type="button" className="dterm-newsession" disabled={starting} title={t("desks.chat.newSession.hint")} aria-label={t("desks.chat.newSession")} onClick={() => setConfirmNew(true)}>
              {t("desks.chat.newSession")}
            </button>
          ) : null}
          {onHide ? <HideButton onHide={onHide} /> : null}
        </span>
      </div>

      <div ref={scroller} className="chat-scroll dterm-chat-scroll" role="log" aria-live="polite" aria-label={t("chat.messages")}>
        {state.loading ? <Loading label={t("chat.loading")} /> : null}
        {state.loadError ? <ErrorState message={state.loadError} onRetry={() => { dispatch({ type: "reset", id: conversation.id }); client.current!.onOpen(); }} /> : null}
        {!state.loading && !state.loadError && state.items.length === 0 && !pinned ? (
          <EmptyState icon="chat" title={words?.emptyTitle ?? t("desks.chat.empty.title")} description={words?.emptyText ?? t("desks.chat.empty.text")} />
        ) : null}
        {state.items.map((item) => (
          <MessageItem
            key={item.key}
            item={withoutAbout(item)}
            actions={{ projectName: name, canSave: false, onPermission: answerPermission, onSaveMessage: () => undefined, onSaveAttachment: () => undefined }}
          />
        ))}
        {pinned ? <MessageItem item={{ kind: "assistant", key: "pinned-questions", text: pinned, streaming: false, status: "complete" }} actions={{ projectName: name, canSave: false, onPermission: answerPermission, onSaveMessage: () => undefined, onSaveAttachment: () => undefined }} /> : null}
        <WorkingLine conversationId={conversation.id} running={state.running} />
      </div>

      {desk?.budget_state === "warn" && !exhausted ? (
        <div className="dterm-chat-note" role="status">
          <Pill tone="warn">{t("desks.chat.budget.warn", { pct: pct ?? 80 })}</Pill>
        </div>
      ) : null}

      {exhausted ? (
        <div className="dterm-chat-input">
          <p className="hint" role="status">
            {t("desks.chat.budget.exhausted")}
          </p>
          <Input disabled aria-label={t("desks.chat.input")} placeholder={t("desks.chat.placeholder")} />
        </div>
      ) : (
        <Composer
          ref={composer}
          model={state.model}
          running={state.running}
          agentsBusy={agentsBusy}
          stopping={state.stopping}
          options={null}
          modelMenuRequest={0}
          usagePct={pct}
          conversationId={conversation.id}
          onModel={requestModel}
          onSend={send}
          onStop={stop}
          host={{ placeholder: words?.placeholder ?? t("desks.chat.placeholder"), label: words?.input ?? t("desks.chat.input"), tierMenuOnly: true }}
        />
      )}

      {confirmNew ? <NewSessionConfirm onCancel={() => setConfirmNew(false)} onConfirm={startNewSession} /> : null}

      {confirmOpus ? (
        <OpusConfirm
          onCancel={() => setConfirmOpus(false)}
          onConfirm={() => {
            setConfirmOpus(false);
            pickModel("opus");
          }}
        />
      ) : null}
    </div>
  );
}

