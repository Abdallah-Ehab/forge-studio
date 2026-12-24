"""Model configuration: `~/.config/forge/models.yaml`, plus a per-project choice of model.

    default: claude
    roles:
      routine: local          # cheaper model for routine edits
    models:
      claude: {provider: anthropic, model: claude-opus-5-6, effort: high}
      local: {provider: openai_compatible, model: my-model, base_url: "http://localhost:11434/v1"}

Keys never go in this file. They come from an environment variable or the OS keyring
(service "forge", user = the variable's name).
"""

import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import keyring
import keyring.errors
import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from forge_orchestrator.llm import LLMProvider, NoModelConfigured, ProviderError

KEYRING_SERVICE = "forge"
KEY_ENV = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
}
LOOPBACK = ("localhost", "127.0.0.1", "::1")


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["anthropic", "openai", "gemini", "openai_compatible"]
    model: str
    effort: str | None = None
    vision: bool | None = None
    thinking: bool | None = None
    max_context: int | None = None
    max_output_tokens: int | None = None
    fallbacks: bool | None = None  # anthropic: retry safety refusals on another Claude model
    base_url: str | None = None  # openai_compatible only
    api_key_env: str | None = None  # openai_compatible only

    @model_validator(mode="after")
    def _check(self) -> "ModelConfig":
        if self.provider != "openai_compatible" and (self.base_url or self.api_key_env):
            raise ValueError("base_url and api_key_env are only for openai_compatible")
        if self.provider != "anthropic" and self.fallbacks is not None:
            raise ValueError("fallbacks is only for anthropic")
        if self.api_key_env and self.base_url:
            url = urlsplit(self.base_url)
            if url.scheme != "https" and url.hostname not in LOOPBACK:
                raise ValueError("a remote base_url that needs a key must use https")
        return self


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default: str
    roles: dict[str, str] = {}
    models: dict[str, ModelConfig]

    @model_validator(mode="after")
    def _names_exist(self) -> "ModelsConfig":
        for name in (self.default, *self.roles.values()):
            if name not in self.models:
                raise ValueError(f"no model named {name!r}")
        return self

    def choose(self, role: str | None = None, project_choice: str | None = None) -> ModelConfig:
        """Pick a model. A project may only name one of the user's own models.

        Project folders can come from other people, so they must not be able to set a base_url or a
        key variable: that would let them send the user's key anywhere.
        """
        name = project_choice or self.roles.get(role or "", self.default)
        if name not in self.models:
            raise ProviderError("config", f"The project asks for model {name!r}, which isn't in models.yaml")
        return self.models[name]


def config_path() -> Path:
    if own := os.environ.get("FORGE_CONFIG_DIR"):  # like all other settings; tests rely on it
        return Path(own).expanduser() / "models.yaml"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "forge" / "models.yaml"


def load_config(path: Path | None = None) -> ModelsConfig:
    path = path or config_path()
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        return ModelsConfig.model_validate(data)
    except FileNotFoundError as exc:
        raise NoModelConfigured(f"No model is configured. Create {path}") from exc
    except yaml.YAMLError as exc:
        raise ProviderError("config", f"{path} isn't valid YAML") from exc
    except ValidationError as exc:
        # Leave out the input values: someone may have pasted a key into the file.
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'file'}: {e['msg']}" for e in exc.errors(include_input=False)
        )
        raise ProviderError("config", f"{path}: {problems}") from None


def find_key(names: tuple[str, ...]) -> str | None:
    for name in names:
        if value := os.environ.get(name):
            return value
    for name in names:
        try:
            if value := keyring.get_password(KEYRING_SERVICE, name):
                return value
        except keyring.errors.KeyringError:
            return None
    return None


def create_provider(config: ModelConfig, http_client: Any = None) -> LLMProvider:
    names = (config.api_key_env,) if config.api_key_env else KEY_ENV.get(config.provider, ())
    key = find_key(names)
    if names and not key:
        raise ProviderError(
            "config",
            f"No API key for {config.provider}. Set {names[0]}, or run: "
            f"keyring set {KEYRING_SERVICE} {names[0]}",
        )
    fields = ("effort", "vision", "thinking", "max_context", "max_output_tokens", "fallbacks", "base_url")
    options = {name: value for name in fields if (value := getattr(config, name)) is not None}
    options["http_client"] = http_client
    match config.provider:
        case "anthropic":
            from forge_orchestrator.providers.anthropic import AnthropicProvider

            return AnthropicProvider(config.model, key or "", **options)
        case "openai":
            from forge_orchestrator.providers.openai import OpenAIProvider

            return OpenAIProvider(config.model, key or "", **options)
        case "gemini":
            from forge_orchestrator.providers.gemini import GeminiProvider

            return GeminiProvider(config.model, key or "", **options)
        case "openai_compatible":
            from forge_orchestrator.providers.openai_compatible import OpenAICompatibleProvider

            return OpenAICompatibleProvider(config.model, key, **options)
