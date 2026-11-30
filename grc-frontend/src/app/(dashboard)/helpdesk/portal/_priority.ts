// The portal's two plain questions and what they send to the priority matrix (impact x urgency, the same
// grid a ticket gets on create: backend tickets.priority_from_matrix). "Who is affected?" is the impact and
// "How urgent?" the urgency, so every priority P1-P5 is reachable (the old page sent impact = urgency).
// Pure: checked by scripts/helpdesk-nav.selftest.mjs. Private file: not a route.

export type Level = "low" | "medium" | "high";
/** An answer the requester may not have given yet (""): "Who is affected?" starts unanswered and is required. */
export type Answer = Level | "";
export type Choice = { value: Level; label: string; hint: string };

export const AFFECTED: Choice[] = [
  { value: "low", label: "Just me", hint: "Only I am affected" },
  { value: "medium", label: "My team", hint: "Several colleagues or my team" },
  { value: "high", label: "The whole branch or many people", hint: "A branch, a department or lots of customers" },
];
export const URGENCY: Choice[] = [
  { value: "low", label: "Whenever", hint: "It's not blocking me" },
  { value: "medium", label: "Soon", hint: "It's slowing me down" },
  { value: "high", label: "Right away", hint: "I can't work until it's fixed" },
];
/** For a request ("Who is it for?" / "How soon do you need it?") the same values in request words. */
export const FOR_WHOM: Choice[] = [
  { value: "low", label: "Just me", hint: "It's for me" },
  { value: "medium", label: "My team", hint: "Several colleagues need it" },
  { value: "high", label: "The whole branch or many people", hint: "A branch or department relies on it" },
];
export const HOW_SOON: Choice[] = [
  { value: "low", label: "Whenever", hint: "No deadline" },
  { value: "medium", label: "Soon", hint: "Within the next few days" },
  { value: "high", label: "Right away", hint: "I can't work without it" },
];

const LEVELS: readonly string[] = ["low", "medium", "high"];
/** A stored or AI value as a level; anything else falls back (never sent raw). */
export function asLevel(v: unknown, fallback: Level): Level;
export function asLevel(v: unknown, fallback: Answer): Answer;
export function asLevel(v: unknown, fallback: Answer): Answer {
  return typeof v === "string" && LEVELS.includes(v.trim().toLowerCase()) ? (v.trim().toLowerCase() as Level) : fallback;
}

/** The matrix input for the two answers: impact from who is affected, urgency from how urgent. */
export const matrixInput = (affected: Answer, urgency: Answer) => ({ impact: affected, urgency });

export const choiceLabel = (list: Choice[], v: string) => list.find((c) => c.value === v)?.label ?? "Not answered yet";

/** "first response within 1h, resolution within 8h (business hours)" from GET /helpdesk/priority-preview. */
export function slaSentence(p: { response?: string | null; resolution?: string | null; window?: string | null }): string {
  const parts = [p.response && `first response within ${p.response}`, p.resolution && `resolution within ${p.resolution}`]
    .filter(Boolean).join(", ");
  return parts ? `${parts}${p.window ? ` (${p.window})` : ""}` : "";
}
