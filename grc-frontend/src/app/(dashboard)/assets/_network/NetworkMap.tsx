'use client';

/** Network map: the IT asset inventory drawn as a network diagram.
 * Backbone (Internet, firewalls, routers, switches, subnets) is a tiered diagram; the servers, PCs and
 * other devices behind each backbone node are grouped in one box under it so the map stays readable
 * at hundreds of assets. Every link says how CAIVA knows it: measured (SNMP), declared, or inferred. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import {
  Camera, Cloud, Database, Download, Globe, HardDrive, Laptop, Layers, Maximize, Maximize2, Minimize, Minus, Monitor, Network, Phone,
  Bell, Plus, Printer, RefreshCw, Router, Search, Server, Shield, Wifi, X, Zap, type LucideIcon,
} from 'lucide-react';
import { networkMapApi, type NetEdge, type NetKind, type NetMap, type NetNode, type NetStatus } from '@/lib/networkMapApi';
import { fmtBps, ifKey, netmonApi, type AlarmSeverity, type NetAlarm, type PortLoad } from '@/lib/netmonApi';
import type { MapHighlight } from '@/lib/netflowApi';
import { CARD_SHADOW, Empty, Loading } from '../../dashboard/_components/kit';

/* ─── vocabulary ─────────────────────────────────────────────────────── */

const KIND: Record<NetKind, { icon: LucideIcon; label: string; plural: string }> = {
  internet: { icon: Globe, label: 'Internet', plural: 'Internet' },
  subnet: { icon: Layers, label: 'Subnet', plural: 'Subnets' },
  firewall: { icon: Shield, label: 'Firewall', plural: 'Firewalls' },
  router: { icon: Router, label: 'Router', plural: 'Routers' },
  switch: { icon: Network, label: 'Switch', plural: 'Switches' },
  ap: { icon: Wifi, label: 'Access point', plural: 'Access points' },
  server: { icon: Server, label: 'Server', plural: 'Servers' },
  workstation: { icon: Laptop, label: 'Workstation', plural: 'Workstations' },
  hypervisor: { icon: Layers, label: 'Hypervisor', plural: 'Hypervisors' },
  storage: { icon: HardDrive, label: 'Storage', plural: 'Storage' },
  database: { icon: Database, label: 'Database', plural: 'Databases' },
  printer: { icon: Printer, label: 'Printer', plural: 'Printers' },
  camera: { icon: Camera, label: 'Camera', plural: 'Cameras' },
  voip: { icon: Phone, label: 'Phone', plural: 'Phones' },
  ups: { icon: Zap, label: 'UPS', plural: 'UPS' },
  cloud: { icon: Cloud, label: 'Cloud', plural: 'Cloud' },
  device: { icon: Monitor, label: 'Device', plural: 'Other devices' },
};
const BACKBONE: NetKind[] = ['internet', 'subnet', 'firewall', 'router', 'switch'];
const UPSTREAM: NetKind[] = ['internet', 'router', 'firewall'];

const ST: Record<NetStatus, { label: string; c: string; ink: string; bg: string; rank: number }> = {
  offline: { label: 'Offline', c: '#DC2626', ink: '#991B1B', bg: '#FDECEC', rank: 5 },
  crit: { label: 'Critical', c: '#B91C1C', ink: '#991B1B', bg: '#FDECEC', rank: 4 },
  error: { label: 'Check error', c: '#7C3AED', ink: '#5B21B6', bg: '#F3EEFE', rank: 3 },
  warn: { label: 'Warning', c: '#F59E0B', ink: '#92400E', bg: '#FEF4E4', rank: 2 },
  ok: { label: 'Healthy', c: '#16A34A', ink: '#166534', bg: '#EAF7EE', rank: 1 },
  none: { label: 'Not monitored', c: '#94A3B8', ink: '#64748B', bg: '#F1F5F9', rank: 0 },
};
const stOf = (n?: NetNode) => ST[n?.status ?? 'none'] ?? ST.none;
const isProblem = (n?: NetNode) => stOf(n).rank >= 2;

const EVIDENCE: Record<NetEdge['kind'], { label: string; help: string; dash?: string; color: string; width: number }> = {
  measured: { label: 'Measured', help: 'Read from the devices themselves (SNMP LLDP / CDP / switch MAC tables).', color: '#475569', width: 2 },
  declared: { label: 'Declared', help: 'Recorded by a person as a "connects to" relationship on the asset.', dash: '8 3 2 3', color: '#28578F', width: 2 },
  inferred: { label: 'Inferred', help: 'Worked out from IP addresses: same subnet, or the only / nearest perimeter device.', dash: '4 4', color: '#A3AEBE', width: 1.5 },
};

/* ─── layout ─────────────────────────────────────────────────────────── */

const NODE_W = 184, NODE_H = 56, GROUP_W = 232, ROW = 26, GROUP_HEAD = 36, MAX_ROWS = 8, COL = 252, V_GAP = 64, PAD = 32;

type LNode = { id: string; w: number; h: number; up: boolean; top?: boolean; leaf?: boolean };
type Placed = { x: number; y: number; w: number; h: number };

/** Tiered network layout: the best-connected backbone device is the core; Internet / routers / firewalls
 * climb above it, everything else hangs below with each child under its parent (tidy tree over BFS). */
function layoutTree(nodes: LNode[], links: [string, string][]) {
  if (!nodes.length) return { pos: new Map<string, Placed>(), W: 600, H: 300 };
  const adj = new Map<string, string[]>(nodes.map((n) => [n.id, []]));
  links.forEach(([a, b]) => { if (adj.has(a) && adj.has(b) && a !== b) { adj.get(a)!.push(b); adj.get(b)!.push(a); } });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  // 1) rows: BFS from the best-connected device; upstream devices climb above it, the Internet is always
  //    the top of its branch (what hangs off the Internet sits below it, never above)
  const level = new Map<string, number>(), kids = new Map<string, string[]>(), roots: string[] = [];
  // the core is the best-connected switch / subnet; firewalls, routers and the Internet are never the centre
  const order = [...nodes].sort((a, b) => Number(!!a.top) - Number(!!b.top) || Number(a.up) - Number(b.up) || Number(!!a.leaf) - Number(!!b.leaf)
    || adj.get(b.id)!.length - adj.get(a.id)!.length || a.id.localeCompare(b.id));
  for (const s of order) {
    if (level.has(s.id)) continue;
    roots.push(s.id);
    level.set(s.id, 0);
    const q = [s.id];
    while (q.length) {
      const n = q.shift()!, ln = level.get(n)!, parentTop = !!byId.get(n)!.top;
      for (const m of adj.get(n)!) {
        if (level.has(m)) continue;
        const mn = byId.get(m)!;
        level.set(m, (mn.top || (mn.up && !parentTop)) && ln <= 0 ? ln - 1 : ln + 1);
        kids.set(n, [...(kids.get(n) ?? []), m]);
        q.push(m);
      }
    }
  }
  // 2) wanted column: a tidy tree (leaves take the next column, a parent sits over its children);
  //    the root's upstream branch is centred over the root
  const want = new Map<string, number>();
  let cursor = 0;
  const place = (n: string, skip?: Set<string>): number => {
    const ch = (kids.get(n) ?? []).filter((m) => !skip?.has(m));
    if (!ch.length) { want.set(n, cursor); cursor += 1; return want.get(n)!; }
    const xs = ch.map((m) => place(m));
    want.set(n, (xs[0] + xs[xs.length - 1]) / 2);
    return want.get(n)!;
  };
  for (const r of roots) {
    const up = new Set((kids.get(r) ?? []).filter((m) => level.get(m)! < 0));
    const rx = place(r, up);
    if (up.size) {
      const start = cursor;
      const xs = Array.from(up, (m) => place(m));
      const shift = rx - (xs[0] + xs[xs.length - 1]) / 2;
      const moved = new Set<string>();
      const mv = (n: string) => { if (moved.has(n)) return; moved.add(n); want.set(n, want.get(n)! + shift); (kids.get(n) ?? []).forEach(mv); };
      up.forEach(mv);
      cursor = Math.max(start, ...Array.from(moved, (n) => want.get(n)! + 1));
    }
    cursor += 0.5;   // a little air between separate networks
  }
  // 3) each row keeps its order but never overlaps: at least one column apart
  const x = new Map<string, number>();
  const levels = Array.from(new Set(level.values())).sort((a, b) => a - b);
  levels.forEach((l) => {
    let prev = -Infinity;
    nodes.filter((n) => level.get(n.id) === l).sort((a, b) => want.get(a.id)! - want.get(b.id)!).forEach((n) => {
      prev = Math.max(want.get(n.id)!, prev + 1);
      x.set(n.id, prev);
    });
  });
  // the Internet sits centred over everything that connects to it (alone on its row, so no overlap)
  nodes.filter((n) => n.top && adj.get(n.id)!.length).forEach((n) => {
    const row = nodes.filter((m) => level.get(m.id) === level.get(n.id));
    if (row.length === 1) x.set(n.id, adj.get(n.id)!.reduce((s, m) => s + x.get(m)!, 0) / adj.get(n.id)!.length);
  });
  const rowH = new Map(levels.map((l) => [l, Math.max(...nodes.filter((n) => level.get(n.id) === l).map((n) => n.h))]));
  const top = new Map<number, number>();
  let y = PAD;
  levels.forEach((l) => { top.set(l, y); y += rowH.get(l)! + V_GAP; });
  const xs = Array.from(x.values()), minX = Math.min(...xs), maxX = Math.max(...xs);
  const pos = new Map<string, Placed>();
  nodes.forEach((n) => pos.set(n.id, { x: PAD + (x.get(n.id)! - minX) * COL + (COL - n.w) / 2, y: top.get(level.get(n.id)!)!, w: n.w, h: n.h }));
  return { pos, W: PAD * 2 + (maxX - minX + 1) * COL, H: y - V_GAP + PAD };
}

