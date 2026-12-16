import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useApiQuery } from "@/api";
import { Button, EmptyState, ErrorState, Loading, Pane } from "@/design";
import { useI18n } from "@/i18n";
import type { ScreenProps } from "@/shell/registry";
import { ChatSplitter } from "../desks/ChatSplitter";
import { DeskChat } from "../desks/DeskChat";
import { readConversation } from "../desks/deskChatApi";
import { loadChatHidden, loadChatWidth, saveChatHidden, saveChatWidth } from "../desks/terminalPrefs";
import "../desks/desks.css";
import { ChartTab } from "./ChartTab";
import { ConfigPanel, keyOf } from "./ConfigPanel";
import type { Choice } from "./ConfigPanel";
import { LogTab } from "./LogTab";
import { OptimizationTab } from "./OptimizationTab";
import { ReviewsTab } from "./ReviewsTab";
import { SummaryTab } from "./SummaryTab";
import { TradesTab } from "./TradesTab";
import { lineHasNoThresholds } from "./ThresholdsPanel";
import { errorText, hasCode, jobErrorText, paths, useOwnerBlocked, verdictApi } from "./api";
import { parseChatAnswers } from "./chatQuestions";
import { describeParams } from "./format";
import { execute } from "./runFlow";
import type { Phase, Plan } from "./runFlow";
import { CONFIG_WIDTH_DEFAULT, CONFIG_WIDTH_MIN, loadConfigWidth, saveConfigWidth } from "./configPrefs";
import { futuresSourceOf, isFuture, useConfigForm } from "./useConfigForm";
import type { DataRange, DataSource, FeeTable, LineId, LogLine, MonteCarloData, ParamAxis, QuestionState, RunSummary, RunTrades, StrategyRow, ThresholdSet, Verdict, WalkForwardData } from "./types";
import type { CodeRow } from "@/api/strategyCode";
import "./backtest.css";

/** How often the screen asks whether a new evaluation finished (ms). */
export const POLL_MS = 2000;

export interface Selection {
  strategy: string;
  version: number;
}

type TabId = "summary" | "trades" | "chart" | "optimization" | "reviews" | "log";
const TABS: TabId[] = ["summary", "trades", "chart", "optimization", "reviews", "log"];

