"""Failed sign-in limit (per email and per client address)."""
import pytest

from app.routes import auth_routes as auth


@pytest.fixture(autouse=True)
def _clear():
    auth._fails.clear()
    yield
    auth._fails.clear()


def test_email_locked_after_five_failures():
    for _ in range(auth.MAX_FAILS_PER_EMAIL - 1):
        auth._record_failure("a@x.com", "1.1.1.1")
    assert auth._locked_for("a@x.com", "1.1.1.1") == 0
    auth._record_failure("a@x.com", "1.1.1.1")
    wait = auth._locked_for("a@x.com", "1.1.1.1")
    assert 0 < wait <= auth.FAIL_WINDOW_S + 1
    assert auth._locked_for("b@x.com", "2.2.2.2") == 0


def test_address_locked_after_many_emails():
    for i in range(auth.MAX_FAILS_PER_ADDRESS):
        auth._record_failure(f"u{i}@x.com", "3.3.3.3")
    assert auth._locked_for("new@x.com", "3.3.3.3") > 0


def test_old_failures_expire(monkeypatch):
    for _ in range(auth.MAX_FAILS_PER_EMAIL):
        auth._record_failure("a@x.com", "1.1.1.1")
    later = auth.time.monotonic() + auth.FAIL_WINDOW_S + 1
    monkeypatch.setattr(auth.time, "monotonic", lambda: later)
    assert auth._locked_for("a@x.com", "1.1.1.1") == 0
