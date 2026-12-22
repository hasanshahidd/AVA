'use client';

/* AI discovery settings (tenant settings, admin:settings:edit): GET / PUT /ai-inventory/settings. Rendered inside the
 * register's "Discovery settings" panel, which carries the title. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { aiSettings, aiSettingsKey, saveAiSettings, type AiSettings } from './aiApi';

const ROWS: { key: Exclude<keyof AiSettings, 'ai_shadow_sensitive_departments'>; label: string; help: string; warn?: string }[] = [
  { key: 'ai_discovery_enabled', label: 'Find AI on the estate',
    help: 'Agents, agentless scans, the network probe, network traffic, identity providers and proxy logs look for AI tools and services. Off: nothing new is found; what was found stays listed.' },
  { key: 'ai_saas_named_users', label: "Store people's names for cloud AI use",
    help: 'Off: each person is kept as a pseudonym that cannot be reversed without the server secret.',
    warn: 'Turning this on stores who uses which AI service under their real name. Check your privacy policy and works agreements first.' },
  { key: 'ai_block_rejected_on_pcs', label: 'Block rejected AI tools on PCs',
    help: "On Windows PCs with the CAIVA agent (1.5.0 or later), a rejected AI tool's programs are stopped and blocked from the network by a Windows Firewall rule. Nothing is uninstalled or deleted. Approving the tool again, or turning this off, removes the block. Agentless scans only report the tool.",
    warn: "Turning this on stops people's running programs on their PCs. Each rejection can leave it out with \"Also block on PCs\"." },
  { key: 'ai_block_on_linux_mac', label: 'Also block on Linux and Mac',
    help: "Needs the switch above. On Linux and Mac computers with the CAIVA agent (1.5.1 or later, running as root), a rejected AI tool's programs are stopped and their permission to run is removed. These systems cannot block one program from the network, so this is how it is kept from starting again. Nothing is uninstalled or deleted, and the system's own programs are never touched. Approving the tool again, or turning this off, puts each program's permission back exactly as it was.",
    warn: 'Linux and Mac computers are often servers. Turn this on only when stopping a rejected AI tool on them is agreed.' },
  { key: 'ai_browser_full_urls', label: 'Keep full addresses of AI website visits',
    help: "PCs with the CAIVA agent (1.5.4 or later) or an agentless scan read the browsers' history and send only visits to AI websites of CAIVA's list. Off: only the website and the day are kept (for example chatgpt.com, 3 visits on 21 Dec). Other browsing never leaves the PC either way.",
    warn: 'Turning this on keeps the full address of each AI website visit, which can show what a person worked on. Check your privacy policy and works agreements first.' },
];

export function AiSettingsCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: aiSettingsKey, queryFn: aiSettings });
  const save = useMutation({ mutationFn: saveAiSettings, onSuccess: (d) => { qc.setQueryData(aiSettingsKey, d); qc.invalidateQueries({ queryKey: ['ai-inventory'] }); } });
  if (q.isLoading) return <div className="flex items-center gap-2 text-[12px] text-[#64748B]"><Loader2 className="h-4 w-4 animate-spin" aria-hidden />Loading the settings…</div>;
  if (q.isError || !q.data) {
    return (
      <p role="alert" className="m-0 text-[12px] text-[#B23A3A]">
        The settings could not be loaded.{' '}
        <button type="button" onClick={() => q.refetch()} className="cursor-pointer border-0 bg-transparent p-0 font-semibold text-[#005B96] hover:underline">Try again</button>
      </p>
    );
  }
  const data = q.data;
  return (
    <div className="flex flex-col" data-ai-settings>
      {ROWS.map((r) => {
        const id = `ai-setting-${r.key}`;
        return (
          <label key={r.key} htmlFor={id} className="flex cursor-pointer items-start gap-3 border-b border-[#EEF1F4] py-3 text-[12.5px] text-[#334155] last:border-b-0">
            <input id={id} type="checkbox" role="switch" aria-checked={data[r.key]} checked={data[r.key]} disabled={save.isPending}
              onChange={(e) => save.mutate({ [r.key]: e.target.checked })} className="mt-[3px] h-4 w-4 shrink-0 accent-[#005B96]" aria-describedby={`${id}-help`} />
            <span className="min-w-0">
              <b className="font-semibold text-[#0F172A]">{r.label}</b>
              <span className="ml-1.5 text-[11px] font-semibold text-[#64748B]">{data[r.key] ? 'On' : 'Off'}</span>
              <span id={`${id}-help`} className="block text-[11.5px] leading-relaxed text-[#64748B]">{r.help}</span>
              {r.warn && <span className="mt-0.5 block text-[11.5px] text-[#9A6410]">{r.warn}</span>}
            </span>
          </label>
        );
      })}
      {save.isPending && <p className="m-0 mt-1 flex items-center gap-1.5 text-[12px] text-[#64748B]"><Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />Saving…</p>}
      {save.isError && <p role="alert" className="m-0 mt-1 text-[12px] text-[#B23A3A]">The change was not saved. Try again.</p>}
    </div>
  );
}
