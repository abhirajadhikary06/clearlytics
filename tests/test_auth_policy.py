"""Password policy unit checks and (DB-guarded) login rate limiting."""
import os

import pytest

from app import _password_problems


@pytest.mark.parametrize("password, expected", [
    ("", "at least 8 characters"),
    ("abc1", "at least 8 characters"),
    ("12345678", "at least one letter"),
    ("abcdefgh", "at least one digit"),
    ("abcd1234", None),
    ("Abcdefg9Z", None),
])
def test_password_policy(password, expected):
    assert _password_problems(password) == expected


@pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL for real login posts")
def test_login_rate_limit_blocks_after_five_attempts():
    import app as app_module

    app_module.app.config["TESTING"] = True
    client = app_module.app.test_client()

    for _ in range(6):
        client.post("/login", data={"email": "nobody@example.invalid", "password": "badpass1"})

    page = client.get("/login")
    assert b"Too many attempts" in page.data
