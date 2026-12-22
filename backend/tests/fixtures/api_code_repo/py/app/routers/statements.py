import requests
from fastapi import APIRouter, Depends, Security

from ..auth import get_current_user

router = APIRouter(prefix="/statements")
API_KEY = "fake_payment_key_not_real_0000"


@router.get("/{account_id}")
def get_statement(account_id: int, month: str, user=Depends(get_current_user)):
    resp = requests.get("https://ledger.example-ledger.com/entries", headers={"X-Api-Key": API_KEY}, verify=False)
    return resp.json()


@router.post("/export")
def export(body: ExportRequest):
    return requests.post("https://user:hunter2pass@export.example-export.com/jobs?token=abc123", json={}, timeout=10)
