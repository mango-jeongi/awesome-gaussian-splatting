import os
import subprocess
import sys
from pathlib import Path


def test_under_budget_site_still_obeys_release_reader(tmp_path):
    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / "bin"
    binary.mkdir()
    uv = binary / "uv"
    uv.write_text('#!/bin/sh\nshift\nshift\nexec "$TEST_PYTHON" "$@"\n')
    uv.chmod(0o755)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.html").write_text("ok")
    env = {
        **os.environ,
        "PATH": f"{binary}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(root),
        "TEST_PYTHON": sys.executable,
    }

    def run():
        return subprocess.run(
            ["bash", str(root / ".github/feed-public-budget.sh")],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    assert run().returncode == 0
    (docs / "link").symlink_to("index.html")
    rejected = run()
    assert rejected.returncode != 0
    assert "Release sites cannot contain symlinks" in rejected.stderr
    (docs / "link").unlink()
    (docs / "release.json").write_text("{}")
    rejected = run()
    assert rejected.returncode != 0
    assert "Site already contains release metadata" in rejected.stderr
    (docs / "release.json").unlink()
    for i in range(4_999):
        (docs / f"{i}.txt").touch()
    rejected = run()
    assert rejected.returncode != 0
    assert "Release size budget exceeded" in rejected.stderr
