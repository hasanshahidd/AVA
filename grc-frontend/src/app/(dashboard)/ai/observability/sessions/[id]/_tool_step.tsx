'use client';

/** One tool call of a chat as one line: icon, tool, what it was asked in a few words (the command, the file, the URL,
 *  the click), how long it took and whether it failed; opened, the full input and output. Private to the chat. */
import { useId, useState } from 'react';
import {
  Bot, ChevronDown, ChevronRight, FilePen, FileText, Globe, ListChecks, MousePointerClick, PanelRightOpen, Plug, Search, Send, Terminal, Wrench, type LucideIcon,
} from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import type { ChatItem } from '../../_api';
import { Deletable } from './_delete';
import { ms } from '../../_ui';

export type ToolCall = { id: string; tool: string; input?: ChatItem; output?: ChatItem };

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
const PREVIEW = 120;
const oneLine = (s: string) => s.replace(/\s+/g, ' ').trim();

type Arg = (key: string) => string | undefined;
const scalar = (v: unknown) => (typeof v === 'string' ? v : typeof v === 'number' || typeof v === 'boolean' ? String(v)
  : Array.isArray(v) && v.length && v.every((x) => typeof x === 'number') ? `(${v.join(', ')})` : undefined);

/** The tool's arguments by name. Input cut at 8 KB is no longer JSON: its whole string fields are still read by pattern. */
function argsOf(text: string): { arg: Arg; firstString: () => string | undefined } {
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

/** The key detail shown on the line: `strong` in bold (a file's name), then `text` (muted, monospace when code). */
type Detail = { prefix?: string; strong?: string; text?: string; mono?: boolean };

const firstLine = (s?: string) => s?.split('\n').find((l) => l.trim())?.trim();
function fileDetail(path: string, range?: string): Detail {
  const cut = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
  return { strong: path.slice(cut + 1) + (range ? ` ${range}` : ''), text: cut >= 0 ? path.slice(0, cut + 1) : undefined, mono: true };
}
function readRange(a: Arg): string | undefined {
  const from = Number(a('offset')), n = Number(a('limit'));
  if (from > 0 && n > 0) return `lines ${from}–${from + n - 1}`;
  if (from > 0) return `from line ${from}`;
  return n > 0 ? `first ${n} lines` : undefined;
}

/** What the call was asked, by tool; any other tool: its first text argument, else the start of its input. */
function detailOf(c: ToolCall): Detail {
  const text = c.input?.text ?? '';
  const { arg, firstString } = argsOf(text);
  const name = c.tool.replace(/^mcp__.+?__/, '');
  const low = name.toLowerCase();
  const path = arg('file_path') ?? arg('notebook_path');
  // the AI's own words for the command when it wrote some (Claude Code does); the command itself shows when opened
  if (['Bash', 'PowerShell'].includes(c.tool) && arg('description')) return { text: arg('description') };
  if (['Bash', 'PowerShell'].includes(c.tool) && arg('command')) return { text: oneLine(arg('command') ?? ''), mono: true };
  if (['Read', 'Edit', 'MultiEdit', 'Write', 'NotebookEdit'].includes(c.tool) && path) return fileDetail(path, c.tool === 'Read' ? readRange(arg) : undefined);
  if (['Grep', 'Glob'].includes(c.tool) && arg('pattern')) return { strong: arg('pattern'), text: arg('path') ? `in ${arg('path')}` : undefined, mono: true };
  if (['Agent', 'Task'].includes(c.tool)) return { prefix: 'Sub-agent:', strong: arg('description') ?? firstLine(arg('prompt')), text: arg('subagent_type') };
  if (c.tool === 'SendMessage') return { prefix: arg('to') ? `to ${arg('to')}:` : undefined, text: firstLine(arg('message') ?? arg('content')) };
  if (c.tool === 'WebSearch' || low === 'find') return { text: arg('query'), mono: false };
  if (c.tool === 'WebFetch' || low.includes('navigate')) return { text: arg('url'), mono: true };
  if (low.includes('computer') || low.includes('click')) {
    const what = arg('action_summary') ?? arg('text') ?? arg('coordinate') ?? arg('ref');
    return { strong: arg('action'), text: what };
  }
  if (low.includes('javascript')) return { text: firstLine(arg('text') ?? arg('code') ?? arg('script')), mono: true };
  if (low.includes('plan') || low === 'todowrite') return { text: 'Updated the plan' };
  const s = firstString();
  return s ? { text: oneLine(s).slice(0, 300) } : { text: oneLine(text).slice(0, PREVIEW), mono: true };
}

function iconOf(tool: string): LucideIcon {
  const low = tool.toLowerCase();
  if (['Bash', 'PowerShell'].includes(tool)) return Terminal;
  if (tool === 'Read') return FileText;
  if (['Edit', 'MultiEdit', 'Write', 'NotebookEdit'].includes(tool)) return FilePen;
  if (['Grep', 'Glob'].includes(tool) || low.endsWith('__find')) return Search;
  if (['Agent', 'Task'].includes(tool)) return Bot;
  if (tool === 'SendMessage') return Send;
  if (['WebFetch', 'WebSearch'].includes(tool) || low.includes('navigate')) return Globe;
  if (low.includes('computer') || low.includes('click')) return MousePointerClick;
  if (low.includes('plan') || tool === 'TodoWrite') return ListChecks;
  return tool.startsWith('mcp__') ? Plug : Wrench;
}

export function CallDetail({ c }: { c: ToolCall }) {
  return (
    <div className="flex flex-col gap-1.5">
      {[c.input, c.output].filter((x): x is ChatItem => !!x).map((it) => (
        <div key={it.role} className="min-w-0">
          <p className="m-0 mb-0.5 text-[10.5px] font-semibold uppercase tracking-[.04em]" style={{ color: T.muted }}>
            {it.role === 'tool_input' ? 'Asked' : 'Result'}{masked(it) ? ` · ${masked(it)}` : ''}
          </p>
          <pre className="m-0 max-h-[320px] overflow-auto whitespace-pre-wrap rounded bg-[#F8FAFC] p-2 font-mono text-[11.5px] [overflow-wrap:anywhere]" style={{ color: T.text }}>
            {it.role === 'tool_input' ? pretty(it.text) : it.text}
          </pre>
        </div>
      ))}
      {!c.input && !c.output && <p className="m-0 text-[11.5px]" style={{ color: T.faint }}>No input or result was kept for this step.</p>}
    </div>
  );
}

function pretty(text: string): string {
  try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; }
}

