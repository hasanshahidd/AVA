"""The SQLModel names Avacom's code imports, over plain SQLAlchemy (CAIVA does not use SQLModel).

``select``, ``func`` and ``or_`` are SQLAlchemy's own; ``col`` only marks a column for type checkers.
``Session.exec`` (SQLModel's) is added by ``compat.db.RcaSession``.
"""
from sqlalchemy import func, or_, select  # noqa: F401


def col(column):
    return column
