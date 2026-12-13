"""
Build Order step 2: the Decider replaces hardcoded actions.

Same primary flow as scripts/hardcoded_fd_open.py (login -> search -> account
detail -> open FD -> confirm -> success), but every action from the dashboard
onward is chosen by an LLM each turn via DiscoveryOrchestrator, not
scripted. No artifact is recorded yet -- that's Build Order step 3.

Usage:
  uv run python scripts/discovery_run.py --provider ollama
  uv run python scripts/discovery_run.py --provider gemini   # requires GEMINI_API_KEY
"""

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from discovery_agent.bootstrap import login
from discovery_agent.llm.base import LLMProvider
from discovery_agent.orchestrator import DiscoveryOrchestrator
from discovery_agent.run_logger import RunLogger

BASE_URL = "http://localhost:3000"
OUT_DIR = Path(__file__).parent / "step2_output"

DEFAULT_GOAL = (
    "Search for the customer 'Ramesh' and open the matching account. "
    "Open a Fixed Deposit on that account with a principal amount of 100000 "
    "and a tenure of 12 months, then confirm the request. Stop once you reach "
    "a screen that clearly shows either a success confirmation or a message "
    "that the request needs supervisor approval."
)


def build_provider(name: str, model: str | None) -> LLMProvider:
    if name == "ollama":
        from discovery_agent.llm.ollama_provider import OllamaProvider

        return OllamaProvider(model=model) if model else OllamaProvider()
    if name == "gemini":
        from discovery_agent.llm.gemini_provider import GeminiProvider

        return GeminiProvider(model=model) if model else GeminiProvider()
    if name == "openrouter":
        from discovery_agent.llm.openrouter_provider import OpenRouterProvider

        return OpenRouterProvider(model=model) if model else OpenRouterProvider()
    raise ValueError(f"unknown provider: {name}")


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["ollama", "gemini", "openrouter"], default="ollama")
    parser.add_argument("--model", default=None, help="override the provider's default model name")
    parser.add_argument("--goal", default=DEFAULT_GOAL)
    parser.add_argument("--username", default="manager1")
    parser.add_argument("--password", default="password123")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument(
        "--allow-risky", action="store_true",
        help="authorize the run to perform risky/irreversible actions (e.g. the FD Confirm click) "
        "without pausing for human escalation",
    )
    args = parser.parse_args()

    provider = build_provider(args.provider, args.model)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_page()

        try:
            login(page, BASE_URL, args.username, args.password)
            print(f"[discovery] logged in as {args.username}, starting discovery loop with provider={args.provider}")

            run_logger = RunLogger("discovery")
            print(f"[discovery] run_id={run_logger.run_id} -> evidence/runs/{run_logger.run_id}.jsonl")
            orchestrator = DiscoveryOrchestrator(
                page, provider, args.goal, allowed_origin=BASE_URL,
                evidence_dir=OUT_DIR, allow_risky_actions=args.allow_risky, run_logger=run_logger,
            )
            result = orchestrator.run()

            print(f"\n=== DISCOVERY RESULT: {result.outcome} ===")
            if result.detail:
                print(f"detail: {result.detail}")
            if result.escalations:
                print(f"escalations: {[e.model_dump() for e in result.escalations]}")
            print()
            for turn in result.history:
                picked = turn.candidate_acted_on
                picked_desc = f'{picked.action_type} {picked.role} "{picked.name}"' if picked else "(none)"
                print(
                    f"  step {turn.step}: {picked_desc} value={turn.action.value!r} "
                    f"reasoning={turn.action.reasoning!r} -> {turn.outcome}"
                )

            OUT_DIR.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(OUT_DIR / "final.png"))
        finally:
            browser.close()

    is_success = orchestrator.taxonomy.is_success(result.outcome)
    return 0 if is_success or result.outcome.startswith("business_outcome") else 1


if __name__ == "__main__":
    sys.exit(main())
