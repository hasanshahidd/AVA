"""Avacom's own test, ported unchanged but for imports (avacom tests/rca/test_patterns.py @ e53a30d)."""
import os

os.environ.setdefault("SESSION_SECRET", "test-hd-rca")
"""Repeated log lines collapse into patterns; different lines stay apart."""

from grc.modules.helpdesk_native.rca.rca.patterns import WILDCARD, TemplateMiner, mask, mine, tokens


def test_variable_parts_are_masked():
    line = ("2026-10-13T08:10:01.123Z conn 7f3a9c2e-1b2d-4c5e-8f90-123456789abc from 10.20.4.10:5432 "
            "pool (200/200) took 4000 ms at 08:10:01 seg 000000010000A2F1 mac 00:1a:2b:3c:4d:5e")
    assert mask(line) == ("<time> conn <uuid> from <ip> pool (<num>/<num>) took <num> ms at <time> "
                          "seg <hex> mac <mac>")


def test_words_with_digits_are_kept():
    assert mask("lvextend -L +500G /dev/vg_pgdata on db-core-01 via pts/0") == \
        "lvextend -L +500G /dev/vg_pgdata on db-core-01 via pts/<num>"


def test_repeats_that_differ_in_a_value_are_one_pattern():
    lines = [f"An account failed to log on: teller{n:02d} from BR12-WS07 (10.40.12.7)" for n in range(1, 6)]
    templates, assignment = mine(lines)
    assert assignment == [0, 0, 0, 0, 0]
    assert templates == [f"An account failed to log on: {WILDCARD} from BR12-WS07 (<ip>)"]


def test_different_messages_stay_apart():
    lines = ["connection pool exhausted (200/200) for datasource ledger",
             "posting batch 88231 timed out after 4000 ms waiting for db-core-01",
             "connection pool exhausted (200/200) for datasource ledger",
             "posting batch 88232 timed out after 4000 ms waiting for db-core-01"]
    templates, assignment = mine(lines)
    assert assignment == [0, 1, 0, 1]
    assert templates[1] == "posting batch <num> timed out after <num> ms waiting for db-core-01"


def test_lines_of_different_length_or_first_word_never_merge():
    templates, assignment = mine(["disk full", "disk full on /var", "fan failed"])
    assert assignment == [0, 1, 2] and len(templates) == 3


def test_a_line_joins_the_most_similar_pattern():
    lines = ["job backup finished ok after 41 s on vault",
             "job backup failed: quota exceeded on vault now",
             "job backup failed: quota exceeded on tape now"]
    templates, assignment = mine(lines)
    assert assignment == [0, 1, 1]
    assert templates[1] == f"job backup failed: quota exceeded on {WILDCARD} now"


def test_long_lines_fold_their_tail():
    words = tokens(" ".join(f"w{i}x" for i in range(100)))
    assert len(words) == 64 and words[-1].startswith("w63x w64x")


def test_empty_lines_are_one_pattern():
    templates, assignment = mine(["", "  "])
    assert assignment == [0, 0] and templates == [""]


def test_a_line_can_be_matched_without_changing_the_patterns():
    miner = TemplateMiner()
    for line in ("Mount /mnt/wal-archive changed to read-only by NFS client",
                 "An account failed to log on: teller01 from BR12-WS07",
                 "An account failed to log on: teller02 from BR12-WS07"):
        miner.add(line)
    before = miner.templates
    assert miner.match("An account failed to log on: teller77 from BR12-WS07", 0.8) == 1   # the wildcard
    assert miner.match("Mount /mnt/backup changed to read-write by NFS client", 0.8) is None  # 6 of 8 alike
    assert miner.match("Mount /mnt/backup changed to read-write by NFS client", 0.5) == 0
    assert miner.match("fan failed", 0.1) is None and miner.templates == before
