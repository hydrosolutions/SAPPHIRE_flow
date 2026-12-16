#!/usr/bin/env python3
"""Decide whether a pull request changes only the public docs site.

Prints ``docs_site_only=true`` or ``docs_site_only=false`` (to ``--output`` when
given, else stdout). Anything unexpected yields ``false`` so the full CI path runs.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# -I excludes the script directory. Resolve only this checkout's trusted tools.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_identity import (  # noqa: E402
    ReleaseIdentityError,
    git,
    git_bytes,
    require_full_sha,
)

SITE_PREFIX = b"docs/site/"
REGULAR_FILE = {b":000000", b":100644", b"000000", b"100644"}


def site_only_diff(root: Path, before: str, after: str) -> bool:
    """True when the diff is non-empty and touches only regular files in docs/site/."""
    raw = git_bytes(
        [
            "diff",
            "--raw",
            "-z",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--ignore-submodules=none",
            before,
            after,
            "--",
        ],
        cwd=root,
    )
    fields = raw.split(b"\0")
    if fields.pop() != b"" or len(fields) % 2 or not fields:
        return False
    for index in range(0, len(fields), 2):
        metadata = fields[index].split()
        if len(metadata) != 5:
            return False
        old_mode, new_mode, _, _, status = metadata
        path = fields[index + 1]
        if (
            old_mode not in REGULAR_FILE
            or new_mode not in REGULAR_FILE
            or status not in {b"A", b"M", b"D"}
            or not path.startswith(SITE_PREFIX)
        ):
            return False
    return True


def docs_site_only(root: Path, base_sha: str, head_sha: str, merge_sha: str) -> bool:
    for sha in (base_sha, head_sha, merge_sha):
        require_full_sha(sha)
    if git(["rev-parse", "HEAD"], cwd=root, harden=True) != merge_sha:
        raise ReleaseIdentityError("HEAD must equal event merge SHA")
    parents = git(
        ["rev-list", "--parents", "-n", "1", merge_sha], cwd=root, harden=True
    ).split()
    if len(parents) != 3 or parents[0] != merge_sha or parents[2] != head_sha:
        raise ReleaseIdentityError(
            "event merge must have two parents, the second the event head"
        )
    tested = parents[1]
    ancestors = git(
        ["merge-base", "--all", tested, head_sha], cwd=root, harden=True
    ).split()
    if len(ancestors) != 1:
        raise ReleaseIdentityError("PR needs exactly one merge-base with tested base")
    return site_only_diff(root, ancestors[0], head_sha) and site_only_diff(
        root, tested, merge_sha
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", choices=["pull_request", "push"], required=True)
    parser.add_argument("--base-sha", default="")
    parser.add_argument("--head-sha", default="")
    parser.add_argument("--merge-sha", default="")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    result = False
    if args.event == "pull_request":
        try:
            result = docs_site_only(root, args.base_sha, args.head_sha, args.merge_sha)
        except (
            ReleaseIdentityError,
            OSError,
            ValueError,
            subprocess.SubprocessError,
        ) as exc:
            print(f"ci scope: full CI (cannot classify: {exc})", file=sys.stderr)
    line = f"docs_site_only={'true' if result else 'false'}\n"
    if args.output is None:
        sys.stdout.write(line)
    else:
        with args.output.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
