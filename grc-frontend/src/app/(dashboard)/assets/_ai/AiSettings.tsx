'use client';

/* AI discovery settings (tenant settings, shown only with admin:settings:edit): GET / PUT /ai-inventory/settings. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { aiSettings, aiSettingsKey, saveAiSettings, type AiSettings } from './aiApi';

const ROWS: { key: keyof AiSettings; label: string; help: string; warn?: string }[] = [
  { key: 'ai_discovery_enabled', label: 'Find AI on the estate',
    help: 'Agents, agentless scans, the network probe, network traffic, identity providers and proxy logs look for AI tools and services.' },
  { key: 'ai_saas_named_users', label: "Store people's names for cloud AI use",
    help: 'Off: each person is kept as a pseudonym that cannot be reversed without the server secret.',
    warn: 'Turning this on stores who uses which AI service under their real name. Check your privacy policy and works agreements first.' },
];

export function AiSettingsCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: aiSettingsKey, queryFn: aiSettings });
  const save = useMutation({ mutationFn: saveAiSettings, onSuccess: (d) => { qc.setQueryData(aiSettingsKey, d); qc.invalidateQueries({ queryKey: ['ai-inventory'] }); } });
  return (
    <section className="rounded-[13px] border border-[#E2E5EC] bg-white px-3.5 py-2.5" data-ai-settings>
      <h2 className="m-0 text-[13px] font-bold text-[#0F172A]">AI discovery settings</h2>
      {q.isLoading ? <p className="m-0 mt-1 text-[12px] text-[#64748B]">Loading…</p>
        : q.isError ? <p role="alert" className="m-0 mt-1 text-[12px] text-[#B23A3A]">The settings could not be loaded. Reload the page to try again.</p>
        : q.data && ROWS.map((r) => (
          <label key={r.key} className="mt-2 flex cursor-pointer items-start gap-2 text-[12px] text-[#334155]">
            <input type="checkbox" role="switch" checked={q.data[r.key]} disabled={save.isPending}
              onChange={(e) => save.mutate({ [r.key]: e.target.checked })} className="mt-[3px] accent-[#005B96]" />
            <span><b className="font-semibold text-[#0F172A]">{r.label}</b>
              <span className="block text-[11.5px] text-[#64748B]">{r.help}</span>
              {r.warn && <span className="block text-[11.5px] text-[#9A6410]">{r.warn}</span>}</span>
          </label>))}
      {save.isError && <p role="alert" className="m-0 mt-1 text-[12px] text-[#B23A3A]">The change was not saved. Try again.</p>}
    </section>
  );
}
