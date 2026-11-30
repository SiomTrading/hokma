/** The width of the setup column of the screen Backtest, kept in this browser like the width of its chat. Storage that is missing never breaks the screen. */
const KEY = "hokma.backtest.configWidth";
export const CONFIG_WIDTH_MIN = 280;
export const CONFIG_WIDTH_DEFAULT = 340;
export const CONFIG_WIDTH_CAP = 520;
/** From this column width the labels sit to the left of their field instead of above it. */
export const CONFIG_WIDE_FROM = 440;

/** The widest the column may be: 45 percent of the window, never more than 520 px and never below the minimum plus a margin. */
export function configWidthMax(): number {
  const share = Math.round((typeof window === "undefined" ? 1200 : window.innerWidth) * 0.45);
  return Math.max(CONFIG_WIDTH_MIN + 40, Math.min(CONFIG_WIDTH_CAP, share));
}

export function clampConfigWidth(width: number): number {
  return Math.min(configWidthMax(), Math.max(CONFIG_WIDTH_MIN, Math.round(width)));
}

export function loadConfigWidth(): number {
  let raw = Number.NaN;
  try {
    raw = Number(localStorage.getItem(KEY));
  } catch {
    /* no storage */
  }
  return Number.isFinite(raw) && raw > 0 ? clampConfigWidth(raw) : CONFIG_WIDTH_DEFAULT;
}

export function saveConfigWidth(width: number): void {
  try {
    localStorage.setItem(KEY, String(clampConfigWidth(width)));
  } catch {
    /* no storage */
  }
}
