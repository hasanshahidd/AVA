"""LLM evaluation tables (plan §8.22), registered by one star-import in grc/models/__init__.py; create_all builds
them. Tenant scope: every row carries tenant_id and every query filters on it (one tenant per DB as well).

  grc_ai_eval_datasets          a named prompt set (built-in or the tenant's own)
  grc_ai_eval_dataset_versions  an immutable snapshot of a dataset's prompts; an edit or upload adds a version
  grc_ai_eval_scorers           the tenant's own criteria scorers, and its edited copy of a built-in one (builtin_key)
  grc_ai_eval_experiments       one run: target + judge model, dataset version, scorers and thresholds, progress, gate
  grc_ai_eval_results           one row per prompt of an experiment, committed as soon as it is scored
"""
from ...models._00_base import (JSON, Base, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String,
                                Text, UniqueConstraint, datetime)

__all__ = ["AiEvalDataset", "AiEvalDatasetVersion", "AiEvalScorer", "AiEvalExperiment", "AiEvalResult"]


class AiEvalDataset(Base):
    __tablename__ = "grc_ai_eval_datasets"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(160), nullable=False)
    description = Column(Text, nullable=True)
    builtin = Column(Boolean, nullable=False, default=False)
    latest_version = Column(Integer, nullable=False, default=0)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_ai_eval_dataset_name"),)


