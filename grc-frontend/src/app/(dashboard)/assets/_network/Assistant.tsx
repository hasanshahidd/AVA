'use client';

/** "Ask about your network": a side panel next to the network views (never over the tab bar or the page's own
 * buttons). Answers come from CAIVA's network data; actions that change something wait for an explicit Confirm. */
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowRight, Check, Info, Loader2, SendHorizontal, Sparkles, X } from 'lucide-react';
import { apiClient } from '@/lib/api';
import { errText } from '@/lib/netsvcApi';
import { CARD_SHADOW } from '../../dashboard/_components/kit';

interface Action { tool: 'acknowledge_alarm' | 'open_maintenance' | 'create_ticket'; args: Record<string, unknown>; label: string; confirm: string }
interface Answer { answer: string; ai: boolean; note: string | null; links: { label: string; href: string }[]; actions: Action[]; used: string[] }
type Msg = { role: 'user'; text: string } | { role: 'assistant'; a: Answer } | { role: 'error'; text: string };

const api = {
  status: () => apiClient.get<{ ai: boolean; note: string | null }>('/netsvc/assistant/status').then((r) => r.data),
  ask: (question: string, history: { role: 'user' | 'assistant'; content: string }[]) =>
    apiClient.post<Answer>('/netsvc/assistant/ask', { question, history }).then((r) => r.data),
  act: (a: Action) => apiClient.post<{ ok: boolean; message: string }>('/netsvc/assistant/act', { tool: a.tool, args: a.args }).then((r) => r.data),
};

const EXAMPLES = ['What is wrong on the network right now?', 'Who uses the most Internet today?', 'Is the Email service OK this week?',
  'How does traffic get from srv-db-01 to fin-pc-01?'];

export default function Assistant({ onClose }: { onClose: () => void }) {
  const status = useQuery({ queryKey: ['netsvc', 'assistant', 'status'], queryFn: api.status, staleTime: 60_000 });
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState('');
  const end = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const ask = useMutation({
    mutationFn: (q: string) => api.ask(q, msgs.flatMap((m): { role: 'user' | 'assistant'; content: string }[] =>
      m.role === 'user' ? [{ role: 'user', content: m.text }] : m.role === 'assistant' ? [{ role: 'assistant', content: m.a.answer }] : []).slice(-8)),
    onSuccess: (a) => setMsgs((m) => [...m, { role: 'assistant', a }]),
    onError: (e) => setMsgs((m) => [...m, { role: 'error', text: errText(e, 'Could not get an answer. Try again in a moment.') }]),
  });
  useEffect(() => { end.current?.scrollIntoView({ block: 'nearest' }); }, [msgs, ask.isPending]);
  useEffect(() => { input.current?.focus(); }, []);
  const send = (q: string) => {
    const t = q.trim();
    if (!t || ask.isPending) return;
    setMsgs((m) => [...m, { role: 'user', text: t }]);
    setText('');
    ask.mutate(t);
  };
  const s = status.data;
  return (
    <aside aria-label="Network assistant" className={`flex max-h-[calc(100vh-180px)] min-h-[420px] flex-col overflow-hidden rounded-[14px] bg-white xl:sticky xl:top-4 ${CARD_SHADOW}`}>
      <header className="flex items-center gap-2 border-b border-[#EEF1F5] px-4 py-3">
        <Sparkles size={16} className="shrink-0 text-[#28578F]" aria-hidden />
        <div className="min-w-0 flex-1">
          <h2 className="m-0 truncate !text-[14px] font-semibold text-[#0F172A]">Ask about your network</h2>
          <p className="m-0 truncate text-[11.5px] text-[#64748B]">{s?.ai ? 'AI answers from your live network data' : 'Answers from your live network data'}</p>
        </div>
        <button type="button" onClick={onClose} aria-label="Close the assistant" className="grid h-8 w-8 shrink-0 place-items-center rounded-[8px] text-[#64748B] hover:bg-[#F1F5F9]"><X size={16} /></button>
      </header>

      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-4 py-3" aria-live="polite">
        {s && !s.ai && !msgs.length && <p className="m-0 flex gap-2 rounded-[10px] bg-[#EEF4FB] px-3 py-2 text-[12px] leading-relaxed text-[#1E3A5F]"><Info size={14} className="mt-0.5 shrink-0" aria-hidden />
          <span>I can answer the common questions straight from your network data. For free-form questions, an admin can connect an AI provider in Administration → AI provider.</span></p>}
        {!msgs.length && <div className="flex flex-col gap-2">
          <p className="m-0 text-[12.5px] text-[#334155]">Ask in plain words. For example:</p>
          {EXAMPLES.map((q) => <button key={q} type="button" onClick={() => send(q)}
            className="rounded-[10px] border border-[#E2E8F0] px-3 py-2 text-left text-[12.5px] text-[#28578F] hover:bg-[#F8FAFC]">{q}</button>)}
        </div>}
        {msgs.map((m, i) => m.role === 'user'
          ? <p key={i} className="m-0 max-w-[85%] self-end whitespace-pre-wrap break-words rounded-[12px] bg-[#28578F] px-3 py-2 text-[12.5px]" style={{ color: '#fff' }}>{m.text}</p>
          : m.role === 'error' ? <p key={i} role="alert" className="m-0 rounded-[10px] bg-[#FEF2F2] px-3 py-2 text-[12.5px] text-[#991B1B]">{m.text}</p>
          : <AnswerCard key={i} a={m.a} />)}
        {ask.isPending && <p className="m-0 inline-flex items-center gap-2 text-[12.5px] text-[#64748B]"><Loader2 size={14} className="animate-spin" aria-hidden />Looking at the network…</p>}
        <div ref={end} />
      </div>

      <form className="flex items-end gap-2 border-t border-[#EEF1F5] px-3 py-3" onSubmit={(e) => { e.preventDefault(); send(text); }}>
        <label className="sr-only" htmlFor="netassist-q">Your question</label>
        <textarea id="netassist-q" ref={input} rows={2} value={text} maxLength={1000} onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(text); } }}
          placeholder="Why is access-sw-03 down?" className="min-w-0 flex-1 resize-none rounded-[10px] border border-[#D7DCE3] px-3 py-2 text-[12.5px] outline-none focus:border-[#28578F]" />
        <button type="submit" disabled={!text.trim() || ask.isPending} aria-label="Ask" style={{ color: '#fff' }}
          className="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[#28578F] hover:bg-[#1F4673] disabled:opacity-50"><SendHorizontal size={15} /></button>
      </form>
    </aside>);
}

