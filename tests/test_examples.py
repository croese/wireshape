"""Run the examples end to end so they can't silently rot."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

EXAMPLES = Path(__file__).parent.parent / "examples"


def test_employee_directory_demo() -> None:
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / "employee_directory" / "demo.py")],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "from_v1 == from_v2: True" in out
    assert "Same employee: True" in out
    assert "Parsed Employee.salary:        None" in out
    assert '"start_date":"15/01/2024"' in out
    assert '"hiredOn":"2024-01-15"' in out
    for error in ("HTTPStatusError:", "ResponseShapeError:", "ConfigError:"):
        assert error in out