/* ─── model: backbone + host groups ─────────────────────────────────── */

const RANK = { measured: 0, declared: 1, inferred: 2 };

function buildModel(data: NetMap) {
  const byId = new Map(data.nodes.map((n) => [n.id, n]));
  const isBackbone = (id: string) => BACKBONE.includes(byId.get(id)?.kind ?? 'device');
  const backbone = data.nodes.filter((n) => isBackbone(n.id));
  // each host joins the group of the backbone node it is most surely connected to
  const groupOf = new Map<string, string>();
  const best = new Map<string, NetEdge>();
  data.edges.forEach((e) => {
    const pairs: [string, string][] = [[e.source, e.target], [e.target, e.source]];
    pairs.forEach(([h, b]) => {
      if (isBackbone(h) || !isBackbone(b)) return;
      const cur = best.get(h);
      if (!cur || RANK[e.kind] < RANK[cur.kind]) { best.set(h, e); groupOf.set(h, b); }
    });
  });
  const groups = new Map<string, NetNode[]>();
  data.nodes.forEach((n) => {
    if (isBackbone(n.id)) return;
    const g = groupOf.get(n.id) ?? '__other';
    groups.set(g, [...(groups.get(g) ?? []), n]);
  });
  groups.forEach((list) => list.sort((a, b) => stOf(b).rank - stOf(a).rank || a.kind.localeCompare(b.kind) || a.name.localeCompare(b.name)));
  const bbEdges = data.edges.filter((e) => isBackbone(e.source) && isBackbone(e.target));
  const neighbours = new Map<string, { other: string; edge: NetEdge }[]>();
  data.edges.forEach((e) => {
    neighbours.set(e.source, [...(neighbours.get(e.source) ?? []), { other: e.target, edge: e }]);
    neighbours.set(e.target, [...(neighbours.get(e.target) ?? []), { other: e.source, edge: e }]);
  });
  return { byId, backbone, groups, groupOf, best, bbEdges, neighbours };
}

const groupHeight = (n: number, open: boolean) => GROUP_HEAD + Math.min(n, open ? n : MAX_ROWS) * ROW + (n > MAX_ROWS ? ROW : 0) + 8;

/* ─── page ───────────────────────────────────────────────────────────── */

/** compact: just the diagram (no page header, KPI row or notices), for embedding under another screen's result. */
export default function NetworkMapPanel({ alarms = [], onAlarms, highlight, toolbar, compact = false }: { alarms?: NetAlarm[]; onAlarms?: () => void; highlight?: MapHighlight | null; toolbar?: React.ReactNode; compact?: boolean }) {
  const q = useQuery({ queryKey: ['network-map'], queryFn: () => networkMapApi.get().then((r) => r.data), staleTime: 60_000 });
  return (
    <div className="flex flex-col gap-4">
      {!compact && <header className="flex flex-wrap items-end gap-3">
        <p className="m-0 min-w-0 flex-1 max-w-[760px] text-[13px] text-[#64748B]">Your inventory drawn as a network: how firewalls, routers, switches, servers and PCs connect, how sure each link is, and where the problems are. Click a device to open it.</p>
        <button type="button" onClick={() => q.refetch()} disabled={q.isFetching}
          className="inline-flex h-9 items-center gap-1.5 rounded-[10px] border border-[#D7DCE3] bg-white px-3 text-[12.5px] font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60">
          <RefreshCw size={14} className={q.isFetching ? 'animate-spin' : ''} aria-hidden />Refresh</button>
        <Link href="/asset-discovery" style={{ color: "#fff" }} className="inline-flex h-9 items-center rounded-[10px] bg-[#28578F] px-3.5 text-[12.5px] font-semibold hover:bg-[#1F4673]">Discover assets</Link>
      </header>}
      {q.isLoading ? <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}><Loading rows={6} note="Building the network from your inventory…" /></div>
        : q.isError ? <p role="alert" className="m-0 rounded-[12px] bg-[#FEF2F2] px-4 py-3 text-[13px] text-[#991B1B]">Could not load the network map. Try Refresh; if it keeps failing, check that you can open IT Asset Inventory.</p>
        : !q.data || (!q.data.nodes.length && !q.data.unplaced.length) ? (
          <div className={`rounded-[14px] bg-white p-6 ${CARD_SHADOW}`}>
            <Empty icon={<Network size={18} />} title="No devices in the inventory yet"
              body="Run a discovery scan or add assets with an IP address. CAIVA draws the network from your inventory: subnets from IP addresses, and real cabling from switches that answer SNMP."
              href="/asset-discovery" cta="Start discovery" />
          </div>)
        : <MapView data={q.data} alarms={alarms} onAlarms={onAlarms} highlight={highlight} toolbar={toolbar} compact={compact} />}
    </div>
  );
}

