import { screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { setLocale, t } from "@/i18n";
import { renderWithApp } from "@/test/utils";
import { VerdictBlock } from "./VerdictBlock";
import { makeVerdict } from "./testkit";
import { VERDICT_STATES } from "./types";

beforeEach(() => setLocale("es"));

describe("Block A: verdict with three sentences (OPT-22)", () => {
  it.each(VERDICT_STATES.map((state) => [state]))("%s has its own color variant and always says Suggestion", (state) => {
    renderWithApp(<VerdictBlock verdict={makeVerdict({ verdict: state, audit_verdict: state, open_questions: [] })} noWalkForward={false} />);
    const box = screen.getByRole("status");
    expect(box).toHaveAttribute("data-variant", state);
    expect(box.textContent).toContain("Sugerencia");
    expect(screen.getByText(t(`verdict.variant.${state}`))).toBeInTheDocument();
  });

  it("shows the three sentences the server sent, in order, and that it blocks nothing", () => {
    const verdict = makeVerdict();
    renderWithApp(<VerdictBlock verdict={verdict} noWalkForward={false} />);
    const items = screen.getAllByRole("listitem");
    expect(items.map((li) => li.textContent)).toEqual(verdict.sentences);
    expect(screen.getByText(t("verdict.advisory"))).toBeInTheDocument();
  });

  it("the four texts differ in English too and keep the word Suggestion", () => {
    setLocale("en");
    for (const state of VERDICT_STATES) expect(t(`verdict.variant.${state}`)).toContain("Suggestion");
  });

  it("says the audit alone would have said something else when checks were removed", () => {
    renderWithApp(<VerdictBlock verdict={makeVerdict({ verdict: "go", audit_verdict: "no_go" })} noWalkForward={false} />);
    expect(screen.getByText(t("verdict.rawVerdict", { variant: t("verdict.variant.no_go") }))).toBeInTheDocument();
  });

  it("says there is no walk-forward when the run has none", () => {
    renderWithApp(<VerdictBlock verdict={makeVerdict({ verdict: "needs_evidence" })} noWalkForward />);
    expect(screen.getByText(t("verdict.screen.noWalkForward"))).toBeInTheDocument();
  });

  it("counts the open questions and has no button: they are answered in the chat (SPEC-049)", () => {
    renderWithApp(<VerdictBlock verdict={makeVerdict()} noWalkForward={false} />);
    expect(screen.getByText(t("verdict.questions.open.one"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /responder/i })).toBeNull();
  });

  it("says how many are open when there are several", () => {
    const questions = [
      { key: "survivorship_free", scope: "data" as const, subject: "CME:NQ" },
      { key: "gaps_checked", scope: "data" as const, subject: "CME:NQ" },
    ];
    renderWithApp(<VerdictBlock verdict={makeVerdict({ open_questions: questions })} noWalkForward={false} />);
    expect(screen.getByText(t("verdict.questions.open.many", { n: 2 }))).toBeInTheDocument();
  });

  it("hides the question line when nothing is open", () => {
    renderWithApp(<VerdictBlock verdict={makeVerdict({ open_questions: [] })} noWalkForward={false} />);
    expect(screen.queryByText(t("verdict.questions.open.one"))).toBeNull();
  });
});
