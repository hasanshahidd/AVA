'use client';

import { useState } from 'react';
import { Download, Copy } from 'lucide-react';
import { agentsApi } from '@/lib/api';
import { useToast } from '@/components/ui/ToastProvider';

// ─── InstallAgent ─────────────────────────────────────────────────────────
// Mints a one-time enrollment token and shows a COPY-PASTE install command the
// operator runs in an elevated terminal on the target host — the way real
// endpoint agents (Datadog/Wazuh/CrowdStrike) install. This avoids the dead-end
// of downloading a .ps1/.sh that the OS then asks "which app should open this?".
// The backend bakes the tenant (?tenant_slug) into the command so it works even
// though the target host has no browser session.
export function InstallAgent({
  os, canManage, toast, enrollName,
}: {
  os: 'windows' | 'linux' | 'macos';
  canManage: boolean;
  toast: ReturnType<typeof useToast>;
  // Overrides the auto name ("linux agent"). Cloud cards pass "aws agent" etc.
  // so a cloud VM's agent is labelled by provider even though its OS is Linux.
  enrollName?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [cmd, setCmd] = useState<string | null>(null);
  // Optional AD-domain lock: when set, the backend refuses enrollment of any PC
  // not joined to this domain — a leaked install command can't onboard an
  // outside/home machine (it reports WORKGROUP or a different domain).
  const [domain, setDomain] = useState('');
  // Where the agent phones home. Public = the host this console is on (testing,
  // reachable anywhere). Private = the production VPN/internal address the server
  // advertises via AVA_AGENT_PRIVATE_URL (agents on the client network, not the
  // public internet). Defaults to public until the cutover.
  const [reach, setReach] = useState<'public' | 'private'>('public');
  const runner = os === 'windows' ? 'an elevated PowerShell' : 'a terminal as root (sudo)';

  const copyText = async (text: string) => {
    let ok = false;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch { /* insecure context or denied — fall through to execCommand */ }
    if (!ok) {
      // On plain HTTP the Clipboard API is unavailable; use the legacy path so
      // Copy still works until the app is behind HTTPS.
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        ok = document.execCommand('copy');
        document.body.removeChild(ta);
      } catch { ok = false; }
    }
    toast.toast(ok
      ? { title: 'Command copied', message: `Paste it into ${runner} on the machine you want to add.`, type: 'success' }
      : { title: 'Press Ctrl/Cmd+C', message: 'The command is highlighted below — copy it.', type: 'info' });
  };

  const generate = async () => {
    if (!canManage) {
      toast.toast({
        title: 'Permission required',
        message: 'You need the "compliance:agents:manage" permission to install an agent.',
        type: 'warning',
      });
      return;
    }
    setBusy(true);
    try {
      // Mint a one-time token; the backend returns the full install command with
      // the cloud URL + tenant + token baked in (one command per OS family).
      const enr = await agentsApi.enroll({ agent_name: enrollName ?? `${os} agent`, os_family: os, allowed_domain: domain.trim() || undefined, reachability: reach });
      const data = enr.data as { commands?: Record<string, string> };
      const command = data.commands?.[os];
      if (!command) throw new Error('No install command returned by the server');
      setCmd(command);
      await copyText(command);
    } catch (e: unknown) {
      // Prefer the server's reason (e.g. "Private agent reachability is not configured").
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      const msg = detail || (e instanceof Error ? e.message : 'Unknown error');
      toast.toast({ title: 'Could not prepare installer', message: msg, type: 'error' });
    } finally {
      setBusy(false);
    }
  };

  if (!cmd) {
    return (
      <div className="space-y-1.5">
        <input
          type="text"
          value={domain}
          onChange={(e) => setDomain(e.target.value)}
          placeholder="Lock to AD domain (e.g. bank.local) — optional"
          title="Only machines joined to this domain can enrol with this command. Leave blank to allow any machine."
          className="w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-[11px] text-slate-800 placeholder:text-slate-400 focus:border-primary-500 focus:outline-none"
        />
        {/* Reachability: the address baked into the install command the agent
            phones home to. Public for testing; Private for production (server
            must have AVA_AGENT_PRIVATE_URL set to the VPN/internal address). */}
        <div className="flex items-center gap-1 rounded-md border border-slate-200 p-0.5">
          {(['public', 'private'] as const).map((r) => (
            <button
              key={r}
              type="button"
              onClick={() => setReach(r)}
              title={r === 'public'
                ? 'Agent reaches the server on this console’s address — works from anywhere. Use for testing.'
                : 'Agent reaches the server on the production VPN / internal address (AVA_AGENT_PRIVATE_URL). Use in production.'}
              className={`flex-1 rounded px-2 py-1 text-[11px] font-medium transition ${
                reach === r ? 'bg-primary-600 text-white' : 'text-slate-600 hover:bg-slate-100'
              }`}
            >
              {r === 'public' ? 'Public (testing)' : 'Private (production)'}
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={generate}
          disabled={busy}
          className="inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-primary-600 px-3 py-2 text-xs font-medium text-white transition hover:bg-primary-700 disabled:opacity-50"
        >
          <Download className="h-3.5 w-3.5" />
          {busy ? 'Preparing…' : 'Get install command'}
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <ol className="space-y-1 text-[11px] text-slate-600">
        <li><span className="font-semibold text-slate-800">1.</span> Copy the command below.</li>
        <li><span className="font-semibold text-slate-800">2.</span> On the machine you want to add, open {runner}.</li>
        <li><span className="font-semibold text-slate-800">3.</span> Paste it, press Enter — the agent installs, enrols &amp; reports.</li>
      </ol>
      <div className="flex items-stretch gap-1.5">
        <code
          onClick={(e) => {
            const sel = window.getSelection();
            const range = document.createRange();
            range.selectNodeContents(e.currentTarget);
            sel?.removeAllRanges();
            sel?.addRange(range);
          }}
          title="Click to select the whole command"
          className="flex-1 cursor-text select-all overflow-x-auto whitespace-nowrap rounded-md bg-slate-900 px-2.5 py-2 font-mono text-[10px] leading-5 text-slate-100"
        >
          {cmd}
        </code>
        <button
          type="button"
          onClick={() => copyText(cmd)}
          title="Copy command"
          className="inline-flex shrink-0 items-center gap-1 rounded-md bg-primary-600 px-2.5 text-xs font-medium text-white transition hover:bg-primary-700"
        >
          <Copy className="h-3.5 w-3.5" /> Copy
        </button>
      </div>
      <p className="text-[10px] text-slate-400">
        One-time token, expires in 24h. ·{' '}
        <button
          type="button"
          onClick={generate}
          disabled={busy}
          className="underline-offset-2 hover:text-primary-700 hover:underline disabled:opacity-50"
        >
          {busy ? 'Regenerating…' : 'New command'}
        </button>
      </p>
    </div>
  );
}
