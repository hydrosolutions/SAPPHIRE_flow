"""Integration shard contracts for the CI workflow."""

from __future__ import annotations

import fnmatch
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from tools import integration_shards
from tools.integration_shards import (
    ALL_NON_LIVE_ARGS,
    BENCHMARK_NODES,
    CATCH_ALL_SHARD_IDS,
    COMMON_SELECTED_ARGS,
    EXECUTION_GROUPS,
    GROUPS,
    INTEGRATION_ROOT,
    LIVE_ROOT,
    NAMED_GROUPS,
    SHARD_IDS,
    SHARDS,
    Shard,
    all_non_live_args,
    build_shards,
    catch_all_shard_index,
    check_count_partition,
    check_native_partition,
    check_partition,
    collect_files,
    collect_node_ids,
    selected_args,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WORKFLOW_PATH = _REPO_ROOT / ".github/workflows/ci.yml"
_PRIVATE_PATH = _REPO_ROOT / "tools/private_verification_gates.sh"
_SHARD_JOB = "integration-shard"
_AGGREGATE_JOB = "integration"
GROUP_BY_ID = {group.id: group for group in GROUPS}
_CURATED_FILES = tuple(path for _, paths in NAMED_GROUPS for path in paths)


def _node(path: str) -> str:
    if path.endswith("test_swiss_overview.py"):
        return next(node for node in BENCHMARK_NODES if "performance" not in node)
    if path.endswith("test_swiss_overview_performance.py"):
        return next(node for node in BENCHMARK_NODES if "performance" in node)
    return f"{path}::test_selected"


_GROUP_NODES = {
    group_id: tuple(_node(path) for path in paths) for group_id, paths in NAMED_GROUPS
}
_CURATED_NODES = tuple(node for nodes in _GROUP_NODES.values() for node in nodes)
_REST_NODES = {
    shard_id: f"tests/integration/api/test_leg_{shard_id}.py::test_leg"
    for shard_id in CATCH_ALL_SHARD_IDS
}
_REST_NODE = _REST_NODES["rest"]
_SLOW_ONLY_NODE = "tests/integration/test_e2e_pipeline.py::test_slow"

_SELECTED_FIXTURE = {
    (INTEGRATION_ROOT, *COMMON_SELECTED_ARGS): (
        *_CURATED_NODES,
        *_REST_NODES.values(),
    ),
    selected_args(GROUP_BY_ID["performance"]): _GROUP_NODES["performance"],
    selected_args(GROUP_BY_ID["heavy"]): _GROUP_NODES["heavy"],
    (*ALL_NON_LIVE_ARGS, INTEGRATION_ROOT): (
        *_CURATED_NODES,
        *_REST_NODES.values(),
        _SLOW_ONLY_NODE,
    ),
    all_non_live_args(GROUP_BY_ID["performance"]): _GROUP_NODES["performance"],
    all_non_live_args(GROUP_BY_ID["heavy"]): _GROUP_NODES["heavy"],
    **{
        selected_args(GROUP_BY_ID[shard_id]): (node,)
        for shard_id, node in _REST_NODES.items()
    },
    **{
        all_non_live_args(GROUP_BY_ID[shard_id]): (
            (node, _SLOW_ONLY_NODE) if shard_id == "rest" else (node,)
        )
        for shard_id, node in _REST_NODES.items()
    },
}


def _workflow() -> dict[str, Any]:
    return yaml.safe_load(_WORKFLOW_PATH.read_text())


def _run_scripts(job: Mapping[str, Any]) -> list[str]:
    return [step["run"] for step in job["steps"] if "run" in step]


def _pytest_filter_args(script: str) -> tuple[str, ...]:
    run_line = next(
        line.strip() for line in script.splitlines() if "uv run pytest" in line
    )
    args = shlex.split(run_line)
    assert args[:3] == ["uv", "run", "pytest"]
    pytest_args = args[3:]
    pytest_args = [arg for arg in pytest_args if arg != "${PYTEST_ARGS}"]
    filtered: list[str] = []
    skip_next = False
    for arg in pytest_args:
        if skip_next:
            skip_next = False
            continue
        if arg == "-v":
            continue
        if arg == "--junitxml":
            skip_next = True
            continue
        if arg.startswith("--junitxml="):
            continue
        filtered.append(arg)
    return tuple(filtered)


def _fake_collector(
    pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
) -> tuple[str, ...]:
    del repo_root, python
    return _SELECTED_FIXTURE[tuple(pytest_args)]


class TestIntegrationShardDefinitions:
    def test_catch_all_legs_hash_every_unclaimed_file_into_exactly_one_leg(
        self,
    ) -> None:
        claimed = set(_CURATED_FILES)
        discovered = {
            path.relative_to(_REPO_ROOT).as_posix()
            for path in (_REPO_ROOT / INTEGRATION_ROOT).rglob("test_*.py")
            if "/live/" not in path.as_posix()
        } - claimed
        legs = [GROUP_BY_ID[shard_id] for shard_id in CATCH_ALL_SHARD_IDS]
        listed = [path for leg in legs for path in leg.paths]

        assert sorted(listed) == sorted(discovered)
        assert all(leg.ignores == () for leg in legs)

    def test_a_new_file_lands_in_a_deterministic_leg_and_files_spread(
        self, tmp_path: Path
    ) -> None:
        paths = [f"{INTEGRATION_ROOT}/api/test_new_{n}.py" for n in range(60)]
        for path in paths:
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text("def test_x():\n    assert True\n")
        heavy = (("heavy", (paths[0],)),)

        first = build_shards(heavy, repo_root=tmp_path)
        again = build_shards(heavy, repo_root=tmp_path)
        sizes = [len(shard.paths) for shard in first[1:]]

        assert first == again
        assert paths[0] not in {p for shard in first[1:] for p in shard.paths}
        assert [shard.id for shard in first] == ["heavy", *CATCH_ALL_SHARD_IDS]
        assert sum(sizes) == len(paths) - 1
        assert max(sizes) - min(sizes) <= len(paths) // 3

    def test_the_leg_index_depends_only_on_the_path(self) -> None:
        path = "tests/integration/api/test_x.py"

        assert catch_all_shard_index(path) == catch_all_shard_index(path)
        assert 0 <= catch_all_shard_index(path, legs=5) < 5

    def test_curated_files_are_each_claimed_by_exactly_one_group(self) -> None:
        assert len(_CURATED_FILES) == len(set(_CURATED_FILES))
        assert all((_REPO_ROOT / path).is_file() for path in _CURATED_FILES)

    @pytest.mark.parametrize(
        "path",
        [
            "tests/integration/store/test_swiss_overview.py",
        ],
    )
    def test_timing_led_store_files_run_only_in_heavy(self, path: str) -> None:
        shards = {shard.id: shard for shard in SHARDS}

        assert path in shards["heavy"].paths
        assert all(path not in shard.paths for shard in SHARDS[1:])

    def test_shard_ids_are_heavy_then_the_hashed_legs(self) -> None:
        assert ("heavy", *CATCH_ALL_SHARD_IDS) == SHARD_IDS
        assert tuple(group.id for group in GROUPS) == (
            "performance",
            "heavy",
            *CATCH_ALL_SHARD_IDS,
        )
        assert {
            "heavy": ("performance", "heavy"),
            **{shard_id: (shard_id,) for shard_id in CATCH_ALL_SHARD_IDS},
        } == EXECUTION_GROUPS

    def test_pytest_args_scope_a_shard_to_its_paths(self) -> None:
        shard = Shard(
            id="x",
            paths=(INTEGRATION_ROOT,),
            ignores=("tests/integration/db/test_operator_role.py",),
        )

        assert shard.pytest_args() == (
            INTEGRATION_ROOT,
            "--ignore=tests/integration/db/test_operator_role.py",
        )

    def test_a_shard_selecting_nothing_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="selects no paths"):
            Shard(id="empty", paths=())

    def test_all_non_live_collection_clears_repo_addopts(self) -> None:
        assert ALL_NON_LIVE_ARGS[:2] == ("--override-ini", "addopts=")
        assert f"--ignore={LIVE_ROOT}" in ALL_NON_LIVE_ARGS

    def test_curated_paths_are_safe_for_shell_argv_transport(self) -> None:
        with pytest.raises(ValueError, match="not safe"):
            Shard(id="unsafe", paths=("tests/integration/bad path.py",))


