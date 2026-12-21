"""Clean the login fields an operator types or pastes (saved logins, host / service connect forms)."""
from typing import Annotated, Any

from pydantic import BeforeValidator


def clean_login(v: Any) -> Any:
    """Username / host / domain: no leading or trailing whitespace."""
    return v.strip() if isinstance(v, str) else v


def clean_password(v: Any) -> Any:
    """Password: drop leading/trailing newlines and tabs, and trailing spaces. Leading spaces are kept."""
    # a copy-paste adds a trailing space or newline, and SSH / WinRM then reject the login as a wrong password
    return v.rstrip(" \t\r\n").lstrip("\t\r\n") if isinstance(v, str) else v


LoginText = Annotated[str, BeforeValidator(clean_login)]
Password = Annotated[str, BeforeValidator(clean_password)]
