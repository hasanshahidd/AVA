"""grc.ai_gateway.masking.mask_secrets: the shared CAIVA secret rules plus the gateway secret detector."""
import pytest

from grc.ai_gateway.masking import MASK, mask_secrets


@pytest.mark.parametrize("text, gone, kept", [
    ("db password=Hunter2! and user=bob", "Hunter2!", "user=bob"),
    ("API_KEY = 'abc123xyz'", "abc123xyz", "API_KEY"),
    ("set api-key=zz9 then", "zz9", "set "),
    ('{"client_secret": "s3cr3t-val", "name": "ok"}', "s3cr3t-val", '"name": "ok"'),
    ('{"Access Key": 12345, "x": 1}', "12345", '"x": 1'),
    ("session_cookie=abcdef; path=/", "abcdef", "path=/"),
    ("Connection-String=Server=db;Pwd=x", "Server=db", "Connection-String="),
    ("Authorization: Bearer eyJhbGciOi.payload.sig", "eyJhbGciOi", "Authorization: Bearer"),
    ("go to https://alice:pa55w0rd@git.bank.local/repo", "pa55w0rd", "git.bank.local/repo"),
    ("blob " + "A1b2C3d4E5" * 5 + " end", "A1b2C3d4E5" * 5, "blob "),
])
def test_rules_mask_the_value_and_keep_the_rest(text, gone, kept):
    masked, n = mask_secrets(text)
    assert gone not in masked and kept in masked and MASK in masked and n >= 1


def test_pem_private_key_block_is_masked():
    pem = "key:\n-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\nabc\n-----END RSA PRIVATE KEY-----\ndone"
    masked, n = mask_secrets(pem)
    assert "MIIEowIBAAKCAQEA" not in masked and masked.startswith("key:") and masked.endswith("done") and n >= 1


def test_detector_secrets_are_masked_too():
    masked, n = mask_secrets("use AKIAIOSFODNN7EXAMPLE for the bucket")
    assert "AKIAIOSFODNN7EXAMPLE" not in masked and n >= 1


def test_plain_text_is_untouched():
    text = "What is the capital of France? Short words, a URL https://example.com/a/b and an author line."
    assert mask_secrets(text) == (text, 0)
    assert mask_secrets("") == ("", 0)
