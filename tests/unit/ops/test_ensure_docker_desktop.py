"""Tests for scripts/launchd/ensure-docker-desktop.sh (Docker Desktop starter).

docker, pgrep and open are faked through the script's *_CMD seams, so nothing
touches the real Docker daemon or launches an app.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).parent.parent.parent.parent / "scripts" / "launchd"
_SCRIPT = _SCRIPTS_DIR / "ensure-docker-desktop.sh"
_PLIST = _SCRIPTS_DIR / "ch.hydrosolutions.sapphire-docker-ensure.plist"


def _stub(path: Path, *, exit_code: int, record: Path | None = None) -> Path:
    body = "#!/bin/bash\n"
    if record is not None:
        body += f'echo "$@" >> "{record}"\n'
    body += f"exit {exit_code}\n"
    path.write_text(body)
    path.chmod(0o755)
    return path


def _run(
    tmp_path: Path, *, docker_ok: bool, app_running: bool, open_ok: bool = True
) -> tuple[subprocess.CompletedProcess[str], Path]:
    opened = tmp_path / "opened.txt"
    env = {
        **os.environ,
        "DOCKER_CMD": str(_stub(tmp_path / "docker", exit_code=0 if docker_ok else 1)),
        "PGREP_CMD": str(
            _stub(
                tmp_path / "pgrep",
                exit_code=0 if app_running else 1,
                record=tmp_path / "pgrep_args.txt",
            )
        ),
        "OPEN_CMD": str(
            _stub(tmp_path / "open", exit_code=0 if open_ok else 1, record=opened)
        ),
    }
    result = subprocess.run(
        ["bash", str(_SCRIPT)], capture_output=True, text=True, env=env
    )
    return result, opened


class TestEnsureDockerDesktop:
    def test_engine_answering_does_nothing(self, tmp_path: Path) -> None:
        result, opened = _run(tmp_path, docker_ok=True, app_running=False)
        assert result.returncode == 0
        assert not opened.exists()

    def test_app_not_running_opens_it_in_the_background(self, tmp_path: Path) -> None:
        result, opened = _run(tmp_path, docker_ok=False, app_running=False)
        assert result.returncode == 0
        assert opened.read_text().split() == ["-g", "/Applications/Docker.app"]
        # exact match on the main process name, so Helper processes never count
        assert (tmp_path / "pgrep_args.txt").read_text().strip() == "-x Docker Desktop"
        assert "starting it" in result.stdout

    def test_app_running_but_engine_silent_is_left_alone(self, tmp_path: Path) -> None:
        result, opened = _run(tmp_path, docker_ok=False, app_running=True)
        assert result.returncode == 0
        assert not opened.exists()
        assert "not touching" in result.stdout

    def test_failure_to_open_exits_nonzero(self, tmp_path: Path) -> None:
        result, _ = _run(tmp_path, docker_ok=False, app_running=False, open_ok=False)
        assert result.returncode == 1
        assert "could not start" in result.stdout


class TestEnsureDockerDesktopAgent:
    def test_plist_runs_at_load_and_every_five_minutes(self) -> None:
        plist = plistlib.loads(_PLIST.read_bytes())
        assert plist["Label"] == "ch.hydrosolutions.sapphire-docker-ensure"
        assert plist["RunAtLoad"] is True
        assert plist["StartInterval"] == 300
        assert plist["ProgramArguments"][-1].endswith(
            "scripts/launchd/ensure-docker-desktop.sh"
        )