function DetailText({ d }: { d: Detail }) {
  const full = [d.prefix, d.strong, d.text].filter(Boolean).join(' ');
  if (!full) return <span className="min-w-0 flex-1" />;
  return (
    <span className="min-w-0 flex-1 truncate" title={full}>
      {d.prefix && <span style={{ color: T.muted }}>{d.prefix} </span>}
      {d.strong && <span className={`font-semibold ${d.mono ? 'font-mono text-[11.5px]' : ''}`} style={{ color: T.text }}>{d.strong} </span>}
      {d.text && <span className={d.mono ? 'font-mono text-[11.5px]' : ''} style={{ color: T.muted }}>{d.text}</span>}
    </span>
  );
}

/** The line's content: icon, tool, what it was asked, how long, failed. */
export function StepSummary({ c, note }: { c: ToolCall; note?: string }) {
  const failed = failedCall(c);
  const toolMs = c.input?.tool_ms ?? c.output?.tool_ms;
  const Icon = iconOf(c.tool);
  return (
    <>
      <Icon size={13} className="shrink-0" aria-hidden style={{ color: failed ? T.danger : T.warning }} />
      <span className="max-w-[45%] shrink-0 truncate font-semibold" style={{ color: T.ink2 }} title={c.tool}>{friendlyTool(c.tool)}</span>
      <DetailText d={detailOf(c)} />
      {note && <span className="shrink-0 text-[11px]" style={{ color: T.base }}>{note}</span>}
      {toolMs ? <span className="shrink-0 text-[11px] tabular-nums" style={{ color: T.muted }}>{ms(toolMs)}</span> : null}
      {failed && <span className="shrink-0 rounded-full px-1.5 text-[10.5px] font-semibold" style={{ color: T.danger, background: '#FEE2E2' }}>failed</span>}
    </>
  );
}

/** One call, one line; opened: what it was asked and the result. With `onOpen` (a sub-agent's step) a click opens the side window instead. */
export function ToolStep({ c, note, onOpen }: { c: ToolCall; note?: string; onOpen?: () => void }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const failed = failedCall(c);
  const chevron = { size: 12, className: 'shrink-0', 'aria-hidden': true, style: { color: T.faint } } as const;
  return (
    <li className="min-w-0" data-chat="tool" data-chat-failed={failed || undefined}>
      <Deletable ids={[c.input?.id, c.output?.id].filter((x): x is number => x != null)} what="tool step" small>
        <button type="button" onClick={onOpen ?? (() => setOpen((v) => !v))}
          {...(onOpen ? { 'aria-haspopup': 'dialog' as const } : { 'aria-expanded': open, 'aria-controls': id })}
          className={`flex w-full min-w-0 items-center gap-1.5 rounded-md px-1.5 py-[3px] text-left text-[12px] ${failed ? 'hover:bg-[#FBE7E7]' : 'hover:bg-[#F1F4F6]'} ${focusRing}`}
          style={failed ? { background: '#FDF3F3' } : undefined}>
          {onOpen ? <PanelRightOpen {...chevron} /> : open ? <ChevronDown {...chevron} /> : <ChevronRight {...chevron} />}
          <StepSummary c={c} note={note} />
        </button>
        {open && <div id={id} className="mb-1.5 ml-5 mt-1 min-w-0"><CallDetail c={c} /></div>}
      </Deletable>
    </li>
  );
}
