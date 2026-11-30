import { describe, expect, it } from "vitest";
import { MIN_CENTER, fitColumns } from "./BacktestScreen";
import { CONFIG_WIDTH_MIN } from "./configPrefs";
import { sourceLabel } from "./SummaryTab";

describe("the three columns of the screen Backtest", () => {
  it("keep everything as saved when they fit", () => {
    expect(fitColumns(1400, 340, 380, false)).toEqual({ config: 340, chatHidden: false, noRoom: false });
  });

  it("fold the chat first when the results column would go under its minimum", () => {
    const fit = fitColumns(770, 340, 380, false);
    expect(fit.chatHidden).toBe(true);
    expect(fit.noRoom).toBe(true);
    expect(770 - fit.config - 40 - 20).toBeGreaterThanOrEqual(MIN_CENTER);
  });

  it("narrow the setup panel before folding the chat, while it stays at its default or more", () => {
    expect(fitColumns(1320, 520, 380, false)).toEqual({ config: 500, chatHidden: false, noRoom: false });
  });

  it("then bring the setup panel down toward its minimum, never under it", () => {
    expect(fitColumns(900, 520, 380, false).config).toBe(900 - MIN_CENTER - 60);
    expect(fitColumns(500, 520, 380, false).config).toBe(CONFIG_WIDTH_MIN);
  });

  it("do nothing while the room is unknown", () => {
    expect(fitColumns(null, 520, 380, false)).toEqual({ config: 520, chatHidden: false, noRoom: false });
  });

  it("a chat the owner closed stays closed and is not reported as lack of room", () => {
    expect(fitColumns(1400, 340, 380, true)).toEqual({ config: 340, chatHidden: true, noRoom: false });
  });
});

describe("the source named in the line of the data", () => {
  const sources = [{ id: "schwab", name: "Charles Schwab", default: true }];
  it("uses the name of the connected source, whatever the case of the id", () => {
    expect(sourceLabel("Schwab", sources, "chart")).toBe("Charles Schwab");
    expect(sourceLabel("Charles Schwab", sources, "chart")).toBe("Charles Schwab");
  });
  it("never shows the internal id of the service", () => {
    expect(sourceLabel("hokma_market", sources, "chart")).toBe("chart");
  });
  it("keeps the provider as the run saved it otherwise", () => {
    expect(sourceLabel("yahoo finance", [], "chart")).toBe("Yahoo finance");
  });
});
