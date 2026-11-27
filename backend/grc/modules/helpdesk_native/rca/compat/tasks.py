"""Avacom's background runner (queued analyses across workers). CAIVA runs analyses in this process's
thread pool (``rca.analysis._executor``), so nothing is queued."""


class QueuedAnalyses:
    @staticmethod
    def submit(*_, **__):
        raise RuntimeError("CAIVA does not queue analyses")


class InRequest:
    pass
