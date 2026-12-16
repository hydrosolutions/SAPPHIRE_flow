from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
GATE = "needs.scope.outputs.docs_site_only != 'true'"
GATED = (
    "unit",
    "unit-coverage",
    "wheel-only-guard",
    "integration-shard",
    "integration",
    "build-image-and-scan",
    "aquacast-release-image-proof",
)


@pytest.fixture(scope="module")
def jobs() -> dict[str, dict[str, Any]]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    return workflow["jobs"]


def needs(job: dict[str, Any]) -> list[str]:
    value = job.get("needs", [])
    return [value] if isinstance(value, str) else list(value)


class TestDocsSiteLane:
    def test_scope_job_is_never_skipped(self, jobs: dict[str, dict[str, Any]]) -> None:
        # A skipped `scope` would skip every dependent job on pushes to main.
        assert "if" not in jobs["scope"]

    @pytest.mark.parametrize("name", GATED)
    def test_heavy_job_waits_for_scope_and_honours_it(
        self, jobs: dict[str, dict[str, Any]], name: str
    ) -> None:
        assert "scope" in needs(jobs[name])
        assert GATE in str(jobs[name]["if"])

    def test_integration_aggregate_still_runs_through_failures(
        self, jobs: dict[str, dict[str, Any]]
    ) -> None:
        assert "always()" in str(jobs["integration"]["if"])

    def test_only_the_scope_gate_can_skip_a_heavy_job(
        self, jobs: dict[str, dict[str, Any]]
    ) -> None:
        # Pushes get docs_site_only=false from tools/ci_scope.py, so the gate is true.
        for name in GATED:
            condition = str(jobs[name]["if"]).replace("always() && ", "")
            assert condition.strip("${} ") == GATE

    def test_attestation_does_not_depend_on_scope(
        self, jobs: dict[str, dict[str, Any]]
    ) -> None:
        assert "scope" not in needs(jobs["ci-attest"])

    def test_scope_receives_the_event_name(
        self, jobs: dict[str, dict[str, Any]]
    ) -> None:
        run = "".join(str(step.get("run", "")) for step in jobs["scope"]["steps"])
        assert '--event "$EVENT_NAME"' in run

    def test_lint_is_never_gated(self, jobs: dict[str, dict[str, Any]]) -> None:
        assert "if" not in jobs["lint"]
        assert "scope" not in needs(jobs["lint"])
