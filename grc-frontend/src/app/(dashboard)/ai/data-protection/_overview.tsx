'use client';

/** Overview tab: what CAIVA hides (each kind with an example, how it looks masked and which places hide it) and where
 *  it applies: one card per place, edited in place by administrators (PUT /data-protection/gateway | /observability,
 *  each through that place's own settings and audit). Help Desk AI masks on its own: shown, not a setting. */
import { useState, type ReactNode } from 'react';
import Link from 'next/link';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Pencil } from 'lucide-react';
import { T } from '@/lib/interactive/tokens';
import { Days, Failed, TD, TH, Toggle, btn } from '@/components/ai/ui';
import { useToast } from '@/components/ui/ToastProvider';
import { DENSE } from '../../admin/ai-guardrails/_box';
import {
  BROWSER_KINDS, HELPDESK_KINDS, QK, errText, isConflict, putGateway, putObservability,
  type DataProtection, type GatewayBody, type Kind, type Limits, type ObservabilityBody, type Version,
} from './_api';
import { Box, KindChip, LINK, Line, ModeChip, OnOff, SaveBar } from './_parts';
import { StaleNotice, useVersionedForm } from './_form';

type Tone = 'ok' | 'warn' | 'none';
const PILL: Record<Tone, { c: string; bg: string }> = { ok: { c: T.success, bg: '#ECFDF5' }, warn: { c: '#92400E', bg: '#FEF4E4' }, none: { c: T.ink2, bg: T.track } };
function Pill({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className="inline-flex whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-bold" style={{ color: PILL[tone].c, background: PILL[tone].bg }}>{children}</span>;
}
/** What a place keeps, in one pill: nothing kept, kept with personal data hidden, or kept as typed. */
const keepPill = (capture: boolean, pii: boolean) =>
  !capture ? <Pill tone="ok">Text not saved</Pill> : pii ? <Pill tone="ok">Saved, personal data hidden</Pill> : <Pill tone="warn">Saved as typed</Pill>;
const days = (n: number) => `${n.toLocaleString()} day${n === 1 ? '' : 's'}`;

function Cell({ children, tone = 'none', title }: { children: ReactNode; tone?: Tone | 'always' | 'muted'; title?: string }) {
  if (tone === 'muted') return <span className="text-[11.5px]" style={{ color: T.faint }} title={title}>{children}</span>;
  const s = tone === 'always' ? { c: T.base, bg: T.soft } : PILL[tone];
  return <span className="inline-flex whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-semibold" style={{ color: s.c, background: s.bg }} title={title}>{children}</span>;
}

function savedCell(k: Kind, capture: boolean, pii: boolean) {
  if (k.always_on) return <Cell tone="always" title="Always masked before anything is saved">Always</Cell>;
  if (!capture) return <Cell tone="muted" title="This place does not save the text, so there is nothing to hide">Text not saved</Cell>;
  return pii ? <Cell tone="ok">Hidden</Cell> : <Cell tone="warn" title="Saved as typed: turn on 'Hide personal data'">Kept</Cell>;
}

function KindsTable({ d }: { d: DataProtection }) {
  const g = d.places.gateway, o = d.places.observability, b = d.places.browser;
  const hdKinds = d.places.helpdesk.kinds ?? HELPDESK_KINDS;
  return (
    <Box title="What CAIVA hides" sub="Each kind of data CAIVA looks for, how it looks once hidden, and where it is hidden today.">
      <div className="overflow-x-auto">
        <table className={`w-full min-w-[820px] ${DENSE}`} data-dp-kinds>
          <thead><tr>
            <th className={TH} scope="col">What</th><th className={TH} scope="col">Example</th><th className={TH} scope="col">Shown as</th>
            <th className={TH} scope="col">AI gateway</th><th className={TH} scope="col">AI Observability</th><th className={TH} scope="col">Help Desk AI</th>
            <th className={TH} scope="col">Browser</th>
          </tr></thead>
          <tbody>{d.kinds.map((k) => (
            <tr key={k.key} className="border-t" style={{ borderColor: T.line }} data-dp-kind={k.key}>
              <th scope="row" className={`${TD} text-left font-semibold`}><KindChip kind={k.key} label={k.label} /></th>
              <td className={TD}><code className="break-all font-mono text-[11.5px]" style={{ color: T.ink2 }}>{k.example}</code></td>
              <td className={TD}><code className="font-mono text-[11.5px] font-semibold" style={{ color: T.text }}>{k.masked}</code></td>
              <td className={TD}>{savedCell(k, g.capture, g.pii_mask)}</td>
              <td className={TD}>{savedCell(k, o.capture_text, o.pii_mask)}</td>
              <td className={TD}>{hdKinds.includes(k.key) ? <Cell tone="always">Always</Cell> : <Cell tone="muted">Not looked for</Cell>}</td>
              <td className={TD}>{!k.browser || !BROWSER_KINDS.includes(k.key as never) ? <Cell tone="muted" title="The browser does not look for this kind">Not looked for</Cell>
                : !b.enabled ? <Cell tone="muted" title="Browser protection is off">Off</Cell>
                : <ModeChip mode={b.rules[k.key as keyof typeof b.rules] ?? 'off'} />}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      <p className="border-t px-4 py-2 text-[12px]" style={{ borderColor: T.line, color: T.muted }}>
        This is about what CAIVA saves and what leaves a browser. What an AI model itself receives through the gateway is checked by the{' '}
        <Link href="/admin/ai-guardrails" className={LINK} style={{ color: T.base }}>AI guardrails</Link>.
      </p>
    </Box>
  );
}

function EditButton({ onClick, what }: { onClick: () => void; what: string }) {
  return (
    <button type="button" onClick={onClick} className={`${btn} inline-flex items-center gap-1 bg-white`} style={{ borderColor: T.border, color: T.base }} aria-label={`Change ${what}`}>
      <Pencil size={12} aria-hidden /> Change
    </button>
  );
}

const inRange = (n: number, min: number, max: number) => Number.isInteger(n) && n >= min && n <= max;
const limitsOk = (f: { retention_days: number; payload_retention_days: number }, l: Limits) =>
  inRange(f.retention_days, l.retention_min_days, l.retention_max_days) && inRange(f.payload_retention_days, l.payload_retention_min_days, l.payload_retention_max_days);

/** Edit-in-place state of one place: the form (kept through a refetch while it has unsaved changes), the version it
 *  is based on (sent as base_version), save with a toast, and a 409 (changed by someone else) as an error toast and a
 *  refetch, the unsaved changes kept with StaleNotice to reload theirs or keep mine. Other errors show inline. */
function usePlaceForm<B>(saved: B, version: Version | undefined, of: (d: DataProtection) => { form: B; version?: Version },
  put: (b: B & { base_version?: Version }) => Promise<DataProtection>, done: string, alsoRefresh: string[]) {
  const qc = useQueryClient();
  const { toast } = useToast();
  const [editing, setEditing] = useState(false);
  const v = useVersionedForm(saved, version);
  const save = useMutation({
    mutationFn: () => put({ ...v.f, base_version: v.base }),
    onSuccess: (d) => {
      qc.setQueryData(QK.main, d);
      const now = of(d);
      v.savedAs(now.form, now.version);
      alsoRefresh.forEach((k) => qc.invalidateQueries({ queryKey: [k, 'settings'] }));
      setEditing(false);
      toast({ title: done, type: 'success' });
    },
    onError: (e) => {
      if (!isConflict(e)) return;
      toast({ title: 'Changed by someone else', message: errText(e), type: 'error' });
      qc.invalidateQueries({ queryKey: QK.main });
    },
  });
  const cancel = () => { v.reload(); setEditing(false); save.reset(); };
  const notice = editing && v.stale ? <StaleNotice onReload={() => { v.reload(); save.reset(); }} onKeep={() => { v.keepMine(); save.reset(); }} /> : null;
  const error = save.isError && !isConflict(save.error) ? <Failed message={errText(save.error)} /> : null;
  return { editing, setEditing, f: v.f, setF: v.setF, save, cancel, dirty: v.dirty, notice, error };
}

const gwForm = (g: DataProtection['places']['gateway']): GatewayBody =>
  ({ capture: g.capture, pii_mask: g.pii_mask, retention_days: g.retention_days, payload_retention_days: g.payload_retention_days });
const obsForm = (o: DataProtection['places']['observability']): ObservabilityBody => ({ capture_text: o.capture_text, pii_mask: o.pii_mask,
  retention_days: o.retention_days, payload_retention_days: o.payload_retention_days, data_leak_rule: o.data_leak_rule });

function GatewayCard({ d }: { d: DataProtection }) {
  const g = d.places.gateway, l = g.limits;
  const p = usePlaceForm(gwForm(g), g.version, (x) => ({ form: gwForm(x.places.gateway), version: x.places.gateway.version }),
    putGateway, 'AI gateway settings saved', ['ai-gateway']);
  const { f, setF } = p;
  return (
    <Box title="AI gateway" sub="Calls your own apps make through CAIVA's AI gateway." data-dp-place="gateway"
      right={<span className="flex items-center gap-2">{keepPill(g.capture, g.pii_mask)}{d.can_edit && !p.editing && <EditButton what="the AI gateway settings" onClick={() => p.setEditing(true)} />}</span>}>
      {!p.editing ? (
        <dl className="m-0 px-4 py-2">
          <Line k="Save prompts and replies">{g.capture ? 'Yes' : 'No'}</Line>
          <Line k="Hide personal data in what is saved">{g.capture ? <OnOff on={g.pii_mask} /> : <span style={{ color: T.faint }}>Nothing saved</span>}</Line>
          <Line k="Passwords, keys and tokens">Always hidden</Line>
          <Line k="Keep prompts and replies for">{days(g.payload_retention_days)}</Line>
          <Line k="Keep the request log for">{days(g.retention_days)}</Line>
        </dl>
      ) : (
        <form className="flex flex-col gap-3 px-4 py-3" onSubmit={(e) => { e.preventDefault(); if (p.dirty && limitsOk(f, l)) p.save.mutate(); }}>
          {p.notice}{p.error}
          <Toggle title="Save prompts and replies" checked={f.capture} disabled={false} onChange={(v) => setF({ ...f, capture: v })}>
            Keeps each call&apos;s text so administrators can read it in AI gateway → Activity. Off: calls still work; only the text is not saved.
          </Toggle>
          <Toggle title="Hide personal data in what is saved" checked={f.pii_mask} disabled={!f.capture} onChange={(v) => setF({ ...f, pii_mask: v })}>
            Names, e-mails, card numbers and national IDs are replaced in the saved copy. Passwords, keys and tokens are always hidden.
          </Toggle>
          <Days label="Keep prompts and replies for" value={f.payload_retention_days} min={l.payload_retention_min_days} max={l.payload_retention_max_days}
            disabled={false} onChange={(v) => setF({ ...f, payload_retention_days: v })} hint="Then the text is deleted." />
          <Days label="Keep the request log for" value={f.retention_days} min={l.retention_min_days} max={l.retention_max_days}
            disabled={false} onChange={(v) => setF({ ...f, retention_days: v })} hint="Times, tokens and cost." />
          <SaveBar dirty={p.dirty} ok={limitsOk(f, l)} busy={p.save.isPending} onCancel={p.cancel} />
        </form>
      )}
    </Box>
  );
}

function ObservabilityCard({ d }: { d: DataProtection }) {
  const o = d.places.observability, l = o.limits;
  const p = usePlaceForm(obsForm(o), o.version, (x) => ({ form: obsForm(x.places.observability), version: x.places.observability.version }),
    putObservability, 'AI Observability settings saved', ['ai-obs']);
  const { f, setF } = p;
  return (
    <Box title="AI Observability" sub="AI chats and agents the CAIVA agent reads on your PCs." data-dp-place="observability"
      right={<span className="flex items-center gap-2">{keepPill(o.capture_text, o.pii_mask)}{d.can_edit && !p.editing && <EditButton what="the AI Observability settings" onClick={() => p.setEditing(true)} />}</span>}>
      {!p.editing ? (
        <dl className="m-0 px-4 py-2">
          <Line k="Keep chat text">{o.capture_text ? 'Yes' : 'No (default)'}</Line>
          <Line k="Hide personal data in kept text">{o.capture_text ? <OnOff on={o.pii_mask} /> : <span style={{ color: T.faint }}>Nothing kept</span>}</Line>
          <Line k="Flag secrets or personal data in chats"><OnOff on={o.data_leak_rule} /></Line>
          <Line k="Keep chat text for">{days(o.payload_retention_days)}</Line>
          <Line k="Keep usage records for">{days(o.retention_days)}</Line>
        </dl>
      ) : (
        <form className="flex flex-col gap-3 px-4 py-3" onSubmit={(e) => { e.preventDefault(); if (p.dirty && limitsOk(f, l)) p.save.mutate(); }}>
          {p.notice}{p.error}
          <Toggle title="Keep chat text" checked={f.capture_text} disabled={false} onChange={(v) => setF({ ...f, capture_text: v })}>
            Keeps the prompts, replies and tool text. Off by default. Only administrators read it, and every read is recorded.
          </Toggle>
          <Toggle title="Hide personal data in kept text" checked={f.pii_mask} disabled={!f.capture_text} onChange={(v) => setF({ ...f, pii_mask: v })}>
            E-mails, card and account numbers and national IDs are replaced. Passwords, keys and tokens are always hidden.
          </Toggle>
          <Toggle title="Flag secrets or personal data in chats" checked={f.data_leak_rule} disabled={false} onChange={(v) => setF({ ...f, data_leak_rule: v })}>
            Raises a finding when someone puts them into an AI app on a PC. Works even when chat text is not kept.
          </Toggle>
          <Days label="Keep chat text for" value={f.payload_retention_days} min={l.payload_retention_min_days} max={l.payload_retention_max_days}
            disabled={false} onChange={(v) => setF({ ...f, payload_retention_days: v })} hint="Then the text is deleted." />
          <Days label="Keep usage records for" value={f.retention_days} min={l.retention_min_days} max={l.retention_max_days}
            disabled={false} onChange={(v) => setF({ ...f, retention_days: v })} hint="Sessions, steps, models and cost." />
          <SaveBar dirty={p.dirty} ok={limitsOk(f, l)} busy={p.save.isPending} onCancel={p.cancel} />
        </form>
      )}
    </Box>
  );
}

function HelpdeskCard({ d }: { d: DataProtection }) {
  const label = (k: string) => d.kinds.find((x) => x.key === k)?.label ?? k;
  return (
    <Box title="Help Desk AI" sub="Ticket summaries, root-cause reports and other Help Desk AI help." data-dp-place="helpdesk" right={<Pill tone="ok">Always on</Pill>}>
      <div className="flex flex-col gap-2 px-4 py-3 text-[12.5px]" style={{ color: T.ink2 }}>
        <p className="m-0">{d.places.helpdesk.note || 'Help Desk AI hides these before anything goes to the AI model. It is not a setting.'}</p>
        <div className="flex flex-wrap gap-1.5">{(d.places.helpdesk.kinds ?? HELPDESK_KINDS).map((k) => <KindChip key={k} kind={k} label={label(k)} />)}</div>
      </div>
    </Box>
  );
}

function BrowserCard({ d, goBrowser }: { d: DataProtection; goBrowser: () => void }) {
  const b = d.places.browser;
  const label = (k: string) => d.kinds.find((x) => x.key === k)?.label ?? k;
  const by = (m: 'block' | 'warn') => BROWSER_KINDS.filter((k) => b.rules[k] === m).map(label);
  const blocks = by('block'), warns = by('warn');
  const sites = b.sites === 'listed' ? `Only ${b.extra_sites.length.toLocaleString()} listed site${b.extra_sites.length === 1 ? '' : 's'}`
    : `All ${b.ai_sites_count ? `${b.ai_sites_count} ` : ''}AI websites${b.extra_sites.length ? ` + ${b.extra_sites.length}` : ''}${b.skip_sites.length ? `, ${b.skip_sites.length} skipped` : ''}`;
  return (
    <Box title="Browser" sub="ChatGPT and other AI websites, through the CAIVA Data Guard extension." data-dp-place="browser"
      right={<span className="flex items-center gap-2"><OnOff on={b.enabled} />
        <button type="button" onClick={goBrowser} className={`${btn} bg-white`} style={{ borderColor: T.border, color: T.base }}>{d.can_edit ? 'Set up' : 'Open'}</button></span>}>
      {!b.enabled ? (
        <div className="flex flex-col items-start gap-2 px-4 py-3 text-[12.5px]" style={{ color: T.ink2 }}>
          <p className="m-0">Off. When on, the browser warns or stops staff before they paste or send card numbers, CNICs, passwords and more into an AI website.</p>
          <button type="button" onClick={goBrowser} className={`${LINK} border-0 bg-transparent p-0 text-[12.5px]`} style={{ color: T.base }}>How to turn it on →</button>
        </div>
      ) : (
        <dl className="m-0 px-4 py-2">
          <Line k="Blocks">{blocks.length ? blocks.join(', ') : 'Nothing'}</Line>
          <Line k="Warns">{warns.length ? warns.join(', ') : 'Nothing'}</Line>
          <Line k="Send anyway after a warning">{b.allow_send_anyway ? 'Allowed' : 'Not allowed'}</Line>
          <Line k="Sites">{sites}</Line>
        </dl>
      )}
    </Box>
  );
}

export function OverviewTab({ d, goBrowser }: { d: DataProtection; goBrowser: () => void }) {
  return (
    <div className="flex flex-col gap-3" data-dp-overview>
      <KindsTable d={d} />
      <section aria-labelledby="dp-where" className="flex flex-col gap-2">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 id="dp-where" className="m-0 text-[14px] font-bold" style={{ color: T.text }}>Where it applies</h2>
          {!d.can_edit && <span className="text-[12px]" style={{ color: T.muted }}>Only administrators change these settings.</span>}
        </div>
        <div className="grid items-start gap-3 md:grid-cols-2">
          <GatewayCard d={d} /><ObservabilityCard d={d} /><BrowserCard d={d} goBrowser={goBrowser} /><HelpdeskCard d={d} />
        </div>
      </section>
    </div>
  );
}

