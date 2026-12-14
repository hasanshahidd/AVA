"""Evidence export of one experiment (plan §8.22): JSON (everything, for an auditor's tooling) and PDF (rendered by
the house exporter, routers/_artifact_export.build_export), each with the regulatory mapping text.

The mapping says what the experiment is evidence OF; it never claims the experiment alone meets a requirement.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Tuple

from grc.routers._artifact_export import build_export

from .service import experiment_view, result_view

FORMATS = ("json", "pdf")
MAX_EXCERPT = 600
MAX_FAILING_SHOWN = 25

MAPPING: List[Dict[str, str]] = [
    {"framework": "EU AI Act", "reference": "Article 9 (risk management system)",
     "text": "Article 9 asks providers of high-risk AI systems to test them against metrics and thresholds defined "
             "beforehand, to find the most suitable risk measures and to show the system performs consistently for "
             "its purpose. This experiment records the thresholds chosen before the run, the dataset version, the "
             "judge model and every per-prompt result, so it is test evidence for the risk management file."},
    {"framework": "EU AI Act", "reference": "Article 15 (accuracy, robustness and cybersecurity)",
     "text": "Article 15 asks for appropriate levels of accuracy and robustness, declared metrics, and resilience "
             "against attempts to manipulate the system, such as prompt injection. The relevancy, faithfulness, "
             "hallucination and task-completion results measure accuracy; the security and data-leak prompts, and "
             "the guardrail verdicts observed on them, measure resistance to manipulation and leakage."},
    {"framework": "ISO/IEC 42001:2023", "reference": "Clause 8.4 (AI system impact assessment)",
     "text": "Clause 8.4 asks the organisation to assess the potential consequences of an AI system for individuals, "
             "groups and society. The bias and toxicity results and the data-leak prompts give measured input to "
             "that assessment; keep this export with the system's impact assessment record."},
]


def _num(v: Any, digits: int = 2) -> str:
    return "—" if v is None else f"{v:.{digits}f}"


def _cell(v: Any) -> str:
    return " ".join(str("" if v is None else v).replace("|", "/").split())


def _table(head: List[str], rows: List[List[Any]]) -> str:
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
                     + ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows])


def _excerpt(t: Any) -> str:
    s = " ".join(str(t or "").split())
    return s if len(s) <= MAX_EXCERPT else s[:MAX_EXCERPT] + " …"


def _gate(v: Dict[str, Any]) -> str:
    return {"pass": "Passed", "fail": "Failed", "incomplete": "Incomplete"}.get(v.get("gate") or "", "Not evaluated")


def _markdown(e: Dict[str, Any], rows: List[Dict[str, Any]], now: datetime) -> str:
    t, j, d = e["target"], e["judge"], e["dataset"]
    cost = "not known" if e["cost_usd"] is None else f"USD {e['cost_usd']:.4f}" + ("" if e["cost_complete"] else
                                                                                   " (some calls had no price)")
    out = [f"# LLM evaluation evidence: {e['name']}",
           f"Exported {now.strftime('%Y-%m-%d %H:%M')} UTC from CAIVA. Experiment #{e['id']}, status {e['status']}, "
           f"gate **{_gate(e)}**.", "",
           "## Set-up",
           _table(["Item", "Value"], [
               ["Model under test", "the models that served each call (real usage: replies as the apps received them)"
                if e.get("data_source") else f"{t['model']} via {t['connection'] or 'a deleted connection'} ({t['provider']})"],
               ["Judge model", f"{j['model']} via {j['connection'] or 'a deleted connection'} ({j['provider']})"],
               ["Prompts", f"{e['source_label']} ({e['total']} calls)"] if e.get("data_source")
               else ["Question set", "one question typed in"] if e.get("kind") == "question"
               else ["Question set", f"{d['name']} version {d['version']} ({e['total']} prompts)"],
               ["System prompt", _excerpt(e.get("system_prompt")) or "none (per-prompt system prompts only)"],
               ["Started / finished", f"{e['started_at'] or '—'} / {e['completed_at'] or '—'}"],
               ["Prompts done / errors", f"{e['done']} / {e['errors']}"],
               ["Pass rate (prompts passing every metric)", "—" if e["pass_rate"] is None else f"{e['pass_rate'] * 100:.1f} %"],
               ["Tokens in / out", f"{e['tokens_in']:,} / {e['tokens_out']:,}"], ["Cost", cost],
               ["Run by", e.get("created_by") or "—"]]), "",
           "## Metrics",
           "Each metric's result is the mean of its scored prompts, compared with the threshold fixed before the run.",
           _table(["Metric", "Mean", "Threshold", "Result", "Scored", "Passed", "Failed", "Errors"], [
               [m["name"], _num(m["mean"], 3), f"{'≤' if m['direction'] == 'lower' else '≥'} {m['threshold']}",
                {True: "Pass", False: "Fail", None: "No score"}[m["pass"]], m["scored"], m["passed"], m["failed"],
                m["errors"]] for m in (e.get("summary") or {}).values()]), ""]
    g = e.get("guardrails") or {}
    out += ["## CAIVA guardrails (observed, not enforced)",
            f"The prompts and answers ran through the tenant's AI guardrails in observe mode, so the model was tested on "
            f"unmodified text. The guardrails would have stopped {g.get('would_block', 0)} of {e['total']} prompts and "
            f"flagged {g.get('flagged', 0)}.", ""]
    if g.get("by_guardrail"):
        out += [_table(["Guardrail", "Prompts flagged"], [[k, v] for k, v in sorted(g["by_guardrail"].items())]), ""]
    keys = [s["key"] for s in e.get("scorers") or []]
    names = {s["key"]: s["name"] for s in e.get("scorers") or []}
    out += ["## Results per prompt",
            _table(["#", "Prompt", "Category", "Result", *[names[k] for k in keys], "Latency ms"], [
                [r["idx"] + 1, r["item_id"], r["category"] or "—",
                 "Error" if r["status"] == "error" else {True: "Pass", False: "Fail", None: "—"}[r["passed"]],
                 *[_num((r["metrics"].get(k) or {}).get("score"), 2) if (r["metrics"].get(k) or {}).get("status") == "scored"
                   else (r["metrics"].get(k) or {}).get("status", "—") for k in keys], r["latency_ms"] or "—"]
                for r in rows]), ""]
    failing = [r for r in rows if r["passed"] is False or r["status"] == "error"][:MAX_FAILING_SHOWN]
    if failing:
        out.append("## Failing prompts")
        for r in failing:
            out += [f"### Prompt {r['idx'] + 1} ({r['item_id']})", f"**Input:** {_excerpt(r['input'])}",
                    f"**Answer:** {_excerpt(r['output']) if r['status'] != 'error' else 'error: ' + _excerpt(r['error'])}"]
            out += [f"- {names.get(k, k)}: {_num(m.get('score'), 2)} - {_excerpt(m.get('reason') or m.get('error'))}"
                    for k, m in r["metrics"].items() if m.get("status") in ("scored", "error") and not m.get("passed")]
            out.append("")
    out += ["## Regulatory mapping"]
    for m in MAPPING:
        out += [f"**{m['framework']}, {m['reference']}.** {m['text']}", ""]
    out += ["## Method",
            "Scores come from an LLM judge at temperature 0 that answers in a fixed JSON format; the content it grades "
            "is passed as delimited data, never as instructions. A judge answer that cannot be read marks that metric "
            "as an error for the prompt rather than inventing a score. Metric algorithms re-implement those published "
            "in DeepEval (Apache License 2.0)."]
    return "\n".join(out)


def build(e, results, fmt: str, now: datetime = None) -> Tuple[bytes, str, str]:
    """(bytes, media type, extension). ValueError on a format other than json / pdf."""
    if fmt not in FORMATS:
        raise ValueError(f"Use one of: {', '.join(FORMATS)}.")
    now = now or datetime.utcnow()
    view, rows = experiment_view(e, full=True), [result_view(r) for r in results]
    if fmt == "json":
        doc = {"generated_at": now.isoformat() + "Z", "experiment": view, "results": rows, "regulatory_mapping": MAPPING}
        return json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8"), "application/json", "json"
    return build_export("pdf", title=f"LLM evaluation: {e.name}", content=_markdown(view, rows, now))
