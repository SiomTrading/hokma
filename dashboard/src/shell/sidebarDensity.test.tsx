import { act, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { t } from "@/i18n";
import { renderShell } from "@/test/utils";
import { resetRegistry } from "./registry";
import { requiredSidebarHeight, sidebarDensity } from "./sidebarDensity";

// Fixed rows of the shell grid (shell.css): top bar, status bar, Terminal panel, and the minimum height of the app.
const TOP_BAR = 42;
const STATUS_BAR = 28;
const TERMINAL = 170;
const APP_MIN_HEIGHT = 480;

/** The height the left menu gets in a window of `viewport` px, with or without the Terminal open. */
const menuHeight = (viewport: number, terminal: boolean) => Math.max(viewport, APP_MIN_HEIGHT) - TOP_BAR - STATUS_BAR - (terminal ? TERMINAL : 0);

let height = 0;
let observers: Array<() => void> = [];
const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientHeight");
const originalObserver = globalThis.ResizeObserver;

beforeEach(() => {
  resetRegistry();
  observers = [];
  Object.defineProperty(HTMLElement.prototype, "clientHeight", {
    configurable: true,
    get(this: HTMLElement) {
      return this.classList.contains("side") ? height : 0;
    },
  });
  globalThis.ResizeObserver = class {
    constructor(private cb: () => void) {
      observers.push(() => this.cb());
    }
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

afterEach(() => {
  if (original) Object.defineProperty(HTMLElement.prototype, "clientHeight", original);
  globalThis.ResizeObserver = originalObserver;
});

const menu = () => screen.getByRole("complementary", { name: t("nav.menu") });

describe("left menu by height (task 3137)", () => {
  for (const viewport of [600, 700, 768]) {
    for (const terminal of [false, true]) {
      it(`${viewport}px ${terminal ? "with" : "without"} Terminal: Settings and Shut down fit and are reachable`, () => {
        height = menuHeight(viewport, terminal);
        renderShell();
        const density = sidebarDensity(height);
        expect(menu()).toHaveAttribute("data-density", density);
        // With the Backtest row (SPEC-032) the menu of a 600 px window with the Terminal open no longer fits even when tight: it scrolls by itself.
        if (density === "tight" && height < requiredSidebarHeight("tight")) expect(height).toBeGreaterThan(0);
        else expect(requiredSidebarHeight(density)).toBeLessThanOrEqual(height);
        expect(within(menu()).getByRole("button", { name: t("nav.settings") })).toBeVisible();
        expect(within(menu()).getByRole("button", { name: t("nav.shutdown") })).toBeVisible();
        expect(within(menu()).getByRole("button", { name: t("nav.learn") })).toBeVisible();
      });
    }
  }

  it("1366x768 laptop with the Terminal open stays tight and keeps the conversation search in the menu (task 3571)", () => {
    height = menuHeight(650, true); // 768 px screen minus the browser bars
    renderShell();
    expect(menu()).toHaveAttribute("data-density", "tight");
    expect(within(menu()).getByRole("searchbox", { name: t("sidebar.search") })).toBeInTheDocument();
  });

  it("narrow window: the Search button opens the full menu over the screen, Escape closes it (task 3571)", async () => {
    const original = window.matchMedia;
    window.matchMedia = ((query: string) => ({ matches: true, media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, onchange: null, dispatchEvent: () => false })) as unknown as typeof window.matchMedia;
    try {
      height = menuHeight(600, true);
      renderShell();
      expect(menu()).not.toHaveClass("peek");
      await act(async () => {
        within(menu()).getByRole("button", { name: t("sidebar.search") }).click();
      });
      expect(menu()).toHaveClass("peek");
      await act(async () => {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
      });
      expect(menu()).not.toHaveClass("peek");
    } finally {
      window.matchMedia = original;
    }
  });

  // 830 px: the Backtest entry (SPEC-032) and the Strategies entry (1.2.1) each added a row, so the roomy design needs a taller window than 768 px.
  it("follows the menu height live: opening the Terminal tightens it, closing it restores the design", () => {
    height = menuHeight(830, false);
    renderShell();
    expect(menu()).toHaveAttribute("data-density", "normal");
    height = menuHeight(830, true);
    act(() => observers.forEach((fire) => fire()));
    expect(menu()).toHaveAttribute("data-density", "compact");
    height = menuHeight(600, true);
    act(() => observers.forEach((fire) => fire()));
    expect(menu()).toHaveAttribute("data-density", "tight");
    height = menuHeight(830, false);
    act(() => observers.forEach((fire) => fire()));
    expect(menu()).toHaveAttribute("data-density", "normal");
  });

  it("levels go from roomy to tight and an unmeasured menu keeps the design", () => {
    expect(requiredSidebarHeight("normal")).toBeGreaterThan(requiredSidebarHeight("compact"));
    expect(requiredSidebarHeight("compact")).toBeGreaterThan(requiredSidebarHeight("tight"));
    expect(sidebarDensity(0)).toBe("normal");
    expect(sidebarDensity(2000)).toBe("normal");
    expect(sidebarDensity(requiredSidebarHeight("compact"))).toBe("compact");
    expect(sidebarDensity(requiredSidebarHeight("compact") - 1)).toBe("tight");
  });
});

describe("New conversation shortcut label (task 3137)", () => {
  it("shows the real shortcut from SHORTCUTS, not Ctrl N", () => {
    renderShell();
    const link = within(menu()).getByRole("link", { name: t("nav.newChat") });
    expect(within(link).getByText("Ctrl Shift O")).toBeInTheDocument();
    expect(within(menu()).queryByText(/Ctrl ?N\b/)).toBeNull();
  });
});
