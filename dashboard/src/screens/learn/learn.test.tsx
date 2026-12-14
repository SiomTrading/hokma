import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { getToken } from "@/api";
import { setLocale } from "@/i18n";
import { failure, mockApi } from "@/screens/system/testkit";
import { t } from "@/i18n";
import { renderWithApp } from "@/test/utils";
import { HomeScreen } from "@/screens/home/HomeScreen";
import { LearnScreen } from "./LearnScreen";
import { Markdown } from "./Markdown";

afterEach(() => vi.unstubAllGlobals());

type Loc = "es" | "en";
function learnWords(l: Loc) {
  return {
    search: t("learn.search.label", undefined, l),
    topics: t("learn.topics", undefined, l),
    none: t("learn.search.none", undefined, l),
    back: t("learn.back", undefined, l),
    sections: ["empezar", "trabajo", "trading", "conectar", "herramientas", "seguridad", "ayuda"].map((id) => t(`learn.section.${id}`, undefined, l)),
  };
}
function homeWords(l: Loc) {
  const greeting = ["morning", "afternoon", "evening"].map((d) => `^${t(`home.greeting.${d}`, { name: "Ana" }, l)}$`).join("|");
  return {
    greeting: new RegExp(greeting),
    talk: t("home.talk", undefined, l),
    agents: t("home.agents", undefined, l),
    cap: t("home.cap", undefined, l),
    fund: t("home.fund", { fund: "Fondo Uno" }, l),
  };
}

const PROPS = { tabKey: "learn", params: {}, active: true };
const TOPICS = [
  { slug: "que-es-hokma", title: "First steps", section: "empezar" },
  { slug: "chat", title: "Chat", section: "empezar" },
  { slug: "extensions", title: "Extensions", section: "herramientas" },
  { slug: "doc-nuevo", title: "A new doc", section: "otros" },
];
const PROGRESS = (done: number) => ({
  ready: true,
  done,
  total: 3,
  steps: { first_conversation: done >= 1, first_project: done >= 2, first_image: done >= 3 },
});
const FIRST = { slug: "que-es-hokma", title: "First steps", body: "# First steps\n\n1. Talk" };

