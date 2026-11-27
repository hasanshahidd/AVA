"""A ThreadPoolExecutor whose threads see the caller's context (contextvars).

Avacom runs one global database; CAIVA has one per tenant, and ``compat.db`` finds the tenant's
session factory in a context variable. Each submitted call runs in a copy of the submitter's context,
so the evidence sources and the analysis runs it starts reach the right tenant database.
"""
import concurrent.futures
import contextvars


class ThreadPoolExecutor(concurrent.futures.ThreadPoolExecutor):
    def submit(self, fn, /, *args, **kwargs):
        return super().submit(contextvars.copy_context().run, fn, *args, **kwargs)
