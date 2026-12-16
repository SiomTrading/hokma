import { describe, expect, it } from "vitest";
import { parseChatAnswers } from "./chatQuestions";
import { QUESTIONS } from "./testkit";

const asking = QUESTIONS.filter((q) => q.status === "ask");      // survivorship_free, gaps_checked, holdout_untouched
const one = asking.slice(0, 1);

describe("Answers written in the chat (SPEC-049)", () => {
  it("reads one answer per line by the number of the question, with and without a note", () => {
    expect(parseChatAnswers("1 si\n2. no: no revise los huecos\n3) no aplica", asking)).toEqual([
      { key: "survivorship_free", value: "yes" },
      { key: "gaps_checked", value: "no", note: "no revise los huecos" },
      { key: "holdout_untouched", value: "na" },
    ]);
  });

  it("accepts the English words and the accented yes, in any case", () => {
    expect(parseChatAnswers("1 YES\n2 N/A\n3 S\u00ed", asking)).toEqual([
      { key: "survivorship_free", value: "yes" },
      { key: "gaps_checked", value: "na" },
      { key: "holdout_untouched", value: "yes" },
    ]);
  });

  it("can answer only some of the questions: the rest stay open", () => {
    expect(parseChatAnswers("3 no", asking)).toEqual([{ key: "holdout_untouched", value: "no" }]);
  });

  it("the bare answer counts only when a single question is open", () => {
    expect(parseChatAnswers("no", one)).toEqual([{ key: "survivorship_free", value: "no" }]);
    expect(parseChatAnswers("s\u00ed.", one)).toEqual([{ key: "survivorship_free", value: "yes" }]);
    expect(parseChatAnswers("no", asking)).toBeNull();
  });

  it("anything that is not entirely an answer is a normal message for the creator", () => {
    expect(parseChatAnswers("por que cae tanto?", asking)).toBeNull();
    expect(parseChatAnswers("1 si\nademas quiero ver el drawdown", asking)).toBeNull();
    expect(parseChatAnswers("no se si el universo incluye delistados", one)).toBeNull();
    expect(parseChatAnswers("1 nada", asking)).toBeNull();
    expect(parseChatAnswers("", asking)).toBeNull();
  });

  it("a number that is not an open question, or a repeated one, is not an answer", () => {
    expect(parseChatAnswers("4 si", asking)).toBeNull();
    expect(parseChatAnswers("0 si", asking)).toBeNull();
    expect(parseChatAnswers("1 si\n1 no", asking)).toBeNull();
  });

  it("with nothing open nothing is an answer", () => {
    expect(parseChatAnswers("1 si", [])).toBeNull();
  });

  it("cuts a note at the 1000 characters the server keeps", () => {
    const [answer] = parseChatAnswers(`1 no: ${"x".repeat(1500)}`, asking) ?? [];
    expect(answer?.note).toHaveLength(1000);
  });
});
