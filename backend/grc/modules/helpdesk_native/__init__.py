"""AVA-native Help Desk engine (Frappe → FastAPI conversion, step 2).

The live Help Desk engine: `router.py` wires every `/helpdesk/*` sub-router and
`grc/main.py` mounts it.
"""
from .router import router as helpdesk_native_router

__all__ = ["helpdesk_native_router"]
