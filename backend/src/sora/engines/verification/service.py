from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from sora.engines.perception.service import Observation
from sora.engines.skills.manifest import ExpectedOutcome
from sora.schemas import Verdict

VERIFIER_NAME = "deterministic.outcome_matcher"
VERIFIER_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True)
class VerificationResult:
    verdict: Verdict
    evidence: dict[str, Any]
    verifier: str = VERIFIER_NAME
    verifier_version: str = VERIFIER_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "evidence": self.evidence,
            "verifier": self.verifier,
            "verifier_version": self.verifier_version,
        }


class VerificationService:
    """Compares independent observations with a step's expected outcome."""

    def verify(
        self, expected: ExpectedOutcome, observation: Observation | None
    ) -> VerificationResult:
        evidence: dict[str, Any] = {
            "expected": expected.model_dump(mode="json"),
            "observation": observation.payload if observation else None,
            "observation_hash": observation.payload_hash if observation else None,
            "observation_source": observation.source if observation else None,
            "checks": [],
        }
        if observation is None:
            evidence["checks"].append("no observation available")
            return VerificationResult("uncertain", evidence)

        payload = observation.payload
        checks: list[str] = evidence["checks"]
        if payload.get("accessible") is False:
            checks.append(f"observation inaccessible: {payload.get('error_code')}")
            return VerificationResult("uncertain", evidence)

        exists = bool(payload.get("exists"))
        is_file = bool(payload.get("is_file"))
        is_dir = bool(payload.get("is_dir"))

        if expected.type == "path_exists":
            checks.append("path exists")
            return VerificationResult("verified" if exists else "failed", evidence)
        if expected.type == "path_missing":
            checks.append("path does not exist")
            return VerificationResult("verified" if not exists else "failed", evidence)
        if expected.type == "directory_listed":
            checks.append("path exists and is a directory")
            return VerificationResult("verified" if exists and is_dir else "failed", evidence)
        if expected.type == "file_contains":
            if expected.text is None:
                checks.append("file_contains requires expected text")
                return VerificationResult("uncertain", evidence)
            if not exists or not is_file:
                checks.append("expected text in file, but file does not exist")
                return VerificationResult("failed", evidence)
            excerpt = payload.get("text_excerpt")
            if not isinstance(excerpt, str):
                checks.append("file content could not be read")
                return VerificationResult("failed", evidence)
            if expected.text in excerpt:
                checks.append("expected text found in observed file content")
                return VerificationResult("verified", evidence)
            if payload.get("text_truncated") is True:
                checks.append("expected text not in observed prefix; file was truncated")
                return VerificationResult("uncertain", evidence)
            checks.append("expected text not found in observed file content")
            return VerificationResult("failed", evidence)

        if expected.type == "foreground_window_observed":
            checks.append("foreground window identity observed")
            return VerificationResult(
                "verified" if payload.get("accessible") is True else "uncertain", evidence
            )
        if expected.type == "process_list_observed":
            checks.append("bounded process list observed")
            return VerificationResult(
                "verified" if isinstance(payload.get("processes"), list) else "uncertain",
                evidence,
            )
        if expected.type in ("process_running", "process_stopped"):
            running = payload.get("running")
            want_running = expected.type == "process_running"
            checks.append(
                f"process {expected.process_name}: expected {'running' if want_running else 'stopped'}"
            )
            return VerificationResult(
                "verified" if running is want_running else "failed", evidence
            )
        if expected.type == "python_exit":
            code = payload.get("return_code")
            checks.append("observed exit status for the reviewed Python process")
            if type(code) is not int:
                return VerificationResult("uncertain", evidence)
            return VerificationResult("verified" if code == expected.return_code else "failed", evidence)

        if expected.type == "terminal_exit_code":
            checks.append("fresh read-only terminal probe returned expected code")
            matched = (
                payload.get("probe") == expected.terminal_probe
                and payload.get("return_code") == expected.return_code
                and payload.get("timed_out") is False
            )
            return VerificationResult("verified" if matched else "failed", evidence)
        if expected.type == "clipboard_observed":
            checks.append("clipboard text was freshly observed")
            return VerificationResult(
                "verified"
                if isinstance(payload.get("sha256"), str)
                and isinstance(payload.get("length"), int)
                else "uncertain",
                evidence,
            )
        if expected.type == "clipboard_matches":
            checks.append("clipboard text matches expected value")
            expected_hash = (
                hashlib.sha256(expected.text.encode("utf-8")).hexdigest()
                if expected.text is not None
                else None
            )
            return VerificationResult(
                "verified" if payload.get("sha256") == expected_hash else "failed",
                evidence,
            )
        if expected.type == "screenshot_captured":
            checks.append("private PNG artifact exists and has a PNG signature")
            matched = payload.get("exists") is True and payload.get("png_valid") is True
            return VerificationResult("verified" if matched else "failed", evidence)
        if expected.type == "ui_controls_observed":
            checks.append("foreground UI Automation tree is accessible")
            matched = payload.get("accessible") is True and isinstance(
                payload.get("elements"), list
            )
            return VerificationResult("verified" if matched else "uncertain", evidence)

        checks.append(f"unsupported expected outcome type: {expected.type}")
        return VerificationResult("uncertain", evidence)
