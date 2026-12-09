'use client';

/** Quality over time: the online evaluations' mean score per scorer (0 to 1) and the turns that failed their
 *  evaluation, per eval job or all jobs, from the turns' stored evaluations. The failing turns open in Discovery. */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Bar, CartesianGrid, ComposedChart, Line, Tooltip, XAxis, YAxis } from 'recharts';
import { T, focusRing } from '@/lib/interactive/tokens';
import { QK, getQuality, type Range } from './_api';
import { AXIS, Box, Chart, Empty, Failed, KpiTile, Legend, Loading, PALETTE, Segmented, TIP, btn, compact, pct, tickOf, tipLabel } from './_ui';

const FAIL_C = '#B91C1C';

export function QualityTrend({ showFailing }: { showFailing: () => void }) {
  const [rng, setRng] = useState<Range>('7d');
  const [job, setJob] = useState<number | null>(null);
  const q = useQuery({ queryKey: QK.quality(rng, job), queryFn: () => getQuality(rng, job) });
  const d = q.data;
  return (
    <Box title="Quality over time" sub="Online evaluation scores per scorer (0 to 1, higher is better) and the turns that failed their evaluation"
      right={(
        <div className="flex flex-wrap items-center gap-2">
          <select value={job ?? ''} onChange={(e) => setJob(e.target.value ? Number(e.target.value) : null)} aria-label="Eval job"
            className={`rounded-md border bg-white px-2 py-1 text-[12.5px] ${focusRing}`} style={{ borderColor: T.border }}>
            <option value="">All eval jobs</option>
            {(d?.jobs ?? []).map((j) => <option key={j.id} value={String(j.id)}>{j.name}</option>)}
          </select>
          <Segmented label="Range" value={rng} options={[{ value: '24h', label: '24 h' }, { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }] as const} onChange={setRng} />
        </div>
      )}>
      {q.isLoading ? <Loading what="the quality trend" /> : q.isError || !d ? <Failed message="Could not load the quality trend." onRetry={() => q.refetch()} /> : d.totals.scored === 0 ? (
        <Empty title="No evaluated turns in this range">Online evaluation jobs and &quot;Evaluate session&quot; score turns that have captured text; their scores appear here.</Empty>
      ) : (
        <div data-obs-quality>
          <div className="grid grid-cols-2 gap-2 px-4 pt-3 sm:grid-cols-4">
            <KpiTile k={{ label: 'Evaluated turns', value: compact(d.totals.scored), sub: `${d.scorers.length} scorer${d.scorers.length === 1 ? '' : 's'}` }} />
            <KpiTile k={{ label: 'Pass rate', value: pct(d.totals.pass_rate, 0), sub: `${compact(d.totals.passed)} passed every scorer` }} />
            <KpiTile k={{ label: 'Failing turns', value: compact(d.totals.failed), sub: 'failed at least one scorer' }} />
            <div className="flex items-center">
              <button type="button" className={btn} style={{ borderColor: T.border, color: T.base }} disabled={!d.totals.failed} onClick={showFailing} data-action="show-failing">
                Show failing turns in Discovery</button>
            </div>
          </div>
          <Legend items={[...d.scorers.map((s, i) => ({ label: s.name, color: PALETTE[i % PALETTE.length] })), { label: 'Failing turns', color: FAIL_C }]} />
          <Chart name="quality">
            <ComposedChart data={d.points} margin={{ top: 8, right: 4, bottom: 0, left: 0 }}>
              <CartesianGrid stroke="#EEF1F5" vertical={false} />
              <XAxis dataKey="t" tick={AXIS} tickLine={false} axisLine={false} tickFormatter={tickOf(d.bucket, d.range)} minTickGap={28} />
              <YAxis yAxisId="score" domain={[0, 1]} tick={AXIS} tickLine={false} axisLine={false} width={32} tickFormatter={(v) => Number(v).toFixed(1)} />
              <YAxis yAxisId="n" orientation="right" tick={AXIS} tickLine={false} axisLine={false} width={30} allowDecimals={false} />
              <Tooltip labelFormatter={tipLabel} contentStyle={TIP} formatter={(v, n) => [n === 'Failing turns' ? String(v) : Number(v).toFixed(2), String(n)]} />
              <Bar yAxisId="n" dataKey="failed" name="Failing turns" fill={FAIL_C} fillOpacity={0.35} isAnimationActive={false} cursor="pointer" onClick={showFailing} />
              {d.scorers.map((s, i) => (
                <Line key={s.key} yAxisId="score" type="monotone" dataKey={s.key} name={s.name} stroke={PALETTE[i % PALETTE.length]} strokeWidth={1.75} dot={false} connectNulls isAnimationActive={false} />
              ))}
            </ComposedChart>
          </Chart>
        </div>
      )}
    </Box>
  );
}
