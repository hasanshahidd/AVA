'use client';

// The chart for a Help Desk library report or a no-code builder report: bar, line or pie over the
// rows' label column `x` and value columns `y` (recharts, the house chart library). "table" draws nothing.
import React from 'react';
import {
  Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';

export type ChartKind = 'table' | 'bar' | 'line' | 'pie';
const PALETTE = ['#005B96', '#0ea5e9', '#14b8a6', '#f59e0b', '#8b5cf6', '#ef4444', '#64748b', '#84cc16'];
const MAX_POINTS = 40;

export default function HdChart({ kind, rows, x, y, labels }: {
  kind: ChartKind;
  rows: Record<string, unknown>[];
  x: string | null;
  y: string[];
  labels: Record<string, string>;
}) {
  if (kind === 'table' || !x || y.length === 0 || rows.length === 0) return null;
  const data = rows.slice(0, MAX_POINTS).map((r) => ({
    ...Object.fromEntries(y.map((k) => [k, typeof r[k] === 'number' ? r[k] : Number(r[k]) || 0])),
    [x]: String(r[x] ?? '(none)'),
  }));
  const name = (k: string) => labels[k] ?? k;
  return (
    <div className="h-[260px] w-full" aria-label="Report chart">
      <ResponsiveContainer width="100%" height="100%">
        {kind === 'pie' ? (
          <PieChart>
            <Pie data={data} dataKey={y[0]} nameKey={x} innerRadius="45%" outerRadius="80%" paddingAngle={1}>
              {data.map((_, i) => <Cell key={i} fill={PALETTE[i % PALETTE.length]} />)}
            </Pie>
            <Tooltip />
            <Legend wrapperStyle={{ fontSize: 12 }} />
          </PieChart>
        ) : kind === 'line' ? (
          <LineChart data={data} margin={{ top: 8, right: 16, bottom: 4, left: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#E2E5EC" />
            <XAxis dataKey={x} tick={{ fontSize: 11 }} />
            <YAxis tick={{ fontSize: 11 }} />
            <Tooltip />
            <Legend wrapperStyle={{ fontSize: 12 }} />
            {y.map((k, i) => <Line key={k} dataKey={k} name={name(k)} stroke={PALETTE[i % PALETTE.length]} strokeWidth={2} dot={false} />)}
          </LineChart>
        ) : (
          <BarChart data={data} margin={{ top: 8, right: 16, bottom: 4, left: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#E2E5EC" />
            <XAxis dataKey={x} tick={{ fontSize: 11 }} interval={0} angle={data.length > 8 ? -25 : 0} textAnchor={data.length > 8 ? 'end' : 'middle'} height={data.length > 8 ? 60 : 30} />
            <YAxis tick={{ fontSize: 11 }} />
            <Tooltip />
            <Legend wrapperStyle={{ fontSize: 12 }} />
            {y.map((k, i) => <Bar key={k} dataKey={k} name={name(k)} fill={PALETTE[i % PALETTE.length]} radius={[3, 3, 0, 0]} />)}
          </BarChart>
        )}
      </ResponsiveContainer>
    </div>
  );
}
