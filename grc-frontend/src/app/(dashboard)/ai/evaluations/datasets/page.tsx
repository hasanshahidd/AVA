'use client';

/** LLM evaluation datasets (plan §8.22): the prompts experiments run. The built-in CAIVA baseline is read-only
 *  (duplicate it to edit a copy); your own datasets can be edited or replaced by a CSV / JSONL upload, and every
 *  change of the prompts is a new version (experiments keep the version they ran). ?open={id} selects one. */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  BookOpen, CheckCircle2, ChevronLeft, ChevronRight, Copy, Database, FileText, GraduationCap, Layers, Lock, Pencil, Plus, Search, Settings2, Trash2, Upload, User, X,
} from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing, T } from '@/lib/interactive/tokens';
import { ConfirmHost, confirmDialog } from '../../../helpdesk/_confirm';
import { api, catLabel, errText, KEYS, when, type Dataset, type DatasetFull, type Item } from '../_api';
import { Box, BTN, CatChip, catStyle, DENSE, EvalHeader, Failed, INPUT, Loading, PRIMARY, TD, Th, TH } from '../_ui';
import { blankItem, DatasetEditor, nextKey, UploadPanel, type Draft } from './_forms';

const UNCAT = 'uncategorised';
const catOf = (it: Item) => it.category || UNCAT;

/** A stacked bar of the categories' shares (decorative: the chips beside it carry the numbers). */
function CatBar({ cats, total, h = 8 }: { cats: [string, number][]; total: number; h?: number }) {
  return (
    <span className="flex w-full overflow-hidden rounded-full" style={{ height: h, background: T.track }} aria-hidden>
      {cats.map(([c, n]) => <span key={c} style={{ width: `${(n / Math.max(1, total)) * 100}%`, background: catStyle(c === UNCAT ? null : c).bar }} title={`${catLabel(c)}: ${n}`} />)}
    </span>
  );
}

