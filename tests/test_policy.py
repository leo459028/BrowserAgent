from browser_agent.policy import evaluate_task_policy

def test_policy_blocks_unallowlisted_domain():
    task = {
        "risk_level": "low",
        "metadata": {"domains": ["evil.com"]},
        "instructions": "hello",
    }
    decision = evaluate_task_policy(task)
    assert not decision.allowed


def test_policy_allows_subdomain_of_allowlisted_domain(monkeypatch):
    import browser_agent.policy as policy_module
    from browser_agent.config import get_settings

    settings = get_settings().model_copy(update={"allowlist_domains": "example.com"})
    monkeypatch.setattr(policy_module, "get_settings", lambda: settings)
    decision = evaluate_task_policy({"risk_level": "low", "metadata": {"domains": ["www.example.com"]},
                                     "instructions": "hello"})
    assert decision.allowed
