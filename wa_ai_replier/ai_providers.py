from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from .config import ProviderConfig
from .prompt_builder import clean_reply


class AIProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderSpec:
    key: str
    label: str
    kind: str
    default_base_url: str
    env_var: str = ""
    example_model: str = ""
    requires_api_key: bool = True
    supports_model_listing: bool = False
    # Offered in the model dropdown when the provider has no listing endpoint.
    suggested_models: tuple[str, ...] = ()
    notes: str = ""


PROVIDER_SPECS: dict[str, ProviderSpec] = {
    "ollama": ProviderSpec(
        key="ollama",
        label="Ollama local",
        kind="ollama",
        default_base_url="http://localhost:11434",
        example_model="llama3.1",
        requires_api_key=False,
        supports_model_listing=True,
        notes="Runs entirely on this machine. Start Ollama, then use Scan models. No API key needed.",
    ),
    "openai": ProviderSpec(
        key="openai",
        label="OpenAI",
        kind="openai_compatible",
        default_base_url="https://api.openai.com/v1",
        env_var="OPENAI_API_KEY",
        example_model="gpt-4o-mini",
        supports_model_listing=True,
        notes="Add your OpenAI key, then use Scan models to load the list your key can access.",
    ),
    "openrouter": ProviderSpec(
        key="openrouter",
        label="OpenRouter",
        kind="openai_compatible",
        default_base_url="https://openrouter.ai/api/v1",
        env_var="OPENROUTER_API_KEY",
        example_model="openai/gpt-4o-mini",
        supports_model_listing=True,
        notes="One key, many models. Model names are namespaced, e.g. anthropic/claude-3.5-sonnet.",
    ),
    "groq": ProviderSpec(
        key="groq",
        label="Groq",
        kind="openai_compatible",
        default_base_url="https://api.groq.com/openai/v1",
        env_var="GROQ_API_KEY",
        example_model="llama-3.1-8b-instant",
        supports_model_listing=True,
        notes="Very fast hosted inference. Use Scan models after adding your key.",
    ),
    "mistral": ProviderSpec(
        key="mistral",
        label="Mistral",
        kind="openai_compatible",
        default_base_url="https://api.mistral.ai/v1",
        env_var="MISTRAL_API_KEY",
        example_model="mistral-small-latest",
        supports_model_listing=True,
        notes="Use Scan models after adding your key to see what your account can call.",
    ),
    "anthropic": ProviderSpec(
        key="anthropic",
        label="Anthropic Claude",
        kind="anthropic",
        default_base_url="https://api.anthropic.com/v1",
        env_var="ANTHROPIC_API_KEY",
        example_model="claude-haiku-4-5-20251001",
        suggested_models=(
            "claude-opus-5",
            "claude-sonnet-5",
            "claude-haiku-4-5-20251001",
        ),
        notes="Anthropic has no public model-list endpoint, so pick or type a model name.",
    ),
    "google": ProviderSpec(
        key="google",
        label="Google Gemini",
        kind="gemini",
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        env_var="GOOGLE_API_KEY",
        example_model="gemini-1.5-flash",
        suggested_models=("gemini-1.5-flash", "gemini-1.5-pro", "gemini-2.0-flash"),
        notes="Type a Gemini model name. The key is sent as a query parameter, per Google's API.",
    ),
    "cohere": ProviderSpec(
        key="cohere",
        label="Cohere",
        kind="cohere",
        default_base_url="https://api.cohere.com/v2",
        env_var="COHERE_API_KEY",
        example_model="command-r-plus",
        suggested_models=("command-r-plus", "command-r", "command-a-03-2025"),
        notes="Type a Cohere model name; the v2 chat endpoint is used.",
    ),
    "custom_openai": ProviderSpec(
        key="custom_openai",
        label="Custom OpenAI-compatible",
        kind="openai_compatible",
        default_base_url="http://localhost:8000/v1",
        env_var="",
        example_model="local-model",
        requires_api_key=False,
        supports_model_listing=True,
        notes="Point this at any server that speaks the OpenAI chat-completions API (LM Studio, vLLM, llama.cpp).",
    ),
}


