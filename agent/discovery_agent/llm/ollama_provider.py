import ollama

from discovery_agent.llm.base import LLMProvider, ModelT


class OllamaProvider(LLMProvider):
    def __init__(self, model: str = "qwen2.5:7b-instruct", host: str | None = None):
        self.model = model
        self.client = ollama.Client(host=host) if host else ollama.Client()

    def complete(self, prompt: str, schema: type[ModelT]) -> ModelT:
        response = self.client.chat(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            format=schema.model_json_schema(),
            options={"temperature": 0},
        )
        content = response["message"]["content"]
        try:
            return schema.model_validate_json(content)
        except Exception as exc:
            raise ValueError(f"Ollama returned content that doesn't match {schema.__name__} schema: {content!r}") from exc
