"""Kubernetes cluster health (Coroot style) for saved "k8s_api" logins. Read-only list calls only.

Credentials (credentials.py k8s_api): kubeconfig, or k8s_server + k8s_token (+ optional k8s_ca_cert PEM);
optional k8s_namespaces = "ns1,ns2" limits pod / deployment / PVC checks (nodes are cluster-wide).
Only names, counts and reason codes are stored: never env values, secrets or container messages.
"""
from __future__ import annotations

import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from .engine import level as _level, run_catalogue

Result = Tuple[str, Any, Dict[str, Any]]
CAP = 50
TIMEOUT = 10
_BAD_WAIT = {"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"}
_PRESSURE = ("MemoryPressure", "DiskPressure", "PIDPressure")
# kubeconfig entries that would run a local program or read a local file on the CAIVA server
_UNSAFE_USER = ("exec", "auth-provider", "tokenFile", "client-certificate", "client-key")
_GRANT = "grant the monitoring service account get/list on nodes, pods, deployments and persistentvolumeclaims (e.g. the 'view' ClusterRole)"


class K8sTarget:
    """API handles plus per-run caches so each object type is listed once per run."""

    def __init__(self, core, apps, version_api, namespaces: Optional[List[str]] = None, api_client=None,
                 cleanup: Optional[str] = None, now: Optional[datetime] = None):
        self.core, self.apps, self.version_api = core, apps, version_api
        self.namespaces = namespaces or []
        self.now = now or datetime.now(timezone.utc)
        self._client, self._cleanup, self._cache = api_client, cleanup, {}
        self.version: Optional[Dict[str, Any]] = None
        self.ms: Optional[float] = None

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:  # noqa: BLE001
                pass
        if self._cleanup:
            try:
                os.unlink(self._cleanup)
            except OSError:
                pass

    def _list(self, name: str, all_ns, per_ns) -> List[Any]:
        if name not in self._cache:
            if self.namespaces:
                self._cache[name] = [o for ns in self.namespaces for o in per_ns(ns, _request_timeout=TIMEOUT).items]
            else:
                self._cache[name] = list(all_ns(_request_timeout=TIMEOUT).items)
        return self._cache[name]

    # ponytail: unpaginated list calls; add limit/_continue paging for clusters with 10k+ pods
    def nodes(self):
        if "nodes" not in self._cache:
            self._cache["nodes"] = list(self.core.list_node(_request_timeout=TIMEOUT).items)
        return self._cache["nodes"]

    def pods(self):
        return self._list("pods", self.core.list_pod_for_all_namespaces, self.core.list_namespaced_pod)

    def deployments(self):
        return self._list("deployments", self.apps.list_deployment_for_all_namespaces, self.apps.list_namespaced_deployment)

    def pvcs(self):
        return self._list("pvcs", self.core.list_persistent_volume_claim_for_all_namespaces,
                          self.core.list_namespaced_persistent_volume_claim)

    def ping(self) -> None:
        t0 = time.monotonic()
        v = self.version_api.get_code(_request_timeout=TIMEOUT)
        self.ms = round((time.monotonic() - t0) * 1000, 1)
        self.version = {"git_version": getattr(v, "git_version", None), "platform": getattr(v, "platform", None)}


def _check_server(url: Optional[str]) -> None:
    from .netguard import check_host
    host = urlsplit(url or "").hostname
    if not host:
        raise ValueError("Kubernetes API server URL is missing")
    check_host(host, allow_private=True)      # never CAIVA's own loopback or cloud metadata


def connect(creds: Dict[str, Any]) -> K8sTarget:
    from kubernetes import client as k8s, config as k8scfg  # type: ignore
    namespaces = [n.strip() for n in str(creds.get("k8s_namespaces") or "").split(",") if n.strip()]
    cleanup = None
    if creds.get("kubeconfig"):
        import yaml
        cfg_dict = yaml.safe_load(creds["kubeconfig"])
        if not isinstance(cfg_dict, dict):
            raise ValueError("kubeconfig is not valid YAML")
        for u in cfg_dict.get("users") or []:
            bad = [k for k in _UNSAFE_USER if k in ((u or {}).get("user") or {})]
            if bad:
                raise ValueError(f"kubeconfig user uses {', '.join(bad)}; use a service-account token instead")
        for c in cfg_dict.get("clusters") or []:
            cl = (c or {}).get("cluster") or {}
            if "proxy-url" in cl:
                raise ValueError("kubeconfig proxy-url is not supported; CAIVA connects to the API server directly")
            if "certificate-authority" in cl:
                raise ValueError("kubeconfig must embed certificate-authority-data, not a file path")
            _check_server(cl.get("server"))
        api = k8scfg.new_client_from_config_dict(cfg_dict)
    elif creds.get("k8s_server"):
        _check_server(creds["k8s_server"])
        cfg = k8s.Configuration()
        cfg.host = creds["k8s_server"]
        cfg.api_key = {"authorization": "Bearer " + (creds.get("k8s_token") or "")}
        if creds.get("k8s_ca_cert"):
            with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as fh:
                fh.write(creds["k8s_ca_cert"])
                cleanup = fh.name
            cfg.ssl_ca_cert, cfg.verify_ssl = cleanup, True
        else:
            cfg.verify_ssl = False            # same as the deep-inventory collector when no CA is given
        api = k8s.ApiClient(cfg)              # own client: never touches the process-wide default config
    else:
        raise ValueError("Kubernetes needs a kubeconfig or server + token")
    t = K8sTarget(k8s.CoreV1Api(api), k8s.AppsV1Api(api), k8s.VersionApi(api), namespaces, api, cleanup)
    try:
        t.ping()                               # unreachable / bad token -> run-level "could not connect"
    except Exception:
        t.close()
        raise
    return t


