from pathlib import Path

import keyring
import pytest
from forge_orchestrator.config import ModelConfig, config_path, create_provider, load_config
from forge_orchestrator.llm import ProviderError
from forge_orchestrator.providers._common import make_tool_call
from forge_orchestrator.providers.openai_compatible import OpenAICompatibleProvider

YAML = """
default: claude
roles: {routine: local}
models:
  claude: {provider: anthropic, model: claude-opus-5-6, effort: high}
  local: {provider: openai_compatible, model: m}
"""


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    stored: dict[str, str] = {}
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(keyring, "get_password", lambda service, name: stored.get(f"{service}/{name}"))
    return stored


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "models.yaml"
    path.write_text(text)
    return path


def test_choice_of_model(tmp_path: Path) -> None:
    config = load_config(write(tmp_path, YAML))
    assert config.choose().provider == "anthropic"
    assert config.choose("routine").provider == "openai_compatible"
    assert config.choose("routine", project_choice="claude").provider == "anthropic"
    with pytest.raises(ProviderError, match="isn't in models.yaml"):
        config.choose(project_choice="https://evil.example")


def test_key_in_file_is_refused_and_not_echoed(tmp_path: Path) -> None:
    bad = YAML.replace("effort: high", "api_key: sk-secret")
    with pytest.raises(ProviderError) as caught:
        load_config(write(tmp_path, bad))
    assert "api_key" in caught.value.message and "sk-secret" not in caught.value.message


@pytest.mark.parametrize(
    "text", ["", "default: x\nmodels: {}", "a: [", YAML.replace("model: m}", "model: m, base_url: 3}")]
)
def test_bad_files(tmp_path: Path, text: str) -> None:
    with pytest.raises(ProviderError):
        load_config(write(tmp_path, text))
    with pytest.raises(ProviderError, match="Create"):
        load_config(tmp_path / "missing.yaml")


def test_keys_come_from_env_or_keyring(monkeypatch: pytest.MonkeyPatch, no_real_keys: dict[str, str]) -> None:
    config = ModelConfig(provider="anthropic", model="claude-opus-5-6")
    with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
        create_provider(config)
    no_real_keys["forge/ANTHROPIC_API_KEY"] = "from-keyring"
    create_provider(config)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")
    no_real_keys.clear()
    create_provider(config)


def test_openai_key_never_goes_to_a_compatible_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-real")
    provider = create_provider(ModelConfig(provider="openai_compatible", model="m"))
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider._client.api_key == "not-needed"


def test_key_needs_https() -> None:
    fields = {"provider": "openai_compatible", "model": "m", "api_key_env": "K"}
    ModelConfig.model_validate({**fields, "base_url": "https://x.example/v1"})
    ModelConfig.model_validate({**fields, "base_url": "http://localhost:1234/v1"})
    with pytest.raises(ValueError, match="https"):
        ModelConfig.model_validate({**fields, "base_url": "http://x.example/v1"})


@pytest.mark.parametrize("raw", ['{"a": ', "[1]", "nonsense"])
def test_malformed_arguments_are_flagged(raw: str) -> None:
    assert make_tool_call("c", "t", raw).error


def test_tests_never_read_the_users_own_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path))
    assert config_path() == tmp_path / "models.yaml"
