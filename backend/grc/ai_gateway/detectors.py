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
from typing import Any, Dict, List, Optional, Tuple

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
            # Presidio's generic phone finder takes any long digit run (order and tracking numbers); our own phone
            # patterns (rails/config.yml) need a phone-only signal, the same on both paths.
            analyzer.registry.remove_recognizer("PhoneRecognizer")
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


# How a masked value reads (<CNIC>, <IBAN>); other entities keep their own name (<CREDIT_CARD>, <EMAIL_ADDRESS>).
LABELS = {"PK_CNIC": "CNIC", "IBAN_CODE": "IBAN", "PK_NTN": "NTN", "PK_PASSPORT": "PASSPORT"}


_READABLE = {**LABELS, "CREDIT_CARD": "card number", "EMAIL_ADDRESS": "e-mail address", "PHONE_NUMBER": "phone number",
             "US_SSN": "US SSN", "PERSON": "name", "PK_PASSPORT": "passport number"}


def label(entity: str) -> str:
    return LABELS.get(entity, entity)


def readable(entity: str) -> str:
    """The entity in plain words, for rule-hit texts ("CNIC", "IBAN", "card number")."""
    return _READABLE.get(entity, entity)


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        total += (n * 2 - 9 if n > 4 else n * 2) if i % 2 else n
    return total % 10 == 0


def iban_ok(value: str) -> bool:
    """ISO 13616 check: 15-34 characters, country letters, then mod 97 of the rearranged number is 1."""
    v = re.sub(r"\s", "", value).upper()
    if not (15 <= len(v) <= 34 and v[:2].isalpha() and v[2:4].isdigit() and v.isalnum()):
        return False
    return int("".join(str(int(ch, 36)) for ch in v[4:] + v[:4])) % 97 == 1


# The fallback's own patterns (Presidio brings its own CREDIT_CARD and IBAN_CODE recognizers, both checksum-validated).
# A card is 13-19 digits in groups of 1-4 split by one space or dash; the match never takes a trailing separator.
_IBAN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![A-Za-z0-9])")
_CARD_RE = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")
_VALID = {"CREDIT_CARD": lambda t: luhn_ok(re.sub(r"\D", "", t)), "IBAN_CODE": iban_ok}


