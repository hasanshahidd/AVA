'use client';

/** Sessions: every agent session (telemetry) and AI gateway session (one key, user and day), searchable, filtered
 *  and paged. Administrators also search the captured prompts and see each session's first message. */
import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { Filter, Search } from 'lucide-react';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, getSessions, type Filters, type Range, type SessionRow } from './_api';
import { OlderDays, rangeSince } from './_older';
import { Choice, Popover, menuHead, type Custom } from './_range';
import { Coverage, StillReading, hostOf, inScope, useReadingNote, useSources } from './_reading';
import { Box, DENSE, Empty, Failed, ItemLinks, Loading, SourceMark, StatusDot, TD, TH, btn, compact, ms, primary, usd, when } from './_ui';

const SORTS = [
  { value: '-last_activity', label: 'Latest activity' }, { value: '-cost', label: 'Highest cost' }, { value: '-tokens', label: 'Most tokens' },
  { value: '-turns', label: 'Most turns' }, { value: '-duration', label: 'Longest' }, { value: '-errors', label: 'Most errors' },
] as const;
/** A long session id cut to its start; the full id is in the title. */
const shortId = (s: string) => (s.length > 14 ? `${s.slice(0, 12)}…` : s);
type Sort = (typeof SORTS)[number]['value'];
const STATUS = [{ value: '', label: 'All' }, { value: 'ok', label: 'OK (no errors)' }, { value: 'error', label: 'With errors' }] as const;
type Status = (typeof STATUS)[number]['value'];

/** Brand-blue header, bold white: set as important inline styles, as the house table style (light blue) is !important. */
const brandHead = (el: HTMLTableCellElement | null) => {
  if (!el) return;
  el.style.setProperty('background', T.base, 'important');
  el.style.setProperty('color', '#fff', 'important');
  el.style.setProperty('border-bottom-color', T.base, 'important');
};

function Row({ r }: { r: SessionRow }) {
  const href = `/ai/observability/sessions/${encodeURIComponent(r.id)}`;   // a session shows its whole chat
  const sid = r.session_key ?? r.id;
  return (
    <tr className="border-t hover:bg-[#F8FAFC]" style={{ borderColor: T.line }} data-session={r.id}>
      <td className={`${TD} min-w-[220px] max-w-[380px]`}>
        <Link href={href} className={`flex min-w-0 items-center gap-1.5 font-semibold hover:underline ${focusRing}`} style={{ color: T.text }}>
          <SourceMark catalogueKey={r.catalogue_key} name={r.source ?? 'AI'} size={18} />
          <span className="truncate">{r.title || r.source || 'Unknown source'}</span>
          {r.kind === 'gateway' && <span className="ml-1.5 shrink-0 rounded px-1 py-0.5 text-[10.5px] font-semibold" style={{ background: T.track, color: T.ink2 }}>Gateway</span>}
        </Link>
        {r.title && <p className="truncate text-[11.5px] font-medium" style={{ color: T.ink2 }}>{r.source ?? 'Unknown source'}</p>}
        {r.first_message && r.first_message !== r.title
          ? <p className="truncate text-[11.5px]" style={{ color: T.muted }} title={r.first_message}>{r.first_message}</p>
          : !r.first_message && r.prompt_length != null && <p className="text-[11.5px]" style={{ color: T.muted }} title="Length of the first prompt; its text is not captured">Prompt {r.prompt_length.toLocaleString()} chars</p>}
        <p className="truncate font-mono text-[11px]" style={{ color: T.faint }} title={`Session ID: ${sid}`}>
          {shortId(sid)}{r.app_tag ? <span className="font-sans"> · {r.app_tag}</span> : null}
        </p>
      </td>
      <td className={TD}><ItemLinks aiItemRef={r.ai_item_ref} hostId={r.host_asset_id} hostName={r.host_name} /></td>
      <td className={`${TD} font-mono text-[11px]`} style={{ color: T.muted }} title="Salted hash of the user's e-mail or account id">{r.user ?? '—'}</td>
      <td className={`${TD} text-right tabular-nums`}>{compact(r.turns)}</td>
      <td className={TD}><StatusDot status={r.status} />{r.rule_hits ? <span className="ml-2 text-[11px] font-semibold" style={{ color: '#9A3412' }}>{r.rule_hits} rule hit{r.rule_hits > 1 ? 's' : ''}</span> : null}</td>
      <td className={`${TD} text-right tabular-nums`}>{ms(r.duration_ms)}</td>
      <td className={`${TD} text-right tabular-nums`} title={`${(r.tokens_in ?? 0).toLocaleString()} in, ${(r.tokens_out ?? 0).toLocaleString()} out${r.from_metrics ? ' (from the source\'s metrics)' : ''}`}>
        <span className="whitespace-nowrap" style={{ color: T.muted }}>{compact(r.tokens_in ?? 0)} → {compact(r.tokens_out ?? 0)}</span>{' '}
        <span className="whitespace-nowrap font-semibold">= {compact((r.tokens_in ?? 0) + (r.tokens_out ?? 0))}{r.from_metrics ? '*' : ''}</span>
      </td>
      <td className={`${TD} text-right tabular-nums`}>{usd(r.cost_usd)}</td>
      <td className={`${TD} whitespace-nowrap`}>{when(r.last_activity)}</td>
    </tr>
  );
}

/** custom: a from / to range picked on the page (the preset `range` then reaches back to its start); asked: the user
 *  picked the range here, so a range past what is copied asks the PCs at once. */
