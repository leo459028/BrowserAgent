from browser_guard import SECRET_PLACEHOLDER
from browser_guard.redaction import Redactor


def test_default_rules_redact_known_shapes():
    r = Redactor()
    assert r.text("Authorization: Bearer abcdefghijklmnop12345") == "Authorization: Bearer [REDACTED_TOKEN]"
    assert "sk-[REDACTED_KEY]" in r.text("key sk-abcdefghijklmnopqrstuvwx")
    assert r.text("4111 1111 1111 1234") == "****-****-****-1234"
    assert "[REDACTED_JWT]" in r.text("t=eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeKKF2QT4")


def test_extra_secrets_replaced_literally_and_first():
    assert Redactor().text("typed hunter2 here", extra_secrets=["hunter2", ""]) == f"typed {SECRET_PLACEHOLDER} here"


def test_data_recurses_and_preserves_non_strings():
    out = Redactor().data({"a": ["Bearer abcdefghijklmnop12345", 7], "b": None})
    assert out == {"a": ["Bearer [REDACTED_TOKEN]", 7], "b": None}


def test_disabled_redactor_still_removes_extra_secrets():
    assert Redactor(enabled=False).text("pw hunter2", extra_secrets=["hunter2"]) == f"pw {SECRET_PLACEHOLDER}"
