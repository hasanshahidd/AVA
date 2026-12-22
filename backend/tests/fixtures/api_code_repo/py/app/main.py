from fastapi import FastAPI, Depends
from app.routers import statements

app = FastAPI()
app.include_router(statements.router, prefix="/api/v1")


@app.get("/ping")
def ping():
    return {"ok": True}
