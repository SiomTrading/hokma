import { Button, Field, Input, Select } from "@/design";
import { useI18n } from "@/i18n";
import { BARS } from "./useConfigForm";
import type { ConfigForm } from "./useConfigForm";
import type { LineId } from "./types";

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
  onSelect: (value: string) => void;
  /** True when the version has no PARAMS (not a strategy of the pandas flow): there is nothing to optimize. */
  noAxes: boolean;
  running: boolean;
  ownerBlocked: boolean;
  onExecute: () => void;
}

/** The left column of the screen (SPEC-064 2.1): strategy, instrument, time frame, dates, parameters, mode, the closed Advanced section and Ejecutar. */
export function ConfigPanel({ form, choices, selected, onSelect, noAxes, running, ownerBlocked, onExecute }: Props) {
  const { t } = useI18n();
  const { state } = form;
  const known = selected ? choices.some((c) => keyOf(c) === keyOf(selected)) : true;
  const bars = BARS.includes(state.bar) ? BARS : [...BARS, state.bar];
  const ready = form.plan() !== null;
  const optimizing = state.mode === "optimize";

  return (
    <aside className="pane bt-config" aria-label={t("verdict.cfg.title")}>
      <h2 className="h2 bt-config-title">{t("verdict.cfg.title")}</h2>
      <Field label={t("verdict.select.label")}>
        {(p) => (
          <Select {...p} value={selected ? keyOf(selected) : ""} onChange={(event) => onSelect(event.target.value)}>
            <option value="">{t("verdict.select.placeholder")}</option>
            {selected && !known ? <option value={keyOf(selected)}>{selected.strategy} v{selected.version}</option> : null}
            {choices.map((c) => (
              <option key={keyOf(c)} value={keyOf(c)}>
                {c.line ? t("verdict.select.option", { name: c.strategy, version: c.version, line: c.line }) : t("verdict.select.optionNew", { name: c.strategy, version: c.version })}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <Field label={t("verdict.cfg.instrument")}>{(p) => <Input {...p} value={state.instrument} onChange={(event) => form.set({ instrument: event.target.value })} />}</Field>
      <Field label={t("verdict.cfg.bar")}>
        {(p) => (
          <Select {...p} value={state.bar} onChange={(event) => form.set({ bar: event.target.value })}>
            {bars.map((bar) => (
              <option key={bar} value={bar}>
                {bar}
              </option>
            ))}
          </Select>
        )}
      </Field>
      <div className="bt-config-dates">
        <Field label={t("verdict.cfg.from")}>{(p) => <Input {...p} type="date" value={state.from} onChange={(event) => form.set({ from: event.target.value })} />}</Field>
        <Field label={t("verdict.cfg.to")}>{(p) => <Input {...p} type="date" value={state.to} onChange={(event) => form.set({ to: event.target.value })} />}</Field>
      </div>

      <fieldset className="bt-config-params">
        <legend className="lbl">{t("verdict.cfg.params")}</legend>
        {state.rows.length === 0 ? <p className="p bt-hint">{t("verdict.cfg.params.none")}</p> : null}
        {noAxes && state.rows.length > 0 ? <p className="p bt-hint">{t("verdict.cfg.params.last")}</p> : null}
        {state.rows.length > 0 ? (
          <table className="bt-params">
            <thead>
              <tr>
                <th scope="col">{t("verdict.cfg.param.name")}</th>
                {optimizing ? (
                  <>
                    <th scope="col">{t("verdict.cfg.param.min")}</th>
                    <th scope="col">{t("verdict.cfg.param.max")}</th>
                    <th scope="col">{t("verdict.cfg.param.step")}</th>
                  </>
                ) : (
                  <th scope="col">{t("verdict.cfg.param.value")}</th>
                )}
              </tr>
            </thead>
            <tbody>
              {state.rows.map((row) => (
                <tr key={row.name}>
                  <th scope="row">{row.name}</th>
                  {optimizing && row.kind !== "choice" && row.kind !== "fixed" ? (
                    <>
                      <td>
                        <Input aria-label={`${row.name} ${t("verdict.cfg.param.min")}`} value={row.low} onChange={(event) => form.setRow(row.name, { low: event.target.value })} />
                      </td>
                      <td>
                        <Input aria-label={`${row.name} ${t("verdict.cfg.param.max")}`} value={row.high} onChange={(event) => form.setRow(row.name, { high: event.target.value })} />
                      </td>
                      <td>
                        <Input aria-label={`${row.name} ${t("verdict.cfg.param.step")}`} value={row.step} onChange={(event) => form.setRow(row.name, { step: event.target.value })} />
                      </td>
                    </>
                  ) : optimizing ? (
                    <td colSpan={3} className="bt-hint">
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

      <div className="bt-config-mode" role="radiogroup" aria-label={t("verdict.cfg.mode")}>
        <label>
          <input type="radio" name="bt-mode" checked={!optimizing} onChange={() => form.set({ mode: "run" })} /> {t("verdict.cfg.mode.run")}
        </label>
        <label title={noAxes ? t("verdict.cfg.mode.noAxes") : undefined}>
          <input type="radio" name="bt-mode" checked={optimizing} disabled={noAxes} onChange={() => form.set({ mode: "optimize" })} /> {t("verdict.cfg.mode.optimize")}
        </label>
      </div>

      <details className="bt-config-adv">
        <summary>{t("verdict.cfg.advanced")}</summary>
        <Field label={t("verdict.cfg.capital")}>{(p) => <Input {...p} inputMode="decimal" value={state.capital} onChange={(event) => form.set({ capital: event.target.value })} />}</Field>
        <Field label={t("verdict.cfg.fees")}>{(p) => <Input {...p} value={state.fees} onChange={(event) => form.set({ fees: event.target.value })} />}</Field>
      </details>

      <Button variant="primary" onClick={onExecute} disabled={!selected || running || ownerBlocked || !ready}>
        {t("verdict.cfg.execute")}
      </Button>
      {selected && !ready ? <p className="p bt-hint">{t("verdict.cfg.invalid")}</p> : null}
    </aside>
  );
}
