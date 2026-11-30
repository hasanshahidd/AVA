"""Version comparison for specification search — real ordering, not string matching.

    vkey("1.1.1k") < vkey("3.0.8")        vkey("3.0") == vkey("3.0.0")
    vkey("3.0.0-beta1") < vkey("3.0.0")   vkey("T76 Ver. 01.25.00") == vkey("1.25")

How a version string is read:
  * a Debian epoch ("1:") is dropped; the dotted number run with the most parts is the version
    ("T76 Ver. 01.25.00" -> 1.25.0); trailing ".0" parts are ignored (3.0 == 3.0.0);
  * letters glued to it are a patch level (1.1.1k > 1.1.1, 8.9p1 > 8.9) unless they spell a
    pre-release (rc / beta / alpha / pre / dev / preview -> sorts BEFORE the release);
  * "-rc1", "~beta2" after a separator are pre-releases too.

Limits (stated in SEARCH.md): a distro revision is ignored ("1.1.1f-1ubuntu2.19" compares as 1.1.1f,
so a back-ported fix is not seen); a string with no digits is not comparable (the condition is
false, never a guess); date-like versions compare as numbers.
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

_PRE = ("alpha", "beta", "rc", "pre", "dev", "preview", "snapshot")
_RUN = re.compile(r"\d+(?:[._]\d+)*")
_GLUED = re.compile(r"([a-z]+)(\d*)")
_SEP_PRE = re.compile(r"[-~.]?(%s)[-.]?(\d*)" % "|".join(_PRE))

VKey = Tuple[Tuple[int, ...], int, str, int]


def vkey(value) -> Optional[VKey]:
    """Sortable key of a version string, or None when it carries no number."""
    t = re.sub(r"^\d+:", "", str(value or "").strip().lower())
    runs = list(_RUN.finditer(t))
    if not runs:
        return None
    m = max(runs, key=lambda r: len(re.split(r"[._]", r.group(0))))   # first run wins a tie
    nums = [int(x[:9]) for x in re.split(r"[._]", m.group(0))]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    rest = t[m.end():]
    pre = _SEP_PRE.match(rest)
    if pre:
        return tuple(nums), -1, pre.group(1), int(pre.group(2) or 0)
    glued = _GLUED.match(rest)
    if glued:
        return tuple(nums), 1, glued.group(1), int(glued.group(2)[:9] or 0)
    return tuple(nums), 0, "", 0


def compare(a, op: str, b) -> bool:
    """`a <op> b` as versions. False when either side is not a version."""
    ka, kb = vkey(a), vkey(b)
    if ka is None or kb is None:
        return False
    return {"eq": ka == kb, "ne": ka != kb, "lt": ka < kb, "lte": ka <= kb, "gt": ka > kb, "gte": ka >= kb}[op]


if __name__ == "__main__":  # pure self-check
    assert vkey("1.1.1k") < vkey("3.0.8") and vkey("3.0") == vkey("3.0.0") and vkey("1.1.1k") > vkey("1.1.1")
    assert vkey("3.0.0-beta1") < vkey("3.0.0") < vkey("3.0.1") and vkey("3.0.0rc2") < vkey("3.0.0")
    assert vkey("T76 Ver. 01.25.00") == vkey("1.25") and vkey("1:1.1.1f-1ubuntu2.19") == vkey("1.1.1f")
    assert vkey("10.0.26200") > vkey("10.0.22631") and vkey("2.55.0.3") > vkey("2.52.0") and vkey("9") < vkey("10")
    assert vkey("unknown") is None and not compare("unknown", "lt", "1.0") and compare("8.9p1", "gt", "8.9")
    print("versions self-check OK")
