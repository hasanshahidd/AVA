'use client';

/**
 * Visual query builder of the Explore page:
 *   Find [entity] where [conditions] and that have / do not have [related entity where conditions] ...
 * It edits a draft of the query tree. `onChange` fires only when the draft is complete (no empty
 * value); the page turns the tree into text through the backend, so the typed form and the builder
 * always show the same query. Everything offered here comes from GET /search/schema (the whitelist).
 */
import { useEffect, useState } from 'react';
import { Plus, X } from 'lucide-react';
import type { Cond, QNode, QRel, QTree, Schema, SchemaEntity, SchemaField } from '@/lib/interactive/search-api';

const OP_LABEL: Record<string, string> = { contains: 'contains', eq: 'is', lt: '<', lte: '≤', gt: '>', gte: '≥', cidr: 'in network', ne: '≠' };
const NEG_LABEL: Record<string, string> = { contains: 'does not contain', eq: 'is not', cidr: 'not in network' };
const VERSION_OPS = ['eq', 'ne', 'lt', 'lte', 'gt', 'gte'];
const MAX_DEPTH = 3;

// `!`: the global form reset gives every select / input 16px text and wide padding
const ctl = 'h-[26px] rounded-[6px] border border-[#E2E5EC] bg-white !py-0 !pl-1.5 !text-[12px] !leading-[24px] text-[#0F172A] outline-none focus:border-[#005B96] focus:ring-2 focus:ring-[rgba(0,91,150,.18)]';
const pick = `${ctl} !pr-6 [background-position:right_2px_center]`;
const box = `${ctl} !pr-1.5`;
const ghost = 'inline-flex h-[26px] cursor-pointer items-center gap-1 rounded-[6px] border border-dashed border-[#B6C2D2] bg-transparent px-2 text-[11.5px] font-medium text-[#005B96] hover:border-[#005B96] hover:bg-[#EFF5FA] outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#005B96]';

const emptyValue = (f: SchemaField): Cond['value'] => (f.type === 'bool' ? true : f.type === 'enum' ? f.options[0] ?? '' : '');
const newCond = (f: SchemaField): Cond => ({ field: f.key, op: f.ops[0], value: emptyValue(f), not: false });
const condDone = (c: Cond) => c.value !== '' && c.value != null && (!c.vop || !!c.version);
const nodeDone = (n: QNode): boolean => n.where.every(condDone) && n.relations.every(nodeDone);

/** Text / number input that commits on Enter or blur, so a half-typed value never runs a search. */
function Value({ value, onCommit, type = 'text', placeholder, label, width = 150 }: { value: string; onCommit: (v: string) => void; type?: string; placeholder?: string; label: string; width?: number }) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  return (
    <input value={v} type={type} placeholder={placeholder} aria-label={label} spellCheck={false} maxLength={200} style={{ width }}
      onChange={(e) => setV(e.target.value)} onBlur={() => v !== value && onCommit(v)}
      onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); onCommit(v); } }} className={box} />
  );
}

