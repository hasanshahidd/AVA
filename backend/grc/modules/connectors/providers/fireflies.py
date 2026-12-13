"""Fireflies.ai adapter — meeting transcription pickup.

Fetches recently transcribed meetings via the Fireflies GraphQL API at
`https://api.fireflies.ai/graphql` (`transcripts(limit, skip, fromDate)`, at most
50 per page, `skip` pages back). Each transcript becomes a committee meeting with
draft minutes downstream (`sync_runner._persist_transcripts`).

Auth: simple `Authorization: Bearer <api_key>` — Fireflies issues
long-lived personal API keys, no OAuth dance needed.

API docs: https://docs.fireflies.ai/graphql-api/intro
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..base import ConnectionTestResult, MeetingTranscript, TranscribeAdapter
from ..registry import ProviderField, ProviderMeta
from ._saas_http import check, committee_field, http, iso, probe

logger = logging.getLogger(__name__)


FIREFLIES_ENDPOINT = "https://api.fireflies.ai/graphql"


_BASE_FIELDS = """
    id
    title
    date
    duration
    participants
    summary {
      overview
      action_items
      keywords
      bullet_gist%s
    }
    sentences {
      speaker_name
      text
      start_time
    }%s"""
# The rest of the documented Transcript metadata (docs.fireflies.ai/schema/transcript). Never asked for:
# organizer / host e-mails, attendee and user records, shared_with, media URLs (people and signed links).
_META_FIELDS = """
    dateString
    privacy
    transcript_url
    meeting_link
    calendar_id
    cal_id
    calendar_type
    is_live
    speakers { id }
    channels { id title is_private }
    meeting_info { fred_joined silent_meeting summary_status }
    analytics {
      sentiments { negative_pct neutral_pct positive_pct }
      categories { questions date_times metrics tasks }
      speakers { speaker_id duration word_count longest_monologue monologues_count filler_words questions
                 duration_pct words_per_minute }
    }"""
_QUERY = """
query Transcripts($limit: Int, $skip: Int, $fromDate: DateTime) {
  transcripts(limit: $limit, skip: $skip, fromDate: $fromDate) {%s
  }
}
"""
_LIST_QUERY = _QUERY % (_BASE_FIELDS % ("", ""))
_FULL_QUERY = _QUERY % (_BASE_FIELDS % ("\n      meeting_type", _META_FIELDS))
_TEXT = ("sentences", "participants", "summary", "meeting_link")  # minutes, attendee e-mails, the join link (passcode)

LABEL = "Fireflies"
_PAGE = 50  # Fireflies caps `transcripts(limit:)` at 50; `skip` walks older pages
_AUTH_CODES = {"auth_failed", "unauthenticated", "forbidden", "invalid_api_key"}


class FirefliesAdapter(TranscribeAdapter):
    provider = "fireflies"

    def _graphql(self, query: str, variables: Optional[Dict[str, Any]] = None, *, timeout: int = 60) -> Dict[str, Any]:
        key = self.credentials.get("api_key")
        if not key:
            raise RuntimeError(f"{LABEL}: API key is missing")
        payload: Dict[str, Any] = {"query": query}
        if variables:
            payload["variables"] = variables
        resp = http("POST", FIREFLIES_ENDPOINT, label=LABEL, verify=self.verify_ssl, timeout=timeout, json=payload,
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        body = check(resp, LABEL, "GraphQL query", ok=(200,)).json() or {}
        errors = body.get("errors") or []
        if errors:
            first = errors[0] if isinstance(errors[0], dict) else {}
            code = str(first.get("code") or (first.get("extensions") or {}).get("code") or "").lower()
            if code in _AUTH_CODES:
                raise RuntimeError(f"{LABEL}: authentication rejected ({code}) — check the API key")
            raise RuntimeError(f"{LABEL} GraphQL error: {code or 'query failed'}")  # message may quote the query; code only
        return body.get("data") or {}

    def test_connection(self) -> ConnectionTestResult:
        def go():
            user = self._graphql("{ user { user_id email } }", timeout=20).get("user") or {}
            return {"user_email": user.get("email")}
        return probe(LABEL, go, "Authenticated to Fireflies.ai.")

    def fetch_transcripts(
        self,
        *,
        since: Optional[datetime] = None,
        limit: int = 50,
    ) -> List[MeetingTranscript]:
        variables: Dict[str, Any] = {"limit": min(limit, _PAGE), "skip": 0}
        if since:
            variables["fromDate"] = iso(since)
        out: List[MeetingTranscript] = []
        self.read_notes: Dict[str, str] = {}
        query = _FULL_QUERY
        while len(out) < limit:
            try:
                items = self._graphql(query, variables).get("transcripts") or []
            except RuntimeError as exc:
                if query is _LIST_QUERY or "authentication rejected" in str(exc):
                    raise
                # a field the workspace's plan does not serve: the transcripts themselves still come in
                self.read_notes["transcript metadata"] = f"not read: {str(exc)[:200]}"
                query = _LIST_QUERY
                continue
            out.extend(_transcript(t) for t in items[: limit - len(out)])
            if len(items) < variables["limit"]:
                break
            variables = {**variables, "skip": variables["skip"] + len(items)}
        return out


def _transcript(t: Dict[str, Any]) -> MeetingTranscript:
    try:
        started = _parse_dt(t.get("date"))
    except Exception:
        started = datetime.now(timezone.utc)
    duration = t.get("duration")  # minutes
    ended = started + _duration_to_delta(duration) if duration else None
    summary_obj = t.get("summary") or {}
    return MeetingTranscript(
        source_id=t.get("id") or "",
        title=t.get("title") or "(untitled meeting)",
        started_at=started,
        ended_at=ended,
        duration_minutes=round(duration) if isinstance(duration, (int, float)) else None,
        attendees=list(t.get("participants") or []),
        transcript_markdown=_sentences_to_markdown(t.get("sentences") or []),
        summary=summary_obj.get("overview") or _text(summary_obj.get("bullet_gist")),
        action_items=_action_items(summary_obj.get("action_items")),
        raw={**{k: v for k, v in t.items() if k not in _TEXT},
             "summary": {k: summary_obj.get(k) for k in ("keywords", "meeting_type") if summary_obj.get(k)},
             "speaker_count": len(t.get("speakers") or []) or len({s.get("speaker_name") for s in t.get("sentences") or []
                                                                  if s.get("speaker_name")})},
    )


def _text(value: Any) -> Optional[str]:
    if isinstance(value, list):
        return "\n".join(str(v) for v in value) or None
    return value or None


def _action_items(value: Any) -> List[str]:
    """Fireflies returns action_items as ONE newline-separated String, grouped under
    "**Owner**" heading lines; each item becomes "Owner: item" (a list is tolerated too)."""
    lines = value if isinstance(value, list) else str(value or "").splitlines()
    out: List[str] = []
    owner = None
    for line in (str(l).strip() for l in lines):
        if line.startswith("**") and line.endswith("**") and len(line) > 4:
            owner = line.strip("* ").strip()
        elif line.lstrip("-*• ").strip():
            item = line.lstrip("-*• ").strip()
            out.append(f"{owner}: {item}" if owner else item)
    return out


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e12 else value, tz=timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _duration_to_delta(value: Any):
    from datetime import timedelta
    try:
        return timedelta(minutes=float(value))
    except Exception:
        return timedelta()


def _sentences_to_markdown(sentences: List[Dict[str, Any]]) -> str:
    if not sentences:
        return ""
    lines = []
    current_speaker = None
    for s in sentences:
        speaker = s.get("speaker_name") or "Speaker"
        text = (s.get("text") or "").strip()
        if not text:
            continue
        if speaker != current_speaker:
            lines.append(f"\n**{speaker}:**")
            current_speaker = speaker
        lines.append(text)
    return "\n".join(lines).strip()


META = ProviderMeta(
    provider="fireflies",
    label="Fireflies.ai",
    category="transcribe",
    description="Pull meeting transcripts from Fireflies.ai. Auto-creates committee meeting minutes with action items extracted.",
    auth_method="api_key",
    fields=[
        ProviderField(key="api_key", label="API key",
                      kind="password", required=True,
                      help_text="Fireflies personal or workspace API key."),
        committee_field(),
    ],
    adapter_cls=FirefliesAdapter,
    docs_url="https://docs.fireflies.ai/graphql-api/intro",
)