function AnswerCard({ a }: { a: Answer }) {
  return (
    <div className="flex flex-col gap-2 rounded-[12px] border border-[#E2E8F0] bg-[#FCFDFE] px-3 py-2.5">
      <div className="whitespace-pre-wrap break-words text-[12.5px] leading-relaxed text-[#0F172A]">{a.answer}</div>
      {a.note && <p className="m-0 text-[11.5px] text-[#64748B]">{a.note}</p>}
      {!!a.links.length && <div className="flex flex-wrap gap-1.5">{a.links.map((l) => (
        <Link key={l.href} href={l.href} title={l.label} className="inline-flex max-w-full items-center gap-1 rounded-full bg-[#EAF1F9] px-2.5 py-1 text-[12px] font-medium text-[#28578F] hover:bg-[#DCE8F5]">
          <span className="truncate">{l.label}</span><ArrowRight size={12} className="shrink-0" aria-hidden /></Link>))}</div>}
      {a.actions.map((x) => <ActionRow key={`${x.tool}-${JSON.stringify(x.args)}`} x={x} />)}
    </div>);
}

function ActionRow({ x }: { x: Action }) {
  const qc = useQueryClient();
  const [asking, setAsking] = useState(false);
  const m = useMutation({ mutationFn: () => api.act(x), onSuccess: () => qc.invalidateQueries({ queryKey: ['netmon'] }) });
  if (m.isSuccess) return <p role="status" className="m-0 inline-flex items-center gap-1.5 text-[12px] text-[#166534]"><Check size={13} aria-hidden />{m.data.message}</p>;
  return (
    <div className="flex flex-col gap-1.5 rounded-[10px] border border-dashed border-[#CBD5E1] px-2.5 py-2">
      {!asking ? <button type="button" onClick={() => setAsking(true)} title={x.label}
          className="truncate text-left text-[12px] font-semibold text-[#28578F] hover:underline">{x.label}…</button>
        : <>
          <p className="m-0 text-[12px] text-[#334155]"><b>{x.label}?</b> {x.confirm}</p>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => m.mutate()} disabled={m.isPending} style={{ color: '#fff' }}
              className="inline-flex h-8 items-center rounded-[9px] bg-[#28578F] px-3 text-[12px] font-semibold disabled:opacity-50">{m.isPending ? 'Working…' : 'Confirm'}</button>
            <button type="button" onClick={() => setAsking(false)} className="inline-flex h-8 items-center rounded-[9px] border border-[#D7DCE3] bg-white px-3 text-[12px] font-medium text-[#334155]">Cancel</button>
          </div>
          {m.isError && <p role="alert" className="m-0 text-[12px] text-[#991B1B]">{errText(m.error, 'That did not work. Try again, or do it from the Alarms tab.')}</p>}
        </>}
    </div>);
}
