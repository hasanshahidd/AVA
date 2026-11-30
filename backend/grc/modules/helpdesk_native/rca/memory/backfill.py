# Ported from Avacom (avacom/memory/backfill.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""Build the episodes of incidents resolved before the learning memory existed.

    python -m grc.modules.helpdesk_native.rca.memory.backfill [--tenant ID] [--rebuild] [--embed] [--playbooks]

Idempotent: an incident that has an episode is left as it is unless --rebuild
(which keeps what people recorded); a forgotten episode is never rebuilt.
--embed embeds the episodes without a vector when the tenant has embeddings on.
--playbooks drafts the playbooks of every group with enough episodes (AI calls,
within AVACOM_MEMORY_PLAYBOOKS_PER_HOUR). It uses the server's database settings,
like the API.
"""

import argparse
import json
import sys

from grc.modules.helpdesk_native.rca.compat.sql import select


def _tenants(tenant_id: str | None) -> list[str]:
    from grc.modules.helpdesk_native.rca.compat.db import existed_or_new_session
    from grc.modules.helpdesk_native.rca.compat.models import IncidentEpisode

    if tenant_id:
        return [tenant_id]
    with existed_or_new_session() as session:
        return sorted(set(session.exec(select(IncidentEpisode.tenant_id)).all()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m grc.modules.helpdesk_native.rca.memory.backfill", description=__doc__.split("\n\n")[0])
    parser.add_argument("--tenant", help="only this tenant (default: every tenant)")
    parser.add_argument("--rebuild", action="store_true", help="also rebuild the episodes that exist")
    parser.add_argument("--embed", action="store_true", help="embed episodes without a vector (if turned on)")
    parser.add_argument("--playbooks", action="store_true", help="draft the playbooks of every group")
    arguments = parser.parse_args(argv)

    from grc.modules.helpdesk_native.rca.memory import embeddings, episodes, playbooks

    result = {"episodes": episodes.backfill(arguments.tenant, rebuild=arguments.rebuild)}
    for tenant_id in _tenants(arguments.tenant):
        if arguments.embed:
            result.setdefault("embedded", {})[tenant_id] = embeddings.embed_missing(tenant_id)
        if arguments.playbooks:
            drafted = [playbooks.refresh(tenant_id, group["kind"], group["key"])
                       for group in playbooks.groups(tenant_id) if group["episodes"] >= playbooks.MIN_EPISODES]
            result.setdefault("playbooks", {})[tenant_id] = sum(1 for row in drafted if row is not None)
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