/** The id that one press of Run gives its run: the log lines of that run carry it, and the screen reads only those. */
const newToken = (): string => `r${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;

function fromParams(params: Record<string, string>): Selection | null {
  const version = Number(params.version);
  return params.strategy && Number.isInteger(version) && version >= 1 ? { strategy: params.strategy, version } : null;
}

function parseKey(value: string): Selection | null {
  const at = value.lastIndexOf("@");
  if (at < 1) return null;
  const version = Number(value.slice(at + 1));
  return Number.isInteger(version) && version >= 1 ? { strategy: value.slice(0, at), version } : null;
}

type Params = Record<string, number | string | boolean>;

/** The results column is the main one: it never gets narrower than this. */
export const MIN_CENTER = 420;
/** The two gaps between the three columns, and the width the closed-chat tab takes. */
const GAPS = 20;
const CHAT_TAB = 40;
/** Under this window width the CSS stacks the three blocks one under the other (see backtest.css). */
const STACKED_BELOW = 1100;

/**
 * What the three columns get out of the room the screen really has (the side bars of Hokma already took theirs). The results column keeps
 * its minimum first: when the three do not fit the setup panel narrows down to its default width, then the chat folds by itself and the panel goes down toward its minimum. Nothing here
 * is saved: with more room the chat and the saved widths come back.
 */
export function fitColumns(room: number | null, config: number, chat: number, chatHidden: boolean): { config: number; chatHidden: boolean; noRoom: boolean } {
  if (room === null) return { config, chatHidden, noRoom: false };
  let hidden = chatHidden;
  let noRoom = false;
  if (!hidden && config + MIN_CENTER + chat + GAPS > room) {
    // First the setup panel gives up width, down to its default; when even that does not leave the results their minimum, the chat folds.
    const left = room - MIN_CENTER - chat - GAPS;
    if (left >= CONFIG_WIDTH_DEFAULT) return { config: left, chatHidden: false, noRoom: false };
    hidden = true;
    noRoom = true;
  }
  const reserve = (hidden ? CHAT_TAB : chat) + GAPS;
  return { config: Math.max(CONFIG_WIDTH_MIN, Math.min(config, room - MIN_CENTER - reserve)), chatHidden: hidden, noRoom };
}

/**
 * The Backtest screen, like the Strategy Analyzer of NinjaTrader (SPEC-064): the setup on the left, the results in tabs in the middle and the chat of Hokma fixed on the right.
 * Run always runs a new backtest and then evaluates it; the old verdict is never evaluated again from here.
 */
export interface Embed {
  /** The version the module Estrategias has open (null: none). The screen then does not keep its own selection. */
  selection: Selection | null;
  /** registry id -> "Name vN": what the selector, the chat and its label call a version. A strategy of the factory has no name here and keeps its own. */
  names: Record<string, string>;
  /** What the empty screen says when nothing is selected. */
  pickText?: string;
  onSelect: (selection: Selection | null) => void;
}

export function BacktestScreen({ params, embed }: Partial<ScreenProps> & { embed?: Embed }) {
  const { t } = useI18n();
  const ownerBlocked = useOwnerBlocked();
  const strategies = useApiQuery<StrategyRow[]>(paths.strategies);
  const generated = useApiQuery<{ rows: CodeRow[] }>(paths.codeGenerated);
  const reviewed = useApiQuery<{ rows: CodeRow[] }>(paths.codeStrategies);
  const feeTables = useApiQuery<FeeTable[]>(paths.feeTables);
  const dataSources = useApiQuery<DataSource[]>(paths.dataSources);
  const [own, setOwn] = useState<Selection | null>(() => fromParams(params ?? {}));
  const sel = embed ? embed.selection : own;
  const setSel = (next: Selection | null) => (embed ? embed.onSelect(next) : setOwn(next));
  const names = embed?.names ?? {};
  const shown = (s: Selection) => names[s.strategy] ?? `${s.strategy} v${s.version}`;
  const [local, setLocal] = useState<Verdict | null>(null);
  const [thresholdsOpen, setThresholdsOpen] = useState(false);
  // SPEC-049: the answers the owner wrote in the chat are being saved and the suggestion recomputed / were just saved.
  const [recomputing, setRecomputing] = useState(false);
  const [answersSaved, setAnswersSaved] = useState(false);
  const [evaluating, setEvaluating] = useState<{ baseId: number | null; jobId: number | null } | null>(null);
  const [phase, setPhase] = useState<Phase | null>(null);
  const [grid, setGrid] = useState<{ done: number; total: number; seconds: number } | null>(null);
  // The grid this screen found already running when it was opened or reloaded (its run id): its POST belongs to a screen that is gone, so this one waits for it to end by asking (task 3435, bug 1310).
  const [attached, setAttached] = useState<string | null>(null);
  const [fresh, setFresh] = useState<{ runId?: number; optId?: number } | null>(null);
  // The log of the run that was just started: its token and the lines read so far. The screen follows this token, never the last thing the server has.
  const [logToken, setLogToken] = useState<string | null>(null);
  const [logLines, setLogLines] = useState<LogLine[]>([]);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [evalError, setEvalError] = useState<string | null>(null);
  const [tab, setTab] = useState<TabId>("summary");
  const [pick, setPick] = useState<{ runId: number | null; params: Params } | null>(null);
  const [chatWidth, setChatWidth] = useState(() => loadChatWidth("backtest"));
  const [chatHidden, setChatHidden] = useState(() => loadChatHidden("backtest"));
  const [configWidth, setConfigWidth] = useState(loadConfigWidth);
  const layoutRef = useRef<HTMLDivElement>(null);
  // The width the three columns share, measured on the screen itself (null while unknown or when the blocks are stacked).
  const [room, setRoom] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = layoutRef.current;
    if (!el) return;
    const measure = () => setRoom(el.clientWidth > 0 && window.innerWidth > STACKED_BELOW ? el.clientWidth : null);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  const fit = fitColumns(room, configWidth, chatWidth, chatHidden);

  const latest = useApiQuery<Verdict>(sel ? paths.latest(sel.strategy, sel.version) : null);
  const verdict = local && sel && local.strategy_id === sel.strategy && local.strategy_version === sel.version ? local : (latest.data ?? null);

  useEffect(() => setLocal(null), [latest.data, sel]);
  useEffect(() => {
    setEvaluating(null);
    setPhase(null);
    setFresh(null);
    setLogToken(null);
    setLogLines([]);
    setProgress(null);
    setEvalError(null);
    setRecomputing(false);
    setAnswersSaved(false);
    setThresholdsOpen(false);
    setPick(null);
    setAttached(null);
  }, [sel]);

  // Opened (or reloaded, or came back from another screen) while a grid of this strategy runs in the engine: build the state again from the server, with its progress, its log and the Cancel button.
  useEffect(() => {
    if (!sel) return;
    let alive = true;
    verdictApi
      .progress(sel.strategy)
      .then((p) => {
        if (!alive || !p.running || !p.run_id) return;
        setAttached(p.run_id);
        setLogToken(p.run_id);
        setGrid({ done: p.done, total: p.total, seconds: p.seconds });
        setPhase((now) => now ?? "optimizing");
        setTab("log");
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sel?.strategy, sel?.version]);

  // While a grid runs the server says how far it is; a grid of years of minutes takes a long time and the owner must see it moving and be able to stop it. When the grid of an attached screen ends,
  // its result (the optimization it saved) is shown here: the screen that started it, and its POST, are gone.
  useEffect(() => {
    if (phase !== "optimizing" || !sel) {
      setGrid(null);
      return;
    }
    const strategy = sel.strategy;
    let alive = true;
    const tick = () =>
      verdictApi
        .progress(strategy, logToken)
        .then((p) => {
          if (!alive) return;
          if (p.running) {
            setGrid({ done: p.done, total: p.total, seconds: p.seconds });
            return;
          }
          setGrid(null);
          if (attached === null) return; // a grid of this screen: its own POST ends the phase
          const end = p.last && p.last.run_id === attached ? p.last : null;
          setAttached(null);
          setPhase(null);
          if (end?.status === "done" && end.optimization_id !== null) {
            setFresh((now) => ({ ...now, optId: end.optimization_id as number }));
            setTab("optimization");
          } else if (end?.status === "failed") {
            setEvalError(end.message || t("verdict.error.generic"));
          }
          strategies.reload();
          latest.reload();
        })
        .catch(() => undefined);
    const timer = setInterval(tick, 2000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, sel, logToken, attached]);

  // The versions that can be run: the ones that have a finished run, then the approved ones that never ran (their backtest is version 1 of their spec).
  const list = strategies.data ?? [];
  const choices = useMemo<Choice[]>(() => {
    const out: Choice[] = list.map((r) => ({ strategy: r.strategy_id, version: r.version, line: r.line }));
    for (const code of [...(generated.data?.rows ?? []), ...(reviewed.data?.rows ?? [])]) {
      if (!out.some((c) => c.strategy === code.registry_id)) out.push({ strategy: code.registry_id, version: 1, line: null });
    }
    return out;
  }, [list, generated.data, reviewed.data]);

  const row = sel ? list.find((r) => r.strategy_id === sel.strategy && r.version === sel.version) : undefined;
  const line: LineId | null = verdict?.line ?? row?.line ?? null;
  const axesQuery = useApiQuery<ParamAxis[]>(sel ? paths.params(sel.strategy) : null);
  const axes = sel === null ? [] : (axesQuery.data ?? (axesQuery.error ? [] : null));
  const form = useConfigForm(sel, row?.config ?? null, axes, dataSources.data?.find((s) => s.default)?.id ?? "", futuresSourceOf(dataSources.data));

  const thresholds = useApiQuery<ThresholdSet>(line ? paths.thresholds(line) : null);
  const noThresholds = line !== null && lineHasNoThresholds(thresholds);

  // The run on screen is the one just made, until its verdict arrives; then the one of the verdict; a version that was never evaluated shows its last run.
  const runId = fresh?.runId ?? verdict?.runs.run ?? row?.run_id ?? null;
  const optId = fresh?.optId ?? verdict?.runs.optimize ?? null;
  const summary = useApiQuery<RunSummary>(runId !== null ? paths.summary(runId) : null);
  const trades = useApiQuery<RunTrades>(runId !== null ? paths.trades(runId) : null);
  const walk = useApiQuery<WalkForwardData>(verdict?.runs.walkforward ? paths.walkforward(verdict.runs.walkforward) : null);
  const carlo = useApiQuery<MonteCarloData>(verdict?.runs.montecarlo ? paths.montecarlo(verdict.runs.montecarlo) : null);

  // The progress the server reports while it evaluates, and the verdict that arrives when it is done.
  const serverProgress = verdict?.evaluating ?? null;
  useEffect(() => {
    if (serverProgress && !evaluating && verdict) setEvaluating({ baseId: verdict.verdict_id, jobId: null });
  }, [serverProgress, evaluating, verdict]);

  useEffect(() => {
    if (!evaluating || !sel) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let jobId = evaluating.jobId;
    const tick = async () => {
      let jobDone = false;
      let fromJob = false;
      if (jobId !== null) {
        try {
          const job = await verdictApi.job(jobId);
          if (!alive) return;
          if (job.state === "failed") {
            // The evaluation failed: say why and stop waiting.
            setEvaluating(null);
            setProgress(null);
            setEvalError(job.error ? `${jobErrorText(job.error, t)}${job.error.message ? ` (${job.error.message})` : ""}` : t("verdict.error.generic"));
            return;
          }
          jobDone = job.state === "done";
          fromJob = true;
          if (!jobDone) setProgress({ done: job.done, total: job.total });
        } catch (cause) {
          if (!alive) return;
          if (hasCode(cause, "no_job")) jobId = null; // the engine restarted: the verdict itself says when it is done
        }
      }
      try {
        const next = await verdictApi.latest(sel.strategy, sel.version);
        if (!alive) return;
        if ((jobDone || next.verdict_id !== evaluating.baseId) && !next.evaluating) {
          setEvaluating(null);
          setProgress(null);
          setTab((now) => (now === "log" ? "summary" : now));      // the run is over: its results, with the log one tab away
          setLocal(next);
          latest.reload();
          strategies.reload();
          return;
        }
        if (!fromJob) setProgress(next.evaluating ?? null);
      } catch {
        /* nothing saved yet or a short failure: ask again */
      }
      if (alive) timer = setTimeout(() => void tick(), POLL_MS);
    };
    timer = setTimeout(() => void tick(), POLL_MS);
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [evaluating, sel]);

  const run = async (plan: Plan | null) => {
    if (!sel || !plan || phase !== null) return;
    setEvalError(null);
    setFresh(null);
    setPick(null);
    const token = newToken();
    setLogToken(token);
    setLogLines([]);
    setTab("log");
    let blown = false;
    try {
      const jobId = await execute({ ...plan, base: { ...plan.base, run_token: token } }, {
        blown: () => {
          blown = true;
        },
        phase: setPhase,
        optimized: (id) => setFresh((now) => ({ ...now, optId: id })),
        ran: (id) => setFresh((now) => ({ ...now, runId: id })),
      });
      setPhase(null);
      if (blown) {
        setEvalError(t("verdict.error.accountBlown"));
        setTab("summary");
        strategies.reload();
        return;
      }
      setEvaluating({ baseId: verdict?.verdict_id ?? null, jobId });
    } catch (cause) {
      setPhase(null);
      if (!hasCode(cause, "cancelled")) setEvalError(errorText(cause, hasCode(cause, "run_failed") ? t("verdict.error.runFailed") : t("verdict.error.generic")));
      strategies.reload();
    }
  };

  const busy = phase !== null || evaluating !== null;
  // The lines of the log of this run: read while it runs, and once more when it ends, so the last line (the result or the cause of the error) is never missed.
  const seen = useRef(0);
  useEffect(() => {
    seen.current = 0;
  }, [logToken]);
  useEffect(() => {
    if (!logToken) return;
    let alive = true;
    const pull = () =>
      verdictApi
        .log(logToken, seen.current)
        .then((found) => {
          if (!alive || found.lines.length === 0) return;
          seen.current = found.last;
          setLogLines((now) => [...now, ...found.lines]);
        })
        .catch(() => undefined);
    void pull();
    if (!busy) return () => void (alive = false);
    const timer = setInterval(() => void pull(), 1200);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [logToken, busy]);
  const dates = useApiQuery<DataRange>(form.source && isFuture(form.state.instrument) ? paths.dataRange(form.source, form.state.instrument) : null);
  // A run counts only when its trades can be read: the line of the state and the tab Resumen must agree on it.
  const hasRun = runId !== null && !trades.error;
  const noRun = runId === null && (latest.error === undefined || hasCode(latest.error, "no_run") || latest.error.status === 404);
  const open = verdict?.open_questions.length ?? 0;
  const shownProgress = progress ?? serverProgress;

  // SPEC-049: the questions the creator cannot answer alone are asked in the chat, as a message of the creator, and the owner answers by writing there.
  const questionStates = useApiQuery<QuestionState[]>(sel && open > 0 ? paths.questions(sel.strategy, sel.version) : null);
  // useApiQuery keeps the last data when the path becomes null: with nothing open there is nothing to ask, whatever the old answer said.
  const asking = useMemo(() => (open > 0 ? (questionStates.data ?? []).filter((q) => q.status === "ask") : []), [open, questionStates.data]);
  const isData = (q: QuestionState) => (q.scope ? q.scope === "data" : sel !== null && q.subject !== `${sel.strategy}@${sel.version}`);
  const askingText =
    asking.length === 0 || ownerBlocked
      ? undefined
      : [
          asking.length === 1 ? t("verdict.questions.chat.intro.one") : t("verdict.questions.chat.intro.many", { n: asking.length }),
          asking.map((q, index) => `${index + 1}. ${t(`verdict.question.${q.key}`)}${isData(q) ? ` (${q.subject})` : ""}`).join("\n"),
          t("verdict.questions.chat.how"),
        ].join("\n\n");
  /** The owner wrote the answers in the chat: same endpoints the old sheet used (answers, then recompute with cause answers). Text that is not an answer goes to the creator as always. */
  const answerFromChat = (text: string): boolean => {
    if (!sel || !verdict || ownerBlocked || recomputing) return false;
    const inputs = parseChatAnswers(text, asking);
    if (inputs === null) return false;
    const target = sel;
    const base = verdict;
    setRecomputing(true);
    setAnswersSaved(false);
    setEvalError(null);
    void (async () => {
      try {
        await verdictApi.answers(target.strategy, target.version, inputs);
        setLocal(await verdictApi.recompute(base.verdict_id, "answers"));
        setAnswersSaved(true);
        questionStates.reload();
      } catch (cause) {
        setEvalError(errorText(cause, t("verdict.error.generic")));
      } finally {
        setRecomputing(false);
      }
    })();
    return true;
  };

  // The chat of the version: the line that tells Hokma which run is open goes before every question.
  const openChat = useCallback(
    () => verdictApi.conversation(sel?.strategy ?? "", sel?.version ?? 0).then((found) => readConversation({ ...found, id: found.conversation_id })),
    [sel?.strategy, sel?.version],
  );
  const about = useMemo(() => {
    if (!sel) return undefined;
    const onTrial = tab === "optimization" && pick !== null;
    const shownRun = onTrial ? (pick.runId ?? runId) : runId;
    return [
      names[sel.strategy] ? t("verdict.chat.aboutNamed", { name: shown(sel), strategy: sel.strategy, version: sel.version }) : t("verdict.chat.about", { strategy: sel.strategy, version: sel.version }),
      shownRun === null ? null : t("verdict.chat.run", { run: shownRun }),
      tab === "optimization" && optId !== null ? t("verdict.chat.opt", { opt: optId }) : null,
      onTrial ? t("verdict.chat.row", { params: describeParams(pick.params, "en") }) : null,
    ]
      .filter(Boolean)
      .join("") + ":";
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sel, tab, pick, runId, optId, t, embed?.names]);

  const resize = (width: number, final: boolean) => {
    setChatWidth(width);
    if (final) saveChatWidth("backtest", width);
  };
  const resizeConfig = (width: number, final: boolean) => {
    setConfigWidth(width);
    if (final) saveConfigWidth(width);
  };
  const showChat = (visible: boolean) => {
    setChatHidden(!visible);
    saveChatHidden("backtest", !visible);
  };

  const suggestion = verdict ? t(`verdict.variant.${verdict.verdict}`) + (open > 0 ? `. ${open === 1 ? t("verdict.questions.open.one") : t("verdict.questions.open.many", { n: open })}` : "") : null;

  return (
    <section className="bt-screen" aria-label={t("verdict.screen.title")}>
      <div ref={layoutRef} className={fit.chatHidden ? "bt-layout nochat" : "bt-layout"} style={{ "--chat-w": `${chatWidth}px`, "--cfg-w": `${fit.config}px` } as React.CSSProperties}>
        <ConfigPanel
          form={form}
          choices={choices}
          names={names}
          selected={sel}
          onSelect={(value) => setSel(parseKey(value))}
          noAxes={axes !== null && axes.length === 0}
          running={busy}
          ownerBlocked={ownerBlocked}
          onExecute={() => void run(form.plan())}
          feeTables={feeTables.data ?? null}
          sources={dataSources.data ?? null}
          range={form.source && isFuture(form.state.instrument) ? (dates.data ?? null) : null}
          width={fit.config}
          max={room === null ? undefined : Math.max(CONFIG_WIDTH_MIN, room - MIN_CENTER - ((fit.chatHidden ? CHAT_TAB : chatWidth) + GAPS))}
          onResize={resizeConfig}
        />

        <div className="bt-center">
          <h1 className="h2 bt-title">{embed ? t("strategies.tab.optimizer") : t("verdict.screen.title")}</h1>

          {ownerBlocked ? (
            <p className="bt-owner-warning" role="status">
              {t("verdict.owner.missing")}
            </p>
          ) : null}

          {busy ? (
            <div className="bt-progress" role="status">
              <span className="p">
                {phase === "optimizing"
                  ? grid && grid.total > 0
                    ? t("verdict.screen.optimizingProgress", { k: grid.done, n: grid.total, m: Math.floor(grid.seconds / 60) })
                    : t("verdict.screen.optimizing")
                  : phase === "running"
                    ? t("verdict.screen.running")
                    : shownProgress && shownProgress.total > 0
                      ? t("verdict.screen.progress", { k: shownProgress.done, n: shownProgress.total })
                      : shownProgress
                        ? t("verdict.screen.preparing")
                        : t("verdict.screen.evaluating")}
              </span>
              {phase === "optimizing" && grid && grid.total > 0 ? <progress max={grid.total} value={grid.done} aria-label={t("verdict.screen.optimizing")} /> : null}
              {phase === "optimizing" && sel ? <Button onClick={() => void verdictApi.cancel(sel.strategy, logToken)}>{t("verdict.screen.cancel")}</Button> : null}
              {phase === null && shownProgress && shownProgress.total > 0 ? <progress max={shownProgress.total} value={shownProgress.done} aria-label={t("verdict.screen.evaluating")} /> : null}
              {phase === null && verdict ? <span className="p">{t("verdict.screen.evaluatingKeep")}</span> : null}
            </div>
          ) : null}

          {evalError ? (
            <p className="err" role="alert">
              {evalError}
            </p>
          ) : null}

          {recomputing ? (
            <p className="p bt-ok" role="status">
              {t("verdict.recomputing")}
            </p>
          ) : null}
          {answersSaved && !recomputing ? (
            <p className="p bt-ok" role="status">
              {t("verdict.questions.saved")}
            </p>
          ) : null}

          {!sel && strategies.loading && !strategies.data ? <Loading /> : null}
          {!sel && strategies.error ? <ErrorState message={strategies.error.message} onRetry={strategies.reload} /> : null}
          {!sel && strategies.data ? <EmptyState icon="backtest" title={choices.length === 0 ? t("verdict.screen.noStrategies") : (embed?.pickText ?? t("verdict.screen.pick"))} /> : null}

          {sel ? (
            <>
              <p className="bt-suggestion" role="status" data-variant={verdict?.verdict ?? "none"} data-line="suggestion">
                <span className="bt-verdict-dot" aria-hidden="true" />
                <span>{suggestion ?? (hasRun ? t("verdict.line.noEval") : t("verdict.line.none"))}</span>
              </p>

              <div className="bt-tabs" role="tablist" aria-label={t("verdict.tab.label")}>
                {TABS.map((id) => (
                  <button key={id} type="button" role="tab" id={`bt-tab-${id}`} aria-selected={tab === id} aria-controls="bt-panel" className={tab === id ? "bt-tab on" : "bt-tab"} onClick={() => setTab(id)}>
                    {t(`verdict.tab.${id}`)}
                  </button>
                ))}
              </div>
              <div className="bt-panel" role="tabpanel" id="bt-panel" aria-labelledby={`bt-tab-${tab}`}>
                {noRun && tab !== "reviews" && tab !== "optimization" && tab !== "log" ? <p className="p bt-empty">{t("verdict.screen.noRun")}</p> : null}
                {tab === "summary" && !noRun ? <SummaryTab summary={summary} trades={trades} runId={runId ?? 0} sources={dataSources.data ?? null} /> : null}
                {tab === "trades" && !noRun ? <TradesTab trades={trades} /> : null}
                {tab === "chart" && !noRun ? <ChartTab trades={trades} /> : null}
                {tab === "optimization" ? (
                  <OptimizationTab
                    optId={optId}
                    ideal={verdict?.ideal ?? { status: "not_found", params: null, plateau_size: null, run_id: null, reason: "no_optimization" }}
                    onPick={setPick}
                    onRunPoint={(point) => void run(form.pointPlan(point))}
                    busy={busy || ownerBlocked}
                  />
                ) : null}
                {tab === "log" ? <LogTab lines={logLines} busy={busy} /> : null}
                {tab === "reviews" ? (
                  <ReviewsTab
                    verdict={verdict}
                    line={line}
                    thresholds={thresholds}
                    noThresholds={noThresholds}
                    ownerBlocked={ownerBlocked}
                    summary={summary}
                    walk={walk}
                    carlo={carlo}
                    thresholdsOpen={thresholdsOpen}
                    onThresholdsOpen={setThresholdsOpen}
                    onVerdict={setLocal}
                  />
                ) : null}
              </div>
            </>
          ) : null}
        </div>

        {fit.chatHidden ? (
          <button type="button" className="bt-chat-tab" disabled={fit.noRoom} title={fit.noRoom ? t("verdict.chat.noRoom") : undefined} onClick={() => showChat(true)}>
            {t("verdict.chat.show")}
          </button>
        ) : (
          <>
            <ChatSplitter width={chatWidth} onChange={resize} />
            {sel ? (
              <DeskChat key={keyOf(sel)} open={openChat} label={t("verdict.chat.label", { name: shown(sel) })} about={about} onHide={() => showChat(false)} pinned={askingText} intercept={answerFromChat} />
            ) : (
              <Pane className="dterm-chat" aria-label={t("desks.terminal.chat")}>
                <EmptyState icon="chat" title={t("verdict.chat.pick")} />
              </Pane>
            )}
          </>
        )}
      </div>
    </section>
  );
}
