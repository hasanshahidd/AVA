"""The detection engines behind the guardrails, loaded once and shared.

* NVIDIA NeMo Guardrails: ``RailsConfig.from_path(rails/)`` is the single rail configuration; the
  prompt-attack check runs NeMo's own ``detect_regex_pattern`` input-rail action on it.
* Microsoft Presidio: ``AnalyzerEngine`` on spaCy ``en_core_web_sm`` plus the ad-hoc recognizers declared in
  the NeMo config (secrets, CNIC, internal host names); ``AnonymizerEngine`` does the replacing.

If a library is missing (an image built before it was added), the same config file is read with PyYAML and
the same patterns run with ``re`` - weaker (no name detection) but never silently off. ``engine_status()``
says which path is live; the Administration page shows it.
"""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

RAILS_DIR = Path(__file__).parent / "rails"
_CHUNK = 100_000          # spaCy handles ~1M chars, but long prompts are analysed in slices to bound latency
_lock = threading.Lock()
_state: Dict[str, Any] = {}


@dataclass(frozen=True)
class Hit:
    entity: str
    start: int
    end: int
    score: float


def _run(coro):
    """NeMo's rail actions are ``async`` but never await I/O for the regex rail: drive the coroutine to its
    first (and only) step so it works from sync and async callers alike, without a second event loop."""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    coro.close()
    raise RuntimeError("rail action awaited unexpectedly")


def _load() -> Dict[str, Any]:
    with _lock:
        if _state:
            return _state
        import yaml
        raw = yaml.safe_load((RAILS_DIR / "config.yml").read_text(encoding="utf-8"))
        sdd = raw["rails"]["config"]["sensitive_data_detection"]
        st: Dict[str, Any] = {"raw": raw, "custom": raw.get("custom_data") or {},
                              "prompts": yaml.safe_load((RAILS_DIR / "prompts.yml").read_text(encoding="utf-8"))}
        # NeMo
        try:
            from nemoguardrails import RailsConfig
            from nemoguardrails.library.regex.actions import detect_regex_pattern
            st["nemo_config"] = RailsConfig.from_path(str(RAILS_DIR))
            st["nemo_detect"] = detect_regex_pattern
            st["nemo"] = "nemoguardrails " + _version("nemoguardrails")
        except Exception as exc:  # noqa: BLE001 - fall back to the same patterns with re
            logger.warning("AI gateway: NeMo Guardrails unavailable (%s); using the built-in regex fallback", exc)
            st["nemo"] = None
        st["injection_re"] = [re.compile(p) for p in raw["rails"]["config"]["regex_detection"]["input"]["patterns"]]
        # Presidio
        try:
            from presidio_analyzer import AnalyzerEngine, PatternRecognizer
            from presidio_analyzer.nlp_engine import NlpEngineProvider
            from presidio_anonymizer import AnonymizerEngine
            nlp = NlpEngineProvider(nlp_configuration={
                "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
            }).create_engine()
            analyzer = AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])
            for rec in sdd["recognizers"]:
                analyzer.registry.add_recognizer(PatternRecognizer.from_dict(rec))
            st["analyzer"], st["anonymizer"] = analyzer, AnonymizerEngine()
            st["presidio"] = "presidio-analyzer " + _version("presidio-analyzer") + " + en_core_web_sm"
        except Exception as exc:  # noqa: BLE001
            logger.warning("AI gateway: Presidio unavailable (%s); using the built-in pattern fallback", exc)
            st["presidio"] = None
        st["fallback_re"] = _fallback_patterns(sdd["recognizers"])
        _state.update(st)
        return _state


def _version(dist: str) -> str:
    try:
        from importlib.metadata import version
        return version(dist)
    except Exception:  # noqa: BLE001
        return "?"


