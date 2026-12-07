import { describe, expect, it } from "vitest";

/** C5, in the source: the keys and the providers are handled in the Connections screen and nowhere else. */
const sources = import.meta.glob<string>(["./**/*.{ts,tsx}", "!./**/*.test.{ts,tsx}", "!./test/**"], { eager: true, query: "?raw", import: "default" });

const filesWith = (needle: string | RegExp) =>
  Object.entries(sources)
    .filter(([, text]) => (typeof needle === "string" ? text.includes(needle) : needle.test(text)))
    .map(([file]) => file)
    .sort();

describe("keys and providers live in one place", () => {
  it("scans the source tree", () => {
    expect(Object.keys(sources).length).toBeGreaterThan(50);
  });

  it("only the Connections screen talks to /api/connections", () => {
    const files = filesWith("/api/connections");
    expect(files).toContain("./screens/connections/api.ts");
    for (const file of files) expect(file.startsWith("./screens/connections/"), file).toBe(true);
  });

  it("only the Connections card draws a password field or names a key field", () => {
    // The key of a data provider lives in the Connections "Add" dialog (AddConnectionDialog and SchwabSteps). The key of an AI engine (task 3127) is another feature,
    // in Settings > Engines and in the engines step of the first run, so its card is another password field. The Telegram bot token (Settings > Telegram) is the third; the Gmail app password (Connections > Add > Email) the fourth; the portal password of the NinjaTrader 8 card (SPEC-038) is sent once and never kept.
    expect(filesWith('type="password"')).toEqual(["./screens/connections/AddConnectionDialog.tsx", "./screens/connections/MailCard.tsx", "./screens/connections/Nt8Card.tsx", "./screens/connections/SchwabSteps.tsx", "./screens/engines/ConnectCards.tsx", "./screens/settings/BackupSection.tsx", "./screens/settings/TelegramSection.tsx"]);
    for (const file of filesWith(/\bkey_id\b|\bsecret\b/)) {
      // backup.ts names the omitted-file reason "secret" (a backend code, not a provider key field).
      expect(file.startsWith("./screens/connections/") || file === "./i18n/messages/connections.ts" || file === "./i18n/messages/backup.ts" || file === "./screens/settings/BackupSection.tsx", file).toBe(true);
    }
  });

  it("only the Connections screen talks to the sign-in of Schwab and its account", () => {
    for (const file of filesWith(/login\/(start|open|finish)|schwab\/account/)) expect(file.startsWith("./screens/connections/"), file).toBe(true);
  });

  it("no source names a retired provider", () => {
    expect(filesWith(/databento|massive/i)).toEqual([]);
  });

  it("no other screen names a data provider", () => {
    const providers = /\b(alpaca|finnhub|coinbase)\b/i;
    for (const file of filesWith(providers)) {
      expect(file.startsWith("./screens/connections/") || file === "./i18n/messages/connections.ts" || file === "./i18n/messages/options.ts", file).toBe(true);   // the option chain says which plan Alpaca gives
    }
  });
});
