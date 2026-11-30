"""Shared steps for the EASM passive-source contract tests (test_contract_easm_source_*.py).

The connector adapter only health-checks the key; the real pull is the asset-discovery
collector (external_collect.KEYED_SOURCES). So each contract runs the REAL adapter and
the REAL collector fetcher, through the guarded transport, against the strict vendor mock.
crt.sh (the keyless baseline, plain requests) is stubbed so nothing leaves the machine.
"""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")

import pytest

from grc.modules.asset_discovery.services import external_collect as ec
from grc.modules.connectors.registry import PROVIDER_REGISTRY

DOMAIN = "bank.com"


def adapter(key, creds):
    return PROVIDER_REGISTRY[key].adapter_cls(console_url=None, credentials=creds, config={})


def collect(monkeypatch, key, creds):
    """collect_domain with only this keyed source (crt.sh stubbed empty) -> {fqdn: observation}."""
    monkeypatch.setattr(ec, "fetch_crtsh", lambda domain, **kw: [])
    return {o["fqdn"]: o for o in ec.collect_domain(DOMAIN, resolve=False, sources={key: creds})}


def assert_test_connection(key, good, bad, secret):
    res = adapter(key, good).test_connection()
    assert res.success, res.message
    rejected = adapter(key, bad).test_connection()
    assert not rejected.success
    assert secret not in rejected.message and bad_value(bad) not in rejected.message
    return rejected


def bad_value(creds):
    return next(v for v in creds.values() if v)


def assert_server_error(key, creds, secret, status="500"):
    with pytest.raises(RuntimeError) as exc:
        ec.KEYED_SOURCES[key](DOMAIN, creds, 10)
    assert status in str(exc.value) and secret not in str(exc.value)