class TestCheckPartition:
    def test_an_exhaustive_partition_is_accepted(self) -> None:
        report = check_partition(
            shard_items={"a": frozenset({"n1"}), "b": frozenset({"n2"})},
            all_items=frozenset({"n1", "n2"}),
        )

        assert report.is_exhaustive_partition
        assert report.describe() == "shards partition the suite exactly"

    def test_missing_items_are_reported(self) -> None:
        report = check_partition(
            shard_items={"a": frozenset({"n1"})},
            all_items=frozenset({"n1", "n2"}),
        )

        assert not report.is_exhaustive_partition
        assert report.missing == frozenset({"n2"})

    def test_duplicated_items_are_reported(self) -> None:
        report = check_partition(
            shard_items={"a": frozenset({"n1"}), "b": frozenset({"n1"})},
            all_items=frozenset({"n1"}),
        )

        assert not report.is_exhaustive_partition
        assert report.duplicated == frozenset({"n1"})

    def test_unexpected_items_are_reported(self) -> None:
        report = check_partition(
            shard_items={"a": frozenset({"n1", "ghost"})},
            all_items=frozenset({"n1"}),
        )

        assert not report.is_exhaustive_partition
        assert report.unexpected == frozenset({"ghost"})

    def test_empty_shards_are_reported(self) -> None:
        report = check_partition(
            shard_items={"a": frozenset(), "b": frozenset({"n1"})},
            all_items=frozenset({"n1"}),
        )

        assert not report.is_exhaustive_partition
        assert report.empty_shards == frozenset({"a"})