function MapView({ data, alarms, onAlarms, highlight, toolbar, compact }: { data: NetMap; alarms: NetAlarm[]; onAlarms?: () => void; highlight?: MapHighlight | null; toolbar?: React.ReactNode; compact?: boolean }) {
  const model = useMemo(() => buildModel(data), [data]);
  // a traced path / service: its devices and links stand out, everything else fades
  const hl = useMemo(() => highlight ? { nodes: new Set(highlight.nodes), edges: new Set(highlight.edges.map(([a, b]) => [a, b].sort().join('|'))) } : null, [highlight]);
  const hlEdge = (a: string, b: string) => !!hl?.edges.has([a, b].sort().join('|'));
  // live monitoring on top of the diagram: port load per link end, active alarms per device
  const loadQ = useQuery({ queryKey: ['netmon', 'links'], queryFn: () => netmonApi.links().then((r) => r.data.ports), refetchInterval: 60_000, staleTime: 30_000 });
  const ports = loadQ.data ?? {};
  const loadOf = (e: NetEdge): PortLoad | null => {
    let best: PortLoad | null = null;
    for (const end of [e.source, e.target]) for (const pair of e.ports) for (const part of pair.split(' - ')) {
      const l = ports[`${end}|${ifKey(part)}`];
      if (l && l.util != null && (!best || (best.util ?? -1) < l.util)) best = l;
    }
    return best;
  };
  const alarmsBy = useMemo(() => {
    const m = new Map<string, { n: number; worst: AlarmSeverity }>();
    const rank: Record<AlarmSeverity, number> = { critical: 0, major: 1, minor: 2, warning: 3, info: 4 };
    alarms.filter((a) => a.asset_id && a.state !== 'resolved' && !a.root_cause_id).forEach((a) => {
      const k = `a${a.asset_id}`, cur = m.get(k);
      m.set(k, { n: (cur?.n ?? 0) + 1, worst: !cur || rank[a.severity] < rank[cur.worst] ? a.severity : cur.worst });
    });
    return m;
  }, [alarms]);
  const activeAlarms = alarms.filter((a) => a.state !== 'resolved' && !a.root_cause_id).length;   // symptoms count with their cause
  const [sel, setSel] = useState<string | null>(null);
  const [hover, setHover] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [showInferred, setShowInferred] = useState(true);
  const [problemsOnly, setProblemsOnly] = useState(false);
  const [vlan, setVlan] = useState<number | null>(null);
  const onVlan = (n?: NetNode) => vlan == null || !!n?.vlans?.includes(vlan);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const s = search.trim().toLowerCase();
  const matches = useMemo(() => new Set(s ? data.nodes.filter((n) => `${n.name} ${(n.ips ?? []).join(' ')} ${n.segment ?? ''} ${n.subnet ?? ''}`.toLowerCase().includes(s)).map((n) => n.id) : []), [data, s]);

  // groups auto-open when they hold a search hit or the selected device
  const isOpen = (g: string) => open.has(g) || (model.groups.get(g) ?? []).some((h) => matches.has(h.id) || h.id === sel);
  const layout = useMemo(() => {
    const ln: LNode[] = model.backbone.map((n) => ({ id: n.id, w: NODE_W, h: NODE_H, up: UPSTREAM.includes(n.kind), top: n.kind === 'internet' }));
    const links: [string, string][] = model.bbEdges.map((e) => [e.source, e.target]);
    model.groups.forEach((list, g) => {
      ln.push({ id: `g:${g}`, w: GROUP_W, h: groupHeight(list.length, isOpen(g)), up: false, leaf: true });
      if (g !== '__other') links.push([g, `g:${g}`]);
    });
    return layoutTree(ln, links);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, open, matches, sel]);

  /* pan & zoom */
  const box = useRef<HTMLDivElement>(null);
  const [view, setView] = useState({ k: 1, x: 0, y: 0 });
  const fit = useCallback((readable = false) => {
    const el = box.current;
    if (!el) return;
    // first open: readable text (at least 60%), top of the diagram in view; the Fit button shows everything
    const k = Math.max(readable ? 0.6 : 0.2, Math.min(1, el.clientWidth / layout.W, el.clientHeight / layout.H));
    setView({ k, x: (el.clientWidth - layout.W * k) / 2, y: Math.max(0, (el.clientHeight - layout.H * k) / 2) });
  }, [layout.W, layout.H]);
  const fitted = useRef(false);
  useEffect(() => { if (!fitted.current) { fit(true); fitted.current = true; } }, [fit]);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect(), mx = e.clientX - r.left, my = e.clientY - r.top;
      setView((v) => {
        const k = Math.max(0.25, Math.min(2.5, v.k * (e.deltaY < 0 ? 1.12 : 1 / 1.12)));
        return { k, x: mx - ((mx - v.x) * k) / v.k, y: my - ((my - v.y) * k) / v.k };
      });
    };
    el.addEventListener('wheel', wheel, { passive: false });
    return () => el.removeEventListener('wheel', wheel);
  }, []);
  const drag = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null);
  const zoomBy = (f: number) => setView((v) => {
    const el = box.current, cx = (el?.clientWidth ?? 0) / 2, cy = (el?.clientHeight ?? 0) / 2;
    const k = Math.max(0.25, Math.min(2.5, v.k * f));
    return { k, x: cx - ((cx - v.x) * k) / v.k, y: cy - ((cy - v.y) * k) / v.k };
  });
  // bring a searched / selected item into view
  const focus = (id: string) => {
    const gid = model.byId.has(id) && !BACKBONE.includes(model.byId.get(id)!.kind) ? `g:${model.groupOf.get(id) ?? '__other'}` : id;
    const p = layout.pos.get(gid), el = box.current;
    if (!p || !el) return;
    setView((v) => ({ ...v, x: el.clientWidth / 2 - (p.x + p.w / 2) * v.k, y: el.clientHeight / 3 - (p.y + p.h / 2) * v.k }));
  };
  const select = (id: string | null) => { setSel(id); if (id) focus(id); };
  // click a device: open its asset page; Internet / virtual subnets have no asset, so show their details
  const router = useRouter();
  const openAsset = (id: string) => { const a = model.byId.get(id)?.asset_id; if (a) router.push(`/assets/${a}`); else select(id); };

  const svgRef = useRef<SVGSVGElement>(null);
  // Exports: the whole diagram (not just the visible part), with the pan/zoom transform removed.
  const svgMarkup = () => {
    const svg = svgRef.current?.cloneNode(true) as SVGSVGElement | undefined;
    if (!svg) return null;
    svg.setAttribute('viewBox', `0 0 ${layout.W} ${layout.H}`);
    svg.setAttribute('width', String(layout.W));
    svg.setAttribute('height', String(layout.H));
    svg.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    svg.setAttribute('style', `font-family:${getComputedStyle(svgRef.current!).fontFamily};background:#fff`);
    svg.removeAttribute('class');
    svg.querySelector('[data-viewport]')?.removeAttribute('transform');
    return new XMLSerializer().serializeToString(svg);
  };
  const fileName = (ext: string) => `network-map-${new Date().toISOString().slice(0, 10)}.${ext}`;
  const save = (blob: Blob, ext: string) => {
    const url = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = url; a.download = fileName(ext); a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const [exportErr, setExportErr] = useState<string | null>(null);
  const exportAs = (fmt: 'svg' | 'png' | 'pdf') => {
    setExportErr(null);
    const markup = svgMarkup();
    if (!markup) return;
    if (fmt === 'svg') return save(new Blob([markup], { type: 'image/svg+xml' }), 'svg');
    if (fmt === 'png') {
      // 2x for sharp text, capped so huge maps stay under the browser's canvas limit
      const scale = Math.min(2, 16000 / Math.max(layout.W, layout.H));
      const img = new Image();
      img.onload = () => {
        const c = document.createElement('canvas');
        c.width = Math.round(layout.W * scale); c.height = Math.round(layout.H * scale);
        const ctx = c.getContext('2d');
        if (!ctx) return setExportErr('Your browser could not create the image.');
        ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, c.width, c.height);
        ctx.drawImage(img, 0, 0, c.width, c.height);
        c.toBlob((b) => (b ? save(b, 'png') : setExportErr('Your browser could not create the image.')), 'image/png');
      };
      img.onerror = () => setExportErr('Your browser could not create the image.');
      img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(markup)}`;
      return;
    }
    // PDF: print the vector diagram on one page sized to the map; the print dialog's "Save as PDF" writes it.
    const frame = document.createElement('iframe');
    frame.setAttribute('aria-hidden', 'true');
    frame.style.cssText = 'position:fixed;width:0;height:0;border:0;right:0;bottom:0';
    document.body.appendChild(frame);
    const doc = frame.contentDocument, win = frame.contentWindow;
    if (!doc || !win) { frame.remove(); return setExportErr('Your browser blocked the PDF export.'); }
    doc.open();
    doc.write(`<!doctype html><html><head><title>${fileName('pdf').replace('.pdf', '')}</title><style>@page{size:${layout.W + 48}px ${layout.H + 48}px;margin:0}`
      + `html,body{margin:0}body{padding:24px;-webkit-print-color-adjust:exact;print-color-adjust:exact}svg{display:block}</style></head><body>${markup}</body></html>`);
    doc.close();
    setTimeout(() => { try { win.focus(); win.print(); } catch { setExportErr('Your browser blocked the PDF export.'); } setTimeout(() => frame.remove(), 60_000); }, 300);
  };

  // Full screen: the map card covers the window (works everywhere) and also asks the browser for real
  // full screen where it is allowed. Esc or the button leaves.
  const card = useRef<HTMLElement>(null);
  const [full, setFull] = useState(false);
  useEffect(() => {
    if (!full) return;
    const leftNative = () => { if (!document.fullscreenElement) setFull(false); };
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && setFull(false);
    const t = setTimeout(() => document.addEventListener('fullscreenchange', leftNative), 0);
    document.addEventListener('keydown', esc);
    return () => { clearTimeout(t); document.removeEventListener('fullscreenchange', leftNative); document.removeEventListener('keydown', esc); };
  }, [full]);
  useEffect(() => { const t = setTimeout(() => fit(), 60); return () => clearTimeout(t); }, [full]); // eslint-disable-line react-hooks/exhaustive-deps
  const toggleFull = () => {
    if (full) { setFull(false); if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined); return; }
    setFull(true);
    void card.current?.requestFullscreen?.()?.catch(() => undefined);
  };

  const { stats } = data;
  const problems = data.nodes.filter(isProblem).sort((a, b) => stOf(b).rank - stOf(a).rank);
  const down = data.edges.filter((e) => e.status === 'down');
  const near = (id: string) => !hover || hover === id || (model.neighbours.get(hover) ?? []).some((x) => x.other === id)
    || model.groupOf.get(id) === hover || id === `g:${hover}`;
  const dim = (n?: NetNode) => (problemsOnly && n && !isProblem(n)) || (s !== '' && n && !matches.has(n.id)) || (vlan != null && !onVlan(n));

  const elbow = (a: Placed, b: Placed) => {
    const [p, c] = a.y <= b.y ? [a, b] : [b, a];
    const px = p.x + p.w / 2, cx = c.x + c.w / 2;
    if (Math.abs(p.y - c.y) < 1) {
      const [l, r] = p.x < c.x ? [p, c] : [c, p];
      return { d: `M${l.x + l.w},${l.y + l.h / 2} H${r.x}`, mx: (l.x + l.w + r.x) / 2, my: l.y + l.h / 2 };
    }
    const y1 = p.y + p.h, y2 = c.y, my = y2 - V_GAP / 2;
    return { d: `M${px},${y1} V${my} H${cx} V${y2}`, mx: (px + cx) / 2, my };
  };

  const kinds = Object.entries(stats.by_kind).sort((a, b) => b[1] - a[1]);
  const segments = data.subnets.length;

  return (
    <>
      {!compact && <section className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7" aria-label="Summary">
        <Kpi label="Devices on the map" value={stats.assets - stats.unplaced} sub={`${stats.assets} in inventory`} />
        <Kpi label="Network devices" value={(stats.by_kind.firewall ?? 0) + (stats.by_kind.router ?? 0) + (stats.by_kind.switch ?? 0)}
          sub={`${stats.by_kind.firewall ?? 0} firewall · ${stats.by_kind.router ?? 0} router · ${stats.by_kind.switch ?? 0} switch`} />
        <Kpi label="Network segments" value={segments} sub="subnets found from IP addresses" />
        <Kpi label="Links" value={data.edges.length} sub={`${stats.links.measured} measured · ${stats.links.declared} declared · ${stats.links.inferred} inferred`} />
        <Kpi label="Need attention" value={stats.problems} tone={stats.problems ? 'warn' : 'ok'} sub="devices with health problems" />
        <Kpi label="Links down" value={stats.down} tone={stats.down ? 'crit' : 'ok'} sub="enabled ports not passing traffic" />
        <button type="button" onClick={onAlarms} className="text-left" aria-label="Open alarms">
          <Kpi label="Active alarms" value={activeAlarms} tone={activeAlarms ? 'crit' : 'ok'} sub="open the Alarms tab" /></button>
      </section>}

      {!compact && (stats.truncated > 0 || stats.unplaced > 0 || stats.links.measured === 0) && (
        <div className="flex flex-col gap-2">
          {stats.truncated > 0 && <Notice tone="warn">The map shows the first {data.nodes.length.toLocaleString()} devices: {stats.truncated.toLocaleString()} healthy
            hosts were left out to keep it responsive. Every firewall, router and switch is always shown; search finds the devices on the map.</Notice>}
          {stats.links.measured === 0 && data.nodes.length > 0 && <Notice tone="info">All links are inferred from IP addresses. For real cabling, add your switches and routers as SNMP devices
            in <Link href="/db-health?tab=list" className="font-semibold underline">DB & Device Health</Link> (or let discovery read them over SNMP) with LLDP or CDP switched on.</Notice>}
        </div>)}

      <section ref={card} className={`flex flex-col overflow-hidden bg-white ${full ? 'fixed inset-0 z-[100] h-screen w-screen' : `rounded-[14px] ${CARD_SHADOW}`}`}>
        <div className="flex flex-wrap items-center gap-2 border-b border-[#EEF1F5] px-4 py-3">
          <label className="relative flex min-w-[220px] flex-1 items-center md:max-w-[340px]">
            <Search size={14} className="pointer-events-none absolute left-2.5 text-[#94A3B8]" aria-hidden />
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find a device, IP or subnet" aria-label="Find a device, IP or subnet"
              onKeyDown={(e) => { if (e.key === 'Enter' && matches.size) select(Array.from(matches)[0]); }}
              className="h-9 w-full rounded-[10px] border border-[#D7DCE3] bg-white pl-8 pr-8 text-[12.5px] outline-none focus:border-[#28578F] focus:ring-2 focus:ring-[#28578F]/15" />
            {search && <button type="button" onClick={() => setSearch('')} aria-label="Clear search" className="absolute right-2 text-[#94A3B8] hover:text-[#334155]"><X size={14} /></button>}
          </label>
          {s && <span className="text-[12px] text-[#64748B]" role="status">{matches.size ? `${matches.size} found · Enter to jump` : 'No device matches'}</span>}
          <Toggle on={problemsOnly} set={setProblemsOnly} label="Problems only" />
          <Toggle on={showInferred} set={setShowInferred} label="Inferred links" />
          {!!data.vlans?.length && <select value={vlan ?? ''} onChange={(e) => setVlan(e.target.value ? Number(e.target.value) : null)} aria-label="Highlight a VLAN"
            className="h-8 max-w-[220px] rounded-[9px] border border-[#D7DCE3] bg-white px-2 text-[12px] text-[#334155]">
            <option value="">All VLANs</option>
            {data.vlans.map((v) => <option key={v.id} value={v.id}>{`VLAN ${v.id}${v.name && v.name !== `VLAN ${v.id}` ? ` · ${v.name}` : ''} (${v.switches} switch${v.switches === 1 ? '' : 'es'})`}</option>)}
          </select>}
          {toolbar}
          <span className="ml-auto inline-flex items-center gap-1">
            <IconBtn label="Zoom out" onClick={() => zoomBy(1 / 1.2)}><Minus size={14} /></IconBtn>
            <span className="w-11 text-center text-[11.5px] tabular-nums text-[#64748B]">{Math.round(view.k * 100)}%</span>
            <IconBtn label="Zoom in" onClick={() => zoomBy(1.2)}><Plus size={14} /></IconBtn>
            <IconBtn label="Fit to screen" onClick={() => fit()}><Maximize2 size={14} /></IconBtn>
            <IconBtn label={full ? 'Exit full screen' : 'Full screen'} onClick={toggleFull}>{full ? <Minimize size={14} /> : <Maximize size={14} />}</IconBtn>
            <DownloadMenu onPick={exportAs} />
          </span>
        </div>

        {vlan != null && <p role="status" className="m-0 flex items-center gap-2 border-b border-[#EEF1F5] bg-[#F5F3FF] px-4 py-2 text-[12px] text-[#5B21B6]">
          <i className="h-2 w-4 rounded-full bg-[#7C3AED]" aria-hidden />VLAN {vlan}: the switches carrying it stay bright and the links between two of them are purple. Everything else is faded.
          <button type="button" onClick={() => setVlan(null)} className="ml-auto font-semibold underline">Show all</button></p>}
        {highlight && <p role="status" className="m-0 flex items-center gap-2 border-b border-[#EEF1F5] bg-[#EEF4FB] px-4 py-2 text-[12.5px] text-[#1E3A5F]">
          <span className="inline-block h-1 w-5 rounded-full bg-[#28578F]" aria-hidden /><span className="min-w-0 flex-1 truncate" title={highlight.label}>{highlight.label}</span>
          {highlight.onClear && <button type="button" onClick={highlight.onClear} className="shrink-0 font-semibold text-[#28578F] underline">Clear</button>}</p>}
        {exportErr && <p role="alert" className="m-0 border-b border-[#EEF1F5] bg-[#FEF2F2] px-4 py-2 text-[12px] text-[#991B1B]">{exportErr}</p>}
        <div className={`grid xl:grid-cols-[minmax(0,1fr)_340px] ${full ? 'min-h-0 flex-1' : ''}`}>
          <div ref={box} className={`relative ${full ? 'h-full' : 'h-[640px]'} cursor-grab touch-none overflow-hidden bg-[#FAFBFD] active:cursor-grabbing`}
            onPointerDown={(e) => { if ((e.target as Element).closest('[data-node]')) return; drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y }; (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); }}
            onPointerMove={(e) => { const d = drag.current; if (d) setView((v) => ({ ...v, x: d.vx + e.clientX - d.x, y: d.vy + e.clientY - d.y })); }}
            onPointerUp={() => { drag.current = null; }} onClick={(e) => { if (!(e.target as Element).closest('[data-node]')) setSel(null); }}>
            <svg ref={svgRef} className="h-full w-full" role="img" aria-label={`Network diagram with ${data.nodes.length} devices and ${data.edges.length} links`}>
              <defs><pattern id="nm-dots" width="18" height="18" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="0.9" fill="#E2E8F0" /></pattern></defs>
              <rect width="100%" height="100%" fill="url(#nm-dots)" />
              <g data-viewport transform={`translate(${view.x} ${view.y}) scale(${view.k})`} style={{ fontFamily: 'inherit' }}>
                {/* backbone links */}
                {model.bbEdges.map((e, i) => {
                  if (e.kind === 'inferred' && !showInferred && e.status !== 'down') return null;
                  const a = layout.pos.get(e.source), b = layout.pos.get(e.target);
                  if (!a || !b) return null;
                  const g = elbow(a, b), ev = EVIDENCE[e.kind], isDown = e.status === 'down';
                  const ld = isDown ? null : loadOf(e), u = ld?.util ?? null;
                  const lc = u == null ? null : u >= 80 ? '#DC2626' : u >= 50 ? '#D97706' : '#16A34A';
                  // two ways to focus the map: a VLAN (purple) or a path / service highlight (blue)
                  const inVlan = vlan != null && onVlan(model.byId.get(e.source)) && onVlan(model.byId.get(e.target));
                  const onPath = hlEdge(e.source, e.target);
                  const faded = hl ? !onPath : !near(e.source) || !near(e.target) || (vlan != null ? !inVlan : dim(model.byId.get(e.source)) && dim(model.byId.get(e.target)));
                  return (
                    <g key={i} opacity={faded ? 0.15 : 1}>
                      {onPath && <path d={g.d} fill="none" stroke="#28578F" strokeOpacity={0.25} strokeWidth={10} strokeLinejoin="round" />}
                      <path d={g.d} fill="none" stroke={isDown ? '#DC2626' : inVlan ? '#7C3AED' : lc ?? (onPath ? '#28578F' : ev.color)} strokeWidth={isDown ? 2.5 : inVlan ? 3.5 : u != null ? Math.max(ev.width, 1.5 + (u / 100) * 3.5) : onPath ? 3 : ev.width} strokeDasharray={isDown ? '6 4' : ev.dash} strokeLinejoin="round" />
                      <title>{`${model.byId.get(e.source)?.name} ↔ ${model.byId.get(e.target)?.name}\n${ev.label} (${e.method})${e.ports.length ? `\nPorts: ${e.ports.join(', ')}` : ''}${isDown ? '\nLINK DOWN' : ''}${ld ? `\nLoad: ${Math.round(u ?? 0)}% · in ${fmtBps(ld.in_bps)} · out ${fmtBps(ld.out_bps)} (${ld.if_name})` : ''}`}</title>
                      {u != null && <g transform={`translate(${g.mx} ${g.my})`}>
                        <rect x={-19} y={-9} width={38} height={18} rx={9} fill="#fff" stroke={lc!} />
                        <text textAnchor="middle" y={4} fontSize={10.5} fontWeight={700} fill={lc!}>{Math.round(u)}%</text></g>}
                      {isDown && <g transform={`translate(${g.mx} ${g.my})`}>
                        <rect x={-62} y={-11} width={124} height={22} rx={11} fill="#FEF2F2" stroke="#FCA5A5" />
                        <text textAnchor="middle" y={4} fontSize={11} fontWeight={600} fill="#B91C1C">✕ {e.ports[0]?.split(' - ')[0] ?? 'link'} down</text></g>}
                    </g>);
                })}
                {/* backbone node -> its device group */}
                {Array.from(model.groups.keys()).map((g) => {
                  const a = layout.pos.get(g), b = layout.pos.get(`g:${g}`);
                  if (!a || !b) return null;
                  const list = model.groups.get(g)!;
                  const kind = list.reduce<NetEdge['kind']>((k, h) => { const e = model.best.get(h.id); return e && RANK[e.kind] < RANK[k] ? e.kind : k; }, 'inferred');
                  if (kind === 'inferred' && !showInferred) return null;
                  const ev = EVIDENCE[kind];
                  const onPath = !!hl && list.some((h) => hlEdge(g, h.id));
                  return <path key={g} d={elbow(a, b).d} fill="none" stroke={onPath ? '#28578F' : ev.color} strokeWidth={onPath ? 3 : ev.width} strokeDasharray={ev.dash} opacity={(hl ? onPath : near(g)) ? 1 : 0.15} />;
                })}
                {/* backbone nodes */}
                {model.backbone.map((n) => {
                  const p = layout.pos.get(n.id);
                  if (!p) return null;
                  const K = KIND[n.kind], t = stOf(n), Icon = K.icon, bad = isProblem(n), virtual = n.kind === 'internet' || n.kind === 'subnet';
                  const count = model.groups.get(n.id)?.length ?? 0;
                  const sub = n.kind === 'subnet' ? `${n.segment ?? data.subnets.find((x) => x.anchor === n.id)?.segment ?? 'Subnet'} · no gateway in inventory`
                    : n.kind === 'internet' ? 'Outside your network' : bad ? t.label : `${K.label}${n.ip ? ` · ${n.ip}` : ''}`;
                  return (
                    <g key={n.id} data-node transform={`translate(${p.x} ${p.y})`} opacity={(hl ? hl.nodes.has(n.id) : near(n.id) && !dim(n)) ? 1 : 0.28}
                      className="cursor-pointer outline-none" tabIndex={0} role="button" aria-label={`${n.name}, ${K.label}, ${t.label}${n.issue ? `: ${n.issue}` : ''}`}
                      onClick={() => openAsset(n.id)} onKeyDown={(e) => e.key === 'Enter' && openAsset(n.id)}
                      onMouseEnter={() => setHover(n.id)} onMouseLeave={() => setHover(null)}>
                      <rect width={NODE_W} height={NODE_H} rx={12} fill={virtual ? '#F8FAFC' : '#fff'} stroke={sel === n.id || hl?.nodes.has(n.id) ? '#28578F' : bad ? t.c : '#D9DFE7'}
                        strokeWidth={hl?.nodes.has(n.id) ? 3 : sel === n.id || bad ? 2 : 1} strokeDasharray={virtual ? '5 4' : undefined}
                        style={{ filter: virtual ? undefined : 'drop-shadow(0 1px 2px rgba(16,24,40,.08))' }} />
                      <rect x={9} y={10} width={36} height={36} rx={10} fill={virtual ? '#EEF2F7' : bad ? t.bg : '#EAF1F9'} />
                      <Icon x={18} y={19} width={18} height={18} color={virtual ? '#64748B' : bad ? t.ink : '#28578F'} strokeWidth={2} />
                      <text x={54} y={25} fontSize={12.5} fontWeight={600} fill="#0F172A">{clip(n.name, 17)}</text>
                      <text x={54} y={41} fontSize={10.5} fill={bad ? t.ink : '#64748B'}>{clip(sub, 24)}</text>
                      {!virtual && <circle cx={NODE_W - 12} cy={12} r={4} fill={t.c}><title>{t.label}</title></circle>}
                      {(() => { const al = alarmsBy.get(n.id); if (!al) return null;
                        const c = al.worst === 'critical' ? '#DC2626' : al.worst === 'major' ? '#EA580C' : '#D97706'; return (
                        <g transform="translate(-8 -8)"><rect width={30} height={18} rx={9} fill={c} />
                          <Bell x={5} y={3.5} width={11} height={11} color="#fff" strokeWidth={2.4} />
                          <text x={19} y={13} fontSize={10.5} fontWeight={700} fill="#fff">{al.n}</text>
                          <title>{`${al.n} active alarm${al.n === 1 ? '' : 's'} (worst: ${al.worst})`}</title></g>); })()}
                      {count > 0 && <g transform={`translate(${NODE_W - 12} ${NODE_H - 2})`}>
                        <rect x={-30} y={-9} width={36} height={18} rx={9} fill="#28578F" />
                        <text x={-12} y={4} textAnchor="middle" fontSize={10.5} fontWeight={700} fill="#fff">{count}</text></g>}
                    </g>);
                })}
                {/* device groups */}
                {Array.from(model.groups.entries()).map(([g, list]) => {
                  const p = layout.pos.get(`g:${g}`);
                  if (!p) return null;
                  const expanded = isOpen(g), shown = expanded ? list : list.slice(0, MAX_ROWS);
                  const anchor = model.byId.get(g), bad = list.filter(isProblem).length;
                  const title = g === '__other' ? 'Other connected devices' : anchor?.kind === 'subnet' ? (anchor.segment ?? anchor.name) : `Behind ${anchor?.name ?? g}`;
                  const cidr = anchor?.kind === 'subnet' ? anchor.name : data.subnets.find((x) => x.anchor === g)?.cidr;
                  return (
                    <g key={g} transform={`translate(${p.x} ${p.y})`} opacity={(hl ? list.some((h) => hl.nodes.has(h.id)) : near(`g:${g}`) || near(g)) ? 1 : 0.28}>
                      <rect width={GROUP_W} height={p.h} rx={12} fill="#fff" stroke={bad ? '#F5C27A' : '#D9DFE7'} style={{ filter: 'drop-shadow(0 1px 2px rgba(16,24,40,.06))' }} />
                      <text x={12} y={17} fontSize={11.5} fontWeight={700} fill="#0F172A">{clip(title, 24)}</text>
                      <text x={12} y={30} fontSize={10} fill="#64748B">{list.length} device{list.length === 1 ? '' : 's'}{cidr ? ` · ${cidr}` : ''}{bad ? ` · ${bad} need attention` : ''}</text>
                      <line x1={0} x2={GROUP_W} y1={GROUP_HEAD} y2={GROUP_HEAD} stroke="#EEF1F5" />
                      {shown.map((h, i) => {
                        const K = KIND[h.kind], t = stOf(h), Icon = K.icon, hit = matches.has(h.id), on = sel === h.id || !!hl?.nodes.has(h.id);
                        return (
                          <g key={h.id} data-node transform={`translate(4 ${GROUP_HEAD + 4 + i * ROW})`} className="cursor-pointer outline-none" tabIndex={0} role="button"
                            aria-label={`${h.name}, ${K.label}, ${t.label}`} opacity={dim(h) ? 0.3 : 1}
                            onClick={() => openAsset(h.id)} onKeyDown={(e) => e.key === 'Enter' && openAsset(h.id)}>
                            <rect width={GROUP_W - 8} height={ROW - 2} rx={7} fill={on ? '#EAF1F9' : hit ? '#FEF9C3' : 'transparent'} className="hover:fill-[#F1F5F9]" />
                            <Icon x={8} y={5} width={14} height={14} color={isProblem(h) ? t.ink : '#475569'} strokeWidth={2} />
                            <text x={28} y={16} fontSize={11.5} fill="#0F172A" fontWeight={on ? 600 : 400}>{clip(h.name, 18)}</text>
                            <text x={GROUP_W - 28} y={16} fontSize={10} fill="#94A3B8" textAnchor="end">{clip(h.ip ?? '', 14)}</text>
                            <circle cx={GROUP_W - 18} cy={12} r={3.5} fill={alarmsBy.get(h.id) ? '#DC2626' : t.c} />
                            <title>{`${h.name} · ${K.label}${h.ip ? ` · ${h.ip}` : ''}\n${t.label}${h.issue ? `: ${h.issue}` : ''}`}</title>
                          </g>);
                      })}
                      {list.length > MAX_ROWS && (
                        <g data-node transform={`translate(4 ${GROUP_HEAD + 4 + shown.length * ROW})`} className="cursor-pointer" role="button" tabIndex={0}
                          onClick={() => setOpen((o) => { const n = new Set(o); if (n.has(g)) n.delete(g); else n.add(g); return n; })}
                          onKeyDown={(e) => e.key === 'Enter' && setOpen((o) => { const n = new Set(o); if (n.has(g)) n.delete(g); else n.add(g); return n; })}>
                          <rect width={GROUP_W - 8} height={ROW - 2} rx={7} fill="#F8FAFC" />
                          <text x={(GROUP_W - 8) / 2} y={16} textAnchor="middle" fontSize={11} fontWeight={600} fill="#28578F">{expanded ? 'Show fewer' : `+ ${list.length - MAX_ROWS} more`}</text>
                        </g>)}
                    </g>);
                })}
              </g>
            </svg>
            {!data.nodes.length && <div className="absolute inset-0 grid place-items-center p-6 text-center">
              <p className="m-0 max-w-[420px] text-[13px] text-[#475569]"><b className="block text-[#0F172A]">Nothing can be placed on the map yet</b>
                None of your {stats.assets} assets has an internal IP address or a recorded connection. They are listed below; add an IP address or run discovery.</p></div>}
            <p className="pointer-events-none absolute bottom-2 left-3 m-0 rounded-[8px] bg-white/85 px-2 py-1 text-[11px] text-[#64748B]">Drag to move · scroll to zoom · click a device for details</p>
          </div>

          <aside className={`flex ${full ? 'min-h-0' : 'max-h-[640px]'} flex-col gap-3 overflow-y-auto border-t border-[#EEF1F5] bg-white p-4 xl:border-l xl:border-t-0`}>
            {sel && model.byId.get(sel) ? <Details n={model.byId.get(sel)!} data={data} model={model} onPick={select} onClose={() => setSel(null)} />
              : <Overview problems={problems} down={down} model={model} onPick={select} kinds={kinds} alarms={activeAlarms} onAlarms={onAlarms} />}
          </aside>
        </div>
      </section>

      {data.unplaced.length > 0 && (
        <details className={`group rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`}>
          <summary className="flex cursor-pointer list-none items-center gap-2 text-[13px] font-semibold text-[#0F172A] [&::-webkit-details-marker]:hidden">
            <span aria-hidden className="transition-transform group-open:rotate-90">›</span>
            {stats.unplaced} asset{stats.unplaced === 1 ? ' is' : 's are'} not on the map
            <span className="text-[12px] font-normal text-[#64748B]">no IP address or connection recorded yet</span></summary>
          <ul className="m-0 mt-3 grid list-none gap-1.5 p-0 sm:grid-cols-2 lg:grid-cols-3">
            {data.unplaced.map((u) => { const Icon = KIND[u.kind]?.icon ?? Monitor; return (
              <li key={u.asset_id}><Link href={`/assets/${u.asset_id}`} className="flex items-center gap-2 rounded-[10px] border border-[#E6E9EF] px-3 py-2 text-[12px] hover:bg-[#F8FAFC]">
                <Icon size={14} className="text-[#64748B]" aria-hidden /><span className="min-w-0 flex-1"><b className="block truncate text-[#0F172A]">{u.name}</b>
                  <span className="block truncate text-[11px] text-[#64748B]">{u.reason}</span></span></Link></li>); })}
          </ul>
          <p className="m-0 mt-2 text-[11.5px] text-[#64748B]">Add an IP address on the asset, or a &quot;connects to&quot; relationship, and it will appear on the map.</p>
        </details>)}
    </>
  );
}

