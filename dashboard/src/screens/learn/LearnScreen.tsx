import { useEffect, useState } from "react";
import { useApiQuery } from "@/api";
import type { QueryState } from "@/api";
import { Button, EmptyState, ErrorState, Icon, Input, Loading, Pane } from "@/design";
import { useI18n } from "@/i18n";
import type { ScreenProps } from "@/shell/registry";
import { Markdown } from "./Markdown";
import type { SearchHit, Topic, TopicSummary } from "./types";
import "./learn.css";

const FIRST_TOPIC = "que-es-hokma";
const MIN_QUERY = 2;

function useDebounced(value: string, ms: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return debounced;
}

interface Group {
  section: string;
  topics: TopicSummary[];
}

/** The ordered list of the api, cut into groups: a new group opens each time the section id changes. */
function groupBySection(topics: TopicSummary[]): Group[] {
  const groups: Group[] = [];
  for (const topic of topics) {
    const last = groups[groups.length - 1];
    if (last && last.section === topic.section) last.topics.push(topic);
    else groups.push({ section: topic.section, topics: [topic] });
  }
  return groups;
}

/** Learn: the search on top, the menu of sections on the left and the reader on the right (one column when narrow). */
export function LearnScreen(_props: ScreenProps) {
  const { t, locale } = useI18n();
  const [query, setQuery] = useState("");
  const [slug, setSlug] = useState<string>(FIRST_TOPIC);
  const [view, setView] = useState<"menu" | "reader">("menu");
  const term = useDebounced(query.trim(), 200);
  const searching = term.length >= MIN_QUERY;

  const topics = useApiQuery<TopicSummary[]>(`/api/learn/topics?lang=${locale}`);
  const hits = useApiQuery<SearchHit[]>(searching ? `/api/learn/search?q=${encodeURIComponent(term)}&lang=${locale}` : null);

  const open = (next: string) => {
    setSlug(next);
    setView("reader");
    setQuery("");
  };

  return (
    <section className="stagger learn">
      <Pane style={{ padding: 12 }}>
        <label htmlFor="learn-search" style={{ position: "absolute", left: -9999 }}>
          {t("learn.search.label")}
        </label>
        <Input id="learn-search" type="search" role="searchbox" placeholder={t("learn.search.placeholder")} value={query} onChange={(event) => setQuery(event.target.value)} autoComplete="off" />
      </Pane>

      {searching ? (
        <div style={{ flex: 1, minHeight: 0, overflow: "auto" }}>
          <SearchResults state={hits} pendingTerm={query.trim() !== term} onOpen={open} />
        </div>
      ) : (
        <div className="learn-body" data-view={view}>
          <TopicMenu state={topics} active={slug} onOpen={open} />
          <Reader slug={slug} locale={locale} onBack={() => setView("menu")} />
        </div>
      )}
    </section>
  );
}

function SearchResults({ state, pendingTerm, onOpen }: { state: QueryState<SearchHit[]>; pendingTerm: boolean; onOpen: (slug: string) => void }) {
  const { t } = useI18n();
  if ((state.loading && !state.data) || pendingTerm) return <Pane><Loading /></Pane>;
  if (state.error) return <Pane><ErrorState message={state.error.message} onRetry={state.reload} /></Pane>;
  const found = state.data ?? [];
  if (found.length === 0) {
    return (
      <Pane>
        <EmptyState icon="search" title={t("learn.search.none")} description={t("learn.search.noneBody")} />
      </Pane>
    );
  }
  return (
    <Pane style={{ padding: "4px 0" }} as="section" aria-label={t("learn.search.results")}>
      {found.map((hit) => (
        <button key={hit.slug} type="button" className="row" onClick={() => onOpen(hit.slug)} style={{ width: "100%", textAlign: "left", background: "none", border: 0, borderTop: "1px solid var(--border)", color: "inherit", cursor: "pointer", flexDirection: "column", alignItems: "flex-start", gap: 4 }}>
          <span className="h2">{hit.title}</span>
          <span className="p" style={{ fontSize: 12 }}>{hit.snippet}</span>
        </button>
      ))}
    </Pane>
  );
}

function TopicMenu({ state, active, onOpen }: { state: QueryState<TopicSummary[]>; active: string; onOpen: (slug: string) => void }) {
  const { t } = useI18n();
  const [closed, setClosed] = useState<ReadonlySet<string>>(new Set());
  const toggle = (section: string) =>
    setClosed((prev) => {
      const next = new Set(prev);
      if (!next.delete(section)) next.add(section);
      return next;
    });
  return (
    <Pane className="learn-menu" as="section" aria-label={t("learn.topics")}>
      {state.loading && !state.data ? <Loading inline /> : null}
      {state.error ? <ErrorState message={state.error.message} onRetry={state.reload} /> : null}
      {groupBySection(state.data ?? []).map((group) => {
        const expanded = !closed.has(group.section);
        return (
          <div key={group.section} className="learn-section">
            <button type="button" className="learn-section-head" aria-expanded={expanded} onClick={() => toggle(group.section)}>
              <span>{t(`learn.section.${group.section}`)}</span>
              <Icon name="chevronRight" size={12} />
            </button>
            {expanded
              ? group.topics.map((topic) => (
                  <button key={topic.slug} type="button" className={topic.slug === active ? "nav on" : "nav"} aria-current={topic.slug === active ? "page" : undefined} onClick={() => onOpen(topic.slug)}>
                    <span>{topic.title}</span>
                  </button>
                ))
              : null}
          </div>
        );
      })}
    </Pane>
  );
}

function Reader({ slug, locale, onBack }: { slug: string; locale: string; onBack: () => void }) {
  const { t } = useI18n();
  const topic = useApiQuery<Topic>(`/api/learn/topics/${encodeURIComponent(slug)}?lang=${locale}`);
  return (
    <section className="fade learn-reader">
      <div className="learn-back">
        <Button size="sm" variant="ghost" onClick={onBack}>
          {t("learn.back")}
        </Button>
      </div>
      <Pane style={{ padding: "20px 24px" }} as="section">
        {topic.loading && !topic.data ? <Loading /> : null}
        {topic.error ? <ErrorState message={topic.error.message} onRetry={topic.reload} /> : null}
        {topic.data ? <Markdown source={topic.data.body} locale={locale} /> : null}
      </Pane>
    </section>
  );
}
