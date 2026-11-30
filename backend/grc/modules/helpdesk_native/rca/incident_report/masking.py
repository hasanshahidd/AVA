# Ported from Avacom (avacom/incident_report/masking.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Masking for everything a report holds, sends or prints: ``grc.modules.helpdesk_native.rca.rca.redaction`` on text made safe first.

Before the redactor reads it, text is normalised (NFKC), invisible characters and lone surrogates are dropped
and every space-like character becomes a plain space, so a card number written with no-break spaces, soft
hyphens or zero-width joiners is still seen. A card number or IBAN split over lines is caught on a copy with
its whitespace collapsed: when that copy shows more of them, the collapsed copy is what is kept, its line
breaks given up so the number never is.
"""

import re
import unicodedata

from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

_INVISIBLE = re.compile(r"[­͏؜ᅟᅠ឴឵᠋-᠎​-‏‪-‮"
                        r"⁠-⁯ㅤ︀-️﻿ﾠ\ud800-\udfff]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_SPACES = re.compile(r"[^\S\n]")  # any whitespace but a line break
_NUMBERS = ("card number", "iban")


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text.replace("\r\n", "\n").replace("\r", "\n")))
    return _SPACES.sub(" ", _CONTROL.sub("", text))


class Masker:
    """Masks text as the report needs it; ``summary`` says what it masked. ``emails=False`` leaves email
    addresses (a contact's), ``extra`` adds a tenant's optional masks (Settings → AI)."""

    def __init__(self, emails: bool = True, extra: tuple[str, ...] = ()):
        self.skip = () if emails else ("email",)
        self.extra = tuple(extra)
        self.redactor = Redactor(skip=self.skip, extra=self.extra)

    def text(self, value: str) -> str:
        text = normalise(value)
        probe = Redactor(skip=self.skip, extra=self.extra)
        probe.text(text)
        collapsed = " ".join(text.split())
        if collapsed != text:
            split = Redactor(skip=self.skip, extra=self.extra)
            split.text(collapsed)
            if sum(split.counts[n] for n in _NUMBERS) > sum(probe.counts[n] for n in _NUMBERS):
                text = collapsed  # a number ran over a line break: its layout goes, the number is masked
        return self.redactor.text(text)

    def summary(self) -> dict[str, int]:
        return self.redactor.summary()
