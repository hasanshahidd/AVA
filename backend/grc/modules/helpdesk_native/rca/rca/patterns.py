# Ported from Avacom (avacom/rca/patterns.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Repeated log lines become one pattern with a count (a Drain-style template miner).

Drain (He et al., ICWS 2017) groups lines by their number of tokens and their
first token, then merges a line into the most similar template of its group:
the positions where they differ become a wildcard. Variable parts (numbers,
addresses, ids, times) are masked first, so they never split a pattern.
"""

import re

WILDCARD = "<*>"
DEFAULT_SIMILARITY = 0.5   # share of positions that must match, as in Drain
MAX_TOKENS = 64            # tokens compared per line; the rest of a longer line is one token
_MASKS = (                 # the most specific first
    ("<uuid>", r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
    ("<time>", r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"),
    ("<time>", r"\b\d{1,2}:\d{2}:\d{2}(?:[.,]\d+)?\b"),
    ("<ip>", r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?\b"),
    ("<mac>", r"\b[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}\b"),
    ("<hex>", r"\b0x[0-9a-fA-F]+\b|\b(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{12,}\b"),
    ("<num>", r"(?<![\w.-])[-+]?\d+(?:\.\d+)?(?![\w.-])"),  # not inside a name: db-core-01
)
_MASK = re.compile("|".join(f"(?P<m{i}>{pattern})" for i, (_, pattern) in enumerate(_MASKS)))


def mask(line: str) -> str:
    """The line with its variable parts replaced by <num>, <ip>, <time>, ..."""
    return _MASK.sub(lambda match: _MASKS[int(match.lastgroup[1:])][0], line)


def tokens(line: str) -> list[str]:
    parts = mask(line).split()
    if len(parts) > MAX_TOKENS:
        parts = parts[: MAX_TOKENS - 1] + [" ".join(parts[MAX_TOKENS - 1:])]
    return parts


def _similarity(template: list[str], line: list[str]) -> float:
    """Share of positions where the line has the template's token (a wildcard is no match)."""
    return sum(a == b for a, b in zip(template, line)) / len(template) if template else 1.0


class TemplateMiner:
    """Feed lines with ``add``; each gets the index of its pattern in ``templates``."""

    def __init__(self, similarity: float = DEFAULT_SIMILARITY):
        self.similarity = similarity
        self._templates: list[list[str]] = []
        self._groups: dict[tuple[int, str], list[int]] = {}

    @property
    def templates(self) -> list[str]:
        return [" ".join(template) for template in self._templates]

    @staticmethod
    def _group(parts: list[str]) -> tuple[int, str]:
        first = parts[0] if parts and not any(c.isdigit() for c in parts[0]) and "<" not in parts[0] else WILDCARD
        return len(parts), first

    def match(self, line: str, similarity: float) -> int | None:
        """The pattern a line belongs to, without learning from it: at least ``similarity`` of its
        positions equal the template's, where a wildcard matches anything. None when none does."""
        parts = tokens(line)
        best, best_score = None, -1.0
        for index in self._groups.get(self._group(parts), ()):
            template = self._templates[index]
            score = sum(a in (b, WILDCARD) for a, b in zip(template, parts)) / len(template) if template else 1.0
            if score > best_score:  # the first of equally good templates
                best, best_score = index, score
        return best if best_score >= similarity else None

    def add(self, line: str) -> int:
        parts = tokens(line)
        group = self._groups.setdefault(self._group(parts), [])
        best, best_score = None, -1.0
        for index in group:
            score = _similarity(self._templates[index], parts)
            if score > best_score:
                best, best_score = index, score
        if best is not None and best_score >= self.similarity:
            template = self._templates[best]
            self._templates[best] = [a if a == b else WILDCARD for a, b in zip(template, parts)]
            return best
        self._templates.append(parts)
        group.append(len(self._templates) - 1)
        return len(self._templates) - 1


def mine(lines: list[str], similarity: float = DEFAULT_SIMILARITY) -> tuple[list[str], list[int]]:
    """The patterns, and for each line the index of its pattern."""
    miner = TemplateMiner(similarity)
    assignment = [miner.add(line) for line in lines]
    return miner.templates, assignment
