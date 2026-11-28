'use client';

// "How this works" notes for the Workflows screens (same collapsible note the Help Desk uses).
import React from 'react';
import { HowThisWorks } from '../../helpdesk/_how';

export function ListGuide() {
  return (
    <HowThisWorks id="wf-list">
      <p>A workflow is <b>a trigger plus steps</b>. The trigger is something that happens in CAIVA (a ticket is created,
        an SLA is at risk, an approval is decided, a critical vulnerability is found…), a schedule, a signed webhook or
        &ldquo;Run by hand&rdquo;. Steps are conditions, actions (assign, set a field, escalate L1 → L2 → L3, notify,
        create a linked ticket, request approval…), waits and approvals.</p>
      <p className="mt-1.5"><b>Start here:</b> open <b>Templates</b> and pick a ready flow (incident L1 → L2 → L3, service
        request and access approvals, normal / emergency change CAB approval, problem → known error). Using one makes
        your own copy, switched off. Pick the people it asks for, test-run it in the builder, then switch it on.</p>
      <p className="mt-1.5">Workflows only ever act inside your workspace and with the permissions of the Workflows module.</p>
    </HowThisWorks>
  );
}

export function RunsGuide() {
  return (
    <HowThisWorks id="wf-runs">
      <p>Every time a workflow fires it records a <b>run</b> with each step it took. <b>Waiting</b> means it is paused
        on a Wait step or an approval; <b>Failed</b> means a step could not finish (open the run to see which step and
        why, then fix the workflow or the data). A run keeps the version of the workflow it started with, so later edits
        never change a run in flight.</p>
    </HowThisWorks>
  );
}

export function BuilderGuide() {
  return (
    <HowThisWorks id="wf-builder">
      <p>Steps run from the trigger along the arrows. <b>Condition</b> branches true / false, <b>Switch</b> branches by a
        value, <b>Approval</b> waits for a person (approved / rejected), <b>Wait</b> pauses, <b>For each</b> repeats for a
        list. Any step can also have an <b>error</b> arrow for when it fails.</p>
      <p className="mt-1.5">Use <code>{'{{payload.field}}'}</code> for the trigger&rsquo;s data (e.g.{' '}
        <code>{'{{payload.ticket_id}}'}</code>) and <code>{'{{vars.<step id>.<output>}}'}</code> for an earlier step&rsquo;s
        result. Save, try it with <b>Test run</b> and sample data, then switch it on. The yellow box lists anything still
        missing before it can be enabled.</p>
    </HowThisWorks>
  );
}