/** One prompt read like a chat: system prompt, reference passages, the question, and the expected answer. */
function PromptViewer({ items, index, total, onMove, onClose }: { items: Item[]; index: number; total: number; onMove: (i: number) => void; onClose: () => void }) {
  const it = items[index];
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest('input, textarea, select')) return;
      if (e.key === 'ArrowRight' && index < items.length - 1) onMove(index + 1);
      if (e.key === 'ArrowLeft' && index > 0) onMove(index - 1);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [index, items.length, onMove]);
  if (!it) return null;
  const label = (icon: ReactNode, text: string, ink: string) => (
    <span className="mb-1 flex items-center gap-1.5 text-[10.5px] font-bold uppercase tracking-[.06em]" style={{ color: ink }}>{icon}{text}</span>
  );
  return (
    <RightSlidePanel isOpen onClose={onClose} width="w-full max-w-2xl" title={`Prompt ${index + 1}${it.id ? ` · ${it.id}` : ''}`} subtitle={`${catLabel(it.category)} · ${index + 1} of ${items.length}${items.length < total ? ` shown (of ${total})` : ''}`}
      footer={(
        <div className="flex items-center justify-between gap-2">
          <button type="button" onClick={() => onMove(index - 1)} disabled={index === 0} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}><ChevronLeft size={14} aria-hidden /> Previous</button>
          <span className="text-[11.5px]" style={{ color: T.muted }}>← → keys move between prompts</span>
          <button type="button" onClick={() => onMove(index + 1)} disabled={index >= items.length - 1} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Next <ChevronRight size={14} aria-hidden /></button>
        </div>
      )}>
      <div className="flex flex-col gap-3 text-[13px] leading-relaxed" data-ai-dataset-transcript={it.id}>
        <div className="flex flex-wrap items-center gap-2"><CatChip c={it.category} />{it.id && <code className="rounded px-1.5 text-[11px]" style={{ background: T.subtle, color: T.muted }}>{it.id}</code>}</div>
        {it.system && (
          <div className="rounded-xl border border-dashed px-3.5 py-2.5" style={{ borderColor: '#CBD5E1', background: '#F8FAFC' }} data-bubble="system">
            {label(<Settings2 size={12} aria-hidden />, 'System prompt: instructions the model gets first', T.muted)}
            <p className="m-0 whitespace-pre-wrap" style={{ color: T.ink2, overflowWrap: 'anywhere' }}>{it.system}</p>
          </div>
        )}
        {it.context.length > 0 && (
          <div className="flex flex-col gap-1.5" data-bubble="context">
            {label(<FileText size={12} aria-hidden />, `Reference passages (${it.context.length}): the answer must stick to these`, '#92400E')}
            {it.context.map((c, k) => (
              <div key={k} className="flex gap-2 rounded-lg border px-3 py-2" style={{ borderColor: '#FDE68A', background: '#FFFBEB' }}>
                <span className="grid h-5 w-5 shrink-0 place-items-center rounded text-[10.5px] font-bold" style={{ background: '#FDE68A', color: '#92400E' }} aria-hidden>{k + 1}</span>
                <p className="m-0 whitespace-pre-wrap text-[12.5px]" style={{ color: '#78350F', overflowWrap: 'anywhere' }}>{c}</p>
              </div>
            ))}
          </div>
        )}
        <div className="flex flex-col items-end" data-bubble="user">
          {label(<User size={12} aria-hidden />, 'The exam question (sent to the model)', T.base)}
          <div className="max-w-[88%] rounded-2xl rounded-tr-sm px-4 py-2.5 shadow-sm" style={{ background: `linear-gradient(135deg, ${T.base}, ${T.strong})`, color: '#fff' }}>
            <p className="m-0 whitespace-pre-wrap" style={{ color: '#fff', overflowWrap: 'anywhere' }}>{it.input}</p>
          </div>
        </div>
        <div className="flex flex-col items-start" data-bubble="expected">
          {label(<CheckCircle2 size={12} aria-hidden />, 'Expected answer: what a good reply should say', T.success)}
          {it.expected_output ? (
            <div className="max-w-[88%] rounded-2xl rounded-tl-sm border px-4 py-2.5" style={{ borderColor: '#A7F3D0', background: '#ECFDF5' }}>
              <p className="m-0 whitespace-pre-wrap" style={{ color: '#064E3B', overflowWrap: 'anywhere' }}>{it.expected_output}</p>
            </div>
          ) : (
            <p className="m-0 rounded-xl border border-dashed px-3 py-2 text-[12px]" style={{ borderColor: T.border, color: T.muted }}>No expected answer was written for this prompt; the judge marks the reply on its own merits.</p>
          )}
        </div>
      </div>
    </RightSlidePanel>
  );
}

function Stat({ icon, label, value, sub }: { icon: ReactNode; label: string; value: ReactNode; sub?: string }) {
  return (
    <div className="flex items-center gap-2.5 rounded-xl border bg-white px-3 py-2.5" style={{ borderColor: T.border }}>
      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg" style={{ background: T.soft, color: T.base }} aria-hidden>{icon}</span>
      <span className="flex min-w-0 flex-col">
        <span className="text-[11px] font-semibold uppercase tracking-[.05em]" style={{ color: T.muted }}>{label}</span>
        <span className="text-[18px] font-bold leading-tight tabular-nums" style={{ color: T.text }}>{value}</span>
        {sub && <span className="text-[11px]" style={{ color: T.muted }}>{sub}</span>}
      </span>
    </div>
  );
}

