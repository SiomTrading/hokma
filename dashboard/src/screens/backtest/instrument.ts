/**
 * The chart picks an asset by its chart symbol (`NQ=F`, `AAPL`, `BTC-USD`, `^GSPC`). A backtest names it by its canonical id (`CONT:NQ`, `EQ:AAPL`, `CRY:BTC-USD`).
 * This is the one place that turns the first into the second; a class the engine cannot run (indexes, currency pairs) answers null, and the panel says so.
 */
export function instrumentOf(symbol: string): string | null {
  const text = symbol.trim().toUpperCase();
  if (text === "") return null;
  if (/^[A-Z]{2,6}:/.test(text)) return text; // already canonical
  const future = /^\/?([A-Z0-9]{1,5})(?:=F)?$/.exec(text);
  if (/=F$/.test(text) || text.startsWith("/")) return future ? `CONT:${future[1]}` : null;
  if (/^[A-Z0-9.\-]{1,10}-(USD|USDT|USDC|EUR)$/.test(text)) return `CRY:${text}`;
  if (/^[A-Z][A-Z0-9.\-]{0,9}$/.test(text)) return `EQ:${text}`;
  return null; // indexes (^GSPC), pairs (EURUSD=X) and anything else
}

/** What the panel shows for an instrument id: `CONT:NQ` is NQ (continuous), `EQ:AAPL` is AAPL. */
export function instrumentLabel(id: string): string {
  const [kind, ...rest] = id.split(":");
  return rest.length === 0 ? id : kind === "CONT" ? `${rest.join(":")} (cont.)` : rest.join(":");
}
