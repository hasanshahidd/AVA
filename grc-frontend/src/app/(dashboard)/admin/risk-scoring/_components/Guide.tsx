'use client';

/** The "Guide" drawer: how risk scoring works, in plain words. Opens only from the Guide button. */
import { useEffect, useRef, type ReactNode } from 'react';
import { RightSlidePanel } from '@/components/ui/RightSlidePanel';

function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-1">
      <h3 className="text-[13px] font-semibold text-slate-900">{title}</h3>
      <div className="space-y-1 text-[12.5px] leading-[1.5] text-slate-600">{children}</div>
    </section>
  );
}

function Body() {
  // focus the panel's close button when it opens, so Esc / Tab work from the keyboard straight away
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { ref.current?.closest('[role="dialog"]')?.querySelector<HTMLElement>('button[aria-label="Close panel"]')?.focus(); }, []);
  return (
    <div ref={ref} className="space-y-4" data-risk-guide="">
      <Part title="The main score">
        <p>Every asset gets a score from 0 to 100. Higher means more risk.</p>
        <p>Internal assets are scored on 5 areas (CIS gaps, open vulnerabilities, CIA criticality, control gaps, linked risks). Websites are scored on 4 (hygiene, exploitability, internet exposure, business impact). The sliders set how much each area counts. Each side must add up to 100%.</p>
      </Part>
      <Part title="What connector data adds">
        <p>Your connected tools (EDR, SIEM, identity, CMDB and others) report on assets. When they find something bad, the score goes up. Connector data never lowers a score.</p>
      </Part>
      <Part title="The formula">
        <p className="rounded bg-slate-50 px-2 py-1.5 font-medium text-slate-800">Final = main + (100 − main) × connector score × X%</p>
        <p>X% is the &quot;can add up to&quot; slider. Example: main score 50, connector score 40, X = 30% → 50 + 50 × 40% × 30% = <b>56</b>.</p>
      </Part>
      <Part title="Which assets a connector counts on">
        <p>Internal assets and websites are all assets in IT Assets. A connector is linked to the assets it reports, so it counts on exactly those assets, whatever kind they are. It has one bar.</p>
      </Part>
      <Part title="Bars and shares">
        <p><b>Bars:</b> each connected connector has one bar. The bars add up to 100%. A bigger bar means that connector counts more. On an asset only the connectors that report it count, so a connector that does not see an asset never waters its score down.</p>
        <p><b>Shares:</b> click a connector to tick the checks and fields it should judge. Their shares add up to 100% inside that connector.</p>
      </Part>
      <Part title="AI governance">
        <p>CAIVA&apos;s own reading of AI use on PCs. Use &quot;Edit AI checks&quot; to choose which of its checks count. It only counts on internal assets.</p>
      </Part>
      <Part title="Sync schedule">
        <p>How often CAIVA pulls fresh data from each connector, so scores use recent findings.</p>
      </Part>
      <Part title="Saving">
        <p>Nothing changes until you press Save. Discard puts everything back. Every saved change is written to the audit log. The Final scores tab shows what your unsaved changes would do.</p>
      </Part>
    </div>
  );
}

export default function Guide({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <RightSlidePanel isOpen={open} onClose={onClose} title="How risk scoring works" width="w-full max-w-md">
      <Body />
    </RightSlidePanel>
  );
}