describe.each([
  ["es", learnWords("es")],
  ["en", learnWords("en")],
] as const)("Learn (%s)", (locale, words) => {
  it("shows the menu grouped by section, opens que-es-hokma in the reader and has no cards", async () => {
    setLocale(locale);
    mockApi({ "GET /api/learn/topics": TOPICS, "GET /api/learn/topics/que-es-hokma": FIRST });
    renderWithApp(<LearnScreen {...PROPS} />);

    const menu = await screen.findByRole("region", { name: words.topics });
    const heads = await within(menu).findAllByRole("button", { expanded: true });
    expect(heads.map((h) => h.textContent)).toEqual([words.sections[0], words.sections[4], t("learn.section.otros", undefined, locale)]);
    expect(within(menu).getByRole("button", { name: "First steps" })).toHaveAttribute("aria-current", "page");
    expect(within(menu).getByRole("button", { name: "Chat" })).not.toHaveAttribute("aria-current");
    expect(await screen.findByRole("heading", { name: "First steps" })).toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: words.search })).toBeInTheDocument();
    expect(screen.queryByText(t("learn.firstDay.title", undefined, locale))).not.toBeInTheDocument();
    expect(screen.queryByText(t("learn.commands.title", undefined, locale))).not.toBeInTheDocument();
    expect(screen.queryByText(t("learn.shortcuts.title", undefined, locale))).not.toBeInTheDocument();
  });

  it("opens a topic with the menu, marks it active and goes back to the menu when narrow", async () => {
    setLocale(locale);
    mockApi({
      "GET /api/learn/topics": TOPICS,
      "GET /api/learn/topics/que-es-hokma": FIRST,
      "GET /api/learn/topics/extensions": { slug: "extensions", title: "Extensions", body: "# Extensions\n\nTurn a plugin **on** with its switch." },
    });
    const { container } = renderWithApp(<LearnScreen {...PROPS} />);
    const body = () => container.querySelector(".learn-body");
    const menu = await screen.findByRole("region", { name: words.topics });
    expect(body()).toHaveAttribute("data-view", "menu");

    await userEvent.click(await within(menu).findByRole("button", { name: "Extensions" }));
    expect(await screen.findByRole("heading", { name: "Extensions" })).toBeInTheDocument();
    expect(within(menu).getByRole("button", { name: "Extensions" })).toHaveAttribute("aria-current", "page");
    expect(body()).toHaveAttribute("data-view", "reader");

    await userEvent.click(screen.getByRole("button", { name: words.back }));
    expect(body()).toHaveAttribute("data-view", "menu");
  });

  it("collapses and expands a section", async () => {
    setLocale(locale);
    mockApi({ "GET /api/learn/topics": TOPICS, "GET /api/learn/topics/que-es-hokma": FIRST });
    renderWithApp(<LearnScreen {...PROPS} />);
    const menu = await screen.findByRole("region", { name: words.topics });
    const head = await within(menu).findByRole("button", { name: words.sections[4] });
    await userEvent.click(head);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(within(menu).queryByRole("button", { name: "Extensions" })).not.toBeInTheDocument();
    await userEvent.click(head);
    expect(within(menu).getByRole("button", { name: "Extensions" })).toBeInTheDocument();
  });

  it("searches every file of the guide, opens a topic and clears the term", async () => {
    setLocale(locale);
    const calls = mockApi({
      "GET /api/learn/topics": TOPICS,
      "GET /api/learn/topics/que-es-hokma": FIRST,
      "GET /api/learn/search": [{ slug: "extensions", title: "Extensions", snippet: "Add a marketplace by link", score: 4 }],
      "GET /api/learn/topics/extensions": { slug: "extensions", title: "Extensions", body: "# Extensions\n\nTurn a plugin **on** with its switch.\n\n<script>alert(1)</script>" },
    });
    renderWithApp(<LearnScreen {...PROPS} />);
    const box = await screen.findByRole("searchbox", { name: words.search });
    await userEvent.type(box, "marketplace");
    const hit = await screen.findByText("Add a marketplace by link");
    expect(calls.find((c) => c.path.startsWith("/api/learn/search"))?.path).toContain(`q=marketplace&lang=${locale}`);
    expect(screen.queryByRole("region", { name: words.topics })).not.toBeInTheDocument();

    await userEvent.click(hit);
    expect(await screen.findByRole("heading", { name: "Extensions" })).toBeInTheDocument();
    expect(screen.getByText("on").tagName).toBe("STRONG");
    expect(document.querySelector("script")).toBeNull();
    expect(box).toHaveValue("");
    expect(screen.getByRole("region", { name: words.topics })).toBeInTheDocument();
  });

  it("says so when the search finds nothing", async () => {
    setLocale(locale);
    mockApi({ "GET /api/learn/topics": TOPICS, "GET /api/learn/topics/que-es-hokma": FIRST, "GET /api/learn/search": [] });
    renderWithApp(<LearnScreen {...PROPS} />);
    await userEvent.type(await screen.findByRole("searchbox", { name: words.search }), "zzzz");
    expect(await screen.findByText(words.none)).toBeInTheDocument();
  });
});

describe("Learn errors", () => {
  it("shows the error with retry when a topic cannot be read", async () => {
    mockApi({ "GET /api/learn/topics": TOPICS, "GET /api/learn/topics/que-es-hokma": failure(404, "That guide topic does not exist.") });
    renderWithApp(<LearnScreen {...PROPS} />);
    expect(await screen.findByText("That guide topic does not exist.")).toBeInTheDocument();
  });
});

