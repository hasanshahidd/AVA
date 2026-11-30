"""Avacom's own test, ported unchanged but for imports (avacom tests/memory/test_memory_similarity.py @ e53a30d)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")
"""The memory's similarity: pure Python text, structure, recency and outcome."""

from grc.modules.helpdesk_native.rca.memory import causes, similarity
from grc.modules.helpdesk_native.rca.memory.similarity import Shape, blend, embedding_score, structure_score, terms, text_scores, tokens


def test_tokens_drop_stop_words_and_numbers_and_split_compound_names():
    assert tokens("The locks on db-cbs-11 failed 3 times") == ["lock", "db-cbs-11", "db", "cbs", "fail", "time"]


def test_a_word_every_incident_shares_weighs_almost_nothing():
    query = terms("now summary")
    scores = text_scores(query, [terms("marked same summary"), terms("unrelated summary")])
    assert all(score < 0.05 for score in scores)


def test_the_closest_text_scores_highest():
    query = terms("Core banking temp space exhausted, teller transactions failing on db-cbs-11")
    close, waf, cert = text_scores(query, [terms("Temp tablespace full on core banking db-cbs-12, teller slow"),
                                           terms("Card payments blocked by a WAF rule"),
                                           terms("Internet banking login failed: certificate expired")])
    assert close > 0.2 and close > cert and waf == 0.0


def test_people_linking_the_same_incident_counts_fully():
    score, reasons = structure_score(Shape("now", same_incident_id="past"), Shape("past"))
    assert (score, reasons) == (1.0, ["marked as the same incident"])


def test_shared_services_hosts_and_rule_make_the_structure_score():
    score, reasons = structure_score(Shape("now", ["postgres", "lvm"], ["db-01"], "rule-1"),
                                     Shape("past", ["Postgres"], ["db-01"], "rule-1"))
    assert score == round(0.5 * (2 / 3) + 0.25 + 0.25, 4)
    assert reasons == ["services: postgres", "hosts: db-01", "the same correlation rule"]


def test_a_fix_that_worked_and_a_right_rca_rank_an_equally_similar_episode_higher():
    plain = blend(0.5, None, 0.5, [], False, 10, "none", None)
    worked = blend(0.5, None, 0.5, [], False, 10, "worked", "right")
    wrong = blend(0.5, None, 0.5, [], False, 10, "none", "wrong")
    assert worked.score > plain.score == wrong.score
    assert worked.relevance == plain.relevance  # the outcome orders, it never makes an episode relevant


def test_the_outcome_never_lifts_an_unrelated_episode():
    unrelated = blend(0.0, None, 0.0, [], False, 0, "worked", "right")
    assert unrelated.relevance < similarity.MIN_RELEVANCE


def test_a_recent_episode_ranks_above_an_old_one():
    assert blend(0.5, None, 0.5, [], False, 1, None, None).score > blend(0.5, None, 0.5, [], False, 365, None,
                                                                          None).score


def test_embeddings_blend_with_the_text_only_when_both_sides_have_one():
    assert embedding_score([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert embedding_score([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert embedding_score(None, [1.0]) is None and embedding_score([1.0], [1.0, 0.0]) is None
    assert blend(0.2, 0.8, 0.0, [], False, 0, None, None).text == 0.5


def test_problem_shapes_come_from_the_text_and_are_kebab_case():
    assert causes.shape_of("Teller transactions failing: core banking temp space exhausted") == "disk-full"
    assert causes.shape_of("WAL archive on a read-only NFS mount") == "storage-failure"
    assert causes.shape_of("Card payments blocked by WAF rule 942100") == "waf-false-positive"
    assert causes.shape_of("clock block") == causes.UNCLASSIFIED
    assert all(causes.valid_shape(shape) for shape in causes.SHAPES)
    assert not causes.valid_shape("Disk Full") and not causes.valid_shape("disk_full")