export function SessionsTab({ range, custom, asked, filters, goConnect }: { range: Range; custom: Custom; asked: boolean; filters: Filters; goConnect: () => void }) {
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  const [status, setStatus] = useState<Status>('');
  const [sort, setSort] = useState<Sort>('-last_activity');
  const [page, setPage] = useState(1);
  useEffect(() => { const t = setTimeout(() => { setQ(text.trim()); setPage(1); }, 300); return () => clearTimeout(t); }, [text]);
  useEffect(() => setPage(1), [range, custom, filters, status, sort]);
  // since / until narrow the preset to the custom dates (a server that does not know them shows the whole preset)
  const params = { range, since: custom?.since, until: custom?.until, q: q || undefined, ...filters, status: status || undefined, sort, page, page_size: 25 };
  const s = useQuery({ queryKey: QK.sessions(params), queryFn: () => getSessions(params), placeholderData: keepPreviousData });
  const d = s.data;
  const note = useReadingNote(filters);
  const pages = d ? Math.max(1, Math.ceil(d.total / d.page_size)) : 1;
  const since = useMemo(() => custom?.since ?? rangeSince(range), [custom, range]);
  const sources = useSources().data?.sources ?? [];
  const scope = sources.filter((x) => x.sync && inScope(x, filters));
  const targets = scope.map((x) => ({ app: x.label, host: hostOf(x), hostId: x.host_asset_id, sync: x.sync }));
  const filtersOn = (status ? 1 : 0) + (sort !== '-last_activity' ? 1 : 0);
  return (
    <div className="flex flex-col gap-2">
    <OlderDays since={since} targets={targets} hostId={filters.host_id} sourceId={filters.source_id} autoAsk={asked && !!custom} />
    {scope.length > 0 && (
      <details className="rounded-lg border bg-white px-3 py-1.5 text-[12px]" style={{ borderColor: T.border, color: T.ink2 }} data-obs-coverage>
        <summary className={`cursor-pointer font-semibold ${focusRing}`} style={{ color: T.ink2 }}>What CAIVA has copied from the PCs ({scope.length} app{scope.length === 1 ? '' : 's'})</summary>
        <div className="flex flex-col gap-1 pb-1 pt-1.5">{scope.map((x) => <div key={x.id} className="flex flex-wrap items-center gap-x-1.5"><b style={{ color: T.text }}>{x.label}</b><Coverage source={x} /></div>)}</div>
      </details>
    )}
    <Box title="Sessions" sub={d ? `${d.total.toLocaleString()} active in this range${d.can_read_content ? '' : ' · prompt search is for administrators'}` : undefined}
      right={
        <div className="flex flex-wrap items-center gap-2">
          <label className="relative">
            <span className="sr-only">Search sessions</span>
            <Search size={13} className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2" style={{ color: T.faint }} aria-hidden />
            <input value={text} onChange={(e) => setText(e.target.value)} maxLength={200} data-obs-session-search
              placeholder={d?.can_read_content && d.capture_text ? 'Source, host, session, user hash or prompt text' : 'Source, host, session or user hash'}
              className={`w-[300px] rounded-md border bg-white py-1 pl-7 pr-2 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }} />
          </label>
          <Popover data="sessions-filter" active={filtersOn > 0} width={220} right
            label={<><Filter size={13} aria-hidden />Filter{filtersOn > 0 && <span className="rounded-full px-1.5 text-[10.5px] text-white" style={{ background: T.base }}>{filtersOn}</span>}</>}>
            {(close) => (
              <>
                <p className={menuHead} style={{ color: T.muted }}>Status</p>
                {STATUS.map((o) => <Choice key={o.value} on={status === o.value} onClick={() => { setStatus(o.value); close(); }}>{o.label}</Choice>)}
                <p className={menuHead} style={{ color: T.muted }}>Sort by</p>
                {SORTS.map((o) => <Choice key={o.value} on={sort === o.value} onClick={() => { setSort(o.value); close(); }}>{o.label}</Choice>)}
              </>
            )}
          </Popover>
        </div>
      }>
      {s.isLoading ? <Loading what="sessions" /> : s.isError || !d ? <Failed message="Could not load the sessions." onRetry={() => s.refetch()} /> : d.rows.length === 0 && note && !q && !status ? <StillReading note={note} /> : d.rows.length === 0 ? (
        <Empty title={q || status ? 'No session matches' : 'No sessions in this range'}
          action={!q && !status && !d.sources.length ? <button type="button" className={primary} style={{ background: T.base }} onClick={goConnect}>Connect a tool</button> : undefined}>
          {q || status ? 'Try another search, status or a longer time range.' : 'Sessions appear as soon as a connected tool or the AI gateway sends a request.'}
        </Empty>
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className={`w-full ${DENSE}`}>
              <thead><tr data-obs-sessions-head>
                {(['Session', 'AI item and host', 'User', 'Turns', 'Status', 'Duration', 'Tokens', 'Cost', 'Last activity'] as const).map((h) => (
                  <th key={h} className={`${TH} ${['Turns', 'Duration', 'Tokens', 'Cost'].includes(h) ? 'text-right' : ''}`} ref={brandHead}>{h}</th>
                ))}
              </tr></thead>
              <tbody>{d.rows.map((r) => <Row key={r.id} r={r} />)}</tbody>
            </table>
          </div>
          <div className="flex items-center justify-between gap-2 border-t px-4 py-2 text-[12px]" style={{ borderColor: T.line, color: T.muted }}>
            <span>{d.rows.some((r) => r.from_metrics) ? '* tokens and cost from the source\'s metrics' : ''}</span>
            <span className="flex items-center gap-2">
              Page {d.page} of {pages}
              <button type="button" className={btn} style={{ borderColor: T.border }} disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>Previous</button>
              <button type="button" className={btn} style={{ borderColor: T.border }} disabled={page >= pages} onClick={() => setPage((p) => p + 1)}>Next</button>
            </span>
          </div>
        </>
      )}
    </Box>
    </div>
  );
}
