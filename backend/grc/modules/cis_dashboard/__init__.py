"""CIS Benchmark dashboard (docs/cis-dashboard/PLAN.md).

Three derived tables, rebuilt per asset from the immutable run history (refresh.py), and the read endpoints the
dashboard and the asset Compliance tab use (router.py). Keep this __init__ import-free: grc/models/__init__.py
imports .models from here to register the tables.
"""