/* ─── side panel ─────────────────────────────────────────────────────── */

type Model = ReturnType<typeof buildModel>;

function Overview({ problems, down, model, onPick, kinds, alarms, onAlarms }: { problems: NetNode[]; down: NetEdge[]; model: Model; onPick: (id: string) => void; kinds: [string, number][]; alarms: number; onAlarms?: () => void }) {
  return (
    <>
      {alarms > 0 && <button type="button" onClick={onAlarms} className="flex items-center gap-2 rounded-[10px] border border-[#FCA5A5] bg-[#FEF2F2] px-3 py-2 text-left text-[12.5px] text-[#991B1B] hover:shadow-sm">
        <Bell size={15} aria-hidden /><span className="flex-1"><b>{alarms} active alarm{alarms === 1 ? '' : 's'}</b><span className="block text-[11.5px]">Acknowledge, assign or open a ticket in the Alarms tab</span></span></button>}
      <section>
        <h2 className="m-0 mb-2 !text-[13.5px] font-semibold text-[#0F172A]">Where are the problems?</h2>
        {!problems.length && !down.length ? <p className="m-0 rounded-[10px] bg-[#EAF7EE] px-3 py-2 text-[12px] text-[#166534]">No problems: every monitored device is healthy and every measured link is up.</p> : (
          <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
            {down.map((e, i) => (
              <li key={`d${i}`}><button type="button" onClick={() => onPick(e.source)} className="w-full rounded-[10px] border border-[#FCA5A5] bg-[#FEF2F2] px-3 py-2 text-left text-[12px] hover:shadow-sm">
                <b className="text-[#991B1B]">Link down</b><span className="block text-[#7F1D1D]">{model.byId.get(e.source)?.name} ↔ {model.byId.get(e.target)?.name}</span>
                <span className="block text-[11px] text-[#991B1B]">Port {e.ports[0] ?? '?'} is enabled but not passing traffic: check the cable, the port or the device at the other end.</span></button></li>))}
            {problems.slice(0, 30).map((n) => { const t = stOf(n); return (
              <li key={n.id}><button type="button" onClick={() => onPick(n.id)} className="w-full rounded-[10px] border px-3 py-2 text-left text-[12px] hover:shadow-sm" style={{ borderColor: t.c, background: t.bg }}>
                <span className="flex items-center gap-1.5"><i className="h-2 w-2 rounded-full" style={{ background: t.c }} /><b className="truncate text-[#0F172A]">{n.name}</b>
                  <span className="ml-auto shrink-0 text-[11px] font-semibold" style={{ color: t.ink }}>{t.label}</span></span>
                <span className="mt-0.5 block text-[11.5px]" style={{ color: t.ink }}>{n.issue ?? 'Open to see why'}</span></button></li>); })}
            {problems.length > 30 && <li className="text-[11.5px] text-[#64748B]">+ {problems.length - 30} more: turn on Problems only to see them on the map.</li>}
          </ul>)}
      </section>
      <section className="rounded-[12px] border border-[#EEF1F5] p-3">
        <h2 className="m-0 mb-2 !text-[13px] font-semibold text-[#0F172A]">How to read the map</h2>
        <ul className="m-0 flex list-none flex-col gap-1.5 p-0 text-[11.5px] text-[#475569]">
          <li>Top: Internet, firewalls and routers. Then the core switch, then the switches below it. Each box under a switch lists the devices behind it.</li>
          {(['ok', 'warn', 'crit', 'offline', 'none'] as NetStatus[]).map((k) => <li key={k} className="flex items-center gap-2"><i className="h-2.5 w-2.5 rounded-full" style={{ background: ST[k].c }} />{ST[k].label}{k === 'none' && ' (no health check on it)'}</li>)}
          {(Object.keys(EVIDENCE) as NetEdge['kind'][]).map((k) => (
            <li key={k} className="flex items-start gap-2"><svg width="26" height="8" className="mt-1 shrink-0" aria-hidden><line x1="0" y1="4" x2="26" y2="4" stroke={EVIDENCE[k].color} strokeWidth="2" strokeDasharray={EVIDENCE[k].dash} /></svg>
              <span><b>{EVIDENCE[k].label}:</b> {EVIDENCE[k].help}</span></li>))}
          <li className="flex items-center gap-2"><svg width="26" height="8" aria-hidden><line x1="0" y1="4" x2="26" y2="4" stroke="#DC2626" strokeWidth="2.5" strokeDasharray="6 4" /></svg>Link down</li>
        </ul>
      </section>
      <section className="rounded-[12px] border border-[#EEF1F5] p-3">
        <h2 className="m-0 mb-2 !text-[13px] font-semibold text-[#0F172A]">On the map</h2>
        <ul className="m-0 grid list-none grid-cols-2 gap-1.5 p-0 text-[12px]">
          {kinds.map(([k, v]) => { const K = KIND[k as NetKind] ?? KIND.device; const Icon = K.icon; return (
            <li key={k} className="flex items-center gap-1.5 text-[#334155]"><Icon size={13} className="text-[#64748B]" aria-hidden />{K.plural}<b className="ml-auto tabular-nums">{v}</b></li>); })}
        </ul>
      </section>
    </>
  );
}

