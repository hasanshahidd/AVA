# Ported from Avacom (avacom/memory/embeddings.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Optional embeddings of episodes, from the tenant's own AI service (``grc.modules.helpdesk_native.rca.memory.settings``).

Nothing here is installed or runs by default: the text goes through the same
client factory as the RCA (``grc.modules.helpdesk_native.rca.ai.client``), masked first with the
tenant's masks, to the OpenAI-compatible /embeddings call. Vectors are stored
as JSON on the episode with their model's name; ranking compares only vectors
of the same model. A failure leaves the episode without a vector: the pure
Python similarity still ranks it.
"""

import hashlib
import logging
import threading
from collections import OrderedDict
from uuid import UUID

from grc.modules.helpdesk_native.rca.compat.sql import or_, select

from grc.modules.helpdesk_native.rca.ai import client as ai_client
from grc.modules.helpdesk_native.rca.ai.settings import AIUnavailable
from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session
from grc.modules.helpdesk_native.rca.compat.models import IncidentEpisode
from grc.modules.helpdesk_native.rca.memory import settings as memory_settings
from grc.modules.helpdesk_native.rca.memory.episodes import similarity_text
from grc.modules.helpdesk_native.rca.rca.redaction import Redactor

TIMEOUT_S = 20
MAX_INPUT_CHARS = 4000
BATCH = 32
MAX_CACHED = 256  # embeddings of incidents being compared, held in this process
_cache: OrderedDict = OrderedDict()
_cache_lock = threading.Lock()
logger = logging.getLogger(__name__)


def embed_texts(tenant_id: str, texts: list[str]) -> tuple[str, list[list[float]]] | None:
    """(model, one vector per text), or None when embeddings are off or the service failed."""
    settings = memory_settings.load(tenant_id)
    model = memory_settings.embedding_model(tenant_id, settings)
    if not settings.embeddings or not model or not texts:
        return None
    try:
        connection = ai_client.for_tenant(tenant_id, timeout=TIMEOUT_S, max_retries=0)
    except AIUnavailable:
        return None
    redact = Redactor(extra=connection.masks)
    inputs = [redact.text(text)[:MAX_INPUT_CHARS] or "-" for text in texts]
    try:
        answer = connection.client.embeddings.create(model=model, input=inputs)
        data = sorted(answer.data, key=lambda item: item.index)
        vectors = [[round(float(value), 6) for value in item.embedding] for item in data]
    except Exception as exc:
        logger.warning("the AI service could not embed the memory's texts",
                       extra={"tenant_id": tenant_id, "error": type(exc).__name__})
        return None
    if len(vectors) != len(texts) or any(not vector for vector in vectors):
        return None
    return model, vectors


def query_vector(tenant_id: str, text: str) -> tuple[str, list[float]] | None:
    """The embedding of an incident being compared, cached in this process."""
    settings = memory_settings.load(tenant_id)
    model = memory_settings.embedding_model(tenant_id, settings)
    if not settings.embeddings or not model or not text.strip():
        return None
    key = (tenant_id, model, hashlib.sha256(text.encode()).hexdigest())
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return model, _cache[key]
    answer = embed_texts(tenant_id, [text])
    if answer is None:
        return None
    with _cache_lock:
        _cache[key] = answer[1][0]
        while len(_cache) > MAX_CACHED:
            _cache.popitem(last=False)
    return answer[0], answer[1][0]


def embed_missing(tenant_id: str, episode_ids: list | None = None, limit: int = 200) -> int:
    """Embed the tenant's episodes that have no vector of the current model (or only these); how many."""
    settings = memory_settings.load(tenant_id)
    model = memory_settings.embedding_model(tenant_id, settings)
    if not settings.embeddings or not model:
        return 0
    query = select(IncidentEpisode.id, IncidentEpisode.problem_summary, IncidentEpisode.rca_cause,
                   IncidentEpisode.note).where(
        IncidentEpisode.tenant_id == tenant_id, IncidentEpisode.forgotten_at.is_(None),
        or_(IncidentEpisode.embedding_model.is_(None), IncidentEpisode.embedding_model != model))
    if episode_ids is not None:
        query = query.where(IncidentEpisode.id.in_([UUID(str(i)) for i in episode_ids]))
    with existed_or_new_session() as session:  # read, then let go of the database while the AI answers
        wanted = [(row.id, _text(row)) for row in session.exec(
            query.order_by(IncidentEpisode.updated_at.desc()).limit(limit)).all()]
    done = 0
    for start in range(0, len(wanted), BATCH):
        batch = wanted[start:start + BATCH]
        answer = embed_texts(tenant_id, [text for _, text in batch])
        if answer is None:
            break
        with existed_or_new_session() as session:
            for (episode_id, text), vector in zip(batch, answer[1]):
                episode = session.get(IncidentEpisode, episode_id)
                if episode is None or episode.forgotten_at or similarity_text(episode) != text:
                    continue  # forgotten or rebuilt meanwhile: its next follow-up embeds the new text
                episode.embedding, episode.embedding_model = vector, answer[0]
                session.add(episode)
                done += 1
            session.commit()
    return done


def _text(row) -> str:
    return similarity_text(IncidentEpisode(problem_summary=row.problem_summary or "", rca_cause=row.rca_cause,
                                           note=row.note))


def embed_episode(tenant_id: str, episode_id) -> bool:
    return embed_missing(tenant_id, [episode_id]) == 1
