from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("ci_scope", ROOT / "tools/ci_scope.py")
assert spec is not None and spec.loader is not None
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)

ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(repo: Path, *args: str, stdin: str | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=ENV,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def stage(repo: Path, path: str, text: str, mode: str = "100644") -> None:
    """Stage via the index so case-differing paths survive case-insensitive disks."""
    blob = git(repo, "hash-object", "-w", "--stdin", stdin=text)
    git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}")


def merged_pr(
    repo: Path, changes: dict[str, str | None], mode: str = "100644"
) -> tuple[str, str, str]:
    """Return (base, head, merge) SHAs; the merge commit ends up checked out."""
    git(repo, "init", "-q", "-b", "main")
    stage(repo, "docs/site/index.html", "old")
    stage(repo, "src/app.py", "old")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "-c", "pr")
    for path, text in changes.items():
        if text is None:
            git(repo, "update-index", "--force-remove", path)
        else:
            stage(repo, path, text, mode)
    git(repo, "commit", "-q", "--allow-empty", "-m", "change")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")
    return base, head, git(repo, "rev-parse", "HEAD")


def classify(repo: Path, shas: tuple[str, str, str]) -> bool:
    return scope.docs_site_only(repo, *shas)


class TestDocsSiteOnly:
    def test_site_files_only(self, tmp_path: Path) -> None:
        shas = merged_pr(
            tmp_path, {"docs/site/index.html": "new", "docs/site/a.css": "b"}
        )
        assert classify(tmp_path, shas) is True

    def test_site_deletion_is_still_site_only(self, tmp_path: Path) -> None:
        shas = merged_pr(tmp_path, {"docs/site/index.html": None})
        assert classify(tmp_path, shas) is True

    def test_mixed_site_and_source_takes_full_path(self, tmp_path: Path) -> None:
        shas = merged_pr(tmp_path, {"docs/site/index.html": "new", "src/app.py": "new"})
        assert classify(tmp_path, shas) is False

    @pytest.mark.parametrize(
        "path",
        ["docs/sitemap/x.html", "src/docs/site/x.html", "Docs/site/x.html"],
    )
    def test_prefix_lookalikes_take_full_path(self, tmp_path: Path, path: str) -> None:
        shas = merged_pr(tmp_path, {path: "new"})
        assert classify(tmp_path, shas) is False

    def test_workflow_change_takes_full_path(self, tmp_path: Path) -> None:
        shas = merged_pr(tmp_path, {".github/workflows/ci.yml": "on: push"})
        assert classify(tmp_path, shas) is False

    @pytest.mark.parametrize("mode", ["100755", "120000"])
    def test_executable_or_symlink_in_site_takes_full_path(
        self, tmp_path: Path, mode: str
    ) -> None:
        shas = merged_pr(tmp_path, {"docs/site/x": "index.html"}, mode=mode)
        assert classify(tmp_path, shas) is False

    def test_empty_diff_takes_full_path(self, tmp_path: Path) -> None:
        shas = merged_pr(tmp_path, {})
        assert classify(tmp_path, shas) is False

    def test_rejects_head_that_is_not_the_event_merge(self, tmp_path: Path) -> None:
        base, head, merge = merged_pr(tmp_path, {"docs/site/index.html": "new"})
        git(tmp_path, "commit", "-q", "--allow-empty", "-m", "later")
        with pytest.raises(scope.ReleaseIdentityError, match="HEAD must equal"):
            scope.docs_site_only(tmp_path, base, head, merge)


class TestMain:
    def run_main(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *args: str
    ) -> str:
        out = tmp_path / "out"
        monkeypatch.setattr(sys, "argv", ["ci_scope", *args, "--output", str(out)])
        assert scope.main() == 0
        return out.read_text()

    def test_push_is_never_site_only(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        assert (
            self.run_main(monkeypatch, tmp_path, "--event", "push")
            == "docs_site_only=false\n"
        )

    def test_unclassifiable_pull_request_fails_closed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        text = self.run_main(
            monkeypatch,
            tmp_path,
            "--event",
            "pull_request",
            "--base-sha",
            "not-a-sha",
        )
        assert text == "docs_site_only=false\n"