function Details({ n, data, model, onPick, onClose }: { n: NetNode; data: NetMap; model: Model; onPick: (id: string) => void; onClose: () => void }) {
  const K = KIND[n.kind], t = stOf(n), Icon = K.icon;
  const links = (model.neighbours.get(n.id) ?? []).sort((a, b) => RANK[a.edge.kind] - RANK[b.edge.kind]);
  const vms = data.hosts.filter((h) => h.host === n.id).map((h) => model.byId.get(h.vm)).filter(Boolean) as NetNode[];
  const hostOf = data.hosts.filter((h) => h.vm === n.id).map((h) => model.byId.get(h.host)).filter(Boolean) as NetNode[];
  const behind = model.groups.get(n.id) ?? [];
  const facts: [string, React.ReactNode][] = [
    ['IP addresses', n.ips?.length ? n.ips.join(', ') : '—'], ['Subnet', n.subnet ?? (n.public ? 'Public address' : '—')], ['Segment', n.segment ?? '—'],
    ['Operating system', n.os ?? '—'], ['Vendor', n.vendor ?? '—'], ['Location', n.location ?? '—'], ['Criticality', n.criticality ?? 'Not rated'],
    ['Internet facing', n.internet_facing ? 'Yes' : 'No'], ['Last seen', n.last_seen ? new Date(n.last_seen + (n.last_seen.endsWith('Z') ? '' : 'Z')).toLocaleString() : '—'],
  ];
  const pct = (v?: number | null) => (v == null ? '—' : <span style={{ color: v >= 90 ? '#991B1B' : v >= 75 ? '#92400E' : undefined }}>{`${Math.round(v)}%`}{v >= 90 ? ' (high)' : ''}</span>);
  if (n.cpu != null || n.mem != null) facts.push(['CPU busy', pct(n.cpu)], ['Memory used', pct(n.mem)]);
  const w = n.wireless;
  if (w?.role === 'controller') facts.push(['Access points', `${w.aps ?? 0}${w.aps_down ? ` · ${w.aps_down} down` : ' · all up'}`], ['Wireless clients', w.clients ?? '—']);
  else if (w) facts.push(['Access point', w.status === 'down' ? <span key="d" className="font-semibold text-[#991B1B]">Down{w.controller ? ` (seen by ${w.controller})` : ''}</span> : `Up${w.controller ? ` · via ${w.controller}` : ''}`],
    ['Wireless clients', w.clients ?? '—']);
  if (n.stp) facts.push(['Spanning tree', n.stp.is_root ? 'Root bridge' : `Root port ${n.stp.root_port ?? '?'}`],
    ['Blocked ports', n.stp.blocked.length ? n.stp.blocked.slice(0, 6).join(', ') + (n.stp.blocked.length > 6 ? ' …' : '') : 'None']);
  if (n.vlans?.length) facts.push(['VLANs', n.vlans.length > 12 ? `${n.vlans.slice(0, 12).join(', ')} … (${n.vlans.length})` : n.vlans.join(', ')]);
  return (
    <>
      <header className="flex items-start gap-3">
        <span className="grid h-10 w-10 shrink-0 place-items-center rounded-[10px]" style={{ background: isProblem(n) ? t.bg : '#EAF1F9', color: isProblem(n) ? t.ink : '#28578F' }}><Icon size={18} aria-hidden /></span>
        <div className="min-w-0 flex-1">
          <h2 className="m-0 truncate !text-[15px] font-semibold text-[#0F172A]">{n.name}</h2>
          <p className="m-0 text-[12px] text-[#64748B]">{K.label}{n.ip ? ` · ${n.ip}` : ''}</p>
        </div>
        <button type="button" onClick={onClose} aria-label="Close details" className="grid h-8 w-8 place-items-center rounded-[8px] text-[#64748B] hover:bg-[#F1F5F9]"><X size={16} /></button>
      </header>
      {n.kind !== 'internet' && n.kind !== 'subnet' && (
        <div className="rounded-[10px] px-3 py-2 text-[12px]" style={{ background: t.bg, color: t.ink }}>
          <b>{t.label}</b>{n.issue ? `: ${n.issue}` : n.status === 'none' ? ': no health check runs on this device. Add an SNMP, SSH or WinRM login in DB & Device Health to monitor it.' : ''}
        </div>)}
      {n.asset_id && <dl className="m-0 grid grid-cols-2 gap-1.5">{facts.map(([k, v]) => (
        <div key={k} className="min-w-0 rounded-[8px] bg-[#F8FAFC] px-2.5 py-1.5"><dt className="text-[10.5px] font-medium uppercase tracking-[0.04em] text-[#94A3B8]">{k}</dt>
          <dd className="m-0 break-words text-[12px] text-[#0F172A]">{v}</dd></div>))}</dl>}
      <section>
        <h3 className="m-0 mb-1.5 !text-[12.5px] font-semibold text-[#0F172A]">Connections ({links.length})</h3>
        {!links.length ? <p className="m-0 text-[12px] text-[#64748B]">No connection known.</p> : (
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {links.slice(0, 40).map(({ other, edge }, i) => { const o = model.byId.get(other); const ev = EVIDENCE[edge.kind]; return (
              <li key={i}><button type="button" onClick={() => onPick(other)} className="flex w-full items-start gap-2 rounded-[8px] px-2 py-1.5 text-left text-[12px] hover:bg-[#F8FAFC]">
                <svg width="20" height="10" className="mt-1 shrink-0" aria-hidden><line x1="0" y1="5" x2="20" y2="5" stroke={edge.status === 'down' ? '#DC2626' : ev.color} strokeWidth="2" strokeDasharray={edge.status === 'down' ? '5 3' : ev.dash} /></svg>
                <span className="min-w-0 flex-1"><b className="block truncate text-[#0F172A]">{o?.name ?? other}</b>
                  <span className="block text-[11px] text-[#64748B]">{ev.label} · {edge.method}{edge.ports.length ? ` · ${edge.ports.join(', ')}` : ''}</span></span>
                {edge.status === 'down' && <span className="shrink-0 rounded-full bg-[#FDECEC] px-1.5 text-[10.5px] font-semibold text-[#991B1B]">down</span>}
              </button></li>); })}
            {links.length > 40 && <li className="px-2 text-[11.5px] text-[#64748B]">+ {links.length - 40} more</li>}
          </ul>)}
      </section>
      {n.asset_id && BACKBONE.includes(n.kind) && <Interfaces assetId={n.asset_id} />}
      {behind.length > 0 && <p className="m-0 text-[12px] text-[#475569]">{behind.length} device{behind.length === 1 ? '' : 's'} connect through {n.name}; they are listed in the box under it.</p>}
      {(vms.length > 0 || hostOf.length > 0) && <section>
        <h3 className="m-0 mb-1.5 !text-[12.5px] font-semibold text-[#0F172A]">{vms.length ? `Virtual machines (${vms.length})` : 'Runs on'}</h3>
        <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0">{(vms.length ? vms : hostOf).map((v) => (
          <li key={v.id}><button type="button" onClick={() => onPick(v.id)} className="rounded-full border border-[#D7DCE3] px-2.5 py-0.5 text-[11.5px] text-[#28578F] hover:bg-[#F5F9FD]">{v.name}</button></li>))}</ul>
      </section>}
      {n.asset_id && <Link href={`/assets/${n.asset_id}`} style={{ color: "#fff" }} className="mt-auto inline-flex h-9 items-center justify-center rounded-[10px] bg-[#28578F] px-3 text-[12.5px] font-semibold hover:bg-[#1F4673]">Open asset</Link>}
    </>
  );
}

