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
      <Part title="Four blocks, each with a weight">
        <p>Every asset gets a score from 0 to 100. Higher means more risk. It is made from four blocks. Each block has a <b>Weight</b> bar in its card header (how much the block counts) and its own parts inside (which add up to 100%).</p>
        <ul className="list-disc space-y-0.5 pl-4">
          <li><b>Internal assets</b> (servers, PCs): the main score from 5 areas: CIS gaps, open vulnerabilities, CIA criticality, control gaps, linked risks.</li>
          <li><b>EASM (websites)</b>: the main score from 4 areas: hygiene, exploitability, internet exposure, business impact.</li>
          <li><b>AI governance on PCs</b>: CAIVA&apos;s own reading of AI use on a PC, from its 10 checks.</li>
          <li><b>Connector data</b>: what your connected tools (EDR, SIEM, identity, CMDB and others) report, one bar per connector.</li>
        </ul>
        <p>An asset is either internal or a website, so it uses the Internal or the EASM block, never both.</p>
        <p><b>Two 100% rules.</b> The four card weights together add up to 100%. Inside each card, its fields (areas, AI checks, connector bars and each connector&apos;s fields) add up to 100% of that card. Save stays off until both are at 100%.</p>
      </Part>
      <Part title="The formula">
        <p className="rounded bg-slate-50 px-2 py-1.5 font-medium text-slate-800">Final = main + (100 − main) × (C × connector score + A × AI score) ÷ (M + C + A)</p>
        <p>M is the Internal assets or EASM weight (whichever the asset is), C the Connector data weight, A the AI governance weight. A block with no data on the asset is left out of the sum, so it never waters the score down.</p>
        <p>The main score is what the asset already scores. Connector data and AI governance can only add to it, never lower it.</p>
      </Part>
      <Part title="Examples (weights: Internal 40, EASM 40, AI 10, Connector 10 = 100)">
        <p><b>Server</b> with main 50 and connector score 40%, no AI data: 50 + 50 × (10 × 40%) ÷ (40 + 10) = <b>54</b>.</p>
        <p><b>PC</b> with main 50, connector score 40%, AI score 30%: 50 + 50 × (10 × 40% + 10 × 30%) ÷ (40 + 10 + 10) = <b>55.8</b>.</p>
        <p>The EASM weight does not enter an internal asset&apos;s sum (and the Internal weight not a website&apos;s): each asset uses only its own cards.</p>
        <p><b>Asset with no connector or AI data</b>: final = main, unchanged.</p>
      </Part>
      <Part title="Inside each block">
        <p><b>Main score areas:</b> Edit on the Internal or EASM card sets how much each area counts. They add up to 100%.</p>
        <p><b>AI checks:</b> Edit on the AI governance card ticks the checks that count and their shares (adding up to 100%).</p>
        <p><b>Connector bars:</b> each connected connector has one bar; the bars add up to 100%. A connector counts on exactly the assets it reports, internal or website. On an asset only the connectors that report it count.</p>
        <p><b>Connector checks and fields:</b> click a connector to tick what it should judge. Their shares add up to 100% inside that connector.</p>
      </Part>
      <Part title="Where the scores show">
        <p>The same scores are used everywhere: Final scores here, the Risk Posture page and each asset&apos;s page in IT Assets. Save, and they all update.</p>
      </Part>
      <Part title="Sync schedule">
        <p>How often CAIVA pulls fresh data from each connector, so scores use recent findings.</p>
      </Part>
      <Part title="Saving">
        <p>Nothing changes until you press Save. Discard puts everything back. Every saved change is written to the audit log. The Final scores tab shows what your unsaved changes would do before you save.</p>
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
