"""Contract for the provider registry the Administration → Connectors page renders from.

Owner: every category shows at least 9 connectors, all real (no beta), each with vendor API
docs and a strict-mock contract test (tests/contracts/test_contract_<category>_<key>.py).
The old asserts here (an 8-provider allow-list, a Frappe Help Desk engine, a list of
"removed" GRC providers) predate the native Help Desk and the connector expansion.
"""
import pathlib

from grc.modules.connectors.registry import PROVIDER_REGISTRY, list_providers
from grc.modules.connectors.providers.servicenow import META as SN_META

CATEGORIES = {"ticketing", "siem", "edr", "identity", "pentest", "collab", "transcribe",
              "easm_source", "cmdb", "directory"}
MIN_PER_CATEGORY = 9
CONTRACTS = pathlib.Path(__file__).parent / "contracts"


def _visible():
    return [p for p in list_providers() if not p.internal]


def test_every_category_has_at_least_nine_real_connectors():
    counts = {c: 0 for c in CATEGORIES}
    for p in _visible():
        assert p.category in CATEGORIES, f"{p.provider}: unknown category {p.category}"
        counts[p.category] += 1
    assert {c: n for c, n in counts.items() if n < MIN_PER_CATEGORY} == {}


def test_no_connector_is_beta_and_each_is_documented_and_wired():
    for p in _visible():
        assert p.beta is False, p.provider
        assert p.adapter_cls is not None, p.provider
        assert (p.docs_url or "").startswith("https://"), p.provider


def test_every_customer_connector_has_a_contract_test():
    have = {f.stem for f in CONTRACTS.glob("test_contract_*.py")}
    missing = [p.provider for p in _visible() if f"test_contract_{p.category}_{p.provider}" not in have]
    assert missing == []


def test_credential_fields_are_secret_inputs():
    for p in PROVIDER_REGISTRY.values():
        for f in p.fields:
            is_id = f.key.endswith("_id")  # a key / client ID is an identifier, not the secret
            if not is_id and any(w in f.key for w in ("password", "secret", "token", "api_key")) and f.is_credential:
                assert f.kind == "password", f"{p.provider}.{f.key} is a secret shown as {f.kind}"


def test_servicenow_keeps_vuln_ticketing_drops_exception_config():
    keys = {f.key for f in SN_META.fields}
    assert "vuln_table" in keys          # vuln ticketing kept
    assert "exception_table" not in keys  # GRC exception-push config stripped