def provider_options() -> list[tuple[str, str]]:
    return [(key, spec.label) for key, spec in PROVIDER_SPECS.items()]


def provider_label_to_key(label_or_key: str) -> str:
    if label_or_key in PROVIDER_SPECS:
        return label_or_key
    for key, spec in PROVIDER_SPECS.items():
        if spec.label == label_or_key:
            return key
    return "ollama"


def provider_label(key: str) -> str:
    return PROVIDER_SPECS.get(key, PROVIDER_SPECS["ollama"]).label


def provider_spec(key: str) -> ProviderSpec:
    return PROVIDER_SPECS.get(key, PROVIDER_SPECS["ollama"])


def suggested_models(key: str) -> list[str]:
    """Model names to pre-fill the dropdown with before any live scan."""
    spec = provider_spec(key)
    names = list(spec.suggested_models) or ([spec.example_model] if spec.example_model else [])
    return names


def provider_from_config(config: ProviderConfig) -> "BaseChatClient":
    spec = PROVIDER_SPECS.get(config.provider, PROVIDER_SPECS["ollama"])
    if spec.kind == "ollama":
        return OllamaClient(config)
    if spec.kind == "openai_compatible":
        return OpenAICompatibleClient(config, spec)
    if spec.kind == "anthropic":
        return AnthropicClient(config, spec)
    if spec.kind == "gemini":
        return GeminiClient(config, spec)
    if spec.kind == "cohere":
        return CohereClient(config, spec)
    raise AIProviderError(f"Unsupported provider: {config.provider}")


class BaseChatClient:
    def __init__(self, config: ProviderConfig, spec: ProviderSpec):
        self.config = config
        self.spec = spec

    @property
    def model(self) -> str:
        model = self.config.model.strip() or self.spec.example_model
        if not model:
            raise AIProviderError("Choose a model first.")
        return model

    @property
    def api_key(self) -> str:
        return self.config.api_key.strip() or os.environ.get(self.spec.env_var, "").strip()

    @property
    def base_url(self) -> str:
        return (self.config.base_url or self.spec.default_base_url).rstrip("/")

    @property
    def request_timeout(self) -> int:
        return max(30, int(getattr(self.config, "request_timeout_seconds", 240) or 240))

    def generate(self, messages: list[dict[str, str]]) -> str:
        raise NotImplementedError

    def _require_api_key(self) -> str:
        key = self.api_key
        if key:
            return key
        hint = f" Set it on the AI tab or in the {self.spec.env_var} environment variable." if self.spec.env_var else ""
        raise AIProviderError(f"Missing API key for {self.spec.label}.{hint}")

    def _post(self, url: str, **kwargs) -> dict:
        return _request_json("POST", url, self.spec.label, timeout=self.request_timeout, **kwargs)


class OllamaClient(BaseChatClient):
    def __init__(self, config: ProviderConfig):
        super().__init__(config, PROVIDER_SPECS["ollama"])

    def generate(self, messages: list[dict[str, str]]) -> str:
        payload = self._post(
            f"{self.base_url}/api/chat",
            json={
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {
                    "temperature": self.config.temperature,
                    "num_predict": self.config.max_tokens,
                },
            },
        )
        message = payload.get("message")
        if not isinstance(message, dict):
            raise AIProviderError(f"Ollama returned an unexpected response: {_preview(payload)}")
        return clean_reply(str(message.get("content", "") or ""))


