import type { CSSProperties } from "react";

const GAP = 4;
const EDGE = 8;
/** Below this much room under the field, the popup opens above it when there is more room there. */
const MIN_BELOW = 260;

/**
 * Where a popup of the panel goes: `position: fixed` (no ancestor of the screen can cut it), under the field that opened it, as wide as
 * asked but never wider than the window, and shifted so it never leaves the window. With little room below it opens above the field.
 * Its height is capped to the room it has, so the list scrolls instead of leaving the window.
 */
export function placePopup(anchor: HTMLElement | null, preferred = 360): CSSProperties {
  const win = typeof window === "undefined" ? { innerWidth: 1200, innerHeight: 800 } : window;
  const width = Math.max(200, Math.min(preferred, win.innerWidth - EDGE * 2));
  if (!anchor) return { position: "fixed", top: 80, left: 12, width };
  const a = anchor.getBoundingClientRect();
  const left = Math.min(Math.max(a.left, EDGE), win.innerWidth - EDGE - width);
  const below = win.innerHeight - a.bottom - GAP - EDGE;
  const above = a.top - GAP - EDGE;
  if (below < MIN_BELOW && above > below) return { position: "fixed", left, width, bottom: win.innerHeight - a.top + GAP, maxHeight: Math.max(160, above) };
  return { position: "fixed", left, width, top: a.bottom + GAP, maxHeight: Math.max(160, below) };
}
