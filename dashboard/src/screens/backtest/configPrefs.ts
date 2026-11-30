/** The width of the setup column of the screen Backtest, kept in this browser like the width of its chat. Storage that is missing never breaks the screen. */
const KEY = "hokma.backtest.configWidth";
export const CONFIG_WIDTH_MIN = 260;
export const CONFIG_WIDTH_DEFAULT = 300;

/** The widest the column may be: 45 percent of the window, never below the minimum plus a margin. */
export function configWidthMax(): number {
  return Math.max(CONFIG_WIDTH_MIN + 40, Math.round((typeof window === "undefined" ? 1200 : window.innerWidth) * 0.45));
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
