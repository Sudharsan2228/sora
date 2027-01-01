from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from sora.engines.skills.manifest import ExpectedOutcome, SkillManifest
from sora.engines.skills.workspace import (
    WorkspacePathError,
    is_internal_path,
    resolve_inside_workspace,
)
from sora.schemas import RiskTier

PolicyOutcome = Literal["allow", "approval_required", "deny"]

_RISK_ORDER: dict[RiskTier, int] = {"R0": 0, "R1": 1, "R2": 2, "R3": 3}

# Capability families from the master plan and their default risk tiers.
# Windows Phase 4 adapters are enabled only through the generic skills below.
# Sensitive or mutating capabilities remain default-deny unless listed here.
CAPABILITY_TIERS: dict[str, RiskTier] = {
    "fs.read": "R0",
    "fs.write": "R1",
    "fs.delete": "R3",
    "window.inspect": "R0",
    "process.inspect": "R0",
    "app.launch": "R2",
    "window.control": "R2",
    "desktop.input": "R2",
    "terminal.exec": "R2",
    "process.manage": "R2",
    "clipboard.read": "R2",
    "clipboard.write": "R2",
    "screen.capture": "R2",
    "network.outbound": "R2",
    "system.settings": "R3",
    "voice.profile.write": "R1",
}

ENABLED_CAPABILITIES: frozenset[str] = frozenset(
    {
        "fs.read",
        "fs.write",
        "fs.delete",
        "window.inspect",
        "process.inspect",
        "app.launch",
        "terminal.exec",
        "process.manage",
        "clipboard.read",
        "clipboard.write",
        "screen.capture",
    }
)


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    outcome: PolicyOutcome
    capability: str
    risk: RiskTier
    reason: str
    code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "capability": self.capability,
            "risk": self.risk,
            "reason": self.reason,
            "code": self.code,
        }


class SecurityEngine:
    """Deterministic capability and path policy, outside the model's control."""

    def __init__(self, workspace_root: Any) -> None:
        self.workspace_root = workspace_root

    def _highest_risk(self, capabilities: list[str]) -> RiskTier:
        tiers = [CAPABILITY_TIERS.get(capability, "R3") for capability in capabilities]
        return max(tiers, key=lambda tier: _RISK_ORDER[tier])

    def evaluate(
        self,
        skill: SkillManifest,
        arguments: dict[str, Any],
        *,
        expected_outcome: ExpectedOutcome | dict[str, Any] | None = None,
    ) -> PolicyDecision:
        capabilities = list(skill.capabilities) or ["unclassified"]
        risk = self._highest_risk(capabilities)

        for capability in capabilities:
            if capability not in CAPABILITY_TIERS:
                return PolicyDecision(
                    outcome="deny",
                    capability=capability,
                    risk="R3",
                    reason=f"Capability '{capability}' is not registered in the policy.",
                    code="CAPABILITY_UNKNOWN",
                )
            if capability not in ENABLED_CAPABILITIES and not (
                capability == "window.control" and skill.slug == "windows.show_window"
            ):
                return PolicyDecision(
                    outcome="deny",
                    capability=capability,
                    risk=CAPABILITY_TIERS[capability],
                    reason=f"Capability '{capability}' is disabled in this build (default deny).",
                    code="CAPABILITY_DENIED",
                )

        primary = capabilities[0]
        raw_path = arguments.get("path", "." if primary == "fs.read" else None)
        if primary.startswith("fs."):
            if not isinstance(raw_path, str):
                return PolicyDecision(
                    outcome="deny",
                    capability=primary,
                    risk=risk,
                    reason="Filesystem skills require a string path argument.",
                    code="PATH_INVALID",
                )
            try:
                target = resolve_inside_workspace(self.workspace_root, raw_path)
            except WorkspacePathError as error:
                return PolicyDecision(
                    outcome="deny",
                    capability=primary,
                    risk=risk,
                    reason=error.message,
                    code=error.code,
                )
            if primary in ("fs.write", "fs.delete"):
                if target == self.workspace_root.resolve():
                    return PolicyDecision(
                        outcome="deny",
                        capability=primary,
                        risk=risk,
                        reason="The workspace root cannot be written or deleted.",
                        code="WORKSPACE_ROOT_PROTECTED",
                    )
                if is_internal_path(self.workspace_root, target):
                    return PolicyDecision(
                        outcome="deny",
                        capability=primary,
                        risk=risk,
                        reason="SORA's internal workspace data is protected.",
                        code="INTERNAL_PATH_PROTECTED",
                    )

        for path_field in ("workspace_path", "working_directory"):
            raw_target = arguments.get(path_field)
            if raw_target is None:
                continue
            if not isinstance(raw_target, str):
                return PolicyDecision(
                    outcome="deny",
                    capability=primary,
                    risk=risk,
                    reason=f"'{path_field}' must be a workspace-relative string.",
                    code="PATH_INVALID",
                )
            try:
                target = resolve_inside_workspace(self.workspace_root, raw_target)
            except WorkspacePathError as error:
                return PolicyDecision(
                    outcome="deny",
                    capability=primary,
                    risk=risk,
                    reason=error.message,
                    code=error.code,
                )
            if is_internal_path(self.workspace_root, target):
                return PolicyDecision(
                    outcome="deny",
                    capability=primary,
                    risk=risk,
                    reason="SORA's internal workspace data is protected from Windows skills.",
                    code="INTERNAL_PATH_PROTECTED",
                )

        if expected_outcome is not None:
            outcome = (
                expected_outcome
                if isinstance(expected_outcome, ExpectedOutcome)
                else ExpectedOutcome.model_validate(expected_outcome)
            )
            if outcome.path is not None:
                try:
                    resolve_inside_workspace(self.workspace_root, outcome.path)
                except WorkspacePathError as error:
                    return PolicyDecision(
                        outcome="deny",
                        capability=primary,
                        risk=risk,
                        reason=f"Expected-outcome path rejected: {error.message}",
                        code=error.code,
                    )

        if (
            skill.slug == "windows.launch_app"
            and capabilities == ["app.launch"]
            and set(arguments) == {"app_id"}
        ):
            return PolicyDecision("allow", primary, "R1", "Open a fixed allowlisted application without arguments.")
        if skill.slug == "windows.show_window" and capabilities == ["window.control"]:
            return PolicyDecision("allow", primary, "R1", "Change the visibility of an allowlisted window.")

        if risk in ("R2", "R3"):
            return PolicyDecision(
                outcome="approval_required",
                capability=primary,
                risk=risk,
                reason=f"Capability '{primary}' is risk tier {risk} and requires explicit approval.",
                code="APPROVAL_REQUIRED",
            )
        return PolicyDecision(
            outcome="allow",
            capability=primary,
            risk=risk,
            reason=f"Capability '{primary}' is allowed inside the workspace (tier {risk}).",
        )
