from __future__ import annotations

from dataclasses import asdict, replace
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from sapphire_flow.config.dhm import DhmBinding, DhmConfig
from sapphire_flow.config.provisional_rating import ProvisionalRatingConfig
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.flows.onboarding_observations import onboarding_capture_scopes
from sapphire_flow.services.provisional_station_admission import (
    admitted_onboarding_bindings,
)
from sapphire_flow.types.enums import StationStatus
from sapphire_flow.types.rating_reference import canonical_content
from tests.unit.adapters.test_dhm import station
from tests.unit.types.test_rating_reference import assumed_reference

if TYPE_CHECKING:
    from sapphire_flow.types.station import StationConfig


def admission_fixture() -> tuple[StationConfig, ProvisionalRatingConfig, DhmConfig]:
    reference = assumed_reference()
    target = replace(
        station(),
        id=reference.station_id,
        tenant_id=reference.tenant_id,
        station_status=StationStatus.ONBOARDING,
        forecast_targets=None,
    )
    opt = ProvisionalRatingConfig(
        tenant_id=target.tenant_id,
        station_id=target.id,
        station_code=target.code,
        model_ids=("fixture-model",),
        reference_content=canonical_content(asdict(reference)),
        reconciliation_days=1,
        evidence_mode="native_capture",
        station_admission="onboarding_evaluation",
    )
    dhm = DhmConfig(
        endpoint=reference.endpoint,
        bindings=(
            DhmBinding(
                network="dhm",
                station_code=target.code,
                api_station_id=reference.api_station_id,
                level_reference="unknown",
                onboarding_station_id=target.id,
            ),
        ),
        max_requests_per_batch=10,
        max_bytes_per_batch=10000,
        max_batch_seconds=30,
    )
    return target, opt, dhm


def test_default_is_not_onboarding_authority() -> None:
    target, opt, dhm = admission_fixture()
    default = opt.model_copy(update={"station_admission": "operational_only"})
    assert admitted_onboarding_bindings([target], (default.to_domain(),), dhm) == ()
    with pytest.raises(ConfigurationError, match="conflicts with rating"):
        onboarding_capture_scopes(
            dhm,
            [target],
            frozenset({target.id}),
            rating_bindings=(default.to_domain(),),
        )


def test_explicit_scope_preserves_raw_capture_and_station_metadata() -> None:
    target, opt, dhm = admission_fixture()
    binding = opt.to_domain()
    assert admitted_onboarding_bindings([target], (binding,), dhm) == (binding,)
    [scope] = onboarding_capture_scopes(
        dhm, [target], frozenset({target.id}), rating_bindings=(binding,)
    )
    assert scope.station_id == target.id
    assert scope.level_reference.value == "unknown"
    assert target.forecast_targets is None
    assert target.station_status is StationStatus.ONBOARDING


@pytest.mark.parametrize(
    "fault",
    [
        "tenant",
        "code",
        "network",
        "provider",
        "uuid",
        "unit",
        "duplicate",
        "capture_opt_in",
    ],
)
def test_mismatched_admission_fails_closed(fault: str) -> None:
    target, opt, dhm = admission_fixture()
    bindings = (opt.to_domain(),)
    if fault == "tenant":
        target = replace(target, tenant_id=uuid4())
    elif fault == "code":
        target = replace(target, code="other")
    elif fault == "network":
        target = replace(target, network="other")
    elif fault == "unit":
        target = replace(target, water_level_unit="cm")
    elif fault == "duplicate":
        bindings *= 2
    else:
        change = {
            "provider": {"api_station_id": 99999},
            "uuid": {"onboarding_station_id": uuid4()},
            "capture_opt_in": {"onboarding_station_id": None},
        }[fault]
        dhm = replace(dhm, bindings=(replace(dhm.bindings[0], **change),))
    with pytest.raises(ConfigurationError, match="onboarding|DHM"):
        admitted_onboarding_bindings([target], bindings, dhm)


@pytest.mark.parametrize(
    "status", [StationStatus.SUSPENDED, StationStatus.DECOMMISSIONED]
)
def test_inactive_transition_is_excluded_from_capture_and_forecast(
    status: StationStatus,
) -> None:
    target, opt, dhm = admission_fixture()
    target = replace(target, station_status=status)
    assert admitted_onboarding_bindings([target], (opt.to_domain(),), dhm) == ()
    assert (
        onboarding_capture_scopes(
            dhm, [target], frozenset({target.id}), rating_bindings=(opt.to_domain(),)
        )
        == ()
    )


def test_ordinary_promotion_requires_handoff() -> None:
    target, opt, dhm = admission_fixture()
    with pytest.raises(ConfigurationError, match="promotion handoff"):
        admitted_onboarding_bindings(
            [replace(target, station_status=StationStatus.OPERATIONAL)],
            (opt.to_domain(),),
            dhm,
        )


@pytest.mark.parametrize("fault", ["legacy", "verified"])
def test_evaluation_requires_native_owner_assumption(fault: str) -> None:
    from tests.unit.services.test_provisional_discharge import inputs

    _, opt, _ = admission_fixture()
    data = opt.model_dump()
    if fault == "legacy":
        data["evidence_mode"] = "legacy_custody"
    else:
        proof = inputs()[3]
        data.update(tenant_id=proof.tenant_id, station_id=proof.station_id)
        data["reference_content"] = canonical_content(asdict(proof))
    with pytest.raises(ValueError, match="onboarding evaluation requires"):
        ProvisionalRatingConfig.model_validate(data)