/** Ports of a polled device: live load, errors, and a 24-hour traffic line for the one you open. */
function Interfaces({ assetId }: { assetId: number }) {
  const q = useQuery({ queryKey: ['netmon', 'ifaces', assetId], queryFn: () => netmonApi.interfaces(assetId).then((r) => r.data.items), refetchInterval: 60_000 });
  const [open, setOpen] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const rows = q.data ?? [];
  if (q.isLoading || !rows.length) return null;     // not an SNMP-polled device
  const used = rows.filter((r) => r.admin_up && r.oper_up);
  const shown = all ? rows : used.slice(0, 12);
  return (
    <section>
      <h3 className="m-0 mb-1.5 !text-[12.5px] font-semibold text-[#0F172A]">Ports ({used.length} up of {rows.length})</h3>
      <ul className="m-0 flex list-none flex-col gap-1 p-0">
        {shown.map((r) => {
          const u = Math.max(r.in_util ?? 0, r.out_util ?? 0), k = `${r.connection_id}:${r.if_index}`;
          const c = !r.oper_up ? '#94A3B8' : u >= 80 ? '#DC2626' : u >= 50 ? '#D97706' : '#16A34A';
          return (
            <li key={k}><button type="button" onClick={() => setOpen(open === k ? null : k)} className="w-full rounded-[8px] px-2 py-1.5 text-left text-[11.5px] hover:bg-[#F8FAFC]">
              <span className="flex items-center gap-2"><i className="h-2 w-2 shrink-0 rounded-full" style={{ background: c }} />
                <b className="min-w-0 flex-1 truncate text-[#0F172A]">{r.if_name}{r.if_alias ? <span className="font-normal text-[#94A3B8]"> · {r.if_alias}</span> : null}</b>
                <span className="tabular-nums text-[#475569]">{r.oper_up ? `${Math.round(u)}%` : r.admin_up ? 'down' : 'disabled'}</span></span>
              {r.oper_up && <span className="mt-1 block h-1.5 overflow-hidden rounded-full bg-[#EEF1F5]"><i className="block h-full" style={{ width: `${Math.min(100, u)}%`, background: c }} /></span>}
              <span className="mt-0.5 block text-[10.5px] text-[#64748B]">in {fmtBps(r.in_bps)} · out {fmtBps(r.out_bps)}{r.err_pct ? ` · errors ${r.err_pct}%` : ''}{r.speed_bps ? ` · ${fmtBps(r.speed_bps)} port` : ''}</span>
            </button>{open === k && <Spark conn={r.connection_id} idx={r.if_index} />}</li>);
        })}
      </ul>
      {(rows.length > shown.length || all) && <button type="button" onClick={() => setAll(!all)} className="mt-1 px-2 text-[11.5px] font-medium text-[#28578F]">{all ? 'Only ports that are up' : `All ${rows.length} ports`}</button>}
    </section>
  );
}

