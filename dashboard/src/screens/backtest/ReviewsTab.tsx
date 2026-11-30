import type { QueryState } from "@/api";
import { useI18n } from "@/i18n";
import { ChecksBlock } from "./ChecksBlock";
import { Empty } from "./Block";
import { Fold } from "./Fold";
import { MonteCarloBlock } from "./MonteCarloBlock";
import { NoticesBlock, collectNotices } from "./NoticesBlock";
import { SuggestionsBlock } from "./SuggestionsBlock";
import { CopyThresholdsNotice, ThresholdsPanel } from "./ThresholdsPanel";
import { VerdictBlock } from "./VerdictBlock";
import { WalkForwardBlock } from "./WalkForwardBlock";
import { formatDateTime } from "./format";
import type { LineId, MonteCarloData, RunSummary, ThresholdSet, Verdict, WalkForwardData } from "./types";

interface Props {
  verdict: Verdict | null;
  line: LineId | null;
  thresholds: QueryState<ThresholdSet>;
  noThresholds: boolean;
  ownerBlocked: boolean;
  summary: QueryState<RunSummary>;
  walk: QueryState<WalkForwardData>;
  carlo: QueryState<MonteCarloData>;
  thresholdsOpen: boolean;
  onThresholdsOpen: (open: boolean) => void;
  onVerdict: (verdict: Verdict) => void;
  onAnswer: () => void;
}

/** The tab Revisiones (SPEC-064 2.6): what the screen showed one block under another, now in closed drawers. Nothing opens by itself, and the editor of the limits is not even mounted until it is opened. */
export function ReviewsTab(p: Props) {
  const { t, locale } = useI18n();
  const { verdict } = p;
  const removed = verdict?.excluded.filter((e) => e.by !== "system").length ?? 0;       // the ones the owner took out, not the ones that do not apply
  const meta = verdict
    ? [
        t("verdict.header.last", { when: formatDateTime(verdict.created_at, locale) }),
        t("verdict.header.run", { run: verdict.runs.run }),
        t("verdict.header.thresholds", { line: verdict.thresholds.line, version: verdict.thresholds.version }),
        removed === 0 ? null : removed === 1 ? t("verdict.header.removed.one") : t("verdict.header.removed.many", { n: removed }),
      ]
        .filter(Boolean)
        .join(" | ")
    : "";

  return (
    <div className="bt-reviews">
      {p.line !== null && p.noThresholds ? <CopyThresholdsNotice line={p.line} ownerBlocked={p.ownerBlocked} onDone={p.thresholds.reload} /> : null}
      {verdict ? (
        <>
          <Fold name="verdict" title={t("verdict.block.verdict")}>
            {meta ? <p className="p bt-meta">{meta}</p> : null}
            {removed > 0 ? <p className="p bt-inherited">{removed === 1 ? t("verdict.header.inherited.one") : t("verdict.header.inherited", { n: removed })}</p> : null}
            <VerdictBlock verdict={verdict} ownerBlocked={p.ownerBlocked} onAnswer={p.onAnswer} noWalkForward={verdict.runs.walkforward === null} />
          </Fold>
          <Fold name="checks" title={t("verdict.block.checks")}>
            <ChecksBlock verdict={verdict} ownerBlocked={p.ownerBlocked} onVerdict={p.onVerdict} onAnswer={p.onAnswer} />
          </Fold>
        </>
      ) : (
        <Empty>{t("verdict.line.none")}</Empty>
      )}
      {p.line !== null ? (
        <Fold name="thresholds" title={t("verdict.thresholds.open", { line: p.line })} open={p.thresholdsOpen} onOpenChange={p.onThresholdsOpen}>
          <ThresholdsPanel
            line={p.line}
            current={p.thresholds}
            verdict={verdict}
            ownerBlocked={p.ownerBlocked}
            onChanged={p.thresholds.reload}
            onRecomputed={p.onVerdict}
            onClose={() => p.onThresholdsOpen(false)}
          />
        </Fold>
      ) : null}
      {verdict ? (
        <>
          <Fold name="walkforward" title={t("verdict.block.walkforward")}>
            <WalkForwardBlock query={verdict.runs.walkforward ? p.walk : null} />
          </Fold>
          <Fold name="montecarlo" title={t("verdict.block.montecarlo")}>
            <MonteCarloBlock runId={verdict.runs.run} query={verdict.runs.montecarlo ? p.carlo : null} ownerBlocked={p.ownerBlocked} />
          </Fold>
          <Fold name="suggestions" title={t("verdict.block.suggestions")}>
            <SuggestionsBlock suggestions={verdict.suggestions} />
          </Fold>
          <Fold name="notices" title={t("verdict.block.notices")}>
            <NoticesBlock codes={collectNotices({ verdict, summary: p.summary.data, walkforward: p.walk.data, montecarlo: p.carlo.data })} />
          </Fold>
        </>
      ) : null}
    </div>
  );
}
