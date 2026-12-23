'use client';

/** Browser tab: turn the browser guard on or off, and three views: Settings (a rule per kind, what people may do,
 *  the organization's message with a live preview of the dialog, which sites), Keys and set up (_keys.tsx, _setup.tsx)
 *  and Events (_events.tsx). Saves with PUT /data-protection/browser (the whole policy, as the server wants it). */
import { type ReactNode } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Globe, Power } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { Failed, Segmented, Toggle, input } from '@/components/ai/ui';
import { useToast } from '@/components/ui/ToastProvider';
import { confirmDialog } from '../../helpdesk/_confirm';
import {
  BROWSER_KINDS, MESSAGE_MAX, MODE_LABEL, QK, errText, isConflict, parseDomains, putBrowser,
  type BrowserBody, type BrowserKind, type BrowserPolicy, type DataProtection, type RuleMode,
} from './_api';
import { Box, KindChip } from './_parts';
import { DialogPreview } from './_preview';
import { StaleNotice, useVersionedForm } from './_form';
import { KeysBox } from './_keys';
import { SetupBox } from './_setup';
import { EventsBox } from './_events';

export type BrowserView = 'settings' | 'setup' | 'events';
const VIEWS = [{ value: 'settings', label: 'Settings' }, { value: 'setup', label: 'Keys and set up' }, { value: 'events', label: 'Events' }] as const;
const MODES = (['off', 'warn', 'block'] as RuleMode[]).map((m) => ({ value: m, label: MODE_LABEL[m] }));

const body = (b: BrowserPolicy): BrowserBody => ({
  enabled: b.enabled, rules: b.rules, allow_send_anyway: b.allow_send_anyway, mask_option: b.mask_option, message: b.message,
  sites: b.sites, extra_sites: b.extra_sites, skip_sites: b.skip_sites,
});
type Form = Omit<BrowserBody, 'enabled' | 'extra_sites' | 'skip_sites'> & { extra: string; skip: string };
const toForm = (b: BrowserPolicy): Form => ({
  rules: { ...b.rules }, allow_send_anyway: b.allow_send_anyway, mask_option: b.mask_option, message: b.message ?? '',
  sites: b.sites, extra: b.extra_sites.join('\n'), skip: b.skip_sites.join('\n'),
});

/** PUT /data-protection/browser with base_version. A 409 (someone else changed it) is an error toast and a refetch. */
function useSaveBrowser() {
  const qc = useQueryClient();
  const { toast } = useToast();
  return useMutation({
    mutationFn: putBrowser,
    onSuccess: (d) => qc.setQueryData(QK.main, d),
    onError: (e) => {
      if (!isConflict(e)) return;
      toast({ title: 'Changed by someone else', message: errText(e), type: 'error' });
      qc.invalidateQueries({ queryKey: QK.main });
    },
  });
}