const SPARK_RANGES = [{ h: 24, label: '24 h' }, { h: 168, label: '7 d' }, { h: 720, label: '30 d' }, { h: 8760, label: '1 y' }];

function Spark({ conn, idx }: { conn: number; idx: number }) {
  const [hours, setHours] = useState(24);
  const q = useQuery({ queryKey: ['netmon', 'series', conn, idx, hours], queryFn: () => netmonApi.series(conn, idx, hours).then((r) => r.data) });
  const pts = (q.data?.points ?? []).filter((p) => p.in_bps != null || p.out_bps != null);
  const range = SPARK_RANGES.find((r) => r.h === hours)!;
  const picker = (
    <div className="mb-1 flex items-center gap-1" role="tablist" aria-label="History range">
      {SPARK_RANGES.map((r) => <button key={r.h} type="button" role="tab" aria-selected={hours === r.h} onClick={() => setHours(r.h)}
        className={`h-6 rounded-[6px] px-2 text-[10.5px] font-medium ${hours === r.h ? 'bg-white text-[#0F172A] shadow-sm' : 'text-[#64748B] hover:text-[#0F172A]'}`}>{r.label}</button>)}
      {q.data && q.data.resolution !== 'raw' && <span className="ml-auto truncate text-[10.5px] text-[#64748B]" title={q.data.label}>{q.data.label}</span>}
    </div>);
  if (q.isLoading) return <div className="mx-2 mb-1 rounded-[8px] bg-[#F8FAFC] p-2">{picker}<p className="m-0 text-[11px] text-[#94A3B8]">Loading…</p></div>;
  if (pts.length < 2) return <div className="mx-2 mb-1 rounded-[8px] bg-[#F8FAFC] p-2">{picker}<p className="m-0 text-[11px] text-[#94A3B8]">{hours === 24
    ? 'Not enough polls yet: the line appears after two polls (10 minutes).' : 'Not enough history for this range yet: hourly and daily averages are built every 15 minutes from the polls.'}</p></div>;
  const W = 280, H = 64, max = Math.max(1, ...pts.map((p) => Math.max(p.in_bps ?? 0, p.out_bps ?? 0)));
  const line = (k: 'in_bps' | 'out_bps') => pts.map((p, i) => `${(i / (pts.length - 1)) * W},${H - ((p[k] ?? 0) / max) * (H - 4) - 2}`).join(' ');
  return (
    <figure className="m-0 mx-2 mb-1 rounded-[8px] bg-[#F8FAFC] p-2">
      {picker}
      <svg viewBox={`0 0 ${W} ${H}`} className="h-16 w-full" role="img" aria-label={`Traffic over the last ${range.label}`}>
        <polyline points={line('in_bps')} fill="none" stroke="#28578F" strokeWidth="1.6" />
        <polyline points={line('out_bps')} fill="none" stroke="#16A34A" strokeWidth="1.6" />
      </svg>
      <figcaption className="flex justify-between text-[10.5px] text-[#64748B]"><span><i className="mr-1 inline-block h-1.5 w-3 bg-[#28578F]" />in · <i className="mx-1 inline-block h-1.5 w-3 bg-[#16A34A]" />out · last {range.label}</span><span>peak {fmtBps(max)}</span></figcaption>
    </figure>
  );
}

