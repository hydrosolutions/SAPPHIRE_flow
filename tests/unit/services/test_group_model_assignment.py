from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.services.group_model_assignment import (
    AssignmentAction,
    AssignmentPlan,
    AssignmentRefusedError,
    plan_group_assignment,
)
from sapphire_flow.services.write_principal import resolve_run_principal
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import ArtifactScope
from sapphire_flow.types.ids import ModelId, StationGroupId
from sapphire_flow.types.model import ModelRecord
from sapphire_flow.types.station import StationGroup
from sapphire_flow.types.tenant import DEFAULT_TENANT_CODE, DEFAULT_TENANT_ID
from tests.fakes.fake_stores import (
    FakeModelStore,
    FakeStationGroupStore,
    FakeTenantStore,
)

NOW = ensure_utc(datetime(2026, 12, 15, tzinfo=UTC))
MODEL = ModelId("two_branch")
PRIMARY = frozenset({timedelta(hours=3)})


def _plan(time_step: timedelta, primary: frozenset[timedelta] | None) -> AssignmentPlan:
    groups = FakeStationGroupStore()
    groups.store_group(
        StationGroup(
            id=StationGroupId(uuid4()),
            name="g1",
            station_ids=frozenset(),
            created_at=NOW,
            tenant_id=DEFAULT_TENANT_ID,
        )
    )
    models = FakeModelStore()
    models.register_model(
        ModelRecord(
            id=MODEL,
            display_name="x",
            artifact_scope=ArtifactScope.GROUP,
            description="",
            created_at=NOW,
        )
    )
    identity = DeploymentIdentityConfig(
        writable_tenants=frozenset({DEFAULT_TENANT_CODE}), global_admin=False
    )
    principal = resolve_run_principal(
        FakeTenantStore(), identity, tenant_code=DEFAULT_TENANT_CODE, operator=None
    )
    assert principal.tenant_id is not None
    return plan_group_assignment(
        tenant_id=principal.tenant_id,
        group_name="g1",
        model_id=MODEL,
        time_step=time_step,
        priority=1,
        groups=groups,
        models=models,
        principal=principal,
        clock=lambda: NOW,
        primary_time_steps=primary,
    )


class TestPrimaryTimeSteps:
    def test_step_outside_the_primary_is_refused(self) -> None:
        with pytest.raises(AssignmentRefusedError, match="primary step"):
            _plan(timedelta(days=1), PRIMARY)

    def test_primary_step_is_accepted(self) -> None:
        plan = _plan(timedelta(hours=3), PRIMARY)
        assert plan.action is AssignmentAction.CREATE

    def test_no_primary_steps_means_no_restriction(self) -> None:
        plan = _plan(timedelta(days=1), None)
        assert plan.time_step == timedelta(days=1)
