import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ErrorState, Loading, Pane } from "@/design";
import { useI18n } from "@/i18n";
import { strategyBankApi } from "@/api/strategyBank";
import type { StrategyTree as TreeData } from "@/api/strategyBank";
import type { ScreenProps } from "@/shell/registry";
import { BacktestScreen } from "../backtest/BacktestScreen";
import { ChatSplitter } from "../desks/ChatSplitter";
import { DeskChat } from "../desks/DeskChat";
import { readConversation } from "../desks/deskChatApi";
import { loadChatHidden, loadChatWidth, saveChatHidden, saveChatWidth } from "../desks/terminalPrefs";
import "../desks/desks.css";
import "./strategies.css";
import { LiveStrategies } from "./LiveStrategies";
import { StrategyTree } from "./StrategyTree";
import { findStrategy, namesOf, optimizerOf, selOfRegistry, versionOf } from "./treeModel";
import type { NodeSel } from "./treeModel";

/** How often the tree asks the server whether the creator saved something (ms). A new version shows up within this time. */
export const TREE_POLL_MS = 5000;

type TabId = "strategies" | "optimizer" | "live";
const TABS: TabId[] = ["strategies", "optimizer", "live"];

interface Loose {
  strategy: string;
  version: number;
}

function looseFrom(params: Record<string, string>): Loose | null {
  const version = Number(params.version);
  return params.strategy && Number.isInteger(version) && version >= 1 ? { strategy: params.strategy, version } : null;
}

/**
 * The module Estrategias (SPEC-033): the tab Estrategias has the tree on the left and one chat of Hokma on the right; the tab Optimizador is the screen Backtest
 * (SPEC-064) opened on the version that is selected in the tree. The selection is one for both tabs.
 */
