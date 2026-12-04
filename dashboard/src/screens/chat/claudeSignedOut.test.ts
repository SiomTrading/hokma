import { describe, expect, it } from "vitest";
import { initialState, reducer } from "./state";
import { errorText } from "./chatApi";
import { setLocale, t } from "@/i18n";

describe("a turn that fails because the Claude session is gone (bug 1281)", () => {
  it("shows the Claude text and a Sign in again button", () => {
    setLocale("en");
    const next = reducer(initialState("7"), { type: "event", errorText, event: { type: "error", code: "auth", message: "Not logged in", conversation_id: "7", engine: "claude_code" } });
    const notice = next.items[next.items.length - 1];
    expect(notice).toMatchObject({ kind: "notice", tone: "bad", action: "sign_in_again", text: t("chat.err.claudeSignedOut") });
    expect(t("chat.err.claudeSignedOut")).not.toBe("chat.err.claudeSignedOut");
    expect(next.running).toBe(false);
  });

  it("an auth error of another engine keeps the generic text and its own button", () => {
    const next = reducer(initialState("7"), { type: "event", errorText, event: { type: "error", code: "auth", message: "bad key", conversation_id: "7" } });
    expect(next.items[next.items.length - 1]).toMatchObject({ action: "open_engines", text: t("chat.err.auth") });
  });
});
