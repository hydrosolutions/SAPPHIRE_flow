from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter
from sapphire_flow.cli import assign_group_model as agm
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.exceptions import TenantIsolationError
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    ArtifactScope,
    AuditEventType,
    ModelAssignmentStatus,
)
from sapphire_flow.types.ids import (
    CLIMATOLOGY_FALLBACK_MODEL_ID,
    ModelId,
    StationGroupId,
    TenantId,
)
from sapphire_flow.types.model import ModelRecord
from sapphire_flow.types.station import GroupModelAssignment, StationGroup
from sapphire_flow.types.tenant import DEFAULT_TENANT_CODE, DEFAULT_TENANT_ID
from tests.fakes.fake_fi_models import (
    RequirementOnlyFIModel,
    two_branch_fi_input_requirement,
)
from tests.fakes.fake_stores import (
    FakeAuditLogStore,
    FakeModelStore,
    FakeStationGroupStore,
    FakeTenantStore,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pytest

NOW = ensure_utc(datetime(2026, 11, 18, tzinfo=UTC))
MODEL = ModelId("cmal_small")
SCOPED = DeploymentIdentityConfig(
    writable_tenants=frozenset({DEFAULT_TENANT_CODE}), global_admin=False
)
BASE = [
    "--tenant", DEFAULT_TENANT_CODE, "--group-name", "g1",
    "--model", "cmal_small", "--time-step-hours", "24",
]  # fmt: skip


class Rig:
    def __init__(self) -> None:
        self.groups = FakeStationGroupStore()
        self.models = FakeModelStore()
        self.audit = FakeAuditLogStore()
        self.group = StationGroup(
            id=StationGroupId(uuid4()),
            name="g1",
            station_ids=frozenset(),
            created_at=NOW,
            tenant_id=DEFAULT_TENANT_ID,
        )
        self.groups.store_group(self.group)
        self.models.register_model(
            ModelRecord(
                id=MODEL,
                display_name="x",
                artifact_scope=ArtifactScope.GROUP,
                description="",
                created_at=NOW,
            )
        )

    def seed(self, status: ModelAssignmentStatus, hours: int = 24) -> None:
        self.groups.store_group_model_assignment(
            GroupModelAssignment(
                group_id=self.group.id,
                model_id=MODEL,
                time_step=timedelta(hours=hours),
                status=status,
                priority=1,
                created_at=NOW - timedelta(days=3),
            )
        )

    def run(
        self,
        extra: list[str] | None = None,
        *,
        identity: DeploymentIdentityConfig = SCOPED,
        base: list[str] | None = None,
        installed_model: Callable[[ModelId], object | None] | None = None,
    ) -> int:
        args = agm._build_parser().parse_args((base or BASE) + (extra or []))  # pyright: ignore[reportPrivateUsage]
        extra_kwargs: dict[str, object] = (
            {} if installed_model is None else {"installed_model": installed_model}
        )
        return agm.run_assign(
            args,
            identity=identity,
            tenants=FakeTenantStore(),
            groups=self.groups,
            models=self.models,
            audit=self.audit,
            clock=lambda: NOW,
            **extra_kwargs,  # type: ignore[arg-type]
        )

    def assignments(self) -> list[GroupModelAssignment]:
        return list(self.groups.fetch_group_model_assignments(self.group.id))


class TestAssignGroupModel:
    def test_dry_run_prints_change_and_writes_nothing(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rig = Rig()
        assert rig.run() == 0
        out = capsys.readouterr().out
        assert "DRY RUN" in out and "cmal_small" in out and "'g1'" in out
        assert rig.assignments() == []
        assert rig.audit.entries == []

    def test_apply_writes_assignment_and_one_audit_row(self) -> None:
        rig = Rig()
        assert rig.run(["--apply"]) == 0
        (assignment,) = rig.assignments()
        assert assignment.status is ModelAssignmentStatus.ACTIVE
        assert (assignment.time_step, assignment.priority) == (timedelta(days=1), 1)
        (entry,) = rig.audit.entries
        assert entry.event_type is AuditEventType.MODEL_ASSIGNED

    def test_identical_active_rerun_is_noop_and_keeps_created_at(self) -> None:
        rig = Rig()
        rig.seed(ModelAssignmentStatus.ACTIVE)
        assert rig.run(["--apply"]) == 0
        assert rig.assignments()[0].created_at == NOW - timedelta(days=3)
        assert rig.audit.entries == []

    def test_inactive_assignment_is_refused(self) -> None:
        rig = Rig()
        rig.seed(ModelAssignmentStatus.INACTIVE)
        assert rig.run(["--apply"]) == 3
        assert rig.assignments()[0].status is ModelAssignmentStatus.INACTIVE

    def test_unknown_model_is_refused(self) -> None:
        rig = Rig()
        base = [*BASE]
        base[5] = "no_such_model"
        assert rig.run(["--apply"], base=base) == 3
        assert rig.assignments() == []

    def test_installed_model_without_models_row_is_refused(self) -> None:
        # the models row (artifact import) is required even if the class is installed
        rig = Rig()
        rig.models = FakeModelStore()
        assert rig.run(["--apply"]) == 3
        assert rig.assignments() == []

    def test_differing_active_assignment_is_rewritten(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rig = Rig()
        rig.seed(ModelAssignmentStatus.ACTIVE, hours=12)
        assert rig.run() == 0
        assert "REWRITE" in capsys.readouterr().out
        assert rig.assignments()[0].time_step == timedelta(hours=12)
        assert rig.run(["--apply"]) == 0
        (assignment,) = rig.assignments()
        assert assignment.time_step == timedelta(days=1)
        assert len(rig.audit.entries) == 1

    def test_group_in_another_tenant_is_refused(self) -> None:
        rig = Rig()
        rig.groups = FakeStationGroupStore()
        rig.groups.store_group(
            StationGroup(
                id=rig.group.id,
                name="g1",
                station_ids=frozenset(),
                created_at=NOW,
                tenant_id=TenantId(uuid4()),
            )
        )
        assert rig.run(["--apply"]) == 3
        assert rig.assignments() == []

    def test_tenant_mismatch_message_does_not_reveal_foreign_ids(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        foreign = uuid4()

        def raise_mismatch(*args: object, **kwargs: object) -> object:
            raise TenantIsolationError(f"not authorized to write to tenant {foreign}")

        monkeypatch.setattr(agm, "plan_group_assignment", raise_mismatch)
        assert Rig().run(["--apply"]) == 3
        out = capsys.readouterr().out
        assert "--tenant" in out
        assert str(foreign) not in out

    def test_unknown_group_is_refused(self) -> None:
        rig = Rig()
        base = [*BASE]
        base[3] = "nope"
        assert rig.run(base=base) == 3

    def test_tenant_not_writable_is_usage_error(self) -> None:
        rig = Rig()
        other = DeploymentIdentityConfig(
            writable_tenants=frozenset({"other"}), global_admin=False
        )
        assert rig.run(identity=other) == 2

    def test_fallback_priority_invariant_is_usage_error(self) -> None:
        rig = Rig()
        base = [*BASE]
        base[5] = str(CLIMATOLOGY_FALLBACK_MODEL_ID)
        code = rig.run(base=base)
        assert code == 2
        assert rig.assignments() == []


class TestTwoBranchModelAssignment:
    def _adapter(self, *, primary_only: bool = False) -> ForecastInterfaceAdapter:
        return ForecastInterfaceAdapter(
            RequirementOnlyFIModel(
                two_branch_fi_input_requirement(primary_only=primary_only)
            )
        )

    def test_24h_assignment_is_refused(self) -> None:
        rig = Rig()
        adapter = self._adapter()
        assert rig.run(["--apply"], installed_model=lambda _id: adapter) == 3
        assert rig.assignments() == []

    def test_assignment_at_the_primary_step_is_accepted(self) -> None:
        rig = Rig()
        adapter = self._adapter()
        base = [*BASE]
        base[7] = "3"
        assert rig.run(["--apply"], base=base, installed_model=lambda _id: adapter) == 0
        (assignment,) = rig.assignments()
        assert assignment.time_step == timedelta(hours=3)

    def test_single_branch_model_keeps_any_step(self) -> None:
        rig = Rig()
        adapter = self._adapter(primary_only=True)
        assert rig.run(["--apply"], installed_model=lambda _id: adapter) == 0
        assert len(rig.assignments()) == 1

    def test_main_wires_the_installed_model_into_the_refusal(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        rig = Rig()
        adapter = self._adapter()

        class _Conn:
            def __enter__(self) -> _Conn:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

        class _Engine:
            def begin(self) -> _Conn:
                return _Conn()

        monkeypatch.setenv("SAPPHIRE_CONFIG", str(tmp_path / "config.toml"))
        monkeypatch.setattr(agm, "load_deployment_identity_config", lambda _p: SCOPED)
        monkeypatch.setattr(agm, "create_engine_from_env", lambda: _Engine())
        monkeypatch.setattr(agm, "PgTenantStore", lambda _conn: FakeTenantStore())
        monkeypatch.setattr(agm, "PgStationGroupStore", lambda _conn, **_kw: rig.groups)
        monkeypatch.setattr(agm, "PgModelStore", lambda _conn: rig.models)
        monkeypatch.setattr(agm, "PgAuditLogStore", lambda _conn: rig.audit)
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda: {MODEL: adapter},
        )

        assert agm.main([*BASE, "--apply"]) == 3
        assert rig.assignments() == []
