# Ported from Avacom (avacom/memory/causes.py @ e53a30d). Copyright (c) 2026 Avacom. All rights reserved.
"""The closed lists an operator picks from when an incident is resolved, and the kinds of problem.

A cause category says where the fault was; a problem shape says what kind of
problem it was (disk-full, certificate-expiry), so that two incidents on
different systems can still teach each other. The shape is worked out from the
incident's text (``shape_of``) unless someone chose it.
"""

import re

CAUSES = {
    "storage": "Storage: an array, volume, LUN or share failed, slowed down or filled up",
    "network": "Network: a link, firewall, load balancer, DNS or routing problem",
    "database": "Database: locks, overload, replication or a database failure",
    "application-release": "Application release: a newly deployed version brought a defect",
    "configuration-change": "Configuration change: a setting, rule or parameter that was changed",
    "capacity": "Capacity: legitimate demand above what was sized (CPU, memory, connections, queues)",
    "certificate-expiry": "Certificate or credential expiry: a certificate, key or password that ran out",
    "hardware": "Hardware or platform: a host, hypervisor, power or data-centre failure",
    "third-party": "Third party: a provider, card network, payment scheme or external service",
    "security": "Security: an attack, a blocking WAF rule, or access that was refused",
    "no-fault": "No fault: a false alarm or a one-off blip",
    "unknown": "Unknown: the cause was not found",
}
VERDICTS = {"right": "The RCA was right", "partly": "The RCA was partly right", "wrong": "The RCA was wrong"}
RESOLVED_BY = {"fix": "A fix AVACOM prepared and ran", "manual": "Something people did by hand",
               "self": "It recovered by itself"}

# kinds of problem, with the words that point at each (each starts a word: "lock" is not in "block");
# the kind with the most matching words wins, the first listed on a tie
SHAPES: dict[str, tuple[str, ...]] = {
    "disk-full": ("disk full", "no space", "space exhausted", "tablespace", "temp space", "filesystem full",
                  "volume full", "out of space", "quota exceeded", "inode"),
    "storage-failure": ("read-only", "read only", "lun", r"san\b", "nfs", "storage array", "controller failover",
                        "multipath", "i/o error", "io error", "mount", "remount"),
    "memory-exhaustion": ("out of memory", "outofmemory", r"oom\b", "heap", "garbage collection", "gc pause",
                          "memory leak", "memory exhausted"),
    "cpu-saturation": ("cpu saturat", "cpu at 100", "high cpu", "cpu usage", "load average", "run queue"),
    "lock-contention": ("lock", "deadlock", "blocked session", "blocking session", "enqueue", "row lock"),
    "connection-pool-exhaustion": ("connection pool", "too many connections", "max connections",
                                   "pool exhausted", "connection limit"),
    "database-overload": ("slow quer", "query time", "database overload", "db overload", "full table scan",
                          "cache miss"),
    "replication-lag": ("replication lag", "replica lag", "standby lag", "data guard", "replication delay"),
    "certificate-expiry": ("certificate", r"cert\b", "certs", "tls handshake", "ssl handshake", "x509",
                           "expired", "expiry"),
    "dns-failure": (r"dns\b", "name resolution", "nxdomain", "resolver", "servfail"),
    "network-link-failure": ("link down", "interface down", "packet loss", "flapping", "crc error", r"bgp\b",
                             "latency spike", "link failure", "port down", "fibre cut", "fiber cut", "line card",
                             "branches offline"),
    "network-policy-change": ("firewall", r"acl\b", "access list", "route change", "routing change",
                              "security group", "denied by policy"),
    "configuration-change": ("configuration change", "config change", "cdn change", "after the cdn",
                             "misconfigur", "parameter change", "setting changed"),
    "waf-false-positive": (r"waf\b", "web application firewall", "blocked request", "rule blocked"),
    "ddos-attack": ("ddos", "syn flood", "flood", "volumetric", "attack"),
    "time-sync-failure": (r"ntp\b", "clock drift", "time sync", "clock skew", "chrony"),
    "hsm-key-mismatch": (r"hsm\b", "key mismatch", "key ceremony", "pin block", "cryptogram"),
    "release-defect": ("release", "deploy", "rollout", "new version", "upgrade", "regression", "rollback"),
    "batch-overrun": ("batch", "end of day", r"eod\b", "overnight job", "job overran", "cron"),
    "queue-backlog": ("queue depth", "backlog", r"mq\b", "message queue", "consumer lag", "kafka lag"),
    "capacity-surge": ("surge", "peak", "traffic spike", "salary day", "black friday"),
    "third-party-outage": ("third party", "third-party", "provider outage", "card network", r"visa\b",
                           "mastercard", r"swift\b", "upstream provider"),
}
_SHAPE_WORDS = {shape: [re.compile(r"(?<![a-z0-9])" + word) for word in words] for shape, words in SHAPES.items()}
_SHAPE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+){0,5}$")
MAX_SHAPE_CHARS = 48
UNCLASSIFIED = "unclassified"


def valid_shape(value: str) -> bool:
    """A short kebab-case name: lower-case words joined by hyphens."""
    return isinstance(value, str) and len(value) <= MAX_SHAPE_CHARS and bool(_SHAPE.match(value))


def shape_of(text: str) -> str:
    """The kind of problem the text describes, or "unclassified"."""
    lowered = " ".join((text or "").lower().split())
    best, hits = UNCLASSIFIED, 0
    for shape, words in _SHAPE_WORDS.items():
        found = sum(1 for word in words if word.search(lowered))
        if found > hits:
            best, hits = shape, found
    return best


def label(category: str | None) -> str:
    """The short name of a cause category: "Storage"."""
    return CAUSES.get(category or "", "").split(":")[0] or (category or "")
