import type { AnswerInput, AnswerValue, QuestionState } from "./types";

/** The longest note the server keeps for one answer. */
const NOTE_MAX = 1000;

const VALUE = "no\\s+aplica|not\\s+applicable|n\\/a|na|s[i\u00ed]|yes|no";
/** "1 si", "2. no: no guarde el periodo", "3) no aplica", "4 - yes, checked twice": the number of the question, its answer and an optional note after a separator. */
const NUMBERED = new RegExp(`^(\\d{1,3})\\s*[.):\\-]?\\s*(${VALUE})(?![\\p{L}\\d])\\s*\\.?\\s*(?:[:,;\\-]\\s*(.+))?$`, "iu");
/** Only the answer, with nothing else: it is read as the answer to the question when just one is open. */
const BARE = new RegExp(`^(${VALUE})\\s*\\.?$`, "iu");

function valueOf(word: string): AnswerValue {
  const w = word.toLowerCase().replace(/\s+/g, " ");
  if (w === "yes" || w === "si" || w === "s\u00ed") return "yes";
  if (w === "no") return "no";
  return "na";
}

/**
 * SPEC-049: the owner answers the questions of the creator by writing in the chat. A message is an answer only when EVERY line of it
 * has the shape "number answer [: note]" with a number of a question that is open (or the bare answer when just one is open);
 * anything else is a normal message for the creator and returns null.
 */
export function parseChatAnswers(text: string, asking: readonly QuestionState[]): AnswerInput[] | null {
  if (asking.length === 0) return null;
  const lines = text.split(/\r?\n/).map((line) => line.trim()).filter((line) => line.length > 0);
  if (lines.length === 0) return null;
  if (lines.length === 1 && asking.length === 1) {
    const bare = BARE.exec(lines[0] as string);
    if (bare) return [{ key: (asking[0] as QuestionState).key, value: valueOf(bare[1] as string) }];
  }
  const seen = new Set<number>();
  const out: AnswerInput[] = [];
  for (const line of lines) {
    const found = NUMBERED.exec(line);
    if (!found) return null;
    const number = Number(found[1]);
    const question = asking[number - 1];
    if (!question || seen.has(number)) return null;
    seen.add(number);
    const note = (found[3] ?? "").trim().slice(0, NOTE_MAX);
    const value = valueOf(found[2] as string);
    out.push(note ? { key: question.key, value, note } : { key: question.key, value });
  }
  return out;
}
