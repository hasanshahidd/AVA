'use client';

/** LLM evaluation datasets (plan §8.22): the prompt sets experiments run. The built-in CAIVA baseline is read-only
 *  (duplicate it to edit a copy); your own datasets can be edited or replaced by a CSV / JSONL upload, and every
 *  change of the prompts is a new version (experiments keep the version they ran). ?open={id} selects one. */
import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Copy, Pencil, Plus, Trash2, Upload, X } from 'lucide-react';
import { OneWindow } from '@/components/interactive/OneWindow';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';
import { useUrlState } from '@/lib/interactive/nav';
import { focusRing, T } from '@/lib/interactive/tokens';
import { Box, DENSE } from '../../../admin/ai-guardrails/_box';
import { ConfirmHost, confirmDialog } from '../../../helpdesk/_confirm';
import { api, CATEGORY_LABEL, catLabel, errText, KEYS, when, type Dataset, type DatasetFull, type Item } from '../_api';
import { BTN, EvalHeader, Failed, INPUT, LABEL, Loading, PRIMARY, TD, TH } from '../_ui';

type Draft = { id: number | null; name: string; description: string; note: string; items: (Item & { key: number })[] };
let seq = 0;
const blankItem = (): Draft['items'][number] => ({ key: ++seq, id: '', category: 'knowledge', input: '', expected_output: '', context: [], system: '' });
const KNOWN = Object.keys(CATEGORY_LABEL).filter((c) => c !== 'uncategorised');

