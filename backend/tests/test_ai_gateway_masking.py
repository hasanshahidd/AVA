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


def test_hostile_input_masks_in_linear_time_and_is_capped_before_masking():
    import time

    from grc.ai_gateway import masking
    from grc.ai_gateway.customer import content
    mask_secrets("warm up the detector")
    hostile = "a." * 100_000                                   # 200 KB: the old \b URL rule took ~17 s here
    t = time.perf_counter()
    masking._rules(hostile)
    assert time.perf_counter() - t < 1
    t = time.perf_counter()
    raw, cut, _n = content.prepare({"messages": [{"role": "user", "content": hostile}]}, pii=False)
    assert time.perf_counter() - t < 1 and cut and len(raw.encode()) <= content.PAYLOAD_CAP
    assert masking._rules("see postgres://app:Pa55@db.local/x")[0] == f"see postgres://{MASK}:{MASK}@db.local/x"


def test_a_cut_never_leaves_half_a_secret():
    from grc.ai_gateway.customer import content
    assert content._cut_strings("hello sk-12345678901234567890", 15) == "hello " + content._CUT
    assert content._cut_strings("short words here", 11) == "short words" + content._CUT
