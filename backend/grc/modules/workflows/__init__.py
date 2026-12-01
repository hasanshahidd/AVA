"""CAIVA Workflows — event/schedule/webhook/manual automation built for CAIVA.

Importing this package registers the wf_* tables and installs the model event hooks.
"""
from .hooks import emit, install_hooks
from .router import router as workflows_router
from .runtime import start_runtime, stop_runtime
from . import templates_library  # noqa: F401  registers the template library
from . import helpdesk, templates_helpdesk  # noqa: F401  Help Desk triggers/actions + ITIL templates
from . import templates_combinations  # noqa: F401  use-case coverage: every trigger/action/pattern
from . import templates_advanced  # noqa: F401  complex use cases on the newer steps + integrations
from . import integrations  # noqa: F401  HTTP / Slack / ITSM / PagerDuty steps
from . import ai  # noqa: F401  AI step + explain a failed run

install_hooks()
helpdesk.install_hooks()

__all__ = ["workflows_router", "start_runtime", "stop_runtime", "emit"]
