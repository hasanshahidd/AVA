# Ported from Avacom (avacom/memory/similarity.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""How alike two incidents are, in pure Python: no vector database, no model in the default install.

- Text: TF-IDF cosine over the masked problem texts. The weights come from the
  candidates themselves, so a word every incident shares ("failed", "service")
  weighs nothing, and a rare one ("tablespace") weighs most. When the tenant
  has embeddings turned on and both sides have a vector of the same model, the
  text score is half the TF-IDF cosine and half the embeddings' cosine.
- Structure: the services and hosts both name, the same correlation rule, and
  people's own "same incident in the past" link (which always counts fully).
- Then recency (a half-life of HALF_LIFE_DAYS) and the outcome: an episode whose
  fix worked and whose RCA was right ranks above an equally similar one without.
  The outcome only orders similar episodes: it never lifts an unrelated one.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass, field

TEXT_WEIGHT, STRUCTURE_WEIGHT = 0.6, 0.4
MIN_RELEVANCE = 0.1  # below this an episode is not similar enough to show
HALF_LIFE_DAYS = 90
SAME_INCIDENT = 0.9  # people linked it as the same incident: at least this relevant
# an unrelated pair of texts still has an embedding cosine around this; below it counts as nothing
EMBEDDING_FLOOR = 0.2
MAX_TERMS = 200  # distinct terms stored per episode
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.-]*[a-z0-9]|[a-z]")
_STOP = frozenset("""a an and are as at be been by for from has have in into is it its of on or that the this to was
were with not no than then there these they which while will after before during over under up down out all any
some more most other can could should would may might must our your their his her them we you he she
incident incidents alert alerts""".split())


def _stem(word: str) -> str:
    """A light stem, so that "locks", "locked" and "locking" count as one word."""
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def tokens(text: str) -> list[str]:
    """The words of a text that can tell incidents apart: lower case, no stop words or bare numbers. A
    compound name (db-cbs-11) counts as itself and as its parts."""
    found = []
    for token in _TOKEN.findall((text or "").lower()):
        parts = [token] + ([part for part in re.split(r"[-_.]", token) if part] if re.search(r"[-_.]", token) else [])
        for part in parts:
            if part in _STOP or part.isdigit() or len(part) < 2:
                continue
            found.append(_stem(part))
    return found


def terms(text: str) -> dict[str, int]:
    """The term counts stored with an episode: its MAX_TERMS most frequent terms."""
    return dict(Counter(tokens(text)).most_common(MAX_TERMS))


def _idf(documents: list[dict[str, int]]) -> dict[str, float]:
    """BM25's idf: a term in every document weighs almost nothing, one in a single document most. It stays
    above zero, so that a term the query shares with one of only two episodes still counts."""
    count = len(documents)
    frequency = Counter(term for document in documents for term in document)
    return {term: math.log(1 + (count - df + 0.5) / (df + 0.5)) for term, df in frequency.items()}


def _vector(document: dict[str, int], idf: dict[str, float]) -> dict[str, float]:
    return {term: (1 + math.log(count)) * idf.get(term, 0.0) for term, count in document.items() if count > 0}


def _cosine(left: dict[str, float], right: dict[str, float]) -> float:
    shared = set(left) & set(right)
    if not shared:
        return 0.0
    norm = math.sqrt(sum(v * v for v in left.values())) * math.sqrt(sum(v * v for v in right.values()))
    return sum(left[t] * right[t] for t in shared) / norm if norm else 0.0


def text_scores(query: dict[str, int], documents: list[dict[str, int]]) -> list[float]:
    """The TF-IDF cosine of the query with each document, in [0, 1]."""
    idf = _idf(documents + [query])
    wanted = _vector(query, idf)
    return [round(_cosine(wanted, _vector(document, idf)), 4) for document in documents]


def embedding_score(left: list | None, right: list | None) -> float | None:
    """The cosine of two embeddings rescaled so that unrelated texts score 0; None without both."""
    if not left or not right or len(left) != len(right):
        return None
    try:
        dot = sum(float(a) * float(b) for a, b in zip(left, right))
        norm = math.sqrt(sum(float(a) ** 2 for a in left)) * math.sqrt(sum(float(b) ** 2 for b in right))
    except (TypeError, ValueError):
        return None
    if not norm:
        return None
    return round(max(0.0, (dot / norm - EMBEDDING_FLOOR) / (1 - EMBEDDING_FLOOR)), 4)


def _dice(left, right) -> tuple[float, list[str]]:
    a = {str(x).strip().lower(): str(x) for x in left or [] if str(x).strip()}
    b = {str(x).strip().lower() for x in right or [] if str(x).strip()}
    shared = sorted(a[key] for key in set(a) & b)
    return (2 * len(shared) / (len(a) + len(b)) if shared else 0.0), shared


@dataclass
class Shape:
    """What the structural score compares: an incident or an episode."""
    incident_id: str
    services: list = field(default_factory=list)
    hosts: list = field(default_factory=list)
    rule_id: str | None = None
    same_incident_id: str | None = None  # the past incident people marked as the same


def structure_score(query: Shape, past: Shape) -> tuple[float, list[str]]:
    """In [0, 1], with the reasons that make it."""
    if query.same_incident_id and query.same_incident_id == past.incident_id:
        return 1.0, ["marked as the same incident"]
    services, shared_services = _dice(query.services, past.services)
    hosts, shared_hosts = _dice(query.hosts, past.hosts)
    same_rule = bool(query.rule_id and query.rule_id == past.rule_id)
    reasons = ([f"services: {', '.join(shared_services)}"] if shared_services else []) + (
        [f"hosts: {', '.join(shared_hosts)}"] if shared_hosts else []) + (["the same correlation rule"] if same_rule
                                                                          else [])
    return round(0.5 * services + 0.25 * hosts + 0.25 * same_rule, 4), reasons


def recency(age_days: float) -> float:
    return 0.5 ** (max(0.0, age_days) / HALF_LIFE_DAYS)


def outcome(fix_outcome: str | None, rca_verdict: str | None) -> float:
    """In [0, 1]: a fix that worked counts most, then a right RCA."""
    fix_part = {"worked": 0.6, "ran": 0.3}.get(fix_outcome or "", 0.0)
    verdict_part = {"right": 0.4, "partly": 0.2}.get(rca_verdict or "", 0.0)
    return fix_part + verdict_part


@dataclass
class Score:
    score: float
    relevance: float
    text: float
    structure: float
    reasons: list[str]

    def as_dict(self) -> dict:
        return {"score": self.score, "relevance": self.relevance, "text": self.text, "structure": self.structure,
                "reasons": self.reasons}


def blend(text: float, embedding: float | None, structure: float, reasons: list[str], same_incident: bool,
          age_days: float, fix_outcome: str | None, rca_verdict: str | None) -> Score:
    """The final ranking score of one candidate."""
    text_part = text if embedding is None else (text + embedding) / 2
    relevance = TEXT_WEIGHT * text_part + STRUCTURE_WEIGHT * structure
    if same_incident:
        relevance = max(relevance, SAME_INCIDENT)
    shown = list(reasons) + ([f"similar text ({text_part:.2f})"] if text_part >= 0.05 else [])
    score = relevance * (0.75 + 0.15 * recency(age_days) + 0.10 * outcome(fix_outcome, rca_verdict))
    return Score(round(score, 4), round(relevance, 4), round(text_part, 4), structure, shown)
