"""Plan 115b5 (Release B) — post-Release-B Alembic head invariant.

Supersedes the pre-Release-B guard (Plan 115b4 §5E) that asserted revision
`0033` (the camels-ch weather-binding retirement) was ABSENT from `main`'s
head — that invariant existed only to keep the two-release choreography
honest (Release B must never share a deploy with the un-confirmed Release A
reader flip). Release A was confirmed serving on staging 2026-07-17 and
Release B (this migration) has now landed, so that invariant is retired
along with the guard that enforced it.

This test keeps the cheap, DB-free, CI-enforceable shape of its predecessor
(walks ``alembic/versions/`` directly, no DB, no Alembic ``ScriptDirectory``
machinery) and pins the ONE thing that still matters at this level: Alembic
has exactly one head and it matches the current pin below. A rogue migration
branching off an earlier revision instead of the current head would give Alembic
multiple heads at deploy time — an opaque runtime error this test catches
statically instead.

The migration's actual BEHAVIOUR (guard raises when a station has no
replacement reanalysis binding; the guard/delete predicate matches the
reader's effective membership rule incl. NULL-role/inactive edge cases;
`historical_forcing` rows survive; the retire deletes only the camels-ch
binding) is pinned by the DB-backed integration tests in
``tests/integration/db/test_migration_0033_camels_retire.py`` — a real
Postgres container is required to exercise `upgrade()`/`downgrade()`, which
this file deliberately does not do.
"""

from __future__ import annotations

from pathlib import Path

_ALEMBIC_VERSIONS_DIR = Path(__file__).resolve().parents[3] / "alembic" / "versions"