/** The big on/off, with what it means right now (and the next step when no PC is connected yet). */
function Status({ d, goSetup }: { d: DataProtection; goSetup: () => void }) {
  const b = d.places.browser;
  const { toast } = useToast();
  const save = useSaveBrowser();
  const active = b.active_keys;
  const flip = async () => {
    const on = !b.enabled;
    const ok = await confirmDialog(on
      ? { title: 'Turn on browser protection', confirmLabel: 'Turn on', message: 'PCs with the CAIVA Data Guard extension start warning or blocking on AI websites within 15 minutes, using the rules in Settings.' }
      : { title: 'Turn off browser protection', confirmLabel: 'Turn off', danger: true, message: 'The extension stops checking what staff paste or send to AI websites, within 15 minutes. Your rules are kept.' });
    if (!ok) return;
    save.mutate({ ...body(b), enabled: on, base_version: b.version }, {
      onSuccess: () => toast({ title: on ? 'Browser protection is on' : 'Browser protection is off', type: 'success' }),
      onError: (e) => { if (!isConflict(e)) toast({ title: 'Not saved', message: errText(e), type: 'error' }); },
    });
  };
  return (
    <section className="flex flex-wrap items-center gap-4 rounded-xl border bg-white px-4 py-3" style={{ borderColor: b.enabled ? '#A7F3D0' : T.border }} data-dp-browser-status>
      <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full" style={{ background: b.enabled ? '#ECFDF5' : T.track, color: b.enabled ? T.success : T.muted }} aria-hidden>
        <Globe size={20} />
      </span>
      <div className="min-w-0 flex-1">
        <h2 className="m-0 text-[15px] font-bold" style={{ color: T.text }}>Stop sensitive data in the browser: {b.enabled ? 'On' : 'Off'}</h2>
        <p className="m-0 text-[12.5px]" style={{ color: T.muted }}>
          {b.enabled
            ? 'When staff paste or send card numbers, CNICs, passwords and more into an AI website, the browser warns or stops them first. The text itself never leaves the PC.'
            : 'Off: nothing is checked in the browser. Turn it on, then install the CAIVA Data Guard extension on the PCs.'}
        </p>
        {b.enabled && active === 0 && (
          <p className="m-0 mt-1 text-[12.5px] font-semibold" style={{ color: '#92400E' }}>
            No PC is connected yet.{' '}
            <button type="button" onClick={goSetup} className={`border-0 bg-transparent p-0 font-semibold underline ${focusRing}`} style={{ color: T.base }}>Create a key and install the extension</button>.
          </p>
        )}
      </div>
      <button type="button" role="switch" aria-checked={b.enabled} aria-label="Browser protection" onClick={flip} disabled={!d.can_edit || save.isPending}
        title={d.can_edit ? undefined : 'Only administrators change this'}
        className={`inline-flex items-center gap-2 rounded-full border px-1.5 py-1.5 pr-4 text-[13px] font-bold disabled:cursor-not-allowed disabled:opacity-60 ${focusRing}`}
        style={b.enabled ? { background: T.success, borderColor: T.success, color: '#fff' } : { background: '#fff', borderColor: T.border, color: T.ink2 }}>
        <span className="grid h-7 w-7 place-items-center rounded-full" style={{ background: b.enabled ? '#fff' : T.track, color: b.enabled ? T.success : T.muted }}>
          <Power size={15} aria-hidden />
        </span>
        {save.isPending ? 'Saving…' : b.enabled ? 'On' : 'Off'}
      </button>
    </section>
  );
}

