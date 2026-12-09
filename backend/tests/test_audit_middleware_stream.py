"""A POST answered with a StreamingResponse passes the audit middleware: the middleware reads the body to log it,
and the stream's disconnect poll must then wait for the client, not be handed the body a second time (it crashed
the AI gateway's stream=True calls with "Unexpected message received: http.request")."""
import asyncio

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from grc import main


def _app() -> FastAPI:
    app = FastAPI()
    app.middleware("http")(main.audit_log_middleware)

    @app.post("/ai-gateway/v1/chat/completions")
    async def stream(request: Request):
        body = await request.json()

        async def chunks():
            for i in range(3):
                await asyncio.sleep(0.01)            # let the disconnect poll run while the stream is open
                yield f"data: {body['n']}-{i}\n\n"
        return StreamingResponse(chunks(), media_type="text/event-stream")
    return app


def test_a_streamed_post_answers_in_full_through_the_audit_middleware():
    r = TestClient(_app()).post("/ai-gateway/v1/chat/completions", json={"n": 7})
    assert r.status_code == 200
    assert r.text == "data: 7-0\n\ndata: 7-1\n\ndata: 7-2\n\n"
