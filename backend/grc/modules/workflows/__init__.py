"""CAIVA Workflows — event/schedule/webhook/manual automation built for CAIVA.

Importing this package registers the wf_* tables and installs the model event hooks.
"""
from .hooks import emit, install_hooks
from .router import router as workflows_router
from .runtime import start_runtime, stop_runtime
from . import templates_library  # noqa: F401  registers the template library

install_hooks()

__all__ = ["workflows_router", "start_runtime", "stop_runtime", "emit"]