# Release B's confirmed Alembic head was 0033 (Plan 115b5 — the camels-ch
# weather-binding retirement). Plan 035 Task 1 chained migration 0034
# (rating_curves table) onto 0033, and Task 2 chained 0035 (observation +
# forecast rating-curve binding) onto 0034, and Task 3 chained 0036
# (observation_versions archive table) onto 0035 — deliberate, reviewed migration
# additions per the guidance below — advancing the pinned head to 0036. Plan 015
# then chained 0037 (calculated_station_formulas table) + 0038 (its eligibility
# trigger) onto 0036 — advancing the pinned head to 0038. Plan 120 Task 0A then
# chained 0039 (basin/static package provenance + versioned basin state) onto
# 0038 — advancing the pinned head to 0039. Plan 120 Phase-2 Task 2C then chained
# 0040 (basin_static_packages.fingerprint column) onto 0039 — advancing the
# pinned head to 0040. Plan 147 Slice A then chained 0041 (tenants table + seed)
# -> 0042 (stations.tenant_id) -> 0043 (station_groups.tenant_id + per-tenant
# name uniqueness) -> 0044 (station_group_members.tenant_id + composite
# tenant-match FKs) onto 0040 — advancing the pinned head to 0044. Plan 147
# Slice B then chained 0045 (audit_log table) -> 0046 (audit_log
# role-independent append-only guard trigger) onto 0044 — advancing the
# pinned head to 0046. Plan 147 Slice C then chained 0047
# (access_tokens + access_token_stations tables) onto 0046 — advancing the
# pinned head to 0047. Plan 157 T3 then chained 0048
# (model_artifact_provenance table) onto 0047 — advancing the pinned head
# to 0048. Plan 215 T4 then chained 0049 (access_tokens.scope_mode column +
# its two CHECK constraints) onto 0048 — advancing the pinned head to 0049.
# Plan 228's review fixer round then chained 0050 (hindcast_forecasts.
# time_step_seconds column) -> 0051 (restore computation_version to the
# skill_scores/skill_diagrams natural-key indexes — dropped, without a
# metadata.py update to match, by migration 0016) onto 0049 — advancing the
# pinned head to 0051. Plan 228's per-run scope round then chained 0052
# (time_step_seconds/phase_offset_seconds on skill_scores/skill_diagrams,
# widening both natural-key indexes so two (time_step, phase) cohorts never
# collide under ON CONFLICT DO NOTHING) onto 0051 — advancing the pinned
# head to 0052. Plan 241 T4 then chained 0053 (time_step_seconds on
# `forecasts`) onto 0052 — the store inferred an ensemble's cadence from the
# gap between valid_times and fabricated 1 hour when a forecast had only ONE
# step, which Plan 241 made reachable by letting a model declare its horizon
# is a ceiling. Plan 235 then chained 0054 (skill score GENERATIONS — a
# generation identity on `skill_scores`/`skill_diagrams`, plus a partial-index
# split) onto 0053. Plan 253 T1a then chained 0055 (forecasts.input_quality +
# input_quality_flags, both nullable, no server default — Plan 023's unfinished
# half) onto 0054 — advancing the pinned head to 0055. Plan 316 then chained
# 0056 (unchecked observation status) onto 0055; Plan 340 T1 chains 0057
# (append-only operational forecast evidence) onto 0056. Plan 328 T1 then chains
# 0058 (widen the `forecasts.status` CHECK so `superseded` is reachable — the
# partial unique index has excluded that value since 0017 while no status could
# produce it) onto 0057. Plan 340 T2 then chains 0059 (preservation attestations
# and no-cleanup guards) onto 0058 — advancing the pinned head to 0059. Plan 399
# T4 then chains 0060 (warm-start provenance: what a retrained artifact was
# derived FROM, a side table so `model_artifacts` gains no column) onto 0059 —
# advancing the pinned head to 0060. Plan 401 T1 then chains 0061 (the
# `reviewer` access-token role — three role CHECKs re-created, downgrade
# refused while a reviewer row exists) onto 0060 — advancing the pinned head
# to 0061. Plan 341 T1 then chains 0062 (local OIDC human identities and
# station grants) onto 0061. Plan 404 T1 then chains 0065 (append-only
# `rejected_forecasts` — a QC-rejected member/group-station forecast, kept
# outside `forecasts`, D2) onto 0064 — advancing the pinned head to 0065.
# Plan 268 then chains 0066 (DHM delivery identity and rating-type provenance)
# onto 0065. Plan 510 then chains 0067 (the row-limit guard triggers for the
# database-limited operator role) onto 0066. The protected provisional-discharge
# schema and guards chain 0068 onto 0067.
#
# Three of these were authored in parallel branches and renumbered on merge:
# 241 T4, 235 and 253 T1a each first claimed a number another branch had taken.
# Two migrations sharing a down_revision give alembic two heads and break every
# upgrade, so the number is assigned at merge time, not at authoring time.
# Raw forecast lineage protection chains 0071 onto 0070.
# Daily scheduled and isolated one-shot summaries chain 0072 onto 0071.
# Explicit owner-assumed reference basis chains 0073 onto 0072.
# BAFU unit evidence/guards/read state chain 0074–0077 onto published 0073;
# bounded QC serialization chains 0078 onto 0077.
# Native rating provenance chains 0079 onto 0078.
# Atomic native capture and inert evaluation foundations chain 0080 onto 0079.
# Selected operational cache and immutable evidence marker chain0081–0082.
# Reviewed shared discharge history and its lookup index chain0085 onto0084.
# Declared-grid weather evidence chains 0086 onto 0085 (time MVP M2a3).
# Station gauge type and sensor elevation chain 0087 onto 0086 (Plan 540 M2).
# Migration 0090 adds audited operator retries with forward-only evidence.
# Migration 0091 adds immutable declared forecast periods.
# Migration 0092 adds model display labels.
# Migration 0093 adds nullable threshold skill provenance.
# Migration 0095 retains declared rating periods and database availability.
# Migration 0096 adds the per-station ingest-paused switch.
# Migration 0097 retains declared hindcast and verification period identity.
# Migration 0099 admits immutable October discharge through the scoped operator.
# Migration 0102 binds model artifacts and protected evidence to serving YAML.
# Migration 0103 stores delivered manual staff-gauge stage (level correction M0).
# Migration 0104 stores level corrections and two station settings (M1).
# Migration 0105 stores the CHWRR daily-discharge reference table (M0b).
# Migration 0106 appends the dated native rating selection register.
# Migration 0109 adds the gauge-link tables (gauge-link plan M1).
# Migration 0110 adds the time-linear level-correction method (plan M-T1).
# Migration 0111 adds the operator guards for the gauge-link tables (plan M2a).
# Migration 0112 adds the correction writer guard predicate and the `correct` grant.
# Migration 0113 raises the level-correction offset limit and pairs the rating table.
# Migration 0114 lifts the level-correction apply clamp to 4 m.
_RELEASE_B_HEAD = "0114"


