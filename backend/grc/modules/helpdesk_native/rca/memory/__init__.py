# Ported from Avacom (avacom/memory/__init__.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The learning memory: every resolved incident leaves an episode (the cause people confirmed and the
fix that worked), new RCAs and operators get the most similar episodes, and playbooks sum up each
kind of problem."""