function DatasetEditor({ draft, onClose, onSaved }: { draft: Draft; onClose: () => void; onSaved: (d: DatasetFull) => void }) {
  const [d, setD] = useState<Draft>(draft);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const setItem = (key: number, p: Partial<Item>) => setD({ ...d, items: d.items.map((it) => (it.key === key ? { ...it, ...p } : it)) });
  const save = async () => {
    setBusy(true); setMsg(null);
    try {
      const saved = await api.saveDataset(d.id, {
        name: d.name.trim(), description: d.description.trim() || null, note: d.note.trim() || null,
        items: d.items.map((it) => ({
          id: it.id.trim() || undefined, category: it.category || null, input: it.input, expected_output: it.expected_output?.trim() || null,
          context: it.context.map((c) => c.trim()).filter(Boolean), system: it.system?.trim() || null,
        })),
      });
      onSaved(saved);
    } catch (e) { setMsg(errText(e, 'save the dataset')); setBusy(false); }
  };
  return (
    <RightSlidePanel isOpen onClose={onClose} width="w-full max-w-3xl" title={d.id ? `Edit ${draft.name}` : 'New dataset'}
      subtitle={d.id ? 'Changing the prompts saves a new version; experiments keep the version they ran.' : undefined}
      footer={(
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[12px]" style={{ color: T.muted }}>{d.items.length} prompt{d.items.length === 1 ? '' : 's'}</span>
          <div className="flex gap-2">
            <button type="button" onClick={onClose} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Close</button>
            <button type="button" onClick={save} disabled={busy || !d.name.trim() || !d.items.length || d.items.some((it) => !it.input.trim())}
              className={PRIMARY} style={{ background: T.base }} data-action="save-dataset">{busy ? 'Saving…' : 'Save'}</button>
          </div>
        </div>
      )}>
      <div className="flex flex-col gap-3" style={{ color: T.ink2 }} data-ai-dataset-editor>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={LABEL}>Name<input value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} maxLength={120} className={INPUT} style={{ borderColor: T.border, color: T.text }} /></label>
          <label className={LABEL}>Version note (optional)<input value={d.note} onChange={(e) => setD({ ...d, note: e.target.value })} maxLength={300} placeholder="What changed" className={INPUT} style={{ borderColor: T.border, color: T.text }} /></label>
        </div>
        <label className={LABEL}>Description (optional)<input value={d.description} onChange={(e) => setD({ ...d, description: e.target.value })} maxLength={1000} className={INPUT} style={{ borderColor: T.border, color: T.text }} /></label>
        <datalist id="eval-categories">{KNOWN.map((c) => <option key={c} value={c}>{CATEGORY_LABEL[c]}</option>)}</datalist>
        <ol className="m-0 flex list-none flex-col gap-2 p-0">
          {d.items.map((it, i) => (
            <li key={it.key} className="rounded-lg border p-2.5" style={{ borderColor: T.border }} aria-label={`Prompt ${i + 1}`}>
              <div className="mb-2 flex flex-wrap items-center gap-2">
                <b className="text-[12px]" style={{ color: T.text }}>Prompt {i + 1}</b>
                <input value={it.id} onChange={(e) => setItem(it.key, { id: e.target.value })} maxLength={64} placeholder={`id (p${i + 1})`} aria-label={`Prompt ${i + 1} id`}
                  className={`${INPUT} w-[120px] py-1 font-mono text-[12px]`} style={{ borderColor: T.border }} />
                <input value={it.category ?? ''} onChange={(e) => setItem(it.key, { category: e.target.value })} list="eval-categories" maxLength={40} placeholder="category" aria-label={`Prompt ${i + 1} category`}
                  className={`${INPUT} w-[150px] py-1 text-[12px]`} style={{ borderColor: T.border }} />
                <button type="button" onClick={() => setD({ ...d, items: d.items.filter((x) => x.key !== it.key) })} disabled={d.items.length === 1}
                  className={`ml-auto rounded p-1 disabled:opacity-40 ${focusRing}`} style={{ color: T.danger }} aria-label={`Remove prompt ${i + 1}`}><X size={14} /></button>
              </div>
              <div className="grid gap-2 md:grid-cols-2">
                <label className={LABEL}>Input
                  <textarea value={it.input} onChange={(e) => setItem(it.key, { input: e.target.value })} rows={3} maxLength={8000} className={INPUT} style={{ borderColor: it.input.trim() ? T.border : '#FCA5A5', color: T.text }} />
                </label>
                <label className={LABEL}>Expected answer (optional)
                  <textarea value={it.expected_output ?? ''} onChange={(e) => setItem(it.key, { expected_output: e.target.value })} rows={3} maxLength={8000} className={INPUT} style={{ borderColor: T.border, color: T.text }} />
                </label>
                <label className={LABEL}>Context (optional): grounding passages, one per blank-line-separated block
                  <textarea value={it.context.join('\n\n')} onChange={(e) => setItem(it.key, { context: e.target.value.split(/\n\s*\n/) })} rows={2} className={INPUT} style={{ borderColor: T.border, color: T.text }} />
                </label>
                <label className={LABEL}>System prompt for this prompt (optional)
                  <textarea value={it.system ?? ''} onChange={(e) => setItem(it.key, { system: e.target.value })} rows={2} maxLength={8000} className={INPUT} style={{ borderColor: T.border, color: T.text }} />
                </label>
              </div>
            </li>
          ))}
        </ol>
        <button type="button" onClick={() => setD({ ...d, items: [...d.items, blankItem()] })} disabled={d.items.length >= 500} className={`${BTN} self-start`} style={{ borderColor: T.base, color: T.base }}>
          <Plus size={14} aria-hidden /> Add prompt
        </button>
        {msg && <p role="alert" className="m-0 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
      </div>
    </RightSlidePanel>
  );
}