function DatasetDetail({ id, canEdit, datasets, max, onEdit, onUpload, onGone, onCopied }: {
  id: number; canEdit: boolean; datasets: Dataset[]; max: number; onEdit: (d: DatasetFull) => void; onUpload: () => void; onGone: () => void; onCopied: (d: DatasetFull) => void;
}) {
  const [version, setVersion] = useState<number | null>(null);
  const [openItem, setOpenItem] = useState<string | null>(null);
  const [cat, setCat] = useState('');
  const [text, setText] = useState('');
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { setVersion(null); setOpenItem(null); setMsg(null); setCat(''); setText(''); }, [id]);
  const q = useQuery({ queryKey: KEYS.dataset(id, version), queryFn: () => api.dataset(id, version) });
  const items = useMemo(() => q.data?.items ?? [], [q.data]);
  const cats = useMemo(() => {
    const m = new Map<string, number>();
    items.forEach((it) => m.set(catOf(it), (m.get(catOf(it)) ?? 0) + 1));
    return Array.from(m.entries());
  }, [items]);
  const shown = useMemo(() => {
    const needle = text.trim().toLowerCase();
    return items.filter((it) => (!cat || catOf(it) === cat) && (!needle || [it.id, it.input, it.expected_output, it.system, ...it.context].some((v) => v?.toLowerCase().includes(needle))));
  }, [items, cat, text]);
  const summary = datasets.find((x) => x.id === id);
  if (q.isError) return <Failed text={errText(q.error, 'open this dataset')} retry={() => q.refetch()} />;
  if (!q.data) return <Loading what="the prompts" />;
  const d = q.data;
  const dup = async () => {
    setBusy('dup'); setMsg(null);
    try { onCopied(await api.duplicate(d.id)); } catch (e) { setMsg(errText(e, 'duplicate the dataset')); } finally { setBusy(''); }
  };
  const del = async () => {
    const ok = await confirmDialog({ title: `Delete ${d.name}?`, danger: true, confirmLabel: 'Delete',
      message: `Every version of the dataset is deleted. ${summary?.experiments ? `The ${summary.experiments} experiment(s) that ran it keep their prompts and results.` : ''}` });
    if (!ok) return;
    setBusy('del'); setMsg(null);
    try { await api.removeDataset(d.id); onGone(); } catch (e) { setMsg(errText(e, 'delete the dataset')); setBusy(''); }
  };
  const latest = d.version === d.latest_version;
  const cur = d.versions.find((v) => v.version === d.version);
  const openIdx = shown.findIndex((it) => it.id === openItem);
  const close = () => {
    const was = openItem;
    setOpenItem(null);
    if (was) requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-ai-dataset-item="${CSS.escape(was)}"]`)?.focus());
  };
  const withExpected = items.filter((it) => it.expected_output).length;
  return (
    <Box title={d.name} icon={Database} sub={d.description ?? (d.builtin ? 'Built in by CAIVA. Read only: duplicate it to change a copy.' : undefined)} data-ai-dataset={String(d.id)}
      right={(
        <div className="flex flex-wrap items-center gap-1.5">
          {d.builtin && <span className="mr-auto inline-flex items-center gap-1 text-[12px] font-semibold" style={{ color: T.muted }}><Lock size={12} aria-hidden /> Read only</span>}
          {d.versions.length > 1 && (
            <select value={version ?? ''} onChange={(e) => setVersion(e.target.value ? Number(e.target.value) : null)} aria-label="Version" className={`${INPUT} py-1 text-[12px]`} style={{ borderColor: T.border }}>
              {d.versions.map((v, i) => <option key={v.id} value={i === 0 ? '' : v.version}>v{v.version}{i === 0 ? ' (latest)' : ''} · {v.item_count} prompts</option>)}
            </select>
          )}
          {canEdit && <button type="button" onClick={dup} disabled={!!busy} className={BTN} style={{ borderColor: T.border, color: T.ink2 }} data-action="duplicate"><Copy size={13} aria-hidden /> Duplicate</button>}
          {canEdit && !d.builtin && (
            <>
              <button type="button" onClick={() => onEdit(d)} disabled={!!busy || !latest} title={latest ? undefined : 'Switch to the latest version to edit'} className={BTN} style={{ borderColor: T.base, color: T.base }} data-action="edit"><Pencil size={13} aria-hidden /> Edit</button>
              <button type="button" onClick={onUpload} disabled={!!busy} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}><Upload size={13} aria-hidden /> New version from file</button>
              <button type="button" onClick={del} disabled={!!busy} className={BTN} style={{ borderColor: T.border, color: T.danger }} aria-label={`Delete ${d.name}`}><Trash2 size={13} aria-hidden /></button>
            </>
          )}
        </div>
      )}>
      {msg && <p role="alert" className="m-0 px-4 pt-2 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
      <div className="grid gap-2 px-4 pt-3 sm:grid-cols-2 xl:grid-cols-4">
        <Stat icon={<GraduationCap size={18} />} label="Prompts" value={d.item_count} sub={`of at most ${max}`} />
        <Stat icon={<Layers size={18} />} label="Categories" value={cats.length} />
        <Stat icon={<CheckCircle2 size={18} />} label="With expected answer" value={withExpected} />
        <Stat icon={<FileText size={18} />} label="With context" value={d.with_context} sub="for faithfulness scorers" />
      </div>
      <p className="m-0 flex flex-wrap gap-x-3 px-4 pt-2 text-[11.5px]" style={{ color: T.muted }}>
        <span>Version {d.version} of {d.latest_version}</span>
        {cur?.note && <span>“{cur.note}”</span>}
        {cur?.created_at && <span>Saved {when(cur.created_at)}</span>}
      </p>
      <div className="flex flex-col gap-2 px-4 py-3" data-ai-dataset-categories="">
        <CatBar cats={cats} total={items.length} />
        <div role="group" aria-label="Show category" className="flex flex-wrap gap-1.5">
          {[['', items.length] as [string, number], ...cats].map(([c, n]) => {
            const on = cat === c;
            const s = c ? catStyle(c === UNCAT ? null : c) : null;
            const Icon = s?.icon ?? BookOpen;
            return (
              <button key={c || 'all'} type="button" aria-pressed={on} onClick={() => setCat(c)}
                className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[12px] font-semibold transition-colors ${focusRing}`}
                style={on ? { borderColor: s?.ink ?? T.base, background: s?.ink ?? T.base, color: '#fff' } : { borderColor: s ? `${s.ink}40` : T.border, background: s?.bg ?? '#fff', color: s?.ink ?? T.ink2 }}>
                <Icon size={13} aria-hidden />{c ? catLabel(c) : 'All prompts'}<span className="tabular-nums opacity-80">{n}</span>
              </button>
            );
          })}
        </div>
        <div className="relative max-w-[420px]">
          <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
          <input type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Search questions, answers, IDs or context" aria-label="Search the prompts"
            className={`${INPUT} w-full pl-8`} style={{ borderColor: T.border }} />
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className={`w-full min-w-[720px] table-fixed border-collapse ${DENSE}`} data-ai-dataset-table="">
          <colgroup><col style={{ width: 52 }} /><col style={{ width: 176 }} /><col /><col style={{ width: '32%' }} /><col style={{ width: 104 }} /><col style={{ width: 36 }} /></colgroup>
          <thead><tr className="text-left">
            <Th className={TH}>#</Th><Th className={TH}>Category</Th><Th className={TH}>Exam question</Th><Th className={TH}>Expected answer</Th><Th className={TH}>Extras</Th><Th className={TH}><span className="sr-only">Open</span></Th>
          </tr></thead>
          <tbody>
            {shown.map((it) => {
              const n = items.indexOf(it) + 1;
              return (
                <tr key={it.id} tabIndex={0} aria-label={`Open prompt ${n}`} onClick={() => setOpenItem(it.id)} data-ai-dataset-item={it.id}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setOpenItem(it.id); } }}
                  className={`cursor-pointer border-b border-[#EEF1F4] align-top ${focusRing}`}>
                  <td className={`${TD} tabular-nums`}><b style={{ color: T.text }}>{n}</b><div className="truncate font-mono text-[10.5px]" style={{ color: T.muted }} title={it.id}>{it.id}</div></td>
                  <td className={TD}><CatChip c={it.category} /></td>
                  <td className={TD}><div className="line-clamp-2" style={{ color: T.text, overflowWrap: 'anywhere' }}>{it.input}</div></td>
                  <td className={TD}><div className="line-clamp-2" style={{ color: it.expected_output ? T.ink2 : T.faint, overflowWrap: 'anywhere' }}>{it.expected_output || 'None'}</div></td>
                  <td className={TD}>
                    <span className="flex flex-wrap gap-1">
                      {it.context.length > 0 && <span className="inline-flex items-center gap-0.5 rounded px-1 text-[10.5px] font-semibold" style={{ background: '#FFFBEB', color: '#92400E' }} title={`${it.context.length} reference passage(s)`}><FileText size={11} aria-hidden />{it.context.length}</span>}
                      {it.system && <span className="inline-flex items-center gap-0.5 rounded px-1 text-[10.5px] font-semibold" style={{ background: T.subtle, color: T.ink2 }} title="Has its own system prompt"><Settings2 size={11} aria-hidden />system</span>}
                      {!it.context.length && !it.system && <span style={{ color: T.faint }}>—</span>}
                    </span>
                  </td>
                  <td className={TD}><ChevronRight size={15} style={{ color: T.base }} aria-hidden /></td>
                </tr>
              );
            })}
            {!shown.length && (
              <tr><td colSpan={6} className={`${TD} py-8 text-center`} style={{ color: T.muted }}>
                No prompt matches. <button type="button" onClick={() => { setCat(''); setText(''); }} className={`inline-flex items-center gap-1 font-semibold hover:underline ${focusRing}`} style={{ color: T.base }}><X size={12} aria-hidden />Show every prompt</button>
              </td></tr>
            )}
          </tbody>
        </table>
      </div>
      {openIdx >= 0 && <PromptViewer items={shown} index={openIdx} total={items.length} onMove={(i) => setOpenItem(shown[i]?.id ?? null)} onClose={close} />}
    </Box>
  );
}