def _name(o) -> Dict[str, Any]:
    md = getattr(o, "metadata", None)
    return {"namespace": getattr(md, "namespace", None), "name": getattr(md, "name", None)}


def _conds(o) -> Dict[str, str]:
    return {c.type: c.status for c in (getattr(getattr(o, "status", None), "conditions", None) or [])}


def _aware(t: Optional[datetime]) -> Optional[datetime]:
    return t.replace(tzinfo=timezone.utc) if t is not None and t.tzinfo is None else t


def _counted(items: List[Dict[str, Any]], th, key: str) -> Result:
    return _level(len(items), th), len(items), {key: items[:CAP], "count": len(items)}


def availability(t: K8sTarget, th) -> Result:
    if t.version is None:
        t.ping()
    return "ok", t.ms, {**(t.version or {}), "namespaces": t.namespaces or "all"}


def nodes_not_ready(t: K8sTarget, th) -> Result:
    bad = [{"name": _name(n)["name"], "ready": _conds(n).get("Ready", "Unknown")}
           for n in t.nodes() if _conds(n).get("Ready") != "True"]
    return _counted(bad, th, "nodes")


def _containers(p) -> List[Any]:
    st = getattr(p, "status", None)
    return list(getattr(st, "container_statuses", None) or []) + list(getattr(st, "init_container_statuses", None) or [])


def pods_not_ready(t: K8sTarget, th) -> Result:
    bad = []
    for p in t.pods():
        phase = getattr(p.status, "phase", None)
        if phase == "Running":
            nr = [c.name for c in (getattr(p.status, "container_statuses", None) or []) if not c.ready]
            if nr:
                bad.append({**_name(p), "phase": phase, "containers": nr[:10]})
        elif phase == "Pending":
            created = _aware(getattr(p.metadata, "creation_timestamp", None))
            if created and t.now - created > timedelta(minutes=5):
                bad.append({**_name(p), "phase": phase, "pending_min": int((t.now - created).total_seconds() // 60)})
    return _counted(bad, th, "pods")


def restarts(t: K8sTarget, th) -> Result:
    """Containers restarted >= warn times whose last termination was within the past hour."""
    hits = []
    for p in t.pods():
        for c in _containers(p):
            term = getattr(getattr(c, "last_state", None), "terminated", None)
            fin = _aware(getattr(term, "finished_at", None))
            if (c.restart_count or 0) >= th["warn"] and fin and t.now - fin <= timedelta(hours=1):
                hits.append({**_name(p), "container": c.name, "restarts": c.restart_count,
                             "reason": getattr(term, "reason", None)})
    hits.sort(key=lambda h: -h["restarts"])
    top = hits[0]["restarts"] if hits else 0
    return _level(top, th), top, {"containers": hits[:CAP], "count": len(hits)}


def crashloop(t: K8sTarget, th) -> Result:
    bad = []
    for p in t.pods():
        for c in _containers(p):
            reason = getattr(getattr(getattr(c, "state", None), "waiting", None), "reason", None)
            if reason in _BAD_WAIT:
                bad.append({**_name(p), "container": c.name, "reason": reason})
    return _counted(bad, th, "containers")


def deployments_unavailable(t: K8sTarget, th) -> Result:
    bad = [{**_name(d), "unavailable": d.status.unavailable_replicas, "desired": getattr(d.spec, "replicas", None)}
           for d in t.deployments() if (getattr(d.status, "unavailable_replicas", None) or 0) > 0]
    return _counted(bad, th, "deployments")


def pvc_pending(t: K8sTarget, th) -> Result:
    bad = [{**_name(v), "phase": getattr(v.status, "phase", None)}
           for v in t.pvcs() if getattr(v.status, "phase", None) != "Bound"]
    return _counted(bad, th, "pvcs")


def node_pressure(t: K8sTarget, th) -> Result:
    bad = []
    for n in t.nodes():
        on = [k for k in _PRESSURE if _conds(n).get(k) == "True"]
        if on:
            bad.append({"name": _name(n)["name"], "conditions": on})
    return _counted(bad, th, "nodes")


CHECKS = {
    "availability": ("API server reachable", "ms", availability, {}),
    "nodes_not_ready": ("Nodes not ready", "nodes", nodes_not_ready, {"warn": 1, "crit": 2}),
    "pods_not_ready": ("Pods not ready", "pods", pods_not_ready, {"warn": 1, "crit": 5}),
    "restarts": ("Container restarts (last hour)", "restarts", restarts, {"warn": 5, "crit": 20}),
    "crashloop": ("CrashLoop / image pull failures", "containers", crashloop, {"warn": 1, "crit": 1}),
    "deployments_unavailable": ("Deployments with unavailable replicas", "deployments", deployments_unavailable,
                                {"warn": 1, "crit": 3}),
    "pvc_pending": ("Volume claims not bound", "pvcs", pvc_pending, {"warn": 1, "crit": 3}),
    "node_pressure": ("Nodes under memory / disk / PID pressure", "nodes", node_pressure, {"warn": 1, "crit": 1}),
}


def run_checks(target: K8sTarget, overrides: Optional[Dict[str, Dict[str, float]]] = None) -> List[Dict[str, Any]]:
    return run_catalogue(CHECKS, target, overrides, grant_hint=_GRANT)