class OpenAICompatibleClient(BaseChatClient):
    def generate(self, messages: list[dict[str, str]]) -> str:
        headers = {"Content-Type": "application/json"}
        if self.spec.requires_api_key:
            headers["Authorization"] = f"Bearer {self._require_api_key()}"
        elif self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = self._post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json={
                "model": self.model,
                "messages": messages,
                "temperature": self.config.temperature,
                "max_tokens": self.config.max_tokens,
            },
        )
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise AIProviderError(f"{self.spec.label} returned no choices: {_preview(payload)}")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if content is None:
            raise AIProviderError(f"{self.spec.label} returned an empty message: {_preview(payload)}")
        if isinstance(content, list):  # some gateways return content blocks
            content = "".join(
                str(block.get("text", "")) for block in content if isinstance(block, dict)
            )
        return clean_reply(str(content))


class AnthropicClient(BaseChatClient):
    def generate(self, messages: list[dict[str, str]]) -> str:
        api_key = self._require_api_key()
        system = "\n\n".join(
            str(message.get("content", ""))
            for message in messages
            if message.get("role") == "system"
        ).strip()
        anthropic_messages = [
            {"role": "assistant" if item.get("role") == "assistant" else "user", "content": item.get("content", "")}
            for item in messages
            if item.get("role") != "system"
        ]
        if not anthropic_messages:
            raise AIProviderError("Anthropic needs at least one non-system message.")
        body = {
            "model": self.model,
            "messages": anthropic_messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
        if system:  # the API rejects an empty system string
            body["system"] = system
        payload = self._post(
            f"{self.base_url}/messages",
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            json=body,
        )
        chunks = payload.get("content", [])
        if not isinstance(chunks, list):
            raise AIProviderError(f"Anthropic returned an unexpected response: {_preview(payload)}")
        text = "".join(
            str(chunk.get("text", ""))
            for chunk in chunks
            if isinstance(chunk, dict) and chunk.get("type") == "text"
        )
        return clean_reply(text)


class GeminiClient(BaseChatClient):
    def generate(self, messages: list[dict[str, str]]) -> str:
        api_key = self._require_api_key()
        system_parts = [
            {"text": str(item.get("content", ""))}
            for item in messages
            if item.get("role") == "system" and str(item.get("content", "")).strip()
        ]
        contents = []
        for item in messages:
            if item.get("role") == "system":
                continue
            role = "model" if item.get("role") == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": str(item.get("content", ""))}]})
        if not contents:
            raise AIProviderError("Gemini needs at least one non-system message.")
        body = {
            "contents": contents,
            "generationConfig": {
                "temperature": self.config.temperature,
                "maxOutputTokens": self.config.max_tokens,
            },
        }
        if system_parts:  # omitted entirely when empty; the API rejects a blank instruction
            body["systemInstruction"] = {"parts": system_parts}
        payload = self._post(
            f"{self.base_url}/models/{self.model}:generateContent",
            params={"key": api_key},
            json=body,
        )
        candidates = payload.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            blocked = payload.get("promptFeedback", {})
            if blocked:
                raise AIProviderError(f"Gemini blocked the request: {_preview(blocked)}")
            raise AIProviderError(f"Gemini returned no candidates: {_preview(payload)}")
        parts = candidates[0].get("content", {}).get("parts", []) if isinstance(candidates[0], dict) else []
        text = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))
        return clean_reply(text)


class CohereClient(BaseChatClient):
    def generate(self, messages: list[dict[str, str]]) -> str:
        api_key = self._require_api_key()
        payload = self._post(
            f"{self.base_url}/chat",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": self.model,
                "messages": messages,
                "temperature": self.config.temperature,
                "max_tokens": self.config.max_tokens,
            },
        )
        message = payload.get("message")
        content = message.get("content", []) if isinstance(message, dict) else None
        if content is None:
            raise AIProviderError(f"Cohere returned an unexpected response: {_preview(payload)}")
        if isinstance(content, list):
            return clean_reply(
                "".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
            )
        return clean_reply(str(content))


def discover_ollama_models(base_url: str = "http://localhost:11434") -> list[str]:
    models: set[str] = set()
    models.update(_discover_ollama_from_server(base_url))
    models.update(_discover_ollama_from_files())
    return sorted(models, key=str.lower)


