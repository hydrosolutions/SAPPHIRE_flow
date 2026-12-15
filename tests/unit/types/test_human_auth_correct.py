from __future__ import annotations

from uuid import uuid4

from sapphire_flow.types.human_auth import (
    HumanPermission,
    HumanPrincipal,
    StationGrant,
)
from sapphire_flow.types.ids import StationId, TenantId, UserId


def _principal(station: StationId, *permissions: HumanPermission) -> HumanPrincipal:
    return HumanPrincipal(
        user_id=UserId(uuid4()),
        tenant_id=TenantId(uuid4()),
        grants=frozenset(
            StationGrant(station_id=station, permission=p) for p in permissions
        ),
    )


class TestCorrectCapability:
    def test_review_plus_correct_allows_correct(self) -> None:
        sid = StationId(uuid4())
        principal = _principal(sid, HumanPermission.REVIEW, HumanPermission.CORRECT)
        assert principal.allows(sid, HumanPermission.CORRECT)

    def test_a_correct_grant_without_review_allows_nothing(self) -> None:
        sid = StationId(uuid4())
        principal = _principal(sid, HumanPermission.CORRECT)
        assert not principal.allows(sid, HumanPermission.CORRECT)
        assert not principal.allows(sid, HumanPermission.REVIEW)

    def test_review_alone_does_not_allow_correct(self) -> None:
        sid = StationId(uuid4())
        assert not _principal(sid, HumanPermission.REVIEW).allows(
            sid, HumanPermission.CORRECT
        )

    def test_publish_does_not_imply_correct(self) -> None:
        sid = StationId(uuid4())
        principal = _principal(sid, HumanPermission.REVIEW, HumanPermission.PUBLISH)
        assert principal.allows(sid, HumanPermission.PUBLISH)
        assert not principal.allows(sid, HumanPermission.CORRECT)

    def test_the_grant_is_per_station(self) -> None:
        sid, other = StationId(uuid4()), StationId(uuid4())
        principal = _principal(sid, HumanPermission.REVIEW, HumanPermission.CORRECT)
        assert not principal.allows(other, HumanPermission.CORRECT)
