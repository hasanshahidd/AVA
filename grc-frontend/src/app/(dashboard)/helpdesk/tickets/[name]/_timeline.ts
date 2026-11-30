// r14 (owner, prod #82): system events fold into ONE line on the ticket timeline, and repeated team moves (the
// ping-pong the owner saw) into one "Team changed N times" group. Pure, so scripts/ticketView.selfcheck.mjs checks
// it in node. Private file: not a route.

const TEAM_MOVE = /(^|\b)(moved to team|moved to |cleared team)/i;
const KINDS: [string, RegExp][] = [
  ["escalations", /escalat/i],
  ["team moves", TEAM_MOVE],
  ["assignments", /assign/i],
  ["status changes", /status|resolved|closed|reopen|in progress/i],
];
/** Runs of at least this many team moves in a row become one group. */
export const GROUP_MIN = 3;

export type SystemRow = { kind: "one"; index: number } | { kind: "group"; indexes: number[] };

export const isTeamMove = (text: string) => TEAM_MOVE.test(text);

/** "21 system events (escalations, team moves)". */
export function systemSummary(texts: string[]): string {
  const n = texts.length;
  const kinds = KINDS.filter(([, re]) => texts.some((x) => re.test(x))).map(([k]) => k).slice(0, 3);
  return `${n} system event${n === 1 ? "" : "s"}${kinds.length ? ` (${kinds.join(", ")})` : ""}`;
}

/** The events in order, with each run of GROUP_MIN+ consecutive team moves folded into one group. */
export function foldSystem(texts: string[]): SystemRow[] {
  const out: SystemRow[] = [];
  let run: number[] = [];
  const flush = () => {
    if (run.length >= GROUP_MIN) out.push({ kind: "group", indexes: run });
    else run.forEach((index) => out.push({ kind: "one", index }));
    run = [];
  };
  texts.forEach((x, i) => { if (isTeamMove(x)) run.push(i); else { flush(); out.push({ kind: "one", index: i }); } });
  flush();
  return out;
}