/* ─── bits ───────────────────────────────────────────────────────────── */

const clip = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);

function Kpi({ label, value, sub, tone }: { label: string; value: number; sub: string; tone?: 'ok' | 'warn' | 'crit' }) {
  const c = tone === 'crit' && value ? '#B91C1C' : tone === 'warn' && value ? '#B45309' : '#0F172A';
  return (
    <div className={`min-w-0 rounded-[14px] bg-white px-4 py-3 ${CARD_SHADOW}`}>
      <p className="m-0 truncate text-[11.5px] font-medium text-[#64748B]">{label}</p>
      <p className="m-0 mt-1 text-[24px] font-semibold tabular-nums leading-none" style={{ color: c }}>{value.toLocaleString()}</p>
      <p className="m-0 mt-1.5 truncate text-[11px] text-[#94A3B8]" title={sub}>{sub}</p>
    </div>);
}

function Toggle({ on, set, label }: { on: boolean; set: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} onClick={() => set(!on)}
      className="inline-flex h-9 items-center gap-2 rounded-[10px] border border-[#D7DCE3] bg-white px-3 text-[12.5px] text-[#334155] hover:bg-[#F8FAFC]">
      <span className={`relative h-4 w-7 rounded-full transition-colors ${on ? 'bg-[#28578F]' : 'bg-[#CBD5E1]'}`}>
        <span className={`absolute top-0.5 h-3 w-3 rounded-full bg-white transition-all ${on ? 'left-3.5' : 'left-0.5'}`} /></span>{label}
    </button>);
}

function DownloadMenu({ onPick }: { onPick: (fmt: 'svg' | 'png' | 'pdf') => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: Event) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    document.addEventListener('pointerdown', close); document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('pointerdown', close); document.removeEventListener('keydown', esc); };
  }, [open]);
  const items: [('svg' | 'png' | 'pdf'), string, string][] = [
    ['png', 'PNG image', 'For slides, email and chat'], ['pdf', 'PDF document', 'For reports and printing'], ['svg', 'SVG vector', 'Editable, sharp at any size']];
  return (
    <div ref={ref} className="relative">
      <IconBtn label="Download" onClick={() => setOpen((o) => !o)}><Download size={14} /></IconBtn>
      {open && <div role="menu" className="absolute right-0 top-9 z-20 w-[230px] rounded-[10px] border border-[#E2E5EC] bg-white p-1 shadow-lg">
        <p className="m-0 px-2.5 pb-1 pt-1.5 text-[11px] font-semibold uppercase tracking-[0.04em] text-[#94A3B8]">Download whole map</p>
        {items.map(([k, label, hint]) => (
          <button key={k} type="button" role="menuitem" onClick={() => { setOpen(false); onPick(k); }}
            className="flex w-full flex-col items-start rounded-[8px] px-2.5 py-1.5 text-left hover:bg-[#F1F5F9]">
            <span className="text-[12.5px] font-medium text-[#0F172A]">{label}</span>
            <span className="text-[11px] text-[#64748B]">{hint}</span>
          </button>))}
      </div>}
    </div>);
}

function IconBtn({ label, onClick, children }: { label: string; onClick: () => void; children: React.ReactNode }) {
  return <button type="button" onClick={onClick} aria-label={label} title={label}
    className="grid h-8 w-8 place-items-center rounded-[8px] border border-[#D7DCE3] bg-white text-[#334155] hover:bg-[#F8FAFC]">{children}</button>;
}

function Notice({ tone, children }: { tone: 'warn' | 'info'; children: React.ReactNode }) {
  return <p className={`m-0 rounded-[12px] px-4 py-2.5 text-[12.5px] ${tone === 'warn' ? 'bg-[#FEF4E4] text-[#92400E]' : 'bg-[#EEF4FB] text-[#1E3A5F]'}`}>{children}</p>;
}
