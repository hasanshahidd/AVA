'use client';

/** One step of a chat (a tool call, or the AI's thinking) as one row of a folded run, the way the AI app lists it: a
 *  plain description ("Read _chat.tsx", "Ran the type check"), how long it took and whether it failed; opened, what it
 *  was asked and what came back. Works for any AI app: a tool it does not know shows its name and first argument.
 *  Private to the chat. */
import { useId, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import type { ChatItem } from '../../_api';
import { Deletable } from './_delete';
import { ms } from '../../_ui';

export type ToolCall = { id: string; tool: string; input?: ChatItem; output?: ChatItem };

/** A duration as people say it: "0.4 s", "7 s", "3 min", "2 h 5 min". */
export const dur = (n?: number | null) => (n == null ? '—' : n < 1000 ? `${(n / 1000).toFixed(1)} s` : n < 60_000 ? `${Math.round(n / 1000)} s` : ms(n));

export const masked = (it: ChatItem) => [it.secrets_masked ? `${it.secrets_masked} secret${it.secrets_masked > 1 ? 's' : ''} hidden` : '',
  it.pii_masked ? 'personal data hidden' : '', it.truncated ? 'shortened' : ''].filter(Boolean).join(' · ');

/** "mcp__claude-in-chrome__computer" -> "computer (Chrome)", "mcp__ccd_turn__update_plan" -> "update_plan (Claude app task list)". */
// the Claude desktop app's own tools and browsers, by what a reader knows them as
const KNOWN_SERVERS: Record<string, string> = {
  Claude_Browser: "Claude app's built-in browser", 'claude-in-chrome': 'Chrome, via the Claude extension',
  ccd_turn: 'Claude app task list', ccd_session: 'Claude app sessions', ccd_session_mgmt: 'Claude app sessions',
  ccd_view: 'Claude app window', ccd_settings: 'Claude app settings', playwright: 'Playwright browser',
  'computer-use': 'screen control',
};
function serverLabel(server: string): string {
  if (KNOWN_SERVERS[server]) return KNOWN_SERVERS[server];
  if (/^[0-9a-f]{8}-[0-9a-f]{4}-/i.test(server)) return 'connector';
  const words = server.replace(/^plugin_[^_]+_/, '').replace(/[_-]+/g, ' ').trim();
  const short = words.replace(/^claude in /i, '');
  return short === words ? words : short.charAt(0).toUpperCase() + short.slice(1);
}
export function friendlyTool(raw: string): string {
  const m = /^mcp__(.+?)__(.+)$/.exec(raw);
  return m ? `${m[2]} (${serverLabel(m[1])})` : raw;
}

export const failedCall = (c: ToolCall) => (c.input?.tool_status ?? c.output?.tool_status) === 'error';
const oneLine = (s: string) => s.replace(/\s+/g, ' ').trim();
const firstLine = (s?: string) => s?.split('\n').find((l) => l.trim())?.trim();

type Arg = (key: string) => string | undefined;
const scalar = (v: unknown) => (typeof v === 'string' ? v : typeof v === 'number' || typeof v === 'boolean' ? String(v)
  : Array.isArray(v) && v.length && v.every((x) => typeof x === 'number') ? `(${v.join(', ')})` : undefined);

/** The tool's arguments by name. Input cut at 8 KB is no longer JSON: its whole string fields are still read by pattern. */
export function argsOf(text: string): { arg: Arg; firstString: () => string | undefined } {
  let obj: Record<string, unknown> | null = null;
  try {
    const v: unknown = JSON.parse(text);
    if (v && typeof v === 'object' && !Array.isArray(v)) obj = v as Record<string, unknown>;
  } catch { /* not JSON (cut short): read by pattern below */ }
  if (obj) {
    const o = obj;
    return { arg: (k) => scalar(o[k]), firstString: () => Object.values(o).find((v): v is string => typeof v === 'string' && !!v.trim()) };
  }
  const field = (k: string) => new RegExp(`"${k}"\\s*:\\s*("(?:[^"\\\\]|\\\\.)*"|-?\\d+(?:\\.\\d+)?|true|false)`).exec(text)?.[1];
  const decode = (raw?: string) => {
    if (raw == null) return undefined;
    try { return String(JSON.parse(raw)); } catch { return raw; }
  };
  return { arg: (k) => decode(field(k)), firstString: () => decode(/"[\w-]+"\s*:\s*("(?:[^"\\]|\\.)*")/.exec(text)?.[1]) };
}
export const argOf = (c: ToolCall, key: string) => argsOf(c.input?.text ?? '').arg(key);

export const SUB_TOOLS = ['Agent', 'Task'];
export type StepKind = 'cmd' | 'read' | 'edit' | 'search' | 'web' | 'agent' | 'other';
/** What kind of step a tool is, for the run's summary ("Ran 3 commands, read 2 files"); any app's tool names. */
export function kindOf(tool: string): StepKind {
  if (['Bash', 'PowerShell', 'BashOutput', 'KillShell'].includes(tool) || /shell|exec_command|run_in_terminal|run_command/i.test(tool)) return 'cmd';
  if (['Read', 'NotebookRead'].includes(tool) || /read_file|view_file/i.test(tool)) return 'read';
  if (['Edit', 'MultiEdit', 'Write', 'NotebookEdit'].includes(tool) || /apply_patch|write_file|replace|edit_file|create_file/i.test(tool)) return 'edit';
  if (['Grep', 'Glob'].includes(tool) || /search|grep|glob|find|list_dir/i.test(tool)) return 'search';
  if (['WebFetch', 'WebSearch'].includes(tool) || /browser|navigate|chrome|playwright|fetch|screenshot|computer/i.test(tool)) return 'web';
  if (SUB_TOOLS.includes(tool)) return 'agent';
  return 'other';
}

const base = (path: string) => path.slice(Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\')) + 1);
const cut = (s: string, n = 160) => (s.length > n ? `${s.slice(0, n).trimEnd()}…` : s);

/** The step in plain words, as the app writes it: the AI's own description of a command when it gave one. */
export function plainStep(c: ToolCall): string {
  const { arg, firstString } = argsOf(c.input?.text ?? '');
  const name = c.tool.replace(/^mcp__.+?__/, '');
  const low = name.toLowerCase();
  const path = arg('file_path') ?? arg('notebook_path') ?? arg('path') ?? arg('filePath');
  const kind = kindOf(c.tool);
  if (kind === 'cmd') {
    const d = arg('description') ?? arg('justification');
    if (d) return cut(d.charAt(0).toUpperCase() + d.slice(1));
    const cmd = arg('command') ?? arg('cmd') ?? firstString();
    return cmd ? `Ran ${cut(oneLine(cmd), 120)}` : 'Ran a command';
  }
  if (c.tool === 'Read' || (kind === 'read' && path)) return path ? `Read ${base(path)}` : 'Read a file';
  if (c.tool === 'Write') return path ? `Wrote ${base(path)}` : 'Wrote a file';
  if (kind === 'edit') return path ? `Edited ${base(path)}` : 'Edited a file';
  if (c.tool === 'Grep' || c.tool === 'Glob') return `Searched for ${cut(arg('pattern') ?? '', 80)}${arg('path') ? ` in ${base(arg('path') ?? '')}` : ''}`;
  if (c.tool === 'WebSearch') return `Searched the web for ${cut(arg('query') ?? '', 100)}`;
  if (c.tool === 'WebFetch' || low.includes('navigate')) return arg('url') ? `Opened ${cut(arg('url') ?? '', 100)}` : 'Opened a page';
  if (low.includes('screenshot') || arg('action') === 'screenshot') return 'Captured the page';
  if (low === 'computer' || low.includes('click')) return cut(arg('action_summary') ?? arg('text') ?? arg('action') ?? 'Used the page');
  if (low.includes('javascript') || low.includes('evaluate')) return 'Ran page script';
  if (low === 'read_page' || low === 'get_page_text' || low === 'find') return 'Read the page';
  if (low.includes('plan') || low === 'todowrite') return 'Updated the plan';
  if (c.tool === 'SendMessage') {
    // never a pipe / socket address or a bare agent id: who it went to, in words
    const to = arg('to');
    const who = !to ? '' : /^(uds:|bridge:|\\\\|\/)/i.test(to) || /pipe/i.test(to) ? 'another session' : /^a?[0-9a-f]{12,}$/i.test(to) ? 'a sub-agent' : to;
    return `Sent a message${who ? ` to ${who}` : ''}`;
  }
  if (SUB_TOOLS.includes(c.tool)) return arg('description') ?? cut(firstLine(arg('prompt')) ?? 'Sub-agent');
  const s = firstString();
  return s ? `${friendlyTool(c.tool)}: ${cut(oneLine(s), 120)}` : friendlyTool(c.tool);
}

function pretty(text: string): string {
  try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; }
}

const pre = 'm-0 max-h-[320px] overflow-auto whitespace-pre-wrap rounded-md p-2 font-mono text-[11.5px] [overflow-wrap:anywhere]';

/** What the step was asked (a command as the command itself) and what came back. */
export function CallDetail({ c }: { c: ToolCall }) {
  const cmd = kindOf(c.tool) === 'cmd' ? argOf(c, 'command') ?? argOf(c, 'cmd') : undefined;
  const parts = [c.input && { it: c.input, label: cmd ? 'Command' : 'Input', text: cmd ?? pretty(c.input.text) },
    c.output && { it: c.output, label: 'Output', text: c.output.text }].filter((x): x is { it: ChatItem; label: string; text: string } => !!x);
  return (
    <div className="flex flex-col gap-1.5" data-chat="step-detail">
      {parts.map((p) => (
        <div key={p.label} className="min-w-0">
          <p className="m-0 mb-0.5 text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>{p.label}{masked(p.it) ? ` · ${masked(p.it)}` : ''}</p>
          <pre className={pre} style={{ color: T.text, background: '#F6F7F9' }}>{p.text || '(empty)'}</pre>
        </div>
      ))}
      {!parts.length && <p className="m-0 text-[11.5px]" style={{ color: T.faint }}>No input or output was kept for this step.</p>}
    </div>
  );
}

/** One row of an opened run: the step in plain words and ›; a click shows its command / input and output below. */
export function StepRow({ c }: { c: ToolCall }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const failed = failedCall(c);
  const took = c.input?.tool_ms ?? c.output?.tool_ms;
  const text = plainStep(c);
  return (
    <li className="min-w-0 border-t first:border-t-0" style={{ borderColor: T.line }} data-chat="tool" data-chat-failed={failed || undefined}>
      <Deletable ids={[c.input?.id, c.output?.id].filter((x): x is number => x != null)} what="tool step" small>
        <button type="button" onClick={() => setOpen((v) => !v)} aria-expanded={open} aria-controls={id}
          className={`flex w-full min-w-0 items-center gap-2 px-3 py-1.5 text-left text-[12.5px] hover:bg-[#F6F7F9] ${focusRing}`} style={{ color: T.ink2 }}>
          <span className="min-w-0 flex-1 truncate" title={`${friendlyTool(c.tool)}: ${text}`}>{text}</span>
          {failed && <span className="shrink-0 text-[11px] font-semibold" style={{ color: T.danger }}>failed</span>}
          {took ? <span className="shrink-0 text-[11px] tabular-nums" style={{ color: T.faint }}>{dur(took)}</span> : null}
          {open ? <ChevronDown size={13} className="shrink-0" aria-hidden style={{ color: T.faint }} /> : <ChevronRight size={13} className="shrink-0" aria-hidden style={{ color: T.faint }} />}
        </button>
        {open && <div id={id} className="min-w-0 px-3 pb-2"><CallDetail c={c} /></div>}
      </Deletable>
    </li>
  );
}
