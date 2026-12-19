"""Refresh the pinned ci.yml digest in tools/ci_attest.py after a reviewed edit."""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r'^(WORKFLOW_SHA256 = ")[0-9a-f]{64}(")$', re.MULTILINE)


def main() -> int:
    digest = hashlib.sha256(
        (ROOT / ".github/workflows/ci.yml").read_bytes()
    ).hexdigest()
    attest = ROOT / "tools/ci_attest.py"
    text = attest.read_text()
    updated, count = PIN.subn(rf"\g<1>{digest}\g<2>", text)
    if count != 1:
        print("WORKFLOW_SHA256 pin not found exactly once", file=sys.stderr)
        return 1
    attest.write_text(updated)
    print(f"WORKFLOW_SHA256 = {digest}" if updated != text else "pin already current")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
