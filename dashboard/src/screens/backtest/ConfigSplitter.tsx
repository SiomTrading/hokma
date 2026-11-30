import { useEffect, useRef } from "react";
import { useI18n } from "@/i18n";
import { CONFIG_WIDTH_MIN, clampConfigWidth, configWidthMax } from "./configPrefs";

const STEP = 20;

interface Props {
  width: number;
  /** A cap under the general one, from the room the screen has. */
  max?: number;
  /** Called while dragging (`final` false) and when the drag or key press ends (`final` true). */
  onChange: (width: number, final: boolean) => void;
}

/** The bar on the right edge of the setup column: drag it, or use the arrow keys, to make the column wider or narrower. */
export function ConfigSplitter({ width, max, onChange }: Props) {
  const cap = (value: number) => Math.max(CONFIG_WIDTH_MIN, Math.min(clampConfigWidth(value), max ?? Number.POSITIVE_INFINITY));
  const { t } = useI18n();
  const drag = useRef<{ x: number; width: number } | null>(null);
  const latest = useRef(width);
  latest.current = width;
  const stop = useRef<(() => void) | null>(null);

  useEffect(() => () => stop.current?.(), []);

  const start = (event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    drag.current = { x: event.clientX, width: latest.current };
    const move = (e: PointerEvent) => {
      if (!drag.current) return;
      const next = cap(drag.current.width + (e.clientX - drag.current.x));
      latest.current = next;
      onChange(next, false);
    };
    const end = () => {
      stop.current?.();
      onChange(latest.current, true);
    };
    stop.current = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      drag.current = null;
      stop.current = null;
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
  };

  const key = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const delta = event.key === "ArrowRight" ? STEP : event.key === "ArrowLeft" ? -STEP : 0;
    if (delta === 0) return;
    event.preventDefault();
    onChange(cap(width + delta), true);
  };

  return (
    <div
      className="bt-config-split"
      role="separator"
      aria-orientation="vertical"
      aria-label={t("verdict.cfg.resize")}
      aria-valuemin={CONFIG_WIDTH_MIN}
      aria-valuemax={Math.max(CONFIG_WIDTH_MIN, Math.min(configWidthMax(), max ?? Number.POSITIVE_INFINITY))}
      aria-valuenow={width}
      tabIndex={0}
      onPointerDown={start}
      onKeyDown={key}
    />
  );
}