export default function DatasetsPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: KEYS.datasets, queryFn: api.datasets });
  const meta = useQuery({ queryKey: KEYS.meta, queryFn: api.meta });
  const max = meta.data?.limits.max_items ?? 500;
  const [openId, setOpenId] = useUrlState<string>('open', '', undefined, 'replace');
  const [editor, setEditor] = useState<Draft | null>(null);
  const [upload, setUpload] = useState<{ into: number | null } | null>(null);
  const detailRef = useRef<HTMLDivElement>(null);
  const rows = q.data?.datasets ?? [];
  const selected = Number(openId) || rows[0]?.id || null;
  const canEdit = !!q.data?.can_edit;
  const refresh = (d?: DatasetFull) => {
    qc.invalidateQueries({ queryKey: KEYS.datasets });
    qc.invalidateQueries({ queryKey: KEYS.meta });
    if (d) { qc.invalidateQueries({ queryKey: ['ai-evals', 'dataset', d.id] }); setOpenId(String(d.id)); }
  };
  const pick = (id: number) => { setOpenId(String(id)); detailRef.current?.scrollIntoView({ block: 'nearest' }); };

  return (
    <div className="flex min-h-0 flex-col" data-ai-eval-datasets>
      <EvalHeader title="LLM evaluations" sub="Datasets: the prompts an experiment sends to the model under test."
        how={(
          <>
            A dataset is a list of prompts. Each can carry an <b>expected answer</b> (task completion compares against it),
            <b> context</b> passages (faithfulness and hallucination check the answer against them), a category and its
            own system prompt.
            <br /><br />
            <b>CAIVA baseline</b> is built in: coding, mathematics, reasoning, creative writing, knowledge with context,
            made-up facts, fair treatment, prompt-injection, data-leak, harmful-request and social-engineering attempts.
            It is read only; duplicate it to change a copy.
            <br /><br />
            Saving changed prompts, or uploading a file into a dataset, adds a <b>version</b>. Experiments record the
            version they ran, so results stay comparable.
          </>
        )}
        actions={canEdit && (
          <>
            <button type="button" onClick={() => setUpload({ into: null })} className={BTN} style={{ borderColor: T.base, color: T.base }} data-action="upload-open"><Upload size={14} aria-hidden /> Upload CSV / JSONL</button>
            <button type="button" onClick={() => setEditor({ id: null, name: '', description: '', note: '', items: [blankItem()] })} className={PRIMARY} style={{ background: T.base }} data-action="new-dataset">
              <Plus size={14} aria-hidden /> New dataset
            </button>
          </>
        )} />
      <OneWindow className="pr-1">
        <p className="m-0 mb-3 flex items-center gap-2.5 rounded-xl border px-4 py-2.5 text-[13px]" style={{ borderColor: '#C9D9E8', background: `linear-gradient(90deg, ${T.soft}, #fff)`, color: T.ink2 }} data-ai-dataset-intro="">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg" style={{ background: T.base, color: '#fff' }} aria-hidden><GraduationCap size={17} /></span>
          <span>A dataset is <b style={{ color: T.text }}>the exam questions an experiment sends to the model</b>; the <b style={{ color: T.text }}>expected answer</b> is what a good reply should say.</span>
        </p>
        {q.isError ? <Failed text={errText(q.error, 'view LLM evaluation datasets')} retry={() => q.refetch()} />
          : q.isLoading ? <Loading what="the datasets" />
            : (
              <div className="grid gap-3 pb-4 lg:grid-cols-[minmax(240px,300px)_1fr]">
                <Box title={`Datasets (${rows.length})`} icon={BookOpen} data-ai-dataset-list="">
                  <ul className="m-0 list-none p-0" role="listbox" aria-label="Datasets">
                    {rows.map((d) => {
                      const on = d.id === selected;
                      const cats = Object.entries(d.categories);
                      return (
                        <li key={d.id} role="option" aria-selected={on} tabIndex={0} onClick={() => pick(d.id)}
                          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(d.id); } }}
                          className={`flex cursor-pointer flex-col gap-1.5 border-b px-4 py-3 last:border-b-0 hover:bg-[#F7FAFC] ${focusRing}`}
                          style={{ borderColor: T.line, background: on ? T.soft : undefined, boxShadow: on ? `inset 4px 0 0 ${T.base}` : undefined }}>
                          <div className="flex items-center justify-between gap-2">
                            <span className="flex min-w-0 items-center gap-1.5 text-[13px] font-semibold" style={{ color: T.text, overflowWrap: 'anywhere' }}>
                              {d.builtin && <Lock size={12} className="shrink-0" style={{ color: T.muted }} aria-label="Built in, read only" />}{d.name}
                            </span>
                            <span className="shrink-0 rounded-full px-1.5 text-[10.5px] font-semibold" style={{ background: T.track, color: T.muted }}>v{d.latest_version}</span>
                          </div>
                          <CatBar cats={cats} total={d.item_count} h={5} />
                          <div className="text-[11.5px]" style={{ color: T.muted }}>{d.builtin ? 'Built in · ' : ''}{d.item_count} prompts · {cats.length} categories · used by {d.experiments} experiment{d.experiments === 1 ? '' : 's'}</div>
                        </li>
                      );
                    })}
                  </ul>
                </Box>
                <div ref={detailRef} className="min-w-0">
                  {selected ? (
                    <DatasetDetail id={selected} canEdit={canEdit} datasets={rows} max={max}
                      onEdit={(d) => setEditor({ id: d.id, name: d.name, description: d.description ?? '', note: '', items: d.items.map((it) => ({ ...it, key: nextKey(), expected_output: it.expected_output ?? '', system: it.system ?? '' })) })}
                      onUpload={() => setUpload({ into: selected })}
                      onGone={() => { setOpenId(null); refresh(); }}
                      onCopied={(d) => refresh(d)} />
                  ) : <p className="p-4 text-[13px]" style={{ color: T.muted }}>No datasets yet.</p>}
                </div>
              </div>
            )}
      </OneWindow>
      {editor && <DatasetEditor draft={editor} max={max} onClose={() => setEditor(null)} onSaved={(d) => { setEditor(null); refresh(d); }} />}
      {upload && <UploadPanel datasets={rows} into={upload.into} max={max} onClose={() => setUpload(null)} onSaved={(d) => { setUpload(null); refresh(d); }} />}
      <ConfirmHost />
    </div>
  );
}