def _fallback_patterns(recognizers: List[dict]) -> Dict[str, List[re.Pattern]]:
    out: Dict[str, List[re.Pattern]] = {
        "EMAIL_ADDRESS": [re.compile(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b")],
        "CREDIT_CARD": [re.compile(r"\b(?:\d[ -]?){13,16}\b")],
        "IP_ADDRESS": [re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")],
    }
    for rec in recognizers:
        out.setdefault(rec["supported_entity"], []).extend(re.compile(p["regex"]) for p in rec["patterns"])
    return out


def warm_up() -> None:
    """Load both engines in the background at startup so the first AI call does not pay ~30 s of imports."""
    def _go():
        try:
            st = _load()
            if st.get("analyzer") is not None:
                st["analyzer"].analyze(text="warm up john@example.com", language="en")
        except Exception:  # noqa: BLE001
            logger.exception("AI gateway warm-up failed")
    threading.Thread(target=_go, name="ai-gateway-warmup", daemon=True).start()


def custom_data() -> Dict[str, Any]:
    return _load()["custom"]


def engine_status() -> Dict[str, Optional[str]]:
    st = _load()
    return {"nemo": st.get("nemo"), "presidio": st.get("presidio")}


def find(text: str, entities: List[str]) -> List[Hit]:
    """Every occurrence of the given entity types, overlaps resolved to the highest score."""
    if not text or not entities:
        return []
    st = _load()
    hits: List[Hit] = []
    if st.get("analyzer") is not None:
        threshold = st["raw"]["rails"]["config"]["sensitive_data_detection"]["input"]["score_threshold"]
        for off in range(0, len(text), _CHUNK):
            part = text[off:off + _CHUNK]
            for r in st["analyzer"].analyze(text=part, language="en", entities=entities, score_threshold=threshold):
                hits.append(Hit(r.entity_type, r.start + off, r.end + off, float(r.score)))
    else:
        for ent in entities:
            for rx in st["fallback_re"].get(ent, []):
                hits.extend(Hit(ent, m.start(), m.end(), 0.8) for m in rx.finditer(text))
    return _dedupe([h for h in hits if not _not_a_name(text, h)])


# spaCy's PERSON is always 0.85, so the score threshold cannot drop its misses on a security product's prompts:
# a technical id ("CVE-2021-44228", "KB5034441", "DESKTOP-CE3EFJB" -> <PERSON>) and a capitalised instruction that
# opens a sentence ("Summarise what a WAF does"). Names have no digits; one such word starting a sentence is no name.
_PROMPT_VERBS = frozenset(
    "summarise summarize explain describe list give write draft rewrite translate compare analyse analyze tell show "
    "create generate review check find classify extract convert outline suggest recommend define name answer "
    "provide fix improve simplify shorten expand evaluate rate score identify detect validate verify".split())
_SENTENCE_START = re.compile(r"(?:^|[.!?:;\n]\s*)$")


def _not_a_name(text: str, h: Hit) -> bool:
    if h.entity != "PERSON":
        return False
    word = text[h.start:h.end]
    if any(ch.isdigit() for ch in word):
        return True
    return (word.isalpha() and word.lower() in _PROMPT_VERBS
            and bool(_SENTENCE_START.search(text[max(0, h.start - 3):h.start])))


def _dedupe(hits: List[Hit]) -> List[Hit]:
    kept: List[Hit] = []
    for h in sorted(hits, key=lambda h: (-h.score, h.start)):
        if all(h.end <= k.start or h.start >= k.end for k in kept):
            kept.append(h)
    return sorted(kept, key=lambda h: h.start)


def redact(text: str, hits: List[Hit]) -> str:
    """Replace each hit with ``<ENTITY>`` (Presidio Anonymizer when present)."""
    if not hits:
        return text
    st = _load()
    if st.get("anonymizer") is not None:
        from presidio_anonymizer.entities import OperatorConfig, RecognizerResult
        results = [RecognizerResult(h.entity, h.start, h.end, h.score) for h in hits]
        ops = {h.entity: OperatorConfig("replace", {"new_value": f"<{h.entity}>"}) for h in hits}
        return st["anonymizer"].anonymize(text=text, analyzer_results=results, operators=ops).text
    out, last = [], 0
    for h in hits:
        out.append(text[last:h.start]); out.append(f"<{h.entity}>"); last = h.end
    out.append(text[last:])
    return "".join(out)


def injection(text: str) -> List[str]:
    """Patterns of the NeMo regex input rail that match ``text`` (empty = clean)."""
    if not text:
        return []
    st = _load()
    if st.get("nemo_detect") is not None:
        outcome = _run(st["nemo_detect"](source="input", text=text, config=st["nemo_config"]))
        return list((getattr(outcome, "metadata", None) or {}).get("detections") or [])
    return [rx.pattern for rx in st["injection_re"] if rx.search(text)]


def self_check_prompt(text: str) -> str:
    for p in _load()["prompts"]["prompts"]:
        if p["task"] == "self_check_input":
            return p["content"].replace("{{ user_input }}", text[:6000])
    raise KeyError("self_check_input prompt missing")
