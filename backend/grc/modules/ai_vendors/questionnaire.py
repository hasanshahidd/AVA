"""The AI vendor questionnaire: our own short list of what a bank should know about an AI vendor, and its score.

Each question has the answer that is good for us ("yes" or "no") and a weight. "Partly" counts half, "unknown" and
the bad answer count in full. Score = weighted share of risk, 0 (none) to 100; the rating follows from it."""
from __future__ import annotations

from typing import Any, Dict, List

ANSWERS = ("yes", "no", "partly", "unknown")

QUESTIONS: List[Dict[str, Any]] = [
    {"id": "location", "good": "yes", "weight": 3, "area": "Data location",
     "text": "Can the vendor keep our data in a country we have approved?"},
    {"id": "training", "good": "no", "weight": 3, "area": "Model training",
     "text": "Does the vendor use our prompts, files or answers to train its models?"},
    {"id": "retention", "good": "yes", "weight": 2, "area": "Retention",
     "text": "Does the vendor delete our prompts and answers within 30 days, or sooner when we ask?"},
    {"id": "dpa", "good": "yes", "weight": 3, "area": "Contract",
     "text": "Is there a signed data processing agreement between us and the vendor?"},
    {"id": "certified", "good": "yes", "weight": 2, "area": "Assurance",
     "text": "Does the vendor hold a current ISO/IEC 27001 certificate or SOC 2 Type II report for this service?"},
    {"id": "subprocessors", "good": "yes", "weight": 1, "area": "Other companies",
     "text": "Does the vendor list the other companies that handle our data, and tell us before adding one?"},
    {"id": "breach", "good": "yes", "weight": 2, "area": "Incidents",
     "text": "Will the vendor tell us within 72 hours of a breach that touches our data?"},
    {"id": "staff_access", "good": "yes", "weight": 2, "area": "Vendor staff",
     "text": "Do the vendor's staff look at our content only to check abuse, under logged and limited access?"},
    {"id": "admin_control", "good": "yes", "weight": 1, "area": "Our control",
     "text": "Can we decide who in our organisation uses the service (single sign-on, admin console) and see their use?"},
    {"id": "model_change", "good": "yes", "weight": 1, "area": "Model changes",
     "text": "Does the vendor tell us in advance before it changes or retires a model we use?"},
    {"id": "exit", "good": "yes", "weight": 1, "area": "Leaving",
     "text": "Can we take out and delete all our data when we stop using the vendor?"},
]
_BY_ID = {q["id"]: q for q in QUESTIONS}
TEMPLATE_NAME = "AI vendor questionnaire"


def _risk(q: Dict[str, Any], answer: str) -> float:
    if answer == q["good"]:
        return 0.0
    return 0.5 if answer == "partly" else 1.0


def rating_for(score: float) -> str:
    return "low" if score < 25 else "medium" if score < 50 else "high" if score < 75 else "critical"


def score(answers: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Score, rating and the weak points of a set of answers {question id: {"answer", "note"}}; unanswered = unknown."""
    total = sum(q["weight"] for q in QUESTIONS)
    risk, findings = 0.0, []
    for q in QUESTIONS:
        a = (answers.get(q["id"]) or {}).get("answer") or "unknown"
        r = _risk(q, a)
        risk += q["weight"] * r
        if r:
            findings.append({"question": q["id"], "area": q["area"], "text": q["text"], "answer": a,
                             "note": (answers.get(q["id"]) or {}).get("note") or None})
    s = round(100 * risk / total, 1)
    return {"score": s, "rating": rating_for(s), "findings": findings}


def clean(answers: Any) -> Dict[str, Dict[str, Any]]:
    """Only known questions and answers; notes trimmed to 500 characters. Raises ValueError on a bad answer."""
    if not isinstance(answers, dict):
        raise ValueError("Answers must be a list per question.")
    out = {}
    for qid, v in answers.items():
        if qid not in _BY_ID:
            raise ValueError(f"Unknown question: {qid}")
        a = (v or {}).get("answer") if isinstance(v, dict) else None
        if a not in ANSWERS:
            raise ValueError(f"Answer to '{_BY_ID[qid]['area']}' must be yes, no, partly or unknown.")
        note = str((v or {}).get("note") or "").strip()[:500]
        out[qid] = {"answer": a, **({"note": note} if note else {})}
    return out