def list_provider_models(config: ProviderConfig) -> list[str]:
    spec = PROVIDER_SPECS.get(config.provider, PROVIDER_SPECS["ollama"])
    if spec.kind == "ollama":
        return discover_ollama_models(config.base_url or spec.default_base_url)
    if not spec.supports_model_listing:
        raise AIProviderError(
            f"{spec.label} does not expose a model list. Type the model name manually "
            f"(for example {spec.example_model})."
        )
    api_key = config.api_key.strip() or os.environ.get(spec.env_var, "").strip()
    if spec.requires_api_key and not api_key:
        raise AIProviderError(f"Add your {spec.label} API key before listing models.")
    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    base = (config.base_url or spec.default_base_url).rstrip("/")
    payload = _request_json("GET", f"{base}/models", spec.label, headers=headers, timeout=30)
    models = payload.get("data", [])
    if not isinstance(models, list):
        raise AIProviderError(f"{spec.label} returned an unexpected model list: {_preview(payload)}")
    names = [str(item.get("id")) for item in models if isinstance(item, dict) and item.get("id")]
    return sorted(set(names), key=str.lower)


def _discover_ollama_from_server(base_url: str) -> list[str]:
    try:
        response = requests.get(f"{base_url.rstrip('/')}/api/tags", timeout=2.5)
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return []
    models = payload.get("models", [])
    return [str(item.get("name")) for item in models if isinstance(item, dict) and item.get("name")]


def _discover_ollama_from_files() -> list[str]:
    roots = []
    env_root = os.environ.get("OLLAMA_MODELS")
    if env_root:
        roots.append(Path(env_root))
    roots.append(Path.home() / ".ollama" / "models")

    names: set[str] = set()
    for root in roots:
        manifests = root / "manifests"
        if not manifests.exists():
            continue
        for file_path in manifests.rglob("*"):
            if not file_path.is_file():
                continue
            name = _model_name_from_manifest_path(manifests, file_path)
            if name:
                names.add(name)
    return sorted(names, key=str.lower)


def _model_name_from_manifest_path(manifests_root: Path, file_path: Path) -> str:
    try:
        parts = file_path.relative_to(manifests_root).parts
    except ValueError:
        return ""
    if len(parts) < 3:
        return ""
    namespace = parts[-3]
    model = parts[-2]
    tag = parts[-1]
    if namespace == "library":
        return f"{model}:{tag}"
    return f"{namespace}/{model}:{tag}"


def _request_json(method: str, url: str, label: str, **kwargs) -> dict:
    """Do an HTTP call and always surface a readable AIProviderError on failure."""
    try:
        response = requests.request(method, url, **kwargs)
    except requests.Timeout as exc:
        raise AIProviderError(
            f"{label} timed out after {kwargs.get('timeout')}s. Raise 'AI timeout seconds' or pick a smaller model."
        ) from exc
    except requests.ConnectionError as exc:
        raise AIProviderError(
            f"Could not reach {label} at {url}. Check the base URL, your connection, "
            "and that the server is running."
        ) from exc
    except requests.RequestException as exc:
        raise AIProviderError(f"{label} request failed: {exc}") from exc

    if response.status_code >= 400:
        raise AIProviderError(f"{label} returned HTTP {response.status_code}: {_http_detail(response)}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise AIProviderError(
            f"{label} returned a non-JSON response: {response.text[:300]}"
        ) from exc
    if not isinstance(payload, dict):
        raise AIProviderError(f"{label} returned an unexpected response: {_preview(payload)}")
    return payload


def _http_detail(response: requests.Response) -> str:
    """Pull the provider's own error message out of the body when there is one."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:300].strip() or response.reason
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])[:300]
        if isinstance(error, str):
            return error[:300]
        for key in ("message", "detail", "msg"):
            if body.get(key):
                return str(body[key])[:300]
    return _preview(body)


def _preview(value: object) -> str:
    return str(value)[:300]
