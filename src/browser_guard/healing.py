"""Heuristic locator resolver, ported from browser_agent.services.self_healing.

The scoring is unchanged from the platform engine; only the Playwright calls are async.
No external model is involved.
"""

from __future__ import annotations

import difflib
import logging
import re
from typing import Any

from .types import ActionRequest

logger = logging.getLogger("browser_guard.healing")

__all__ = ["HeuristicLocatorResolver"]

_CANDIDATES_SCRIPT = """() => {
    const elements = Array.from(document.querySelectorAll('button, a, input, [role="button"], textarea, select'));
    return elements.slice(0, 80).map((el, idx) => {
        const rect = el.getBoundingClientRect();
        const isVisible = rect.width > 0 && rect.height > 0 && window.getComputedStyle(el).display !== 'none';
        return {
            index: idx,
            tag: el.tagName.toLowerCase(),
            type: el.getAttribute('type') || '',
            text: (el.innerText || el.textContent || el.value || '').trim().substring(0, 80),
            id: el.id || '',
            name: el.getAttribute('name') || '',
            aria_label: el.getAttribute('aria-label') || '',
            role: el.getAttribute('role') || '',
            class_name: el.className || '',
            placeholder: el.getAttribute('placeholder') || '',
            is_visible: isVisible
        };
    }).filter(e => e.is_visible);
}"""


class HeuristicLocatorResolver:
    """Finds a substitute for a target that is not on the page.

    Order: the request's ``fallback_selectors`` (confidence 1.0), then DOM feature matching
    against the target and the ``instruction`` argument, accepted at ``confidence_threshold``.
    """

    def __init__(self, confidence_threshold: float = 0.65) -> None:
        self.confidence_threshold = confidence_threshold

    async def resolve(self, page: Any, request: ActionRequest, timeout_ms: int) -> dict[str, Any] | None:
        target = request.target
        if not target:
            return None
        per_try = max(1, min(int(timeout_ms), 1500))
        for fallback in request.args.get("fallback_selectors") or []:
            if not fallback or fallback == target:
                continue
            try:
                loc = page.locator(fallback).first
                if await loc.count() > 0 and await loc.is_visible(timeout=per_try):
                    return {
                        "target": fallback,
                        "strategy": "fallback_cascade",
                        "confidence": 1.0,
                        "original_target": target,
                    }
            except Exception:
                continue
        try:
            candidates = await page.evaluate(_CANDIDATES_SCRIPT) or []
        except Exception as exc:
            logger.debug("candidate extraction failed: %s", exc)
            return None
        if not candidates:
            return None
        best, score, selector = self._match_best_candidate(
            candidates, target, request.kind, request.args.get("instruction")
        )
        if best is None or score < self.confidence_threshold or not selector:
            return None
        try:
            if await page.locator(selector).count() == 0:
                return None
        except Exception:
            return None
        return {
            "target": selector,
            "strategy": "heuristic_feature_match",
            "confidence": round(score, 2),
            "original_target": target,
            "candidate_tag": best.get("tag"),
            "candidate_text": (best.get("text") or "")[:30],
        }

    def _match_best_candidate(
        self,
        candidates: list[dict[str, Any]],
        target: str,
        action: str,
        instruction: str | None,
    ) -> tuple[dict[str, Any] | None, float, str]:
        target_lower = target.lower()
        inst_lower = (instruction or "").lower()

        best_cand = None
        highest_score = 0.0
        best_selector = ""

        target_tokens = {
            t for t in re.findall(r"\w+", target_lower)
            if len(t) > 2 and t not in {"button", "input", "the", "click", "old", "btn"}
        }
        inst_tokens = {
            t for t in re.findall(r"\w+", inst_lower)
            if len(t) > 2 and t not in {"button", "input", "the", "click", "continue"}
        } if inst_lower else set()
        all_tokens = target_tokens.union(inst_tokens)

        for cand in candidates:
            score = 0.0
            tag = cand["tag"]
            cand_text = cand["text"].lower()
            cand_aria = cand["aria_label"].lower()
            cand_id = cand["id"].lower()
            cand_name = cand["name"].lower()
            cand_placeholder = cand["placeholder"].lower()

            if action == "click" and (tag in {"button", "a"} or cand.get("role") == "button"):
                score += 0.2
            elif action in {"fill", "press"} and tag in {"input", "textarea"}:
                score += 0.2

            cand_identifiers = f"{cand_id} {cand_name} {cand_aria}"
            if any(t in cand_identifiers for t in target_tokens):
                score += 0.4
            elif any(t in cand_text for t in target_tokens):
                score += 0.3

            cand_corpus = f"{cand_text} {cand_aria} {cand_id} {cand_name} {cand_placeholder}"
            if inst_tokens:
                inst_matches = sum(1 for t in inst_tokens if t in cand_corpus)
                score += 0.2 * (inst_matches / len(inst_tokens))

            if cand_text and all_tokens:
                sim = max((difflib.SequenceMatcher(None, t, cand_text).ratio() for t in all_tokens), default=0.0)
                score += 0.2 * sim

            if score > highest_score:
                highest_score = score
                best_cand = cand
                if cand["id"]:
                    best_selector = f"#{cand['id']}"
                elif cand["name"]:
                    best_selector = f"{tag}[name='{cand['name']}']"
                elif cand["aria_label"]:
                    best_selector = f"{tag}[aria-label='{cand['aria_label']}']"
                elif cand["text"]:
                    best_selector = f"{tag}:has-text('{cand['text'][:20]}')"
                elif cand["placeholder"]:
                    best_selector = f"{tag}[placeholder='{cand['placeholder']}']"
                else:
                    best_selector = f"{tag}:nth-of-type({cand['index'] + 1})"

        return best_cand, min(highest_score, 1.0), best_selector
