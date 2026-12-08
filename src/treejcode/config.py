"""Configuration loaded from the current environment and project .env file."""

from __future__ import annotations

import os
from typing import Literal, Self

from dotenv.main import DotEnv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_PROVIDER_MODELS = {"anthropic": "claude-sonnet-4-6", "openai": "gpt-4o"}
_ENV_FIELDS = {
    "provider": "TREEJCODE_PROVIDER",
    "model": "TREEJCODE_MODEL",
    "base_url": "TREEJCODE_BASE_URL",
    "max_tokens": "TREEJCODE_MAX_TOKENS",
    "thinking_enabled": "TREEJCODE_THINKING_ENABLED",
    "thinking_budget": "TREEJCODE_THINKING_BUDGET",
    "system_prompt": "TREEJCODE_SYSTEM_PROMPT",
    "connect_timeout_seconds": "TREEJCODE_CONNECT_TIMEOUT",
    "read_timeout_seconds": "TREEJCODE_READ_TIMEOUT",
}


class LLMConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    provider: Literal["anthropic", "openai"] = "anthropic"
    model: str = Field(default_factory=lambda data: _PROVIDER_MODELS[data["provider"]])
    base_url: str = Field(default_factory=lambda data: f"https://api.{data['provider']}.com")
    api_key: str = Field(default="", repr=False)
    max_tokens: int = 4096
    thinking_enabled: bool = False
    thinking_budget: int = 2048
    system_prompt: str = "You are treeJcode, a helpful AI coding assistant."
    connect_timeout_seconds: float = 10.0
    read_timeout_seconds: float = 120.0
    write_timeout_seconds: float = 30.0
    pool_timeout_seconds: float = 10.0

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, value: str) -> str:
        return value.rstrip("/")

    @model_validator(mode="after")
    def validate_thinking_budget(self) -> Self:
        if (
            self.provider == "anthropic"
            and self.thinking_enabled
            and self.max_tokens <= self.thinking_budget
        ):
            raise ValueError("max_tokens must be greater than thinking_budget")
        return self


class AppConfig(BaseModel):
    llm: LLMConfig

    @classmethod
    def from_env(cls) -> Self:
        """Read .env defaults without changing the process environment."""
        defaults = DotEnv(".env", override=False, encoding="utf-8").dict()
        settings = {key: value for key, value in defaults.items() if value is not None}
        settings.update(os.environ)
        values = {field: settings[key] for field, key in _ENV_FIELDS.items() if key in settings}

        provider = values.get("provider", "anthropic")
        values["api_key"] = (
            settings.get("TREEJCODE_API_KEY") or settings.get(f"{provider.upper()}_API_KEY") or ""
        )
        return cls(llm=LLMConfig.model_validate(values))
