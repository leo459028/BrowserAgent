"""Domain allowlist matching and the declarative RulePolicy."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, Sequence

from .types import ActionRequest, Decision, SessionState

__all__ = ["Rule", "RulePolicy", "host_allowed"]

_STRICTNESS = {"allow": 0, "require_approval": 1, "deny": 2}


def host_allowed(host: str, allow_domains: Sequence[str]) -> bool:
    """True when host is listed or a subdomain of a listed domain.

    An empty list allows nothing; the entry "*" allows every host. The comparison is
    case-insensitive and host carries no port.
    """
    if not allow_domains:
        return False
    if "*" in allow_domains:
        return True
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return False
    for domain in allow_domains:
        d = (domain or "").strip().lower().strip(".")
        if d and (h == d or h.endswith("." + d)):
            return True
    return False


@dataclass(frozen=True)
class Rule:
    """A rule matches when every field that is set matches the request.

    kind is compared for equality; target_matches, text_matches and url_matches are
    regular expressions searched in request.target, request.context["target_text"] and
    request.url. A missing subject never matches.
    """

    id: str
    effect: Literal["allow", "deny", "require_approval"]
    kind: str | None = None
    target_matches: str | None = None
    text_matches: str | None = None
    url_matches: str | None = None
    _compiled: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.effect not in _STRICTNESS:
            raise ValueError(f"rule {self.id!r}: unknown effect {self.effect!r}")
        for name in ("target_matches", "text_matches", "url_matches"):
            pattern = getattr(self, name)
            if pattern is not None:
                self._compiled[name] = re.compile(pattern)

    def matches(self, request: ActionRequest) -> bool:
        if self.kind is not None and request.kind != self.kind:
            return False
        subjects = {
            "target_matches": request.target,
            "text_matches": request.context.get("target_text"),
            "url_matches": request.url,
        }
        for name, regex in self._compiled.items():
            subject = subjects[name]
            if not isinstance(subject, str) or not regex.search(subject):
                return False
        return True


class RulePolicy:
    """Evaluates rules; among matching rules the strictest effect wins."""

    def __init__(self, rules: Sequence[Rule] = (), default: Literal["allow", "deny"] = "allow") -> None:
        if default not in ("allow", "deny"):
            raise ValueError("default must be 'allow' or 'deny'")
        self.rules = tuple(rules)
        self.default = default
        self.needs_target_text = any(rule.text_matches is not None for rule in self.rules)

    async def evaluate(self, request: ActionRequest, state: SessionState) -> Decision:
        winner: Rule | None = None
        for rule in self.rules:
            if rule.matches(request) and (
                winner is None or _STRICTNESS[rule.effect] > _STRICTNESS[winner.effect]
            ):
                winner = rule
        if winner is None:
            return Decision(self.default, reason="no rule matched")
        return Decision(winner.effect, reason=f"rule {winner.id} matched", rule_id=winner.id)