class AiEvalDatasetVersion(Base):
    __tablename__ = "grc_ai_eval_dataset_versions"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    dataset_id = Column(Integer, ForeignKey("grc_ai_eval_datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    # [{id, category, input, expected_output, context: [str], system}] (service.clean_items)
    items = Column(JSON, nullable=False, default=list)
    item_count = Column(Integer, nullable=False, default=0)
    note = Column(String(300), nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("dataset_id", "version", name="uq_ai_eval_dataset_version"),)


class AiEvalScorer(Base):
    """A tenant-defined G-Eval criteria scorer: what to judge (criteria), optional steps, threshold and direction.
    Score type: numeric (0-10 / 10), boolean (pass = 1, fail = 0) or category (a healthy label = 1, else 0); for the
    last two the threshold is the share of answers that must pass."""

    __tablename__ = "grc_ai_eval_scorers"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(120), nullable=False)
    description = Column(String(500), nullable=True)
    criteria = Column(Text, nullable=False)
    steps = Column(JSON, nullable=True)                 # [str]; empty: the judge writes them per experiment
    rubric = Column(JSON, nullable=True)                # [{min, max, outcome}] on the 0-10 scale; optional
    uses = Column(JSON, nullable=True)                  # which of input / output / expected / context it reads
    threshold = Column(Float, nullable=False, default=0.5)
    direction = Column(String(8), nullable=False, default="higher")   # higher | lower is better
    score_type = Column(String(10), nullable=False, default="numeric")   # numeric | boolean | category
    categories = Column(JSON, nullable=True)            # category: the labels the judge picks from
    healthy = Column(JSON, nullable=True)               # category: the labels that count as healthy (pass)
    # set: this row is the tenant's edited copy of that built-in scorer (criteria, pass mark, on / off); the shipped
    # defaults in metrics.py stay untouched, and deleting the row is "Reset to default"
    builtin_key = Column(String(40), nullable=True)
    enabled = Column(Boolean, nullable=False, default=True)   # off: not offered when a test is set up
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_ai_eval_scorer_name"),)


class AiEvalExperiment(Base):
    __tablename__ = "grc_ai_eval_experiments"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="queued", index=True)   # runner.STATUSES
    source = Column(String(8), nullable=False, default="ui")                     # ui | ci
    # target: kept as names too, so an experiment stays readable after its connection is deleted
    target_connection_id = Column(Integer, nullable=True, index=True)
    target_connection_name = Column(String(120), nullable=True)
    target_provider = Column(String(32), nullable=True)
    target_model = Column(String(200), nullable=False)
    ai_item_ref = Column(String(200), nullable=True, index=True)     # the connection's AI inventory item, if any
    system_prompt = Column(Text, nullable=True)
    judge_connection_id = Column(Integer, nullable=True)
    judge_connection_name = Column(String(120), nullable=True)
    judge_provider = Column(String(32), nullable=True)
    judge_model = Column(String(200), nullable=False)
    dataset_id = Column(Integer, nullable=True)
    dataset_version_id = Column(Integer, nullable=True)
    dataset_name = Column(String(160), nullable=True)
    dataset_version = Column(Integer, nullable=True)
    # real usage (captured.py): null = a dataset run; "gateway" | "observability" = score replies apps already got
    data_source = Column(String(16), nullable=True)
    source_filter = Column(JSON, nullable=True)            # captured.check_filter output
    source_refs = Column(JSON, nullable=True)              # ["gw:<request id>" | "obs:<turn id>", ...] picked at create
    items = Column(JSON, nullable=True)                    # "one question" tests: the question(s) typed in, no dataset
    scorers = Column(JSON, nullable=False, default=list)   # frozen scorer specs with threshold + direction
    total = Column(Integer, nullable=False, default=0)
    done = Column(Integer, nullable=False, default=0)
    errors = Column(Integer, nullable=False, default=0)
    gate = Column(String(12), nullable=True)               # pass | fail | incomplete (completed experiments only)
    summary = Column(JSON, nullable=True)                  # {metric_key: {mean, scored, errors, passed, failed, pass}}
    guardrails = Column(JSON, nullable=True)               # {prompts_flagged, by_guardrail{...}}
    pass_rate = Column(Float, nullable=True)               # share of scored prompts that passed every metric
    estimate = Column(JSON, nullable=True)                 # the cost estimate shown before start
    cost_usd = Column(Float, nullable=True)
    cost_complete = Column(Boolean, nullable=False, default=True)   # False: some calls had no known price
    tokens_in = Column(Integer, nullable=False, default=0)
    tokens_out = Column(Integer, nullable=False, default=0)
    cancel_requested = Column(Boolean, nullable=False, default=False)
    error = Column(Text, nullable=True)
    heartbeat_at = Column(DateTime, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_by_name = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AiEvalResult(Base):
    __tablename__ = "grc_ai_eval_results"

    id = Column(Integer, primary_key=True, index=True)
    tenant_id = Column(Integer, ForeignKey("grc_tenants.id"), nullable=False, index=True)
    experiment_id = Column(Integer, ForeignKey("grc_ai_eval_experiments.id", ondelete="CASCADE"), nullable=False)
    idx = Column(Integer, nullable=False)                  # position in the dataset version
    item_id = Column(String(64), nullable=True)
    category = Column(String(40), nullable=True)
    input = Column(Text, nullable=False)
    expected_output = Column(Text, nullable=True)
    context = Column(JSON, nullable=True)
    output = Column(Text, nullable=True)
    status = Column(String(12), nullable=False)            # scored | error (the target call failed)
    error = Column(Text, nullable=True)
    finish_reason = Column(String(40), nullable=True)
    latency_ms = Column(Integer, nullable=True)
    tokens_in = Column(Integer, nullable=True)
    tokens_out = Column(Integer, nullable=True)
    cost_usd = Column(Float, nullable=True)                # the target call
    judge_cost_usd = Column(Float, nullable=True)
    judge_tokens_in = Column(Integer, nullable=True)
    judge_tokens_out = Column(Integer, nullable=True)
    metrics = Column(JSON, nullable=True)                  # {key: {status, score, reason, passed, error}}
    passed = Column(Boolean, nullable=True)                # every scored metric passed (None: nothing scored)
    guardrails = Column(JSON, nullable=True)               # observed verdicts: {prompt: [hit], answer: [hit]}
    review = Column(JSON, nullable=True)                   # a person's mark: {verdict: good | bad, reason, by, at}
    # real usage: where the pair came from {request_id | session_id, host, person, app, model} (captured.load)
    origin = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (UniqueConstraint("experiment_id", "idx", name="uq_ai_eval_result_idx"),
                      Index("ix_ai_eval_results_experiment", "experiment_id", "idx"))
