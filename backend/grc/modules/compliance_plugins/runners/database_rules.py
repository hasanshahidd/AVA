"""Which stored database rules may decide a CIS result. Kept in code, so every install and every later import of the
library gets the same list. It stops new results only; results already stored are not touched."""
from __future__ import annotations

import re
from typing import Optional

PRODUCTS = {"postgresql": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB", "mssql": "SQL Server",
            "oracle-db": "Oracle Database", "mongodb": "MongoDB"}

# Releasing a product = run its rules on a real server, compare them by hand, then add it here.
# PostgreSQL 13-18 share one rule set (run on 16). 10-12 have another, unusable one ("expected: secret_password").
_DATABASE = re.compile(r"postgresql|mysql|sql_server|oracle_database|mongodb", re.I)
_RELEASED = re.compile(r"CIS_PostgreSQL_(13|14|15|16|17|18)_", re.I)

# rule ids of the released benchmarks whose stored query cannot answer the rule
_BY_HAND = {
    "1.3": "the stored query looks at extensions and says nothing about the systemd service",
    "3.1.26": "the stored query does not accept Etc/UTC, which is UTC",
    "4.1": "the stored query finds the normal postgres role on every server, not an interactive login",
    "5.1": "PostgreSQL masks this password, so the stored query gives the same answer on every server",
    "6.10": "the stored query also reports ciphers that the setting switches off (!aNULL, !MD5)",
}
_BY_HAND_18 = {"3.1.20": "PostgreSQL 18 accepts more values for log_connections than the stored query knows"}


def product_label(key: Optional[str]) -> Optional[str]:
    """"mariadb-11.8" -> "MariaDB 11.8"; None when the key is not a database."""
    for prefix, name in PRODUCTS.items():
        if key == prefix or (key or "").startswith(prefix + "-"):
            return f"{name} {key[len(prefix) + 1:]}".strip()
    return None


def not_released(benchmark: Optional[str]) -> bool:
    return bool(_DATABASE.search(benchmark or "")) and not _RELEASED.match(benchmark or "")


def not_checked_reason(plugin) -> Optional[str]:
    """Why this rule must not give a pass or a fail, else None. A person's own answer to a manual rule always counts."""
    if plugin.runner_type == "manual":
        return None
    if not_released(plugin.benchmark):
        return "Not checked: CIS is not released for this database yet."
    if _RELEASED.match(plugin.benchmark or ""):
        why = _BY_HAND.get(plugin.rule_id)
        if not why and "_18_" in plugin.benchmark:
            why = _BY_HAND_18.get(plugin.rule_id)
        if why:
            return f"Check by hand: {why}."
    return None


def no_score_reason(os_normalized: Optional[str], benchmark: Optional[str]) -> Optional[str]:
    """Why a database asset gets no CIS score at all, else None."""
    label = product_label(os_normalized)
    if label and not benchmark:
        return f"There is no CIS benchmark for {label} in the library, so nothing was checked and there is no score."
    if label and not_released(benchmark):
        return (f"CIS checks for {label} are not released yet, so nothing was checked and there is no score. "
                "The asset and its version stay in the inventory.")
    return None
