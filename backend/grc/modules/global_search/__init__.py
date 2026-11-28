"""Global search (Ctrl+K palette), cross-module relations and the Explore query engine.

  versions.py     real version comparison (pure)
  schema.py       THE whitelist: entities, fields, operators, relations, sorts (pure)
  qparse.py       qualifier text <-> validated query tree (pure)
  permissions.py  what the caller may view
  data.py         tenant-scoped loaders + the relation edges (the only place that touches the DB)
  engine.py       evaluate a tree: rows, total, facets, groups, pivots, relation counts
  router.py       GET /search/global, POST /search/explore, GET /search/schema

Guide: docs/interactive/SEARCH.md
"""