def _fallback_patterns(recognizers: List[dict]) -> Dict[str, List[Tuple[re.Pattern, float]]]:
    """{entity: [(pattern, score)]}: the config's recognizers with their own scores, so overlaps resolve as in
    Presidio (a CNIC, 0.85-1.0, beats the card rule's 0.8 on the same digits)."""
    out: Dict[str, List[Tuple[re.Pattern, float]]] = {
        "EMAIL_ADDRESS": [(re.compile(r"\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b"), 0.8)],
        "CREDIT_CARD": [(_CARD_RE, 0.8)],
        "IBAN_CODE": [(_IBAN_RE, 1.0)],
        "IP_ADDRESS": [(re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"), 0.8)],
    }
    for rec in recognizers:
        out.setdefault(rec["supported_entity"], []).extend((re.compile(p["regex"]), float(p.get("score", 0.8)))
                                                           for p in rec["patterns"])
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
        if "IBAN_CODE" in entities:   # Presidio's IBAN recognizer misses Pakistani IBANs (PK36SCBL...)
            hits.extend(Hit("IBAN_CODE", m.start(), m.end(), 1.0) for m in _IBAN_RE.finditer(text) if iban_ok(m.group()))
    else:
        for ent in entities:
            ok = _VALID.get(ent, bool)
            for rx, score in st["fallback_re"].get(ent, []):
                hits.extend(Hit(ent, m.start(), m.end(), score) for m in rx.finditer(text) if ok(m.group()))
    if "PERSON" in entities:   # Pakistani names spaCy misses (Roman Urdu word list, Urdu script), on both paths
        from . import pk_names
        hits.extend(Hit("PERSON", s, e, score) for s, e, score in pk_names.find(text))
    return _dedupe([h for h in hits if not _not_a_name(text, h) and not _bare_number_noise(text, h)
                    and not _lacks_context(text, h)])


# An NTN (1234567-8) or a passport number (AB1234567) has no checksum anyone publishes and the same shape as many
# ordinary IDs (ticket numbers, KB5034441): each counts only with its own word within 40 characters either side.
_CONTEXT_WORDS = {
    "PK_NTN": re.compile(r"\b(?:ntn|national\s+tax|tax\s*(?:payer|number|no|id|registration)|fbr|strn)\b|ٹیکس|این\s*ٹی\s*این",
                         re.IGNORECASE),
    "PK_PASSPORT": re.compile(r"passport|پاسپورٹ", re.IGNORECASE),
}
_CONTEXT_WINDOW = 40


def _lacks_context(text: str, h: Hit) -> bool:
    words = _CONTEXT_WORDS.get(h.entity)
    if words is None:
        return False
    near = text[max(0, h.start - _CONTEXT_WINDOW):h.start] + " " + text[h.end:h.end + _CONTEXT_WINDOW]
    return not words.search(near)


# A bare 13-digit number is far more often a millisecond time stamp (1734012345678) than a CNIC or a card: an undashed
# CNIC counts only with an identity-card word within 30 characters, and a bare 13-digit "card" in the epoch-ms range of
# 2001-2100 is dropped. A dashed CNIC (35202-1234567-1) always counts.
_ID_WORDS = re.compile(r"\b(?:c?nic|id[\s-]?card|identity\s+card|national\s+id)\b|شناختی", re.IGNORECASE)
_ID_WINDOW = 30
_EPOCH_MS = (1_000_000_000_000, 4_102_444_800_000)   # 2001-09-09 .. 2100-01-01 in milliseconds


def _bare_number_noise(text: str, h: Hit) -> bool:
    value = text[h.start:h.end]
    if not (value.isdigit() and len(value) == 13):
        return False
    if h.entity == "PK_CNIC":
        near = text[max(0, h.start - _ID_WINDOW):h.start] + " " + text[h.end:h.end + _ID_WINDOW]
        return not _ID_WORDS.search(near)
    return h.entity == "CREDIT_CARD" and _EPOCH_MS[0] <= int(value) <= _EPOCH_MS[1]


# spaCy's PERSON is always 0.85, so the score threshold cannot drop its misses on a security product's prompts:
# a technical id ("CVE-2021-44228", "KB5034441", "DESKTOP-CE3EFJB" -> <PERSON>) and a capitalised instruction that
# opens a sentence ("Summarise what a WAF does"). Names have no digits; one such word starting a sentence is no name.
_PROMPT_VERBS = frozenset(
    "summarise summarize explain describe list give write draft rewrite translate compare analyse analyze tell show "
    "create generate review check find classify extract convert outline suggest recommend define name answer "
    "provide fix improve simplify shorten expand evaluate rate score identify detect validate verify".split())
_SENTENCE_START = re.compile(r"(?:^|[.!?:;\n]\s*)$")
# A religious figure is not a customer's personal data ("Prophet Muhammad", "Saint Thomas").
_RELIGIOUS_TITLE = re.compile(r"(?i)^(?:prophet|holy|saint|st\.?|pope|lord)\s")


def _not_a_name(text: str, h: Hit) -> bool:
    if h.entity != "PERSON":
        return False
    word = text[h.start:h.end]
    if any(ch.isdigit() for ch in word) or _RELIGIOUS_TITLE.match(word):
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
        ops = {h.entity: OperatorConfig("replace", {"new_value": f"<{label(h.entity)}>"}) for h in hits}
        return st["anonymizer"].anonymize(text=text, analyzer_results=results, operators=ops).text
    out, last = [], 0
    for h in hits:
        out.append(text[last:h.start]); out.append(f"<{label(h.entity)}>"); last = h.end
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
