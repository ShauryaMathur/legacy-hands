"""
OpenRouter provider -- OpenAI-compatible API, pay-as-you-go. Added as a third
option alongside Ollama (free local) and Gemini (free-tier daily/per-minute
caps both hit during dev testing -- see git history / conversation) once
those caps got in the way of iterating. Default model (openai/gpt-oss-20b)
chosen by checking OpenRouter's live /models pricing + supported_parameters
at the time, not guessed -- it's cheap and explicitly lists
"structured_outputs" support.
"""

import os

from openai import OpenAI

from discovery_agent.llm.base import LLMProvider, ModelT

# OpenRouter auto-routes a given model id across multiple backing providers
# (observed: DeepInfra, AkashML for openai/gpt-oss-20b). Empty content with
# finish_reason="stop" recurs intermittently and isn't tied to prompt length
# or schema -- confirmed by replaying the exact failing prompt directly and
# getting a clean response, so it's provider-routing variance, not something
# to fix by changing the request. A bounded retry is the honest mitigation.
MAX_RETRIES = 3


class OpenRouterProvider(LLMProvider):
    def __init__(self, model: str = "openai/gpt-oss-20b", api_key: str | None = None):
        self.model = model
        self.client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=api_key or os.environ.get("OPENROUTER_API_KEY"),
        )

    def complete(self, prompt: str, schema: type[ModelT]) -> ModelT:
        json_schema = schema.model_json_schema()
        json_schema["additionalProperties"] = False

        last_exc: Exception | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": schema.__name__, "schema": json_schema, "strict": True},
                },
                temperature=0,
                max_tokens=1024,
                # gpt-oss is a reasoning model -- it can spend its whole token
                # budget on chain-of-thought before ever emitting the JSON if
                # left at the default effort, observed in practice against the
                # real (long) prompt here even though a short test prompt was
                # fine. This task doesn't need heavy reasoning.
                reasoning_effort="low",
            )
            choice = response.choices[0]
            content = choice.message.content
            if content:
                try:
                    return schema.model_validate_json(content)
                except Exception as exc:
                    last_exc = ValueError(
                        f"OpenRouter returned content that doesn't match {schema.__name__} schema: {content!r}"
                    )
                    last_exc.__cause__ = exc
                    continue
            last_exc = ValueError(
                f"OpenRouter returned no content (finish_reason={choice.finish_reason!r}, "
                f"provider routing variance -- attempt {attempt}/{MAX_RETRIES})"
            )
            print(f"[openrouter] {last_exc}, retrying")

        raise last_exc
