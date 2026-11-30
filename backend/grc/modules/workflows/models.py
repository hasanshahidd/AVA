"""CAIVA Workflows: tables (all new, prefix `wf_`).

  wf_workflows       a workflow: trigger + graph of nodes/edges
  wf_runs            one execution of a workflow
  wf_steps           one executed node inside a run
  wf_events          outbox: something happened in CAIVA (written by hooks / emit())
  wf_approvals       a human decision a run is waiting on
  wf_templates       templates users saved from their own workflows
  wf_workflow_versions  history of every saved definition (restore an older one)
  (bell notifications go to the shared grc_workflow_notifications table, see actions.bell)

New tables -> Base.metadata.create_all creates them on every tenant DB (same as
report_scheduler). Datetimes are naive UTC (codebase convention).

Graph shape (wf_workflows.graph):
  {"nodes": [{"id": "n1", "type": "trigger|condition|switch|action|wait|approval|for_each|end",
              "label": "...", "config": {...}, "position": {"x": 0, "y": 0}}],
   "edges": [{"source": "n1", "target": "n2", "label": "true|false|approved|rejected|each|done|error|<case>|"}]}
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, JSON, String, Text

from grc.models import Base


class WfWorkflow(Base):
    __tablename__ = "wf_workflows"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=False)
    system_key = Column(String(64), nullable=True, index=True)  # built-in workflows (e.g. "ctem_mobilise"); not deletable

    trigger_type = Column(String(16), nullable=False, default="manual")  # event | schedule | manual | webhook
    trigger_event = Column(String(100), nullable=True, index=True)       # for trigger_type=event
    trigger_filter = Column(JSON, nullable=False, default=dict)          # {"match": "all|any", "rules": [{field, op, value}]}
    schedule_cron = Column(String(100), nullable=True)                   # 5-field crontab, UTC
    next_run_at = Column(DateTime, nullable=True, index=True)
    webhook_secret = Column(String(128), nullable=True)                  # HMAC-SHA256 key for trigger_type=webhook

    graph = Column(JSON, nullable=False, default=dict)
    version = Column(Integer, nullable=False, default=1)
    max_concurrent_runs = Column(Integer, nullable=True)                # None = no limit; extra runs wait 'queued'
    timezone = Column(String(64), nullable=True)                         # IANA zone for the schedule + business hours; None = UTC
    business_hours = Column(JSON, nullable=True)                         # {days:[1-7], start, end, holidays:[], schedule_only:bool}
    access = Column(JSON, nullable=True)                                 # {editors:[user ids], runners:[user ids]}; None = everyone

    last_run_at = Column(DateTime, nullable=True)
    created_by_id = Column(Integer, nullable=True)
    updated_by_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class WfRun(Base):
    __tablename__ = "wf_runs"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    workflow_id = Column(Integer, nullable=False, index=True)
    workflow_version = Column(Integer, nullable=False, default=1)
    status = Column(String(16), nullable=False, default="queued", index=True)  # queued|running|waiting|completed|failed|cancelled
    trigger_type = Column(String(16), nullable=False)
    event_name = Column(String(100), nullable=True)
    event_id = Column(Integer, nullable=True)
    payload = Column(JSON, nullable=False, default=dict)   # trigger data
    vars = Column(JSON, nullable=False, default=dict)      # node outputs + loop item
    graph = Column(JSON, nullable=False, default=dict)     # snapshot at start: edits never change a run in flight
    correlation_id = Column(String(200), nullable=True, index=True)
    current_node_id = Column(String(64), nullable=True)
    resume_edge = Column(String(64), nullable=True)        # edge label to follow when a waiting node resumes
    resume_at = Column(DateTime, nullable=True, index=True)
    parent_run_id = Column(Integer, nullable=True)         # for_each child runs
    dry_run = Column(Boolean, nullable=True, default=False)  # simulate: no action really runs, no one is notified
    error = Column(Text, nullable=True)
    started_by_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)

    __table_args__ = (Index("ix_wf_runs_status_resume", "status", "resume_at"),)


class WfStep(Base):
    __tablename__ = "wf_steps"

    id = Column(Integer, primary_key=True)
    run_id = Column(Integer, nullable=False, index=True)
    node_id = Column(String(64), nullable=False)
    node_type = Column(String(16), nullable=False)
    label = Column(String(200), nullable=True)
    status = Column(String(16), nullable=False)            # completed | failed | waiting
    edge = Column(String(64), nullable=True)               # outgoing edge label taken
    input = Column(JSON, nullable=True)
    output = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)
    started_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)


class WfEvent(Base):
    __tablename__ = "wf_events"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=True, index=True)
    name = Column(String(100), nullable=False, index=True)
    payload = Column(JSON, nullable=False, default=dict)
    dedupe_key = Column(String(200), nullable=True, index=True)  # periodic events fire once per key
    status = Column(String(16), nullable=False, default="pending", index=True)  # pending|claimed|done|failed
    runs_started = Column(Integer, nullable=False, default=0)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    processed_at = Column(DateTime, nullable=True)


class WfApproval(Base):
    __tablename__ = "wf_approvals"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    run_id = Column(Integer, nullable=False, index=True)
    node_id = Column(String(64), nullable=False)
    title = Column(String(300), nullable=False)
    message = Column(Text, nullable=True)
    approver_user_ids = Column(JSON, nullable=False, default=list)
    status = Column(String(16), nullable=False, default="pending", index=True)  # pending|approved|rejected|expired
    on_timeout = Column(String(16), nullable=False, default="reject")          # reject | approve
    due_at = Column(DateTime, nullable=True)
    decided_by_id = Column(Integer, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    comment = Column(Text, nullable=True)
    meta = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class WfTemplate(Base):
    """A template a user saved from one of their own workflows ("Save as template").
    Shown next to the built-in library; using it creates a new, disabled workflow."""
    __tablename__ = "wf_templates"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    category = Column(String(100), nullable=False, default="My templates")
    trigger_type = Column(String(16), nullable=False, default="manual")
    trigger_event = Column(String(100), nullable=True)
    trigger_filter = Column(JSON, nullable=False, default=dict)
    schedule_cron = Column(String(100), nullable=True)
    graph = Column(JSON, nullable=False, default=dict)
    created_by_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class WfWorkflowVersion(Base):
    """Snapshot of a workflow's definition each time it changes (history + restore)."""
    __tablename__ = "wf_workflow_versions"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    workflow_id = Column(Integer, nullable=False, index=True)
    version = Column(Integer, nullable=False)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    trigger_type = Column(String(16), nullable=False)
    trigger_event = Column(String(100), nullable=True)
    trigger_filter = Column(JSON, nullable=False, default=dict)
    schedule_cron = Column(String(100), nullable=True)
    graph = Column(JSON, nullable=False, default=dict)
    created_by_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (Index("ix_wf_versions_wf_ver", "workflow_id", "version", unique=True),)


class WfAudit(Base):
    """Workflow activity: who created, changed, enabled, ran, approved or deleted what."""
    __tablename__ = "wf_audit"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, index=True)
    workflow_id = Column(Integer, nullable=True, index=True)
    workflow_name = Column(String(200), nullable=True)   # kept so deleted workflows still read well
    run_id = Column(Integer, nullable=True)
    user_id = Column(Integer, nullable=True)
    action = Column(String(40), nullable=False)
    detail = Column(JSON, nullable=False, default=dict)
    at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)


class WfSettings(Base):
    """Per-workspace settings for outbound workflow steps: the hosts an HTTP step may call and
    the encrypted secrets ({{secret.name}}) those steps may use. Secret values never leave here."""
    __tablename__ = "wf_settings"

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, nullable=False, unique=True, index=True)
    http_allowed_hosts = Column(JSON, nullable=False, default=list)
    secrets = Column(Text, nullable=True)       # encrypt_credentials({name: value})
    updated_by_id = Column(Integer, nullable=True)
    updated_at = Column(DateTime, nullable=True)