describe("Markdown", () => {
  it("renders text, drops raw HTML and external images, and keeps only safe links", () => {
    renderWithApp(<Markdown locale="es" source={'Hi <b onclick="x()">bold</b> ![pic](https://example.com/a.png) [ok](https://example.com) [bad](javascript:alert(1))'} />);
    expect(document.querySelector("b")).toBeNull();
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByRole("link", { name: "ok" })).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.queryByRole("link", { name: "bad" })).not.toBeInTheDocument();
  });

  it("renders GitHub tables, task lists and strikethrough", () => {
    renderWithApp(<Markdown source={"| A | B |\n| --- | --- |\n| one | two |\n\n- [x] done\n\n~~old~~"} />);
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "A" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox")).toBeChecked();
    expect(document.querySelector("del")?.textContent).toBe("old");
  });

  it("loads a relative guide image from the api with the token, in the language of the screen", () => {
    renderWithApp(<Markdown locale="es" source={"![Fondo](assets/fondo.png) ![up](../../x.png) ![abs](/etc/a.png) ![ext](https://example.com/a.png) ![js](javascript:alert(1))"} />);
    const imgs = document.querySelectorAll("img");
    expect(imgs).toHaveLength(1);
    expect(imgs[0]).toHaveAttribute("src", `/api/learn/assets/es/fondo.png?token=${encodeURIComponent(getToken() ?? "")}`);
    expect(imgs[0]).toHaveAttribute("alt", "Fondo");
  });

  it("renders no image without a language, and shows no raw HTML image", () => {
    renderWithApp(<Markdown source={'![Fondo](assets/fondo.png) <img src="assets/x.png">'} />);
    expect(document.querySelector("img")).toBeNull();
  });
});

describe.each([
  ["es", homeWords("es")],
  ["en", homeWords("en")],
] as const)("Home (%s)", (locale, words) => {
  const HOME = {
    ready: true,
    owner_name: "Ana Perez",
    fund_name: "Fondo Uno",
    engine: "claude_code",
    claude_status: "connected",
    agents: { active: 5, total: 10 },
    projects: 3,
    usage: { used: 250, cap: 1000, pct: 25 },
  };

  it("greets with the first name and shows the real numbers and the three Learn cards", async () => {
    setLocale(locale);
    mockApi({ "GET /api/home": HOME, "GET /api/learn/progress": PROGRESS(2) });
    renderWithApp(<HomeScreen {...PROPS} />);
    expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent(words.greeting);
    expect(screen.getByText(words.fund)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: words.agents })).toHaveTextContent("5 / 10");
    expect(screen.getByRole("region", { name: words.cap })).toHaveTextContent("25%");
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "25");
    expect(await screen.findByText(t("learn.firstDay.progress", { done: 2, total: 3 }, locale))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: words.talk })).toBeInTheDocument();
    expect(screen.queryByText(/pr.xima clase|next class|cohorte|cohort/i)).not.toBeInTheDocument();
  });
});

describe("Home states", () => {
  it("asks to define the weekly allowance when there is none", async () => {
    mockApi({ "GET /api/home": { ready: true, owner_name: "", fund_name: "", engine: "claude_code", claude_status: "no_session", agents: { active: 0, total: 0 }, projects: 0, usage: { used: 0, cap: null, pct: null } }, "GET /api/learn/progress": PROGRESS(0) });
    renderWithApp(<HomeScreen {...PROPS} />);
    expect(await screen.findByText(t("home.cap.unset", undefined, "es"))).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(/^Buen/);
    expect(screen.getByText(t("home.claude.no_session", undefined, "es"))).toBeInTheDocument();
    expect(screen.queryByText(/^Tu fondo:/)).not.toBeInTheDocument();
  });

  it("explains that the database is not ready yet", async () => {
    mockApi({ "GET /api/home": { ready: false } });
    renderWithApp(<HomeScreen {...PROPS} />);
    expect(await screen.findByText(t("home.notReady.title", undefined, "es"))).toBeInTheDocument();
  });

  it("shows the error with retry", async () => {
    mockApi({ "GET /api/home": failure(500, "Home failed") });
    renderWithApp(<HomeScreen {...PROPS} />);
    await waitFor(() => expect(screen.getByText("Home failed")).toBeInTheDocument());
  });
});
