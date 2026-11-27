'use client';

/**
 * <SavedViews> — save the current filters / sort / search as a named view, list, apply, delete, and
 * optionally share with the tenant. Backed by /ui/saved-views (grc_ui_saved_views).
 *
 *   <SavedViews scope="findings" current={{ filters, q, sort }} onApply={(p) => apply(p)} />
 *
 * `scope` names the screen (one list of views per scope). `current` is any JSON-serialisable payload
 * (≤ 8 KB) — the component never looks inside it; `onApply` gets it back unchanged.
 */
import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Bookmark, Trash2, Users } from 'lucide-react';
import { savedViewsApi, type SavedView } from '@/lib/interactive/api';

const btn = 'inline-flex h-[30px] shrink-0 cursor-pointer items-center gap-1.5 rounded-[8px] border border-[#E2E5EC] bg-white px-2.5 text-[12px] font-medium text-[#334155] hover:bg-[#F6F7FB] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[#005B96]';

export function SavedViews({ scope, current, onApply, align = 'right', className = '' }: {
  scope: string; current: Record<string, unknown>; onApply: (payload: Record<string, unknown>, view: SavedView) => void;
  align?: 'left' | 'right'; className?: string;
}) {
  const qc = useQueryClient();
  const key = ['idash', 'saved-views', scope];
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [shared, setShared] = useState(false);
  const box = useRef<HTMLSpanElement>(null);
  const views = useQuery({ queryKey: key, queryFn: () => savedViewsApi.list(scope), enabled: open, staleTime: 30_000 });
  const done = () => qc.invalidateQueries({ queryKey: key });
  const create = useMutation({ mutationFn: () => savedViewsApi.create({ scope, name: name.trim(), payload: current, is_shared: shared }), onSuccess: () => { setName(''); setShared(false); done(); } });
  const remove = useMutation({ mutationFn: (id: number) => savedViewsApi.remove(id), onSuccess: done });
  const share = useMutation({ mutationFn: (v: SavedView) => savedViewsApi.update(v.id, { is_shared: !v.is_shared }), onSuccess: done });
  const failed = create.isError || remove.isError || share.isError;

  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); } };
    window.addEventListener('mousedown', away, true);
    window.addEventListener('keydown', esc, true);
    return () => { window.removeEventListener('mousedown', away, true); window.removeEventListener('keydown', esc, true); };
  }, [open]);

  return (
    <span ref={box} className={`relative inline-flex ${className}`} data-saved-views>
      <button type="button" className={btn} onClick={() => setOpen((o) => !o)} aria-haspopup="dialog" aria-expanded={open}><Bookmark size={13} aria-hidden />Views</button>
      {open && (
        <div role="dialog" aria-label="Saved views" className={`absolute top-[calc(100%+6px)] z-[80] w-[300px] rounded-[12px] border border-[#E2E5EC] bg-white p-2 text-[12px] text-[#0F172A] shadow-[0_14px_36px_-10px_rgba(15,23,42,.30)] ${align === 'right' ? 'right-0' : 'left-0'}`}>
          <div className="max-h-[220px] overflow-y-auto">
            {views.isLoading ? <p className="m-0 px-2 py-2 text-[#64748B]">Loading…</p>
              : views.isError ? <p className="m-0 px-2 py-2 text-[#B45309]">Could not load saved views. <button type="button" className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] underline" onClick={() => views.refetch()}>Retry</button></p>
              : !views.data?.length ? <p className="m-0 px-2 py-2 text-[#64748B]">No saved views yet. Set your filters, then save them below.</p>
              : views.data.map((v) => (
                <div key={v.id} className="flex items-center gap-1 rounded-[7px] hover:bg-[#F2F6FA]" data-saved-view={v.name}>
                  <button type="button" onClick={() => { onApply(v.payload, v); setOpen(false); }} title={`Apply “${v.name}”`}
                    className="min-w-0 flex-1 cursor-pointer truncate border-0 bg-transparent px-2 py-[6px] text-left text-[12px] text-[#0F172A] outline-none focus-visible:underline">
                    {v.name}{!v.is_mine && <span className="text-[#94A3B8]"> · shared</span>}
                  </button>
                  {v.is_mine && (
                    <>
                      <button type="button" onClick={() => share.mutate(v)} aria-pressed={v.is_shared} aria-label={v.is_shared ? `Stop sharing ${v.name}` : `Share ${v.name} with the tenant`} title={v.is_shared ? 'Shared with everyone — click to make private' : 'Share with everyone in the tenant'}
                        className={`grid h-6 w-6 shrink-0 cursor-pointer place-items-center rounded border-0 bg-transparent hover:bg-[#E2E8F0] ${v.is_shared ? 'text-[#005B96]' : 'text-[#94A3B8]'}`}><Users size={13} /></button>
                      <button type="button" onClick={() => remove.mutate(v.id)} aria-label={`Delete ${v.name}`} title="Delete"
                        className="grid h-6 w-6 shrink-0 cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:bg-[#FDECEC] hover:text-[#B91C1C]"><Trash2 size={13} /></button>
                    </>
                  )}
                </div>
              ))}
          </div>
          <form className="mt-1.5 flex flex-col gap-1.5 border-t border-[#F1F3F7] pt-2" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}>
            <div className="flex gap-1.5">
              <input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="Name this view" aria-label="View name"
                className="h-[28px] min-w-0 flex-1 rounded-[7px] border border-[#E2E5EC] px-2 text-[12px] outline-none focus:border-[#005B96]" />
              <button type="submit" disabled={!name.trim() || create.isPending} className="h-[28px] cursor-pointer rounded-[7px] border-0 bg-[#005B96] px-3 text-[12px] font-semibold text-white hover:bg-[#014A81] disabled:cursor-default disabled:opacity-50">Save</button>
            </div>
            <label className="flex cursor-pointer items-center gap-1.5 px-0.5 text-[11.5px] text-[#475569]"><input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} />Share with everyone in the tenant</label>
            {failed && <p role="alert" className="m-0 text-[11.5px] text-[#B91C1C]">That did not save. Try again.</p>}
          </form>
        </div>
      )}
    </span>
  );
}