function Settings({ d }: { d: DataProtection }) {
  const b = d.places.browser;
  const ro = !d.can_edit;
  const { toast } = useToast();
  const save = useSaveBrowser();
  const v = useVersionedForm(toForm(b), b.version);
  const { f, setF, dirty } = v;
  const extra = parseDomains(f.extra), skip = parseDomains(f.skip);
  const msgOk = f.message.length <= MESSAGE_MAX;
  const sitesOk = !extra.bad.length && !skip.bad.length && (f.sites === 'all_ai' || extra.ok.length > 0);
  const label = (k: string) => d.kinds.find((x) => x.key === k)?.label ?? k;
  const example = (k: string) => d.kinds.find((x) => x.key === k)?.example;
  const setRule = (k: BrowserKind, m: RuleMode) => setF({ ...f, rules: { ...f.rules, [k]: m } });
  const submit = () => save.mutate({
    enabled: b.enabled, rules: f.rules, allow_send_anyway: f.allow_send_anyway, mask_option: f.mask_option, message: f.message.trim(),
    sites: f.sites, extra_sites: extra.ok, skip_sites: f.sites === 'all_ai' ? skip.ok : [], base_version: v.base,
  }, {
    onSuccess: (d) => {
      v.savedAs(toForm(d.places.browser), d.places.browser.version);
      toast({ title: 'Browser settings saved', message: 'PCs pick them up within 15 minutes.', type: 'success' });
    },
  });
  const failed = save.isError && !isConflict(save.error);
  const area = `${input} ${focusRing} w-full font-mono text-[12px]`;
  return (
    <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); if (dirty && msgOk && sitesOk) submit(); }} data-dp-browser-settings>
      {ro && <p className="m-0 text-[12px]" style={{ color: T.muted }}>Only administrators change these settings.</p>}
      <Box title="What to do when it is found" sub="Off: let it through. Warn: ask first. Block: stop it (the person can still mask it and go on, if you allow that below).">
        <ul className="m-0 list-none divide-y p-0" style={{ borderColor: T.line }}>
          {BROWSER_KINDS.map((k) => (
            <li key={k} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2" data-dp-rule={k}>
              <span className="flex min-w-0 flex-wrap items-center gap-2">
                <KindChip kind={k} label={label(k)} />
                {example(k) && <code className="truncate font-mono text-[11.5px]" style={{ color: T.muted }}>e.g. {example(k)}</code>}
              </span>
              {ro ? <span className="text-[12.5px] font-semibold" style={{ color: T.ink2 }}>{MODE_LABEL[f.rules[k] ?? 'off']}</span>
                : <Segmented label={`When ${label(k)} is found`} value={f.rules[k] ?? 'off'} options={MODES} onChange={(m) => setRule(k, m)} />}
            </li>
          ))}
        </ul>
        <p className="border-t px-4 py-2 text-[11.5px]" style={{ borderColor: T.line, color: T.muted }}>Names are not looked for in the browser: too many ordinary words look like names.</p>
      </Box>

      <Box title="What people see" sub="The dialog never shows the value itself, only what kind of data was found.">
        <div className="grid gap-4 p-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,420px)]">
          <div className="flex flex-col gap-3">
            <Toggle title="Let people send anyway after a warning" checked={f.allow_send_anyway} disabled={ro} onChange={(v) => setF({ ...f, allow_send_anyway: v })}>
              Only for kinds set to Warn. Blocked kinds can never be sent as they are. Each “send anyway” is recorded in Events.
            </Toggle>
            <Toggle title="Offer “Mask and send”" checked={f.mask_option} disabled={ro} onChange={(v) => setF({ ...f, mask_option: v })}>
              Replaces what was found with a placeholder such as &lt;CARD&gt;, then pastes or sends the rest.
            </Toggle>
            <label className="flex flex-col gap-1 text-[12.5px] font-semibold" style={{ color: T.text }}>
              Your message (optional)
              <textarea value={f.message} disabled={ro} rows={3} maxLength={MESSAGE_MAX} onChange={(e) => setF({ ...f, message: e.target.value })}
                placeholder="e.g. Customer data must not be shared with AI tools. Questions? Contact the IT Security desk, ext. 1234."
                className={`${input} ${focusRing} w-full`} style={{ borderColor: msgOk ? T.border : T.danger }} aria-describedby="dp-msg-count" />
              <span id="dp-msg-count" className="self-end text-[11px] font-normal tabular-nums" style={{ color: msgOk ? T.muted : T.danger }}>
                {f.message.length}/{MESSAGE_MAX}
              </span>
            </label>
          </div>
          <DialogPreview rules={f.rules} allowSendAnyway={f.allow_send_anyway} maskOption={f.mask_option} message={f.message} />
        </div>
      </Box>

      <Box title="Which websites" sub="Where the extension checks. Everywhere else it does nothing.">
        <div className="flex flex-col gap-3 p-4">
          <fieldset className="flex flex-col gap-2" disabled={ro}>
            <legend className="sr-only">Which websites</legend>
            {([['all_ai', 'All AI websites CAIVA knows', 'ChatGPT, Gemini, Claude, Copilot, DeepSeek and the rest of CAIVA’s AI website list; new ones are added for you.'],
              ['listed', 'Only the websites I list', 'Nothing else is checked.']] as const).map(([v, t, sub]) => (
              <label key={v} className="flex cursor-pointer items-start gap-2 text-[12.5px]">
                <input type="radio" name="dp-sites" className={`mt-0.5 ${focusRing}`} checked={f.sites === v} onChange={() => setF({ ...f, sites: v })} />
                <span><b style={{ color: T.text }}>{t}</b><span className="block" style={{ color: T.muted }}>{sub}</span></span>
              </label>
            ))}
          </fieldset>
          <div className={`grid gap-3 ${f.sites === 'all_ai' ? 'md:grid-cols-2' : ''}`}>
            <label className="flex flex-col gap-1 text-[12.5px] font-semibold" style={{ color: T.text }}>
              {f.sites === 'all_ai' ? 'Also check these websites' : 'Check these websites'}
              <textarea value={f.extra} disabled={ro} rows={4} onChange={(e) => setF({ ...f, extra: e.target.value })} className={area}
                style={{ borderColor: extra.bad.length || (f.sites === 'listed' && !extra.ok.length) ? T.danger : T.border }}
                placeholder={'chat.internal-ai.example.com\nai.vendor.example'} aria-describedby="dp-extra-hint" />
              <span id="dp-extra-hint" className="text-[11.5px] font-normal" style={{ color: extra.bad.length ? T.danger : T.muted }}>
                {extra.bad.length ? `Not a website name: ${extra.bad.slice(0, 3).join(', ')}${extra.bad.length > 3 ? '…' : ''}`
                  : f.sites === 'listed' && !extra.ok.length ? 'Add at least one website.' : 'One per line, e.g. chat.example.com. Its sub-sites are included.'}
              </span>
            </label>
            {f.sites === 'all_ai' && (
              <label className="flex flex-col gap-1 text-[12.5px] font-semibold" style={{ color: T.text }}>
                Never check these websites
                <textarea value={f.skip} disabled={ro} rows={4} onChange={(e) => setF({ ...f, skip: e.target.value })} className={area}
                  style={{ borderColor: skip.bad.length ? T.danger : T.border }} placeholder="copilot.internal.example.com" aria-describedby="dp-skip-hint" />
                <span id="dp-skip-hint" className="text-[11.5px] font-normal" style={{ color: skip.bad.length ? T.danger : T.muted }}>
                  {skip.bad.length ? `Not a website name: ${skip.bad.slice(0, 3).join(', ')}` : 'For an AI tool your organization approved for this data.'}
                </span>
              </label>
            )}
          </div>
        </div>
      </Box>

      {!ro && (
        <div className="sticky bottom-0 z-10 flex flex-wrap items-center justify-end gap-2 rounded-xl border bg-white px-4 py-2.5 shadow-[0_-2px_8px_rgba(15,23,42,.06)]" style={{ borderColor: T.border }}>
          {v.stale && <div className="w-full"><StaleNotice onReload={() => { v.reload(); save.reset(); }} onKeep={() => { v.keepMine(); save.reset(); }} /></div>}
          {failed && <span role="alert" className="mr-auto text-[12.5px] font-semibold" style={{ color: T.danger }}>{errText(save.error)}</span>}
          {!failed && <span className="mr-auto text-[12px]" style={{ color: dirty ? '#92400E' : T.muted }} role="status">{dirty ? 'You have changes that are not saved.' : 'No changes.'}</span>}
          <button type="button" disabled={!dirty || save.isPending} onClick={() => { v.reload(); save.reset(); }}
            className={`rounded-md border bg-white px-3 py-1.5 text-[12.5px] font-semibold disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`} style={{ borderColor: T.border, color: T.ink2 }}>Discard</button>
          <button type="submit" disabled={!dirty || !msgOk || !sitesOk || save.isPending}
            className={`rounded-md px-3.5 py-1.5 text-[12.5px] font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50 ${focusRing}`} style={{ background: T.base }}>
            {save.isPending ? 'Saving…' : 'Save changes'}</button>
        </div>
      )}
    </form>
  );
}

export function BrowserTab({ d, loading, error, view, setView }: {
  d?: DataProtection; loading: boolean; error: ReactNode; view: BrowserView; setView: (v: BrowserView) => void;
}) {
  return (
    <div className="flex flex-col gap-3" data-dp-browser={view}>
      {loading ? <div className="h-[76px] animate-pulse rounded-xl" style={{ background: T.track }} aria-busy="true" />
        : d ? <Status d={d} goSetup={() => setView('setup')} /> : error}
      <div className="flex"><Segmented label="Browser" value={view} options={VIEWS} onChange={setView} /></div>
      {view === 'settings' && (loading ? <div className="h-[420px] animate-pulse rounded-xl" style={{ background: T.track }} aria-busy="true" />
        : d ? <Settings d={d} /> : <Failed message="The browser settings could not be loaded. Keys, set up and events still work." />)}
      {view === 'setup' && <div className="flex flex-col gap-3"><KeysBox /><SetupBox /></div>}
      {view === 'events' && <EventsBox enabled={d?.places.browser.enabled} goSetup={() => setView('setup')} goSettings={() => setView('settings')} />}
    </div>
  );
}
