'use client';

/** AI services (network): every host's AI services seen on the network (web chats and desktop AI apps that keep no
 *  history on the PC), by program and user. The agent samples every minute; the agentless scan at scan time. */
import { Segmented } from '@/components/ai/ui';
import { AiNetUsage } from '../../assets/_ai/AiNetUsage';
import { Box, Empty } from './_ui';
import { RANGES, type Range } from './_api';

const MINUTES: Record<Range, number> = { '15m': 15, '1h': 60, '24h': 1440, '2d': 2880, '3d': 4320, '7d': 10_080, '14d': 20_160,
  '30d': 43_200, '60d': 86_400, '90d': 129_600 };

export function NetworkTab({ range, setRange }: { range: Range; setRange: (r: Range) => void }) {
  // whole minutes, so the query key (and the request) stays the same between renders
  const since = new Date(Math.floor(Date.now() / 60_000) * 60_000 - MINUTES[range] * 60_000).toISOString();
  return (
    <Box title="AI services used (network)" sub="Which program and user talked to which AI service, from each host's own network connections. No content is read."
      right={<Segmented label="Time range" value={range} options={RANGES} onChange={(v) => setRange(v as Range)} />}>
      <div className="px-3">
        <AiNetUsage since={since} showHost header={false}
          empty={<Empty title="Nothing seen yet">Hosts appear here after their agent (1.4.1 or later) checks in, or after an agentless scan.</Empty>} />
      </div>
    </Box>
  );
}
