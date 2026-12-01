"use client";

/**
 * Knowledge base article → History (r18): every saved version (who, when, what), a line-by-line comparison of any
 * two, and "Restore this version" (a new version; a controlled article comes back as a draft for review).
 *   GET  /helpdesk/articles/{name}/versions
 *   GET  /helpdesk/articles/{name}/versions/diff?a=&b=
 *   POST /helpdesk/articles/{name}/versions/{n}/restore
 * Private file: not a route.
 */
import { useEffect, useState } from "react";
import { History, RotateCcw } from "lucide-react";
import { Empty, ErrorBanner, Loading, Table, useHd, authorLabel } from "../../_ui";
import { Btn, FormError, Select, hdCall } from "../../_admin";
import { confirmDialog } from "../../_confirm";
import { usePermissions } from "@/hooks/usePermissions";
import { apiClient } from "@/lib/api";
import { fmtDateTime } from "../../_dates";

type Version = { version: number; title: string; status: string; visibility: string; category?: string | null; author?: string | null; note?: string | null; created: string };
type Diff = { fields: { field: string; before?: string | null; after?: string | null }[]; lines: { op: "same" | "added" | "removed"; text: string }[]; truncated: boolean };

const cap = (v?: string | null) => (v ? v[0].toUpperCase() + v.slice(1) : "—");
const LINE = { same: "text-[#334155]", added: "bg-emerald-50 text-emerald-900", removed: "bg-rose-50 text-rose-900 line-through decoration-rose-300" };
const MARK = { same: " ", added: "+", removed: "−" };

export function ArticleHistory({ name, onRestored }: { name: string; onRestored: () => void }) {
  const base = `/helpdesk/articles/${encodeURIComponent(name)}`;
  const { data, loading, error, reload } = useHd<{ versions: Version[] }>(`${base}/versions`);
  const canRestore = usePermissions().hasPermission("helpdesk:kb:author");
  const versions = data?.versions || [];
  const [a, setA] = useState("");
  const [b, setB] = useState("");
  const [busy, setBusy] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // compare the newest version with the one before it until the reader picks
  useEffect(() => {
    if (versions.length >= 2 && !a && !b) { setA(String(versions[1].version)); setB(String(versions[0].version)); }
  }, [versions, a, b]);
  const [diff, setDiff] = useState<{ loading: boolean; data: Diff | null }>({ loading: false, data: null });
  useEffect(() => {
    if (!a || !b || a === b) return;
    let live = true;
    setDiff({ loading: true, data: null });
    apiClient.get(`${base}/versions/diff?a=${a}&b=${b}`)
      .then((r) => { if (live) setDiff({ loading: false, data: r.data }); })
      .catch(() => { if (live) { setDiff({ loading: false, data: null }); setErr("Couldn't compare those versions."); } });
    return () => { live = false; };
  }, [base, a, b]);

  const restore = async (v: Version) => {
    if (!(await confirmDialog({ message: `Restore version ${v.version}? Its title, content, category and visibility come back as a new version; nothing in the history is lost.`, confirmLabel: "Restore" }))) return;
    setBusy(v.version); setErr(null);
    const r = await hdCall("post", `${base}/versions/${v.version}/restore`);
    setBusy(null);
    if (!r.ok) { setErr(r.error || "Couldn't restore that version."); return; }
    setA(""); setB("");
    reload();
    onRestored();
  };

  if (loading) return <Loading what="the history" />;
  if (error) return <ErrorBanner msg={error} />;
  if (!versions.length) return <Empty icon={History} title="No versions yet" hint="History starts with the next change: that save keeps today's text as version 1." />;

  const pick = (value: string, set: (v: string) => void, label: string) => (
    <Select aria-label={label} value={value} onChange={(e) => set(e.target.value)} className="!w-auto">
      {versions.map((v) => <option key={v.version} value={v.version}>Version {v.version} · {fmtDateTime(v.created)}</option>)}
    </Select>
  );

  return (
    <div className="flex flex-col gap-3">
      <FormError msg={err} />
      <Table head={["Version", "Saved", "By", "Title", "Status", "Visibility", ""]}>
        {versions.map((v, i) => (
          <tr key={v.version} className="align-top">
            <td className="px-4 py-2 font-mono text-xs text-slate-500">v{v.version}{i === 0 && <span className="ml-1.5 rounded-full bg-[#005B96]/10 px-1.5 font-sans text-[10.5px] font-semibold text-[#005B96]">Current</span>}</td>
            <td className="whitespace-nowrap px-4 py-2 text-xs text-slate-500">{fmtDateTime(v.created)}</td>
            <td className="px-4 py-2 text-xs">{authorLabel(v.author, "—")}{v.note && <div className="text-[11px] text-slate-400">{v.note}</div>}</td>
            <td className="px-4 py-2 text-[13px]">{v.title}{v.category && <div className="text-[11px] text-slate-400">{v.category}</div>}</td>
            <td className="px-4 py-2 text-xs">{v.status}</td>
            <td className="px-4 py-2 text-xs">{v.visibility === "internal" ? "Agents only" : "Public"}</td>
            <td className="px-4 py-2 text-right">
              {canRestore && i > 0 && <Btn icon={<RotateCcw size={13} />} busy={busy === v.version} disabled={busy !== null} onClick={() => restore(v)}>Restore this version</Btn>}
            </td>
          </tr>
        ))}
      </Table>

      {versions.length >= 2 && (
        <section className="rounded-xl border border-slate-200 bg-white">
          <div className="flex flex-wrap items-center gap-2 border-b border-slate-100 px-4 py-2.5 text-[13px]">
            <span className="font-semibold">Compare</span>{pick(a, setA, "Older version")}<span className="text-slate-400">with</span>{pick(b, setB, "Newer version")}
          </div>
          <div className="p-4">
            {a === b ? <p className="m-0 text-[13px] text-slate-500">Pick two different versions.</p>
              : diff.loading || !diff.data ? <p className="m-0 text-[13px] text-slate-400">Comparing…</p> : (
                <div className="flex flex-col gap-3">
                  {diff.data.fields.length > 0 && (
                    <ul className="m-0 flex list-none flex-col gap-1 p-0 text-[12.5px]">
                      {diff.data.fields.map((f) => (
                        <li key={f.field}><b>{f.field}:</b> <span className="text-rose-700 line-through">{f.field === "Visibility" ? cap(f.before) : f.before || "—"}</span> → <span className="text-emerald-700">{f.field === "Visibility" ? cap(f.after) : f.after || "—"}</span></li>
                      ))}
                    </ul>
                  )}
                  {diff.data.lines.every((l) => l.op === "same") ? <p className="m-0 text-[12.5px] text-slate-500">The content is the same.</p> : (
                    <pre className="m-0 max-h-[55vh] overflow-auto whitespace-pre-wrap rounded-lg border border-slate-100 p-2 font-sans text-[12.5px] leading-relaxed">
                      {diff.data.lines.map((l, i) => <div key={i} className={`px-1.5 ${LINE[l.op]}`}><span className="mr-2 select-none text-slate-400">{MARK[l.op]}</span>{l.text || " "}</div>)}
                    </pre>
                  )}
                  {diff.data.truncated && <p className="m-0 text-[11.5px] text-slate-400">Only the first part of a very long comparison is shown.</p>}
                </div>
              )}
          </div>
        </section>
      )}
    </div>
  );
}