class TestCheckCountPartition:
    def test_exactly_once_partition_is_accepted(self) -> None:
        report = check_count_partition(
            shard_items={"a": ("n1",), "b": ("n2",)}, all_items=("n1", "n2")
        )

        assert report.is_exactly_once_partition

    def test_duplicate_in_one_shard_is_rejected(self) -> None:
        report = check_count_partition(
            shard_items={"a": ("n1", "n1"), "b": ("n2",)},
            all_items=("n1", "n2"),
        )

        assert not report.is_exactly_once_partition
        assert report.duplicated_in_shards == frozenset({"n1"})
        assert report.count_mismatched == frozenset({"n1"})

    def test_duplicate_in_whole_collection_is_rejected(self) -> None:
        report = check_count_partition(
            shard_items={"a": ("n1",), "b": ("n2",)},
            all_items=("n1", "n1", "n2"),
        )

        assert not report.is_exactly_once_partition
        assert report.duplicated_in_whole == frozenset({"n1"})
        assert report.count_mismatched == frozenset({"n1"})


class TestInjectedPartitionProof:
    def test_selected_nodes_and_all_non_live_files_partition(self) -> None:
        message = check_native_partition(
            repo_root=_REPO_ROOT, collector=_fake_collector
        )

        assert message == (
            "integration shards partition selected nodes and all non-live files: "
            f"{len(_CURATED_NODES) + len(_REST_NODES)} selected nodes, "
            f"{len(_CURATED_NODES) + len(_REST_NODES) + 1} non-live files"
        )

    def test_duplicate_node_inside_a_shard_fails_through_public_proof(self) -> None:
        def collector(
            pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
        ) -> tuple[str, ...]:
            nodes = _fake_collector(pytest_args, repo_root=repo_root, python=python)
            if tuple(pytest_args) == selected_args(GROUP_BY_ID["heavy"]):
                return (*nodes, nodes[0])
            return nodes

        with pytest.raises(SystemExit, match="duplicated inside a shard"):
            check_native_partition(repo_root=_REPO_ROOT, collector=collector)

    def test_duplicate_node_in_whole_collection_fails_through_public_proof(
        self,
    ) -> None:
        def collector(
            pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
        ) -> tuple[str, ...]:
            nodes = _fake_collector(pytest_args, repo_root=repo_root, python=python)
            if tuple(pytest_args) == (INTEGRATION_ROOT, *COMMON_SELECTED_ARGS):
                return (*nodes, nodes[0])
            return nodes

        with pytest.raises(SystemExit, match="duplicated in whole-suite collection"):
            check_native_partition(repo_root=_REPO_ROOT, collector=collector)

    def test_collector_failure_propagates_through_public_proof(self) -> None:
        def collector(
            pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
        ) -> tuple[str, ...]:
            del pytest_args, repo_root, python
            raise RuntimeError("collection failed")

        with pytest.raises(RuntimeError, match="collection failed"):
            check_native_partition(repo_root=_REPO_ROOT, collector=collector)

    def test_omitting_the_catch_all_loses_current_rest_tests(self) -> None:
        selected_nodes = collect_node_ids(
            (INTEGRATION_ROOT, *COMMON_SELECTED_ARGS),
            repo_root=_REPO_ROOT,
            collector=_fake_collector,
        )
        listed_only = {
            group_id: collect_node_ids(
                selected_args(GROUP_BY_ID[group_id]),
                repo_root=_REPO_ROOT,
                collector=_fake_collector,
            )
            for group_id in ("performance", "heavy")
        }

        report = check_partition(shard_items=listed_only, all_items=selected_nodes)

        assert not report.is_exhaustive_partition
        assert report.missing == frozenset(_REST_NODES.values())

    def test_all_non_live_files_include_slow_only_catch_all_file(self) -> None:
        files = collect_files(
            all_non_live_args(GROUP_BY_ID["rest"]),
            repo_root=_REPO_ROOT,
            collector=_fake_collector,
        )

        assert "tests/integration/test_e2e_pipeline.py" in files

    def test_all_mark_collections_use_addopts_clear(self) -> None:
        seen_args: list[tuple[str, ...]] = []

        def collector(
            pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
        ) -> tuple[str, ...]:
            seen_args.append(tuple(pytest_args))
            return _fake_collector(pytest_args, repo_root=repo_root, python=python)

        check_native_partition(repo_root=_REPO_ROOT, collector=collector)

        all_mark_calls = [
            args for args in seen_args if args[:2] == ALL_NON_LIVE_ARGS[:2]
        ]
        assert len(all_mark_calls) == len(GROUPS) + 1

    def test_performance_group_must_select_exactly_one_node(self) -> None:
        extra = (
            "tests/integration/store/test_swiss_overview_performance.py::"
            "TestSwissOverviewPerformance::test_unexpected"
        )

        def collector(
            pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
        ) -> tuple[str, ...]:
            nodes = _fake_collector(pytest_args, repo_root=repo_root, python=python)
            if tuple(pytest_args) in {
                (INTEGRATION_ROOT, *COMMON_SELECTED_ARGS),
                selected_args(GROUP_BY_ID["performance"]),
                (*ALL_NON_LIVE_ARGS, INTEGRATION_ROOT),
                all_non_live_args(GROUP_BY_ID["performance"]),
            }:
                return (*nodes, extra)
            return nodes

        with pytest.raises(SystemExit, match="performance group must select exactly"):
            check_native_partition(repo_root=_REPO_ROOT, collector=collector)

    def test_parameterized_benchmark_copy_with_colons_in_id_fails(self) -> None:
        extra = (
            "tests/integration/store/test_other.py::X::"
            "test_134_station_bounded_reads[case::variant]"
        )

        def collector(
            pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
        ) -> tuple[str, ...]:
            nodes = _fake_collector(pytest_args, repo_root=repo_root, python=python)
            if tuple(pytest_args) in {
                (INTEGRATION_ROOT, *COMMON_SELECTED_ARGS),
                selected_args(GROUP_BY_ID["rest"]),
                (*ALL_NON_LIVE_ARGS, INTEGRATION_ROOT),
                all_non_live_args(GROUP_BY_ID["rest"]),
            }:
                return (*nodes, extra)
            return nodes

        with pytest.raises(SystemExit, match="benchmark node inventory drifted"):
            check_native_partition(repo_root=_REPO_ROOT, collector=collector)


