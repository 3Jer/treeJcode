"""Models shared by permission policy, configuration and approval handlers."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

type PermissionMode = Literal["default", "acceptEdits", "plan", "dontAsk", "bypassPermissions"]
type SandboxMode = Literal["auto_allow", "enabled", "off"]
type PermissionEffect = Literal["allow", "ask", "deny"]
type DecisionAction = Literal["allow", "ask", "deny"]
type ApprovalChoice = Literal["allow_once", "deny", "allow_always"]
type DecisionLayer = Literal[
    "sensitive_path", "blacklist", "path_sandbox", "rule", "mode", "os_sandbox_auto_allow"
]

CYCLE_PERMISSION_MODES: tuple[PermissionMode, ...] = ("default", "acceptEdits", "plan")


class SecurityConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    sandbox_mode: SandboxMode = "auto_allow"
    sandbox_explicit: bool = False
    sandbox_allow_network: bool = False
    sandbox_seccomp: bool = True
    extra_allowed_roots: tuple[str, ...] = ()
    global_config_dir: Path | None = None
    project_config_dir_name: str = ".treejcode"


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    action: DecisionAction
    layer: DecisionLayer
    reason: str
    matched_rule: str | None = None
    suggested_rule: str | None = None
    rewritten_params: dict[str, Any] | None = None
    out_of_sandbox: bool = False


@dataclass(frozen=True, slots=True)
class PermissionRule:
    tool_name: str
    pattern: str
    effect: PermissionEffect
    rule: str


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    request_id: str
    tool_use_id: str
    tool_name: str
    params: dict[str, Any]
    summary: str
    reason: str
    layer: str
    suggested_rule: str | None = None
    out_of_sandbox: bool = False


class ApprovalHandler(Protocol):
    async def request_approval(self, request: PermissionRequest) -> ApprovalChoice: ...


@dataclass(frozen=True, slots=True)
class SandboxStatus:
    configured_mode: SandboxMode
    effective_mode: SandboxMode
    bwrap_available: bool
    seccomp_active: bool
    network_allowed: bool
    fallback_reason: str | None = None