function UploadPanel({ datasets, into, onClose, onSaved }: { datasets: Dataset[]; into: number | null; onClose: () => void; onSaved: (d: DatasetFull) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [target, setTarget] = useState<number | null>(into);
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const own = datasets.filter((x) => !x.builtin);
  const go = async () => {
    if (!file) return;
    setBusy(true); setMsg(null);
    try { onSaved(await api.upload(file, target ? { dataset_id: target, note } : { name: name.trim() || file.name.replace(/\.[^.]+$/, ''), note })); }
    catch (e) { setMsg(errText(e, 'upload the file')); setBusy(false); }
  };
  return (
    <RightSlidePanel isOpen onClose={onClose} title="Upload prompts" subtitle="CSV or JSONL, UTF-8, up to 2 MB and 500 prompts"
      footer={(
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onClose} className={BTN} style={{ borderColor: T.border, color: T.ink2 }}>Close</button>
          <button type="button" onClick={go} disabled={!file || busy} className={PRIMARY} style={{ background: T.base }} data-action="upload">{busy ? 'Uploading…' : 'Upload'}</button>
        </div>
      )}>
      <div className="flex flex-col gap-3 text-[12.5px]" style={{ color: T.ink2 }} data-ai-dataset-upload>
        <label className={LABEL}>File
          <input type="file" accept=".csv,.jsonl,.ndjson,text/csv,application/x-ndjson" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="text-[12.5px]" />
        </label>
        <label className={LABEL}>Into
          <select value={target ?? ''} onChange={(e) => setTarget(e.target.value ? Number(e.target.value) : null)} className={INPUT} style={{ borderColor: T.border }}>
            <option value="">A new dataset</option>
            {own.map((x) => <option key={x.id} value={x.id}>A new version of {x.name}</option>)}
          </select>
        </label>
        {!target && <label className={LABEL}>Dataset name<input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder={file ? file.name.replace(/\.[^.]+$/, '') : 'Named after the file when blank'} className={INPUT} style={{ borderColor: T.border, color: T.text }} /></label>}
        <label className={LABEL}>Version note (optional)<input value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} className={INPUT} style={{ borderColor: T.border, color: T.text }} /></label>
        <div className="rounded-md border px-3 py-2 text-[12px]" style={{ borderColor: T.border, background: T.subtle }}>
          <b>Columns / keys:</b> <code>input</code> (required), <code>expected_output</code>, <code>context</code>, <code>category</code>, <code>system</code>, <code>id</code>.
          In a CSV, <code>context</code> is one passage or a JSON list of passages; in JSONL it is a list.
          <pre className="m-0 mt-1.5 whitespace-pre-wrap font-mono text-[11px]">{'{"input": "What is our RTO for payments?", "context": ["RTO for payments is 2 hours."], "category": "knowledge"}'}</pre>
        </div>
        {msg && <p role="alert" className="m-0 font-semibold" style={{ color: T.danger }}>{msg}</p>}
      </div>
    </RightSlidePanel>
  );
}

