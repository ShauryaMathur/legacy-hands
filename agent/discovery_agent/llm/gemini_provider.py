import os
import time

from google import genai
from google.genai import errors, types

from discovery_agent.llm.base import LLMProvider, ModelT

# The free tier is genuinely this tight (observed: 5 requests/minute on
# gemini-3.6-flash) -- a multi-step discovery run will hit it under normal
# use, not just under abuse. Retry-with-backoff belongs here regardless of
# who's paying for the API, since a 429 is an expected transient condition
# for this API, not a bug.
MAX_RETRIES = 5
DEFAULT_BACKOFF_SECONDS = 20


class GeminiProvider(LLMProvider):
    def __init__(self, model: str = "gemini-3.6-flash", api_key: str | None = None):
        self.model = model
        self.client = genai.Client(api_key=api_key or os.environ.get("GEMINI_API_KEY"))
        # Read by DiscoveryOrchestrator and excluded from its own timeout
        # clock -- time spent waiting out a vendor rate limit isn't evidence
        # the agent is stuck, and shouldn't be accounted the same way.
        self.total_backoff_seconds = 0.0

    def complete(self, prompt: str, schema: type[ModelT]) -> ModelT:
        response = None
        last_exc: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                response = self.client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0,
                    ),
                )
                break
            except errors.ClientError as exc:
                last_exc = exc
                if getattr(exc, "code", None) != 429 or attempt == MAX_RETRIES:
                    raise
                if self._is_daily_quota_exhausted(exc):
                    # A per-day cap doesn't reset on any backoff we'd wait
                    # out -- retrying just burns wall-clock time to
                    # rediscover the same wall. Fail fast and say so.
                    raise RuntimeError(
                        "Gemini free-tier DAILY quota exhausted for this model "
                        "(resets ~24h, not on backoff). Switch models, enable "
                        "billing, or use --provider ollama until it resets."
                    ) from exc
                delay = self._retry_delay_seconds(exc) or DEFAULT_BACKOFF_SECONDS
                print(f"[gemini] rate-limited (attempt {attempt}/{MAX_RETRIES}), backing off {delay:.0f}s")
                time.sleep(delay)
                self.total_backoff_seconds += delay

        if response is None:
            raise last_exc  # pragma: no cover -- loop above always raises or breaks with a response

        try:
            return schema.model_validate_json(response.text)
        except Exception as exc:
            raise ValueError(f"Gemini returned content that doesn't match {schema.__name__} schema: {response.text!r}") from exc

    @staticmethod
    def _is_daily_quota_exhausted(exc: "errors.ClientError") -> bool:
        try:
            for detail in exc.details.get("error", {}).get("details", []):
                for violation in detail.get("violations", []):
                    if "PerDay" in violation.get("quotaId", ""):
                        return True
        except Exception:
            pass
        return False

    @staticmethod
    def _retry_delay_seconds(exc: "errors.ClientError") -> float | None:
        try:
            for detail in exc.details.get("error", {}).get("details", []):
                if detail.get("@type", "").endswith("RetryInfo"):
                    delay_str = detail.get("retryDelay", "")  # e.g. "23s"
                    if delay_str.endswith("s"):
                        return float(delay_str[:-1]) + 2  # small margin over what the API asked for
        except Exception:
            pass
        return None
