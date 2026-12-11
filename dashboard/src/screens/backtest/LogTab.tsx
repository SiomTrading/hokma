import { useEffect, useRef, useState } from "react";
import { Button } from "@/design";
import { useI18n } from "@/i18n";
import { verdictApi } from "./api";
import type { LogLine } from "./types";

/** The tab Registro: what the run or the optimization is doing, one line each (source, contracts joined, range used, bars, combinations, time, and the cause of any error). */
export function LogTab({ lines, busy }: { lines: LogLine[]; busy: boolean }) {
  const { t } = useI18n();
  const end = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (typeof end.current?.scrollIntoView === "function") end.current.scrollIntoView({ block: "nearest" });
  }, [lines.length]);
  const [said, setSaid] = useState<string | null>(null);
  const copy = async (what: "path" | "log") => {
    try {
      const file = await verdictApi.logFile();
      await navigator.clipboard.writeText(what === "path" ? file.path : file.lines.join("\n"));
      setSaid(what === "path" ? t("verdict.log.copiedPath", { path: file.path }) : t("verdict.log.copiedLog"));
    } catch {
      setSaid(t("verdict.log.copyFailed"));
    }
  };
  const bar = (
    <div className="bt-log-bar">
      <Button size="sm" onClick={() => void copy("path")}>{t("verdict.log.copyPath")}</Button>
      <Button size="sm" onClick={() => void copy("log")}>{t("verdict.log.copyLog")}</Button>
      {said ? <span className="p bt-hint" role="status">{said}</span> : null}
    </div>
  );
  if (lines.length === 0) return <>{bar}<p className="p bt-empty">{busy ? t("verdict.log.waiting") : t("verdict.log.empty")}</p></>;
  return (
    <>
      {bar}
      <ol className="bt-log" aria-label={t("verdict.tab.log")} data-block="log">
      {lines.map((line) => (
        <li key={line.seq} className="bt-log-line" data-level={line.level}>
          <time className="bt-log-time">{new Date(line.at * 1000).toLocaleTimeString()}</time>
          <span className="p">{line.text}</span>
        </li>
      ))}
      <li ref={end} aria-hidden="true" />
      </ol>
    </>
  );
}
