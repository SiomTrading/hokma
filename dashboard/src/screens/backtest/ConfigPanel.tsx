import { useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { Button, Field, Icon, Input, Select } from "@/design";
import { useI18n } from "@/i18n";
import { AssetSearchPopover } from "../chart/AssetSearch";
import { IntervalBar } from "../chart/IntervalBar";
import { ConfigSplitter } from "./ConfigSplitter";
import { CONFIG_WIDE_FROM } from "./configPrefs";
import { instrumentLabel, instrumentOf } from "./instrument";
import { placePopup } from "./popupPlace";
import { MAX_CONTRACTS, MAX_SLIPPAGE } from "./useConfigForm";
import type { ConfigForm } from "./useConfigForm";
import type { DataRange, DataSource, FeeTable, LineId } from "./types";

/** The 4h button the panel always shows next to the favorites of the chart (the "+" opens any other time frame). */
const EXTRA_BARS = ["4h"];

/** One version the owner can run: the ones that have a finished run and the approved ones that never ran. */
export interface Choice {
  strategy: string;
  version: number;
  /** Null for a version that never ran: the line comes with its first verdict. */
  line: LineId | null;
}

export const keyOf = (c: { strategy: string; version: number }) => `${c.strategy}@${c.version}`;

interface Props {
  form: ConfigForm;
  choices: Choice[];
  selected: { strategy: string; version: number } | null;
  /** registry id -> "Name vN" (the module Estrategias gives them). A strategy that is not in it shows its own id, as before. */
  names?: Record<string, string>;
  onSelect: (value: string) => void;
  /** True when the version has no PARAMS (not a strategy of the pandas flow): there is nothing to optimize. */
  noAxes: boolean;
  running: boolean;
  ownerBlocked: boolean;
  onExecute: () => void;
  /** The commission tables of the server; null while they load or when the list could not be read. */
  feeTables: FeeTable[] | null;
  /** The sources of bars connected now; null while they load. */
  sources: DataSource[] | null;
  /** The dates that the chosen source holds for the chosen instrument (null while unknown). */
  range?: DataRange | null;
  /** The width of the column, which the owner changes by dragging its right edge. */
  width: number;
  /** The widest the column may be right now, from the room the screen has (the results column keeps its minimum). */
  max?: number;
  onResize: (width: number, final: boolean) => void;
}

type Popup = { kind: "asset" | "bar"; style: CSSProperties } | null;

/** How wide the popups of the panel are asked to be (they are shifted and capped so they never leave the window). */
const ASSET_POPUP_WIDTH = 360;
const BAR_POPUP_WIDTH = 300;

/** A section of the panel the owner folds: the title is its button. */
function Section({ title, open = true, className, children }: { title: string; open?: boolean; className?: string; children: ReactNode }) {
  return (
    <details className={className ? `bt-sec ${className}` : "bt-sec"} open={open}>
      <summary className="bt-sec-head">{title}</summary>
      <div className="bt-sec-body">{children}</div>
    </details>
  );
}

/** The left column of the screen (SPEC-064 2.1): strategy, instrument, time frame, dates, parameters, mode, the closed Advanced section and Run. */
export function ConfigPanel({ form, choices, selected, names: strategyNames = {}, onSelect, noAxes, running, ownerBlocked, onExecute, feeTables, sources, range = null, width, max, onResize }: Props) {
  const { t } = useI18n();
  const { state } = form;
  const known = selected ? choices.some((c) => keyOf(c) === keyOf(selected)) : true;
  const ready = form.plan() !== null;
  const optimizing = state.mode === "optimize";
  const [popup, setPopup] = useState<Popup>(null);
  const wrap = useRef<HTMLDivElement>(null);
  const instrumentRef = useRef<HTMLButtonElement>(null);
  const barRef = useRef<HTMLDivElement>(null);
  // The popups of the chart are absolute: they hang from the wrapper (not from the scrolling column, which would cut them), anchored to the field that opened them and kept inside the window.
  const [names, setNames] = useState<Record<string, string>>({});
  const pickAsset = (symbol: string, name?: string) => {
    form.pickSymbol(symbol);
    const id = instrumentOf(symbol);
    if (id && name) setNames((all) => ({ ...all, [id]: name }));
  };
  const kind = state.instrument.startsWith("CONT:") ? t("chart.kind.future") : state.instrument.startsWith("CRY:") ? t("chart.kind.crypto") : state.instrument ? t("chart.kind.equity") : "";
  const assetName = state.instrument ? (names[state.instrument] ?? kind) : "";
  const sourceList = sources ?? [];
  const shownSource = form.source;
  const fee = feeTables?.find((f) => f.id === state.fees);
  const sizes = selected?.strategy.startsWith("u_") ?? false;
  const wide = width >= CONFIG_WIDE_FROM;
  const strategyName = selected ? (known ? choices.find((x) => keyOf(x) === keyOf(selected)) : undefined) : undefined;
  const named = (strategy: string) => strategyNames[strategy];
  const strategyTitle = selected
    ? named(selected.strategy)
      ? strategyName?.line
        ? t("verdict.select.optionNamed", { name: named(selected.strategy), line: strategyName.line })
        : named(selected.strategy)
      : strategyName?.line
        ? t("verdict.select.option", { name: selected.strategy, version: selected.version, line: strategyName.line })
        : `${selected.strategy} v${selected.version}`
    : undefined;

  return (
    <div className="bt-config-wrap" ref={wrap}>
    <aside className="pane bt-config" data-wide={wide ? "true" : "false"} aria-label={t("verdict.cfg.title")}>
      <h2 className="h2 bt-config-title">{t("verdict.cfg.title")}</h2>
      <div className="bt-config-body" onScroll={(event) => { if (event.currentTarget.scrollLeft !== 0) event.currentTarget.scrollLeft = 0; }}>
      <Section title={t("verdict.select.label")} className="bt-sec-strategy">
        <Field label={t("verdict.select.label")}>
          {(p) => (
            <Select {...p} title={strategyTitle} value={selected ? keyOf(selected) : ""} onChange={(event) => onSelect(event.target.value)}>
              <option value="">{t("verdict.select.placeholder")}</option>
              {selected && !known ? <option value={keyOf(selected)}>{named(selected.strategy) ?? `${selected.strategy} v${selected.version}`}</option> : null}
              {choices.map((c) => (
                <option key={keyOf(c)} value={keyOf(c)}>
                  {named(c.strategy)
                    ? c.line
                      ? t("verdict.select.optionNamed", { name: named(c.strategy), line: c.line })
                      : t("verdict.select.optionNamedNew", { name: named(c.strategy) })
                    : c.line
                      ? t("verdict.select.option", { name: c.strategy, version: c.version, line: c.line })
                      : t("verdict.select.optionNew", { name: c.strategy, version: c.version })}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <div className="bt-config-mode" role="radiogroup" aria-label={t("verdict.cfg.mode")}>
          <label>
            <input type="radio" name="bt-mode" checked={!optimizing} onChange={() => form.set({ mode: "run" })} /> <span>{t("verdict.cfg.mode.run")}</span>
          </label>
          <label title={noAxes ? t("verdict.cfg.mode.noAxes") : undefined}>
            <input type="radio" name="bt-mode" checked={optimizing} disabled={noAxes} onChange={() => form.set({ mode: "optimize" })} /> <span>{t("verdict.cfg.mode.optimize")}</span>
          </label>
        </div>
      </Section>

      <Section title={t("verdict.cfg.sec.data")} className="bt-sec-data">
        <Field label={t("verdict.cfg.source")}>
          {(p) => (
            <Select {...p} title={sourceList.find((s) => s.id === shownSource)?.name} value={shownSource} disabled={sourceList.length === 0} onChange={(event) => form.set({ dataSource: event.target.value })}>
              {sourceList.length === 0 ? <option value="">{t("verdict.cfg.source.none")}</option> : null}
              {shownSource && !sourceList.some((s) => s.id === shownSource) ? <option value={shownSource}>{shownSource}</option> : null}
              {sourceList.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <p className="p bt-hint">{t("verdict.cfg.source.hint")}</p>
        {range?.known ? (
          <p className="p bt-hint" data-line="source-range">
            {range.first && range.last
              ? t("verdict.cfg.range", { from: range.first, to: range.last, n: range.contracts.length })
              : t("verdict.cfg.range.none")}
          </p>
        ) : null}
        <Field label={t("verdict.cfg.instrument")}>
          {(p) => (
            <button
              {...p}
              ref={instrumentRef}
              type="button"
              className="in bt-pick"
              title={state.instrument ? `${instrumentLabel(state.instrument)}${assetName ? ` · ${assetName}` : ""}` : undefined}
              aria-haspopup="dialog"
              aria-expanded={popup?.kind === "asset"}
              onClick={() => setPopup(popup?.kind === "asset" ? null : { kind: "asset", style: placePopup(instrumentRef.current, ASSET_POPUP_WIDTH) })}
            >
              {state.instrument ? (
                <>
                  <b className="bt-pick-sym">{instrumentLabel(state.instrument)}</b>
                  {assetName ? <span className="bt-pick-name">{assetName}</span> : null}
                </>
              ) : (
                <span className="bt-pick-name">{t("verdict.cfg.instrument.pick")}</span>
              )}
              <Icon name="chevronDown" size={14} strokeWidth={2} />
            </button>
          )}
        </Field>
        {state.unsupported ? (
          <p className="err bt-hint" role="alert" data-line="instrument-unsupported">
            {t("verdict.cfg.instrument.unsupported", { symbol: state.unsupported })}
          </p>
        ) : null}
        <div className="fld bt-field-bar" ref={barRef}>
          <span className="lbl">{t("verdict.cfg.bar")}</span>
          <div className="bt-bar-row">
            <IntervalBar
              value={state.bar}
              onChange={(bar) => form.set({ bar })}
              open={popup?.kind === "bar"}
              onOpenChange={(open) => setPopup(open ? { kind: "bar", style: placePopup(barRef.current, BAR_POPUP_WIDTH) } : null)}
              secondsDisabledReason={t("verdict.cfg.bar.seconds")}
              ticksDisabledReason={t("verdict.cfg.bar.range")}
              boxStyle={popup?.kind === "bar" ? popup.style : { top: 80, left: 12 }}
              extraFavorites={EXTRA_BARS}
            />
          </div>
          {form.barProblem ? (
            <p className="err bt-hint" role="alert" data-line="bar-problem">
              {form.barProblem === "range" ? t("verdict.cfg.bar.range") : form.barProblem === "seconds" ? t("verdict.cfg.bar.seconds") : t("verdict.cfg.bar.invalid")}
            </p>
          ) : null}
        </div>
        <div className="bt-config-dates">
          <Field label={t("verdict.cfg.from")}>{(p) => <Input {...p} type="date" value={state.from} onChange={(event) => form.set({ from: event.target.value })} />}</Field>
          <Field label={t("verdict.cfg.to")}>{(p) => <Input {...p} type="date" value={state.to} onChange={(event) => form.set({ to: event.target.value })} />}</Field>
        </div>
      </Section>
      {popup?.kind === "asset" ? (
        <AssetSearchPopover onPick={pickAsset} onClose={() => setPopup(null)} triggerRef={instrumentRef} style={popup.style} />
      ) : null}

      <Section title={t("verdict.cfg.params")} className="bt-sec-params">
        <fieldset className="bt-config-params">
          <legend className="bt-sr">{t("verdict.cfg.params")}</legend>
          {state.rows.length === 0 ? <p className="p bt-hint">{t("verdict.cfg.params.none")}</p> : null}
          {noAxes && state.rows.length > 0 ? <p className="p bt-hint">{t("verdict.cfg.params.last")}</p> : null}
          {state.rows.length > 0 ? (
            <table className="bt-params" data-mode={optimizing ? "optimize" : "run"}>
              <thead>
                <tr>
                  <th scope="col">{t("verdict.cfg.param.name")}</th>
                  {optimizing ? (
                    <>
                      <th scope="col" className="bt-num">{t("verdict.cfg.param.min")}</th>
                      <th scope="col" className="bt-num">{t("verdict.cfg.param.max")}</th>
                      <th scope="col" className="bt-num">{t("verdict.cfg.param.step")}</th>
                    </>
                  ) : (
                    <th scope="col" className="bt-num">{t("verdict.cfg.param.value")}</th>
                  )}
                </tr>
              </thead>
              <tbody>
                {state.rows.map((row) => (
                  <tr key={row.name}>
                    <th scope="row" title={row.name}>
                      <span className="bt-param-name">{row.name}</span>
                    </th>
                    {optimizing && row.kind !== "choice" && row.kind !== "fixed" ? (
                      <>
                        <td>
                          <Input aria-label={`${row.name} ${t("verdict.cfg.param.min")}`} inputMode="decimal" value={row.low} onChange={(event) => form.setRow(row.name, { low: event.target.value })} />
                        </td>
                        <td>
                          <Input aria-label={`${row.name} ${t("verdict.cfg.param.max")}`} inputMode="decimal" value={row.high} onChange={(event) => form.setRow(row.name, { high: event.target.value })} />
                        </td>
                        <td>
                          <Input aria-label={`${row.name} ${t("verdict.cfg.param.step")}`} inputMode="decimal" value={row.step} onChange={(event) => form.setRow(row.name, { step: event.target.value })} />
                        </td>
                      </>
                    ) : optimizing ? (
                      <td colSpan={3} className="bt-hint bt-param-fixed" title={row.kind === "choice" ? row.choices.join(", ") : row.value}>
                        {row.kind === "choice" ? row.choices.join(", ") : row.value}
                      </td>
                    ) : (
                      <td>
                        <Input aria-label={`${row.name} ${t("verdict.cfg.param.value")}`} value={row.value} onChange={(event) => form.setRow(row.name, { value: event.target.value })} />
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
        </fieldset>
      </Section>

      <Section title={t("verdict.cfg.advanced")} open={false} className="bt-config-adv">
        <Field label={t("verdict.cfg.fees")}>
          {(p) => (
            <Select {...p} title={fee?.name} value={state.fees} onChange={(event) => form.set({ fees: event.target.value })}>
              {!feeTables || !fee ? <option value={state.fees}>{state.fees}</option> : null}
              {(feeTables ?? []).map((table) => (
                <option key={table.id} value={table.id} title={table.reference}>
                  {table.name}
                </option>
              ))}
            </Select>
          )}
        </Field>
        {fee ? <p className="p bt-hint bt-fee-ref">{fee.reference}</p> : null}
        <Field label={t("verdict.cfg.contracts")}>
          {(p) => (
            <Input
              {...p}
              type="number"
              min={1}
              max={MAX_CONTRACTS}
              step={1}
              inputMode="numeric"
              disabled={!sizes}
              value={state.contracts}
              aria-invalid={form.contracts === null ? true : undefined}
              onChange={(event) => form.set({ contracts: event.target.value })}
            />
          )}
        </Field>
        <p className="p bt-hint">{sizes ? (optimizing ? t("verdict.cfg.contracts.fixed") : t("verdict.cfg.contracts.hint")) : t("verdict.cfg.contracts.own")}</p>
        <Field label={t("verdict.cfg.slippage")}>
          {(p) => (
            <Input
              {...p}
              type="number"
              min={0}
              max={MAX_SLIPPAGE}
              step={1}
              inputMode="numeric"
              value={state.slippage}
              aria-invalid={form.slippage === null ? true : undefined}
              onChange={(event) => form.set({ slippage: event.target.value })}
            />
          )}
        </Field>
        <p className="p bt-hint">{t("verdict.cfg.slippage.hint")}</p>
        <Field label={t("verdict.cfg.capital")}>{(p) => <Input {...p} inputMode="decimal" value={state.capital} onChange={(event) => form.set({ capital: event.target.value })} />}</Field>
      </Section>
      </div>

      <div className="bt-config-foot">
        {selected && !ready ? <p className="p bt-hint bt-foot-hint">{t("verdict.cfg.invalid")}</p> : null}
        <Button variant="primary" onClick={onExecute} disabled={!selected || running || ownerBlocked || !ready}>
          {t("verdict.cfg.execute")}
        </Button>
      </div>
    </aside>
    <ConfigSplitter width={width} max={max} onChange={onResize} />
    </div>
  );
}
