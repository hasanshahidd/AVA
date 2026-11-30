"""Shared pieces for the Directory (user import) contract tests (test_contract_directory_*.py):
a bearer-token issuer the mocks use to expire a token mid-listing (the adapter must re-authenticate
once and carry on), and the assertions every directory contract makes on the mapped users."""
import os

os.environ.setdefault("SESSION_SECRET", "test-contract")


class Tokens:
    """Issues tok1, tok2, … and refuses any token that was never issued or has been expired."""

    def __init__(self):
        self.issued, self.expired = [], set()

    def issue(self, ttl=3600):
        self.issued.append(f"tok{len(self.issued) + 1}")
        return {"access_token": self.issued[-1], "expires_in": ttl, "token_type": "Bearer"}

    def ok(self, r):
        h = r.headers.get("authorization", "")
        return h.startswith("Bearer ") and h[7:] in self.issued and h[7:] not in self.expired

    def expire_all(self):
        self.expired.update(self.issued)


def assert_rejected_cleanly(result, *secrets):
    assert not result.success
    for s in secrets:
        assert s not in result.message


def by_id(users):
    return {u.external_id: u for u in users}


def assert_user(u, *, email, name, active=True, username=None):
    assert (u.email, u.display_name, u.active) == (email, name, active)
    if username is not None:
        assert u.username == username
