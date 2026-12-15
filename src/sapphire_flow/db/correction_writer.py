"""The connection pool of the level-correction writer (Stage 2 M2-write).

The pool exists only when the opt-in overlay `docker-compose.correction-writer.yml`
mounts the secret (sign-in plan R5); otherwise `sapphire_correction_writer` is
NOLOGIN, there is no pool, and the write routes answer 404. The role is a separate
LOGIN role that the pool logs in as, never one a session switches into: the
0104/0112 guard triggers test `session_user`."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

import sqlalchemy as sa
from sqlalchemy.engine import make_url

from sapphire_flow.exceptions import ConfigurationError

WRITER_ROLE: Final = "sapphire_correction_writer"
PASSWORD_FILE_ENV: Final = "SAPPHIRE_CORRECTION_WRITER_DB_PASSWORD_FILE"
STATEMENT_TIMEOUT_MS: Final = 5_000
LOCK_TIMEOUT_MS: Final = 2_000
POOL_TIMEOUT_S: Final = 5


def build_writer_engine() -> sa.Engine | None:
    path = os.environ.get(PASSWORD_FILE_ENV, "").strip()
    if not path:
        return None
    try:
        password = Path(path).read_text().strip()
    except OSError as exc:
        raise ConfigurationError(f"{PASSWORD_FILE_ENV} is set but unreadable") from exc
    if not password:
        raise ConfigurationError(f"{PASSWORD_FILE_ENV} is set but empty")
    url = make_url(os.environ["DATABASE_URL"]).set(
        username=WRITER_ROLE, password=password
    )
    return sa.create_engine(
        url,
        pool_size=2,
        max_overflow=1,
        pool_timeout=POOL_TIMEOUT_S,
        pool_pre_ping=True,
        connect_args={
            "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS} "
            f"-c lock_timeout={LOCK_TIMEOUT_MS}"
        },
    )