export function StrategiesScreen({ params, active = true, initialTab }: Partial<ScreenProps> & { initialTab?: TabId }) {
  const { t } = useI18n();
  const [tab, setTab] = useState<TabId>(initialTab ?? "strategies");
  const [tree, setTree] = useState<TreeData | null>(null);
  const [failed, setFailed] = useState(false);
  const [sel, setSel] = useState<NodeSel>(null);
  // A version of the Optimizer that the tree does not have (a strategy of the factory, or a tab saved by an older Hokma): it is shown in the Optimizer and the tree marks nothing.
  const [loose, setLoose] = useState<Loose | null>(() => looseFrom(params ?? {}));
  const [chatWidth, setChatWidth] = useState(() => loadChatWidth("strategies"));
  const [chatHidden, setChatHidden] = useState(() => loadChatHidden("strategies"));
  const alive = useRef(true);

  const read = useCallback(() => {
    strategyBankApi
      .tree()
      .then((next) => {
        if (!alive.current) return;
        setTree(next && Array.isArray(next.folders) && Array.isArray(next.strategies) ? next : { folders: [], strategies: [] });
        setFailed(false);
      })
      .catch(() => alive.current && setFailed(true));
  }, []);

  useEffect(() => {
    alive.current = true;
    read();
    return () => {
      alive.current = false;
    };
  }, [read]);

  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => {
      if (document.visibilityState !== "hidden") read();
    }, TREE_POLL_MS);
    return () => clearInterval(timer);
  }, [active, read]);

  // What the tab saved before the module existed lands on the version it names, when the tree has it.
  useEffect(() => {
    if (!tree || !loose) return;
    const found = selOfRegistry(tree, loose.strategy);
    if (found) {
      setSel(found);
      setLoose(null);
    }
  }, [tree, loose]);

  // A selection that was deleted (here or elsewhere) goes away with it.
  useEffect(() => {
    if (!tree || sel === null) return;
    const gone =
      sel.kind === "folder" ? !tree.folders.some((f) => f.id === sel.id) : sel.kind === "strategy" ? !findStrategy(tree, sel.bankId) : !findStrategy(tree, sel.bankId)?.versions.some((v) => v.version === sel.version);
    if (gone) setSel(null);
  }, [tree, sel]);

  const names = useMemo(() => namesOf(tree), [tree]);
  const opened = loose ?? optimizerOf(tree, sel);

  const select = (next: NodeSel) => {
    setSel(next);
    setLoose(null);
  };
  const fromOptimizer = (next: Loose | null) => {
    const found = next ? selOfRegistry(tree, next.strategy) : null;
    if (found) {
      setSel(found);
      setLoose(null);
    } else {
      setSel(null);
      setLoose(next);
    }
  };

  const on = versionOf(tree, sel);
  const bankId = on?.strategy.bank_id;
  const openChat = useCallback(() => strategyBankApi.conversation(bankId).then((found) => readConversation({ ...found, id: found.conversation_id })), [bankId]);
  const about = on ? t("strategies.chat.about", { name: on.version.display_name, id: on.strategy.bank_id }) : undefined;
  const label = on ? t("strategies.chat.label", { name: on.version.display_name }) : t("strategies.chat.new");

  const words = {
    title: on ? t("strategies.chat.titleOn", { name: on.version.display_name }) : t("strategies.chat.titleNew"),
    emptyTitle: t("strategies.chat.emptyTitle"),
    emptyText: t("strategies.chat.emptyText"),
    placeholder: t("strategies.chat.placeholder"),
    input: t("strategies.chat.input"),
  };
  const resize = (width: number, final: boolean) => {
    setChatWidth(width);
    if (final) saveChatWidth("strategies", width);
  };
  const showChat = (visible: boolean) => {
    setChatHidden(!visible);
    saveChatHidden("strategies", !visible);
  };

  return (
    <Pane as="section" aria-label={t("screen.strategies")} className="strm" data-testid="strategies-screen">
      <div className="strm-tabs" role="tablist" aria-label={t("strategies.tabs")}>
        {TABS.map((id) => (
          <button key={id} type="button" role="tab" id={`strm-tab-${id}`} aria-selected={tab === id} aria-controls={`strm-panel-${id}`} className={tab === id ? "strm-tab on" : "strm-tab"} onClick={() => setTab(id)}>
            {t(`strategies.tab.${id}`)}
          </button>
        ))}
      </div>

      {tab === "strategies" ? (
        <div className={chatHidden ? "strm-layout nochat" : "strm-layout"} role="tabpanel" id="strm-panel-strategies" aria-labelledby="strm-tab-strategies" style={{ "--chat-w": `${chatWidth}px` } as React.CSSProperties}>
          <div className="strm-tree">
            {failed && !tree ? <ErrorState message={t("strategies.error")} onRetry={read} /> : null}
            {!tree && !failed ? <Loading /> : null}
            {tree ? <StrategyTree data={tree} sel={sel} onSelect={select} onChanged={read} /> : null}
          </div>
          {chatHidden ? (
            <button type="button" className="strm-chat-tab" onClick={() => showChat(true)}>
              {t("strategies.chat.show")}
            </button>
          ) : (
            <>
              <ChatSplitter width={chatWidth} onChange={resize} />
              <DeskChat key={bankId ?? "new"} open={openChat} label={label} about={about} onHide={() => showChat(false)} words={words} />
            </>
          )}
        </div>
      ) : tab === "live" ? (
        <div className="strm-live-panel" role="tabpanel" id="strm-panel-live" aria-labelledby="strm-tab-live">
          <LiveStrategies active={active} />
        </div>
      ) : (
        <div className="strm-optimizer" role="tabpanel" id="strm-panel-optimizer" aria-labelledby="strm-tab-optimizer">
          {tree === null && !failed ? <Loading /> : <BacktestScreen tabKey="optimizer" params={{}} active={active} embed={{ selection: opened, names, pickText: t("strategies.optimizer.pick"), onSelect: fromOptimizer }} />}
        </div>
      )}
    </Pane>
  );
}