function CondEditor({ ent, c, onChange, onRemove }: { ent: SchemaEntity; c: Cond; onChange: (c: Cond) => void; onRemove: () => void }) {
  const f = ent.fields.find((x) => x.key === c.field) ?? ent.fields[0];
  const groups = Array.from(new Set(ent.fields.map((x) => x.group)));
  const negatable = f.type !== 'bool';
  const ops = f.ops.flatMap((op) => (negatable && NEG_LABEL[op] ? [[op, OP_LABEL[op]], [`!${op}`, NEG_LABEL[op]]] : [[op, OP_LABEL[op]]]));
  return (
    <span className="inline-flex items-center gap-1 rounded-[8px] border border-[#E2E5EC] bg-[#F6F7FB] p-[3px]" data-cond={c.field}>
      <select aria-label="Field" value={f.key} className={`${pick} max-w-[170px] font-medium`}
        onChange={(e) => onChange(newCond(ent.fields.find((x) => x.key === e.target.value)!))}>
        {groups.map((g) => <optgroup key={g} label={g}>{ent.fields.filter((x) => x.group === g).map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}</optgroup>)}
      </select>
      {f.type !== 'bool' && ops.length > 1 && (
        <select aria-label="Operator" value={`${c.not ? '!' : ''}${c.op}`} className={pick}
          onChange={(e) => onChange({ ...c, op: e.target.value.replace('!', ''), not: e.target.value.startsWith('!') })}>
          {ops.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      )}
      {f.type === 'bool' ? (
        <select aria-label="Value" value={c.value ? 'yes' : 'no'} className={pick} onChange={(e) => onChange({ ...c, value: e.target.value === 'yes' })}><option value="yes">yes</option><option value="no">no</option></select>
      ) : f.type === 'enum' ? (
        <select aria-label="Value" value={String(c.value)} className={`${pick} capitalize`} onChange={(e) => onChange({ ...c, value: e.target.value })}>
          {f.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      ) : (
        <Value label={`${f.label} value`} value={String(c.value ?? '')} type={f.type === 'number' ? 'number' : 'text'} width={f.type === 'number' ? 80 : 150}
          placeholder={f.hint.replace(/^[a-z_]+[:<>=]+/i, '').replace(/"/g, '') || 'value'} onCommit={(v) => onChange({ ...c, value: v })} />
      )}
      {f.type === 'pkg' && (
        <>
          <select aria-label="Version test" value={c.vop ?? ''} className={pick}
            onChange={(e) => onChange(e.target.value ? { ...c, vop: e.target.value, version: c.version ?? '' } : { field: c.field, op: c.op, value: c.value, not: c.not })}>
            <option value="">any version</option>
            {VERSION_OPS.map((o) => <option key={o} value={o}>version {OP_LABEL[o]}</option>)}
          </select>
          {c.vop && <Value label="Version" value={c.version ?? ''} placeholder="3.0.8" width={84} onCommit={(v) => onChange({ ...c, version: v })} />}
        </>
      )}
      <button type="button" onClick={onRemove} aria-label={`Remove the ${f.label} condition`} title="Remove condition"
        className="grid h-[22px] w-[22px] cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:bg-[#FDECEC] hover:text-[#B91C1C]"><X size={13} /></button>
    </span>
  );
}

function NodeEditor({ schema, entity, node, depth, onChange }: { schema: Schema; entity: string; node: QNode; depth: number; onChange: (n: QNode) => void }) {
  const ent = schema.entities.find((e) => e.key === entity);
  if (!ent) return null;
  const setCond = (i: number, c: Cond | null) => onChange({ ...node, where: c ? node.where.map((x, j) => (j === i ? c : x)) : node.where.filter((_, j) => j !== i) });
  const setRel = (i: number, r: QRel | null) => onChange({ ...node, relations: r ? node.relations.map((x, j) => (j === i ? r : x)) : node.relations.filter((_, j) => j !== i) });
  const rels = ent.relations.filter((r) => schema.entities.some((e) => e.key === r.key));
  return (
    <>
      <span className="inline-flex flex-wrap items-center gap-1.5">
        {node.where.length > 0 && <span className="text-[11.5px] text-[#64748B]">where</span>}
        {node.where.map((c, i) => (c.field === 'id' ? (
          <span key={i} className="inline-flex h-[32px] items-center gap-1.5 rounded-[8px] border border-[#E2E5EC] bg-[#F6F7FB] pl-2.5 pr-1 text-[12px]" data-cond="id">
            <span className="text-[#64748B]">this {ent.label}</span><b className="max-w-[220px] truncate font-semibold" title={String(c.value)}>{String(c.value)}</b>
            <button type="button" onClick={() => setCond(i, null)} aria-label="Remove the record condition" title="Remove condition"
              className="grid h-[22px] w-[22px] cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:bg-[#FDECEC] hover:text-[#B91C1C]"><X size={13} /></button>
          </span>
        ) : <CondEditor key={i} ent={ent} c={c} onChange={(x) => setCond(i, x)} onRemove={() => setCond(i, null)} />))}
        <button type="button" className={ghost} data-add-cond={entity} onClick={() => onChange({ ...node, where: [...node.where, newCond(ent.fields[0])] })}><Plus size={12} />condition</button>
        {depth < MAX_DEPTH && rels.length > 0 && (
          <button type="button" className={ghost} data-add-rel={entity}
            onClick={() => onChange({ ...node, relations: [...node.relations, { rel: rels[0].key, mode: 'have', where: [], q: '', relations: [] }] })}><Plus size={12} />related records</button>
        )}
      </span>
      {node.relations.map((r, i) => (
        <div key={i} className="mt-1.5 flex flex-wrap items-center gap-1.5 border-l-2 border-[#C9DCEB] pl-2.5" data-rel={r.rel}>
          <span className="text-[11.5px] text-[#64748B]">{depth === 1 ? 'and that' : 'that'}</span>
          <select aria-label="Have or do not have" value={r.mode} className={`${pick} font-medium`} onChange={(e) => setRel(i, { ...r, mode: e.target.value as QRel['mode'] })}>
            <option value="have">have</option><option value="not_have">do not have</option>
          </select>
          <select aria-label="Related records" value={r.rel} className={`${pick} font-medium`} onChange={(e) => setRel(i, { rel: e.target.value, mode: r.mode, where: [], q: '', relations: [] })}>
            {rels.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
          </select>
          <NodeEditor schema={schema} entity={r.rel} node={r} depth={depth + 1} onChange={(n) => setRel(i, { ...r, ...n })} />
          <button type="button" onClick={() => setRel(i, null)} aria-label="Remove this relation" title="Remove relation"
            className="grid h-[22px] w-[22px] cursor-pointer place-items-center rounded border-0 bg-transparent text-[#94A3B8] hover:bg-[#FDECEC] hover:text-[#B91C1C]"><X size={13} /></button>
        </div>
      ))}
    </>
  );
}

export function QueryBuilder({ schema, tree, onChange }: { schema: Schema; tree: QTree; onChange: (t: QTree) => void }) {
  const [draft, setDraft] = useState(tree);
  useEffect(() => setDraft(tree), [tree]);
  const update = (t: QTree) => { setDraft(t); if (nodeDone(t)) onChange(t); };
  return (
    <div className="text-[12px] text-[#0F172A]" data-query-builder>
      <span className="mr-1.5 inline-flex items-center gap-1.5">
        <span className="text-[11.5px] font-semibold text-[#334155]">Find</span>
        <select aria-label="Record type" value={draft.entity} className={`${pick} font-semibold capitalize`} data-find
          onChange={(e) => update({ entity: e.target.value, where: [], q: '', relations: [] })}>
          {schema.entities.map((e) => <option key={e.key} value={e.key}>{e.plural}</option>)}
        </select>
      </span>
      <NodeEditor schema={schema} entity={draft.entity} node={draft} depth={1} onChange={(n) => update({ ...draft, ...n, entity: draft.entity })} />
    </div>
  );
}