def _down_revisions() -> dict[str, str | None]:
    """Map ``revision -> down_revision`` by importing each migration module's
    top-level string literals — cheap static parse, no DB, no alembic
    ``ScriptDirectory`` machinery required for this narrow check."""
    import ast

    graph: dict[str, str | None] = {}
    for path in _ALEMBIC_VERSIONS_DIR.glob("*.py"):
        if path.stem == "__init__":
            continue
        tree = ast.parse(path.read_text())
        revision: str | None = None
        down_revision: str | None = None
        for node in ast.walk(tree):
            targets: list[ast.expr]
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            if node.value is None or not isinstance(node.value, ast.Constant):
                continue
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                if target.id == "revision":
                    revision = node.value.value
                if target.id == "down_revision":
                    down_revision = node.value.value
        if revision is not None:
            graph[revision] = down_revision
    return graph


class TestReleaseBAlembicHeadIsSingleAndCurrent:
    def test_alembic_head_is_release_b_head(self) -> None:
        # No revision's down_revision points at _RELEASE_B_HEAD, and
        # _RELEASE_B_HEAD itself is a revision that exists — i.e. 0033 is a
        # true leaf (the current head) on this branch.
        graph = _down_revisions()
        assert _RELEASE_B_HEAD in graph, (
            f"expected revision {_RELEASE_B_HEAD} to exist as Release B's head"
        )
        children = [rev for rev, down in graph.items() if down == _RELEASE_B_HEAD]
        assert children == [], (
            f"revision {_RELEASE_B_HEAD} is no longer Alembic's head — "
            f"{children} build on top of it. Update _RELEASE_B_HEAD only as "
            "part of a deliberate, reviewed migration addition."
        )

    def test_alembic_has_exactly_one_head_and_it_is_release_b(self) -> None:
        # A leaf is any revision that is not itself a down_revision of some
        # other revision. Checking only "nothing builds on 0033" (the test
        # above) misses a rogue migration that branches off an EARLIER
        # revision (e.g. down_revision = "0031") — that would create a
        # SECOND head while leaving 0033 untouched, and Alembic would refuse
        # to run (multiple heads) even though the check above still passes.
        # Assert the full leaf set is exactly {0033} so any such stray branch
        # is caught here instead of surfacing as an opaque Alembic runtime
        # error during deploy.
        graph = _down_revisions()
        leaves = set(graph) - {down for down in graph.values() if down is not None}
        assert leaves == {_RELEASE_B_HEAD}, (
            f"expected exactly one Alembic head ({_RELEASE_B_HEAD}), found "
            f"{sorted(leaves)} — a migration branches off an earlier "
            "revision instead of chaining onto Release B's head, which "
            "would give Alembic multiple heads at deploy time."
        )

    def test_unit_chain_preserves_published_reference_basis(self) -> None:
        graph = _down_revisions()
        assert {
            revision: graph[revision]
            for revision in ("0073", "0074", "0075", "0076", "0077", "0078")
        } == {
            "0073": "0072",
            "0074": "0073",
            "0075": "0074",
            "0076": "0075",
            "0077": "0076",
            "0078": "0077",
        }
