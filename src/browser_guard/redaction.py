"""Text redaction applied to everything that leaves a session as text."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Collection, Sequence

from .types import SECRET_PLACEHOLDER

__all__ = ["DEFAULT_RULES", "SECRET_PLACEHOLDER", "RedactionRule", "Redactor"]


@dataclass(frozen=True)
class RedactionRule:
    name: str
    pattern: re.Pattern
    replacement: str


# The first five rules are copied verbatim from browser_agent.services.dlp.DLP_RULES.
DEFAULT_RULES: tuple[RedactionRule, ...] = (
    RedactionRule("bearer_token", re.compile(r"(?i)bearer\s+([a-zA-Z0-9_\-\.]{15,})"), r"Bearer [REDACTED_TOKEN]"),
    RedactionRule("api_key", re.compile(r"\b(sk-[a-zA-Z0-9_\-]{20,})\b"), r"sk-[REDACTED_KEY]"),
    RedactionRule(
        "credit_card", re.compile(r"\b(\d{4})[ -]?(\d{4})[ -]?(\d{4})[ -]?(\d{4})\b"), r"****-****-****-\4"
    ),
    RedactionRule("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), r"***-**-****"),
    RedactionRule(
        "password_kv",
        re.compile(r"(?i)(password|secret|passwd|client_secret)[\"']?\s*[:=]\s*[\"']?([^\s,\"'\\]{4,})[\"']?"),
        r'\1: "[REDACTED]"',
    ),
    RedactionRule(
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        "[REDACTED_JWT]",
    ),
)


class Redactor:
    """Replaces literal secrets with SECRET_PLACEHOLDER, then applies the regex rules.

    Literal secrets are removed even when the redactor is disabled: disabling turns off
    the pattern rules only, never the secret arguments the caller flagged.
    """

    def __init__(self, rules: Sequence[RedactionRule] = DEFAULT_RULES, enabled: bool = True) -> None:
        self.rules = tuple(rules)
        self.enabled = enabled

    def text(self, value: str, extra_secrets: Sequence[str] = ()) -> str:
        if not isinstance(value, str) or not value:
            return value
        out = value
        # Longest first, so a secret that contains another is replaced whole.
        for secret in sorted({s for s in extra_secrets if isinstance(s, str) and s}, key=len, reverse=True):
            out = out.replace(secret, SECRET_PLACEHOLDER)
        if self.enabled:
            for rule in self.rules:
                out = rule.pattern.sub(rule.replacement, out)
        return out

    def data(self, value: Any, extra_secrets: Sequence[str] = (), keep_keys: Collection[str] = ()) -> Any:
        """Redact every string in a structure. Values under a key in keep_keys (at any
        depth) are kept as they are: use it for identifiers and enumerations only."""
        if isinstance(value, str):
            return self.text(value, extra_secrets)
        if isinstance(value, dict):
            return {
                k: (v if k in keep_keys and not isinstance(v, (dict, list, tuple)) else
                    self.data(v, extra_secrets, keep_keys))
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self.data(v, extra_secrets, keep_keys) for v in value]
        if isinstance(value, tuple):
            return tuple(self.data(v, extra_secrets, keep_keys) for v in value)
        return value
