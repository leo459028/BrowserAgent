from dataclasses import dataclass
from browser_guard.guards import navigation_allowed
from browser_guard.policy import host_allowed

from .config import get_settings

@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    requires_approval: bool = False

BLOCKED_KEYWORDS = {"payment", "transfer", "wire", "bank", "password", "mfa", "otp", "login"}

def evaluate_task_policy(task: dict) -> PolicyDecision:
    settings = get_settings()
    risk_level = task.get("risk_level", "low")
    metadata = task.get("metadata", {}) or {}
    domains = metadata.get("domains", [])

    # Same semantics as the browser guard: subdomains of a listed domain pass, "*" allows
    # everything, an empty allowlist allows nothing.
    allowlist = sorted(settings.allowlist_domain_set)
    if any(not host_allowed(str(d), allowlist) for d in domains):
        return PolicyDecision(False, "domain not allowlisted", False)

    plan = metadata.get("plan")
    for step in plan if isinstance(plan, list) else []:
        if isinstance(step, dict) and step.get("action") == "goto":
            url = step.get("url") or step.get("target") or ""
            if not navigation_allowed(url, allowlist):
                return PolicyDecision(False, "plan url not allowlisted", False)

    if risk_level in {"high", "critical"}:
        return PolicyDecision(False, "high-risk task requires manual approval", True)

    instructions = (task.get("instructions") or "").lower()
    if any(keyword in instructions for keyword in BLOCKED_KEYWORDS):
        return PolicyDecision(False, "sensitive action requires manual approval", True)

    return PolicyDecision(True, "allowed", False)
