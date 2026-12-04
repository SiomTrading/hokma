import { useI18n } from "@/i18n";
import { setChatStart } from "@/screens/chat/start";
import { useShell } from "@/shell/useShell";
import { newDraftId } from "@/shell/tabsStorage";

type Shell = ReturnType<typeof useShell>;
type Translate = ReturnType<typeof useI18n>["t"];

/**
 * "+ Create desk": opens a new chat with a first message that asks Hokma to talk the desk through (what to trade, the style, the agents and the rules),
 * to show the summary and to create it only after the owner says yes. There is no form: the chat is the only way (SPEC-036, D5).
 */
export function askHokmaForDesk(shell: Shell, t: Translate): void {
  const draft = newDraftId();
  setChatStart(draft, t("desks.hokma.start"));
  shell.openScreen("chat", { draft });
  shell.toast({ tone: "info", text: t("desks.hokma.toast") });
}
