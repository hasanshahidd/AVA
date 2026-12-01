"use client";

// Integrations → API reference: the Help Desk REST API v1, read from its own OpenAPI document
// (backend itsm_integrations/public_api.py), so the page and the downloadable spec never drift apart.
// The guide text is the document's description (markdown); the endpoint and webhook lists come from its
// paths and webhooks. Private file: not a route.
import { useState, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Check, Copy, Download } from "lucide-react";
import { Btn, Section } from "../_admin";
import { ErrorBanner, Loading, Table, useHd } from "../_ui";

type Op = { summary?: string; description?: string; tags?: string[]; "x-scope"?: string };
type Doc = { info: { description: string; version: string }; paths: Record<string, Record<string, Op>>; webhooks?: Record<string, Record<string, Op>> };

const METHOD_TONE: Record<string, string> = {
  GET: "bg-sky-50 text-sky-700", POST: "bg-emerald-50 text-emerald-700", PATCH: "bg-amber-50 text-amber-700",
};

const md = {
  h2: ({ children }: { children?: ReactNode }) => <h3 className="mb-1.5 mt-5 text-[14px] font-semibold text-[#0F172A]">{children}</h3>,
  p: ({ children }: { children?: ReactNode }) => <p className="my-1.5 leading-relaxed">{children}</p>,
  ul: ({ children }: { children?: ReactNode }) => <ul className="my-1.5 list-disc pl-5">{children}</ul>,
  pre: ({ children }: { children?: ReactNode }) => <pre className="my-2 overflow-x-auto rounded-lg bg-[#0F172A] p-3 text-[12px] leading-relaxed text-slate-100">{children}</pre>,
  code: ({ children, className }: { children?: ReactNode; className?: string }) =>
    className ? <code className={className}>{children}</code> : <code className="rounded bg-[#F1F3F8] px-1 py-0.5 text-[12px]">{children}</code>,
};

function baseUrl() {
  return typeof window !== "undefined" ? `${window.location.origin}/api/helpdesk/v1` : "/api/helpdesk/v1";
}

export function ApiReference() {
  const doc = useHd<Doc>("/helpdesk/v1/openapi.json");
  const [copied, setCopied] = useState(false);
  const d = doc.data;

  const download = () => {
    if (!d) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(d, null, 2)], { type: "application/json" }));
    const a = document.createElement("a");
    a.href = url; a.download = "caiva-helpdesk-api-v1.openapi.json"; a.click();
    URL.revokeObjectURL(url);
  };

  const groups: Record<string, { method: string; path: string; op: Op }[]> = {};
  Object.entries(d?.paths || {}).forEach(([path, ops]) => Object.entries(ops).forEach(([m, op]) => {
    const tag = op.tags?.[0] || "Other";
    (groups[tag] ||= []).push({ method: m.toUpperCase(), path, op });
  }));

  return (
    <Section title="API reference" description="The Help Desk REST API (version 1) for other systems: tickets, changes, problems, knowledge, CMDB and the catalogue."
      action={d && <Btn variant="ghost" icon={<Download size={14} />} onClick={download}>Download OpenAPI</Btn>}>
      {doc.error ? <ErrorBanner msg={doc.error} /> : doc.loading || !d ? <Loading what="the API reference" /> : (
        <div className="space-y-4">
          <div className="flex items-center gap-2 rounded-lg border border-[#E2E5EC] bg-[#F6F7FB] px-3 py-2">
            <span className="text-[12px] text-slate-500">Base URL</span>
            <code className="min-w-0 flex-1 break-all text-[12.5px]">{baseUrl()}</code>
            <Btn variant="ghost" icon={copied ? <Check size={14} /> : <Copy size={14} />}
              onClick={() => { navigator.clipboard?.writeText(baseUrl()); setCopied(true); }}>{copied ? "Copied" : "Copy"}</Btn>
          </div>
          <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
            <div className="rounded-xl border border-[#EEF1F5] bg-white px-4 py-2 text-[12.5px] text-slate-700">
              <ReactMarkdown remarkPlugins={[remarkGfm]} components={md}>{d.info.description}</ReactMarkdown>
            </div>
            <div className="space-y-4">
              {Object.entries(groups).map(([tag, ops]) => (
                <div key={tag}>
                  <p className="m-0 mb-1.5 text-[12px] font-semibold text-[#475569]">{tag}</p>
                  <Table head={["Method", "Path", "What it does", "Needs"]}>
                    {ops.map(({ method, path, op }) => (
                      <tr key={method + path} className="align-top hover:bg-slate-50" title={op.description || ""}>
                        <td className="px-3 py-2"><span className={`rounded px-1.5 py-0.5 text-[11px] font-semibold ${METHOD_TONE[method] || "bg-slate-100 text-slate-700"}`}>{method}</span></td>
                        <td className="px-3 py-2"><code className="break-all text-[12px]">{path}</code></td>
                        <td className="px-3 py-2 text-[12.5px] text-slate-700">{op.summary}</td>
                        <td className="px-3 py-2"><code className="text-[11.5px] text-slate-600">{op["x-scope"] || ""}</code></td>
                      </tr>
                    ))}
                  </Table>
                </div>
              ))}
              {d.webhooks && (
                <div>
                  <p className="m-0 mb-1.5 text-[12px] font-semibold text-[#475569]">Webhook events (set up under Webhooks)</p>
                  <Table head={["Event", "Sent when"]}>
                    {Object.entries(d.webhooks).map(([ev, ops]) => (
                      <tr key={ev} className="hover:bg-slate-50">
                        <td className="px-3 py-2"><code className="text-[12px]">{ev}</code></td>
                        <td className="px-3 py-2 text-[12.5px] text-slate-700">{Object.values(ops)[0]?.summary}</td>
                      </tr>
                    ))}
                  </Table>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </Section>
  );
}
