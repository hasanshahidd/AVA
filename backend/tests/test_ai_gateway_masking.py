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


# ─── personal data: CNIC, IBAN, card (made-up numbers) ───────────────────────

@pytest.mark.parametrize("text, masked", [
    ("CNIC 35202-1234567-1 ok", "CNIC <CNIC> ok"),
    ("CNIC: 3520212345671 ok", "CNIC: <CNIC> ok"),
    ("my national ID is 6110112345671.", "my national ID is <CNIC>."),
    ("3520212345671 is my ID card number", "<CNIC> is my ID card number"),
    ("IBAN PK36SCBL0000001123456702 ok", "IBAN <IBAN> ok"),
    ("IBAN PK36 SCBL 0000 0011 2345 6702 ok", "IBAN <IBAN> ok"),
    ("to DE89370400440532013000 and GB82 WEST 1234 5698 7654 32.", "to <IBAN> and <IBAN>."),
    ("card 4111 1111 1111 1111 then", "card <CREDIT_CARD> then"),
    ("card 4111-1111-1111-1111, ok", "card <CREDIT_CARD>, ok"),
])
def test_cnic_iban_and_card_are_masked_with_their_own_label(text, masked):
    from grc.ai_gateway import detectors, rails
    assert detectors.redact(text, detectors.find(text, rails.PII_INPUT)) == masked


@pytest.mark.parametrize("text", [
    "IBAN PK00SCBL0000001123456702 fails its check digits",
    "order 4111 1111 1111 1112 fails Luhn",
    "ticket ABCD12345678901234 is no IBAN",
    "build 8520212345672 starts with 8 (no province) and fails Luhn",
    # millisecond time stamps: no identity-card word near them, so no CNIC; 1734012345677 also passes Luhn
    '{"ts": 1734012345678, "created": 1734012345677}',
    "at 3520212345671 ms the job ended",
    "id 13520212345671 and 0x3520212345671 and 3520212345671-ab12-cd34 are longer runs",
])
def test_numbers_that_fail_their_check_are_left_alone(text):
    from grc.ai_gateway import detectors, rails
    hits = detectors.find(text, ["IBAN_CODE", "CREDIT_CARD", "PK_CNIC"])
    assert hits == [], [(h.entity, text[h.start:h.end]) for h in hits]


def test_hit_summary_and_readable_names_use_the_labels():
    from grc.ai_gateway import detectors, rails
    text = "CNIC 35202-1234567-1, IBAN PK36SCBL0000001123456702"
    assert rails._summary(detectors.find(text, rails.PII_INPUT)) == ("CNIC x1, IBAN x1", 2)
    assert [detectors.readable(e) for e in ("PK_CNIC", "IBAN_CODE", "CREDIT_CARD")] == ["CNIC", "IBAN", "card number"]
    assert detectors.iban_ok("pk36 scbl 0000 0011 2345 6702") and not detectors.iban_ok("PK36SCBL00000011234567")