class TestCuratedPathValidation:
    def test_every_real_curated_file_is_represented_in_selected_membership(
        self,
    ) -> None:
        selected = tuple(
            node
            for group_id in ("performance", "heavy")
            for node in _fake_collector(
                selected_args(GROUP_BY_ID[group_id]), repo_root=_REPO_ROOT
            )
        )
        selected_files = {node.split("::", maxsplit=1)[0] for node in selected}

        assert selected_files == set(_CURATED_FILES)

    def test_missing_curated_file_fails_through_public_proof(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        path = "tests/integration/db/test_missing.py"
        shards = build_shards((("heavy", (path,)),), catch_all_ids=("rest",))
        monkeypatch.setattr(integration_shards, "GROUPS", shards)
        monkeypatch.setattr(integration_shards, "NAMED_GROUPS", (("heavy", (path,)),))

        with pytest.raises(SystemExit, match="not an existing file"):
            check_native_partition(
                repo_root=tmp_path, collector=_single_path_collector(path)
            )

    def test_live_curated_file_fails_through_public_proof(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        path = "tests/integration/live/test_live.py"
        (tmp_path / path).parent.mkdir(parents=True)
        (tmp_path / path).write_text("def test_live():\n    assert True\n")
        shards = build_shards((("heavy", (path,)),), catch_all_ids=("rest",))
        monkeypatch.setattr(integration_shards, "GROUPS", shards)
        monkeypatch.setattr(integration_shards, "NAMED_GROUPS", (("heavy", (path,)),))

        with pytest.raises(SystemExit, match="live integration"):
            check_native_partition(
                repo_root=tmp_path, collector=_single_path_collector(path)
            )

    def test_empty_curated_file_fails_through_public_proof(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        selected = "tests/integration/db/test_selected.py"
        empty = "tests/integration/db/test_empty.py"
        for path in (selected, empty):
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text("def test_placeholder():\n    assert True\n")
        shards = build_shards((("heavy", (selected, empty)),), catch_all_ids=("rest",))
        monkeypatch.setattr(integration_shards, "GROUPS", shards)
        monkeypatch.setattr(
            integration_shards, "NAMED_GROUPS", (("heavy", (selected, empty)),)
        )

        with pytest.raises(SystemExit, match="not discovered"):
            check_native_partition(
                repo_root=tmp_path,
                collector=_curated_stale_collector(selected=selected, stale=empty),
            )

    def test_slow_only_curated_file_fails_through_public_proof(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        selected = "tests/integration/db/test_selected.py"
        slow_only = "tests/integration/db/test_slow_only.py"
        for path in (selected, slow_only):
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text("def test_placeholder():\n    assert True\n")
        shards = build_shards(
            (("heavy", (selected, slow_only)),), catch_all_ids=("rest",)
        )
        monkeypatch.setattr(integration_shards, "GROUPS", shards)
        monkeypatch.setattr(
            integration_shards, "NAMED_GROUPS", (("heavy", (selected, slow_only)),)
        )

        with pytest.raises(SystemExit, match="no selected non-slow tests"):
            check_native_partition(
                repo_root=tmp_path,
                collector=_curated_stale_collector(
                    selected=selected, stale=slow_only, stale_in_all_mark=True
                ),
            )


def _single_path_collector(path: str):
    node = f"{path}::test_selected"
    rest_node = "tests/integration/api/test_rest.py::test_rest"

    def collector(
        pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
    ) -> tuple[str, ...]:
        del repo_root, python
        args = tuple(pytest_args)
        if args == (INTEGRATION_ROOT, *COMMON_SELECTED_ARGS):
            return (node, rest_node)
        if args == selected_args(integration_shards.GROUPS[0]):
            return (node,)
        if args == selected_args(integration_shards.GROUPS[1]):
            return (rest_node,)
        if args == (*ALL_NON_LIVE_ARGS, INTEGRATION_ROOT):
            return (node, rest_node)
        if args == all_non_live_args(integration_shards.GROUPS[0]):
            return (node,)
        if args == all_non_live_args(integration_shards.GROUPS[1]):
            return (rest_node,)
        raise AssertionError(args)

    return collector


def _curated_stale_collector(
    *, selected: str, stale: str, stale_in_all_mark: bool = False
):
    selected_node = f"{selected}::test_selected"
    stale_node = f"{stale}::test_slow"
    rest_node = "tests/integration/api/test_rest.py::test_rest"

    def collector(
        pytest_args: Sequence[str], *, repo_root: Path, python: str | None = None
    ) -> tuple[str, ...]:
        del repo_root, python
        args = tuple(pytest_args)
        if args == (INTEGRATION_ROOT, *COMMON_SELECTED_ARGS):
            return (selected_node, rest_node)
        if args == selected_args(integration_shards.GROUPS[0]):
            return (selected_node,)
        if args == selected_args(integration_shards.GROUPS[1]):
            return (rest_node,)
        if args == (*ALL_NON_LIVE_ARGS, INTEGRATION_ROOT):
            return (selected_node, rest_node) + (
                (stale_node,) if stale_in_all_mark else ()
            )
        if args == all_non_live_args(integration_shards.GROUPS[0]):
            return (selected_node,) + ((stale_node,) if stale_in_all_mark else ())
        if args == all_non_live_args(integration_shards.GROUPS[1]):
            return (rest_node,)
        raise AssertionError(args)

    return collector


class TestCiWorkflowIntegrationMatrix:
    def test_the_matrix_lists_exactly_the_defined_shards(self) -> None:
        matrix = _workflow()["jobs"][_SHARD_JOB]["strategy"]["matrix"]["shard"]

        assert tuple(matrix) == SHARD_IDS, (
            "ci.yml integration-shard matrix must equal SHARD_IDS "
            f"from tools/integration_shards.py; matrix is {matrix}, expected "
            f"{list(SHARD_IDS)}. Edit the `shard:` line in ci.yml, then run "
            "`uv run python tools/refresh_workflow_hash.py`."
        )

    def test_one_shard_failing_does_not_cancel_the_other(self) -> None:
        assert _workflow()["jobs"][_SHARD_JOB]["strategy"]["fail-fast"] is False

    def test_shards_derive_their_scope_from_this_module(self) -> None:
        run_scripts = "\n".join(_run_scripts(_workflow()["jobs"][_SHARD_JOB]))

        assert "tools/integration_shards.py --pytest-args" in run_scripts
        assert "tests/integration/db/test_operator_role.py" not in run_scripts

    def test_workflow_execution_filters_match_the_proof_filters(self) -> None:
        run_script = next(
            script
            for script in _run_scripts(_workflow()["jobs"][_SHARD_JOB])
            if "uv run pytest" in script
        )

        assert _pytest_filter_args(run_script) == COMMON_SELECTED_ARGS

    def test_both_public_steps_use_exact_partition_filters(self) -> None:
        steps = _workflow()["jobs"][_SHARD_JOB]["steps"]
        performance = next(
            step for step in steps if step.get("id") == "overview_performance"
        )
        main = next(
            step for step in steps if step.get("name") == "Run integration tests"
        )

        assert _pytest_filter_args(performance["run"]) == COMMON_SELECTED_ARGS
        assert _pytest_filter_args(main["run"]) == COMMON_SELECTED_ARGS
        assert "--pytest-args performance" in performance["run"]
        assert '--pytest-args "${{ matrix.shard }}"' in main["run"]
        assert "junit-integration-performance.xml" in performance["run"]
        assert "junit-integration-${{ matrix.shard }}.xml" in main["run"]

    def test_public_performance_step_precedes_main_pytest_only_on_heavy(self) -> None:
        steps = _workflow()["jobs"][_SHARD_JOB]["steps"]
        performance = next(
            step for step in steps if step.get("id") == "overview_performance"
        )
        main = next(
            step for step in steps if step.get("name") == "Run integration tests"
        )

        assert performance["if"] == "matrix.shard == 'heavy'"
        assert performance["timeout-minutes"] == 3
        assert "continue-on-error" not in performance
        proof = next(
            step
            for step in steps
            if step.get("name") == "Prove integration shard partition"
        )
        assert steps.index(proof) < steps.index(performance) < steps.index(main)
        total = sum(step.get("timeout-minutes", 0) for step in steps)
        assert total == 27
        assert total <= _workflow()["jobs"][_SHARD_JOB]["timeout-minutes"]

    def test_private_shard_case_label_covers_every_shard_and_derives_its_id(
        self,
    ) -> None:
        script = _PRIVATE_PATH.read_text()
        label = "integration-heavy|integration-rest|integration-rest[0-9]*)"

        assert f'\n  {label}\n    shard="${{1#integration-}}"\n' in script
        patterns = label.removesuffix(")").split("|")
        unmatched = [
            shard
            for shard in SHARD_IDS
            if not any(
                fnmatch.fnmatchcase(f"integration-{shard}", pattern)
                for pattern in patterns
            )
        ]
        assert not unmatched, (
            f"shard ids {unmatched} are not matched by the case label in "
            "tools/private_verification_gates.sh; widen the pattern there"
        )

    def test_private_performance_runs_inside_heavy_arm_before_main_with_exact_filters(
        self,
    ) -> None:
        script = _PRIVATE_PATH.read_text()
        arm_start = script.index('if [ "$shard" = heavy ]; then')
        arm_end = script.index("\n    fi", arm_start)
        main_command = (
            "args=$(uv run --no-sync python tools/integration_shards.py "
            '--pytest-args "$shard")'
        )
        main_start = script.index(main_command, arm_end)
        arm = script[arm_start:arm_end]
        main = script[main_start:]

        assert "--pytest-args performance" in arm
        assert "--ignore=tests/integration/live -v -m 'not slow and not timing'" in arm
        assert "junit-integration-performance.xml" in arm
        assert "--pytest-args performance" not in main
        assert "junit-integration-$shard.xml" in main
        assert script.index("--pytest-args performance", arm_start) < main_start

    def test_failure_artifact_contract_is_fixed_and_non_masking(self) -> None:
        steps = _workflow()["jobs"][_SHARD_JOB]["steps"]
        upload = next(
            step
            for step in steps
            if step.get("name") == "Upload failed Swiss overview performance evidence"
        )
        assert upload["if"] == (
            "${{ failure() && !cancelled() && matrix.shard == 'heavy' && "
            "steps.overview_performance.outcome == 'failure' }}"
        )
        assert upload["continue-on-error"] is True
        assert upload["timeout-minutes"] == 1
        assert (
            upload["with"]["path"]
            == "${{ runner.temp }}/swiss-overview-performance.json"
        )
        assert upload["with"]["if-no-files-found"] == "error"
        assert upload["with"]["retention-days"] == 7
        assert (
            upload["uses"]
            == "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
        )
        assert upload["with"]["name"] == (
            "swiss-overview-performance-${{ github.run_id }}-${{ github.run_attempt }}"
        )
        writers = [
            step
            for step in steps
            if "SWISS_OVERVIEW_BENCHMARK_OUTPUT" in step.get("env", {})
        ]
        assert len(writers) == 1
        assert writers[0]["id"] == "overview_performance"
        assert (
            writers[0]["env"]["SWISS_OVERVIEW_BENCHMARK_OUTPUT"]
            == upload["with"]["path"]
        )

    def test_partition_proof_runs_in_one_already_set_up_integration_leg(self) -> None:
        proof_steps = [
            step
            for step in _workflow()["jobs"][_SHARD_JOB]["steps"]
            if step.get("name") == "Prove integration shard partition"
        ]

        assert len(proof_steps) == 1
        (proof_step,) = proof_steps
        assert proof_step["if"] == "matrix.shard == 'heavy'"
        assert "tools/integration_shards.py --check-partition" in proof_step["run"]

    def test_each_shard_uploads_a_unique_bounded_junit_artifact(self) -> None:
        steps = _workflow()["jobs"][_SHARD_JOB]["steps"]
        run_step = next(
            step for step in steps if step.get("name") == "Run integration tests"
        )
        upload = next(
            step
            for step in steps
            if step.get("name") == "Upload integration JUnit durations"
        )

        assert "--junitxml" in run_step["run"]
        assert "junit-integration-${{ matrix.shard }}.xml" in run_step["run"]
        assert upload["if"] == "${{ !cancelled() }}"
        assert upload["continue-on-error"] is True
        assert upload["timeout-minutes"] == 1
        assert upload["with"]["name"] == "integration-junit-${{ matrix.shard }}"
        assert upload["with"]["if-no-files-found"] == "warn"

    def test_aggregate_preserves_the_required_integration_check_context(self) -> None:
        job = _workflow()["jobs"][_AGGREGATE_JOB]

        assert "name" not in job
        assert job["needs"] == ["scope", _SHARD_JOB]
        assert (
            job["if"]
            == "${{ always() && needs.scope.outputs.docs_site_only != 'true' }}"
        )

    @pytest.mark.parametrize(
        ("result", "expected"),
        [
            ("success", 0),
            ("failure", 1),
            ("cancelled", 1),
            ("skipped", 1),
            ("", 1),
            ("timed_out", 1),
        ],
    )
    def test_aggregate_yaml_guard_executes_without_checkout_or_uv(
        self, tmp_path: Path, result: str, expected: int
    ) -> None:
        aggregate = _workflow()["jobs"][_AGGREGATE_JOB]
        script = "\n".join(_run_scripts(aggregate))
        executable = script.replace("${{ needs.integration-shard.result }}", result)

        completed = integration_shards.subprocess.run(
            ["bash", "-euo", "pipefail", "-c", executable],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

        assert completed.returncode == expected
        assert "uv run" not in script
        assert "actions/checkout" not in script
        if expected == 0:
            assert "integration shards passed" in completed.stdout
        else:
            assert "::error::integration shards finished" in completed.stdout

    def test_unknown_cli_shard_id_fails(self) -> None:
        with pytest.raises(SystemExit, match="unknown shard"):
            integration_shards.main(["--pytest-args", "unknown"])