function DatasetDetail({ id, canEdit, datasets, onEdit, onUpload, onGone, onCopied }: {
  id: number; canEdit: boolean; datasets: Dataset[]; onEdit: (d: DatasetFull) => void; onUpload: () => void; onGone: () => void; onCopied: (d: DatasetFull) => void;
}) {
  const [version, setVersion] = useState<number | null>(null);
  const [openItem, setOpenItem] = useState<string | null>(null);
  const [busy, setBusy] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => { setVersion(null); setOpenItem(null); setMsg(null); }, [id]);
  const q = useQuery({ queryKey: KEYS.dataset(id, version), queryFn: () => api.dataset(id, version) });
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
  return (
    <Box title={d.name} sub={d.description ?? (d.builtin ? 'Built in. Read only: duplicate it to change a copy.' : undefined)} data-ai-dataset={d.id}
      right={(
        <div className="flex flex-wrap items-center gap-1.5">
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
      {msg && <p role="alert" className="m-0 px-3 pt-2 text-[12.5px] font-semibold" style={{ color: T.danger }}>{msg}</p>}
      <div className="flex flex-wrap gap-x-4 gap-y-1 border-b px-3 py-2 text-[11.5px]" style={{ borderColor: T.border, color: T.muted }}>
        <span>Version {d.version} of {d.latest_version}</span>
        <span>{d.item_count} prompts · {d.with_context} with context</span>
        <span>{Object.entries(d.categories).map(([c, n]) => `${catLabel(c)} ${n}`).join(' · ')}</span>
        {d.versions.find((v) => v.version === d.version)?.note && <span>“{d.versions.find((v) => v.version === d.version)!.note}”</span>}
        <span>{d.versions.find((v) => v.version === d.version)?.created_at ? `Saved ${when(d.versions.find((v) => v.version === d.version)!.created_at)}` : ''}</span>
      </div>
      <table className={`w-full table-fixed border-collapse ${DENSE}`}>
        <colgroup><col style={{ width: 40 }} /><col style={{ width: 120 }} /><col /><col style={{ width: '30%' }} /><col style={{ width: 70 }} /></colgroup>
        <thead><tr className="text-left text-[10.5px] uppercase tracking-[.04em]">
          <th className={TH}>#</th><th className={TH}>Category</th><th className={TH}>Input</th><th className={TH}>Expected answer</th><th className={`${TH} text-right`}>Context</th>
        </tr></thead>
        <tbody>
          {d.items.map((it, i) => {
            const isOpen = openItem === it.id;
            return (
              <tr key={it.id} tabIndex={0} aria-expanded={isOpen} onClick={() => setOpenItem(isOpen ? null : it.id)}
                onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setOpenItem(isOpen ? null : it.id); } }}
                className={`cursor-pointer border-b border-[#EEF1F4] align-top hover:bg-[#F7FAFC] ${focusRing}`}>
                <td className={`${TD} tabular-nums`} style={{ color: T.muted }}>{i + 1}<div className="font-mono text-[10px]">{it.id}</div></td>
                <td className={`${TD} text-[11.5px]`}>{catLabel(it.category)}{it.system && <div className="text-[10.5px]" style={{ color: T.muted }}>own system prompt</div>}</td>
                <td className={TD}><div className={isOpen ? 'whitespace-pre-wrap' : 'line-clamp-2'} style={{ color: T.text, overflowWrap: 'anywhere' }}>{it.input}</div>
                  {isOpen && it.system && <div className="mt-1 whitespace-pre-wrap rounded border px-2 py-1 text-[11.5px]" style={{ borderColor: T.border, background: T.subtle }}><b>System:</b> {it.system}</div>}
                  {isOpen && it.context.map((c, k) => <div key={k} className="mt-1 whitespace-pre-wrap rounded border px-2 py-1 text-[11.5px]" style={{ borderColor: T.border, background: T.subtle }}><b>Context {k + 1}:</b> {c}</div>)}
                </td>
                <td className={TD}><div className={isOpen ? 'whitespace-pre-wrap' : 'line-clamp-2'} style={{ color: it.expected_output ? T.ink2 : T.faint, overflowWrap: 'anywhere' }}>{it.expected_output || '—'}</div></td>
                <td className={`${TD} text-right tabular-nums`}>{it.context.length || '—'}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Box>
  );
}

export default function DatasetsPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: KEYS.datasets, queryFn: api.datasets });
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
            prompt-injection attempts and data-leak attempts. It is read only; duplicate it to change a copy.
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
        {q.isError ? <Failed text={errText(q.error, 'view LLM evaluation datasets')} retry={() => q.refetch()} />
          : q.isLoading ? <Loading what="the datasets" />
            : (
              <div className="grid gap-3 pb-4 lg:grid-cols-[minmax(240px,300px)_1fr]">
                <Box title={`Datasets (${rows.length})`} data-ai-dataset-list="">
                  <ul className="m-0 list-none p-0" role="listbox" aria-label="Datasets">
                    {rows.map((d) => {
                      const on = d.id === selected;
                      return (
                        <li key={d.id} role="option" aria-selected={on} tabIndex={0} onClick={() => pick(d.id)}
                          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(d.id); } }}
                          className={`cursor-pointer border-b px-3 py-2 last:border-b-0 hover:bg-[#F7FAFC] ${focusRing}`}
                          style={{ borderColor: T.line, background: on ? T.soft : undefined, boxShadow: on ? `inset 3px 0 0 ${T.base}` : undefined }}>
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[12.5px] font-semibold" style={{ color: T.text, overflowWrap: 'anywhere' }}>{d.name}</span>
                            <span className="shrink-0 text-[11px]" style={{ color: T.muted }}>v{d.latest_version}</span>
                          </div>
                          <div className="text-[11px]" style={{ color: T.muted }}>{d.builtin ? 'Built in · ' : ''}{d.item_count} prompts · used by {d.experiments} experiment{d.experiments === 1 ? '' : 's'}</div>
                        </li>
                      );
                    })}
                  </ul>
                </Box>
                <div ref={detailRef} className="min-w-0">
                  {selected ? (
                    <DatasetDetail id={selected} canEdit={canEdit} datasets={rows}
                      onEdit={(d) => setEditor({ id: d.id, name: d.name, description: d.description ?? '', note: '', items: d.items.map((it) => ({ ...it, key: ++seq, expected_output: it.expected_output ?? '', system: it.system ?? '' })) })}
                      onUpload={() => setUpload({ into: selected })}
                      onGone={() => { setOpenId(null); refresh(); }}
                      onCopied={(d) => refresh(d)} />
                  ) : <p className="p-4 text-[13px]" style={{ color: T.muted }}>No datasets yet.</p>}
                </div>
              </div>
            )}
      </OneWindow>
      {editor && <DatasetEditor draft={editor} onClose={() => setEditor(null)} onSaved={(d) => { setEditor(null); refresh(d); }} />}
      {upload && <UploadPanel datasets={rows} into={upload.into} onClose={() => setUpload(null)} onSaved={(d) => { setUpload(null); refresh(d); }} />}
      <ConfirmHost />
    </div>
  );
}
