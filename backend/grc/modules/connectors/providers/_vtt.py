"""Transcript text helpers shared by the transcription adapters.

`speaker_markdown` turns (speaker, text) pairs into the "**Speaker:** text"
markdown every TranscribeAdapter emits (consecutive lines by the same speaker
are grouped). `parse_vtt` reads WebVTT as produced by Zoom ("Name: text"
payloads), Teams (`<v Name>text</v>` voice tags) and Webex, returning those
pairs.
"""
from __future__ import annotations

import re
from typing import Iterable, List, Optional, Tuple

_VOICE = re.compile(r"<v(?:\.[^ >]*)?\s+([^>]+)>(.*?)(?:</v>|$)", re.S)
_TAG = re.compile(r"</?[^>]+>")
_NAME_PREFIX = re.compile(r"^([^:.!?]{1,60}):\s+(.+)$", re.S)

Pair = Tuple[Optional[str], str]


def speaker_markdown(pairs: Iterable[Pair]) -> str:
    lines: List[str] = []
    current = object()
    for speaker, text in pairs:
        text = (text or "").strip()
        if not text:
            continue
        speaker = (speaker or "Speaker").strip() or "Speaker"
        if speaker != current:
            lines.append(f"\n**{speaker}:**")
            current = speaker
        lines.append(text)
    return "\n".join(lines).strip()


def speakers(pairs: Iterable[Pair]) -> List[str]:
    """Distinct named speakers in order of first appearance."""
    seen: List[str] = []
    for speaker, _ in pairs:
        if speaker and speaker not in seen:
            seen.append(speaker)
    return seen


def parse_vtt(text: str) -> List[Pair]:
    """WebVTT → [(speaker, text)] per cue. Header, NOTE/STYLE blocks, cue ids
    and timings are dropped; a cue with no speaker yields (None, text)."""
    out: List[Pair] = []
    for block in re.split(r"\r?\n\s*\r?\n", (text or "").strip()):
        lines = block.strip().splitlines()
        timing = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if timing is None:
            continue  # WEBVTT header, NOTE, STYLE
        payload = "\n".join(lines[timing + 1:]).strip()
        if not payload:
            continue
        voice = _VOICE.search(payload)
        if voice:
            out.append((voice.group(1).strip(), _TAG.sub("", voice.group(2)).strip()))
            continue
        payload = _TAG.sub("", payload).strip()
        named = _NAME_PREFIX.match(payload)
        out.append((named.group(1).strip(), named.group(2).strip()) if named else (None, payload))
    return out
