import os
import subprocess
import sys
from pathlib import Path

import pytest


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


@pytest.fixture
def run_cleanup(tmp_path):
    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / "bin"
    binary.mkdir()
    commands = {
        "du": '#!/bin/sh\nprintf "200000001\\tdocs\\n"\n',
        "uv": '#!/bin/sh\ncase "$*" in *MAX_BYTES*) echo 200000000;; *) echo "$*";; esac\n',
        "git": (
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$TEST_GIT_LOG"\n'
            'if [ "$1" = rev-parse ]; then echo "$TEST_FEED_SHA"; fi\n'
            'if [ "$1" = merge-base ]; then exit "${FAIL_ANCESTRY:-0}"; fi\n'
            'if [ "$1" = fetch ] && [ "${FAIL_FETCH:-0}" = 1 ]; then exit 1; fi\n'
            'if [ "$1" = show ]; then printf "{\\"build_digest\\":\\"%064d\\"}" 2; fi\n'
        ),
    }
    for name, script in commands.items():
        path = binary / name
        path.write_text(script)
        path.chmod(0o755)
    manifest_dir = tmp_path / "reports/public-manifests"
    manifest_dir.mkdir(parents=True)
    for number, name in enumerate(
        (
            "572056d9091426ff25b1ddbd22446784787e739a6bb94e14f743d93372008aa7.json",
            "09ad26870a189d9d453af0f3075793fe0276fbd683835e34e844be3530369278.json",
        ),
        start=3,
    ):
        (manifest_dir / name).write_text(f'{{"build_digest":"{number:064d}"}}')
    (tmp_path / "docs/data").mkdir(parents=True)
    (tmp_path / "docs/data/manifest.json").write_text(f'{{"build_digest":"{1:064d}"}}')
    log = tmp_path / "git.log"
    env = {
        **os.environ,
        "PATH": f"{binary}{os.pathsep}{os.environ['PATH']}",
        "TEST_GIT_LOG": str(log),
        "TEST_FEED_SHA": "a" * 40,
        "RECOVERY_FEED_SHA": "",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_RUN_ID": "1",
        "GITHUB_RUN_ATTEMPT": "1",
    }

    def run(**overrides):
        log.write_text("")
        return subprocess.run(
            ["bash", str(root / ".github/feed-public-budget.sh")],
            cwd=tmp_path,
            env={**env, **overrides},
            capture_output=True,
            text=True,
            check=False,
        )

    return run


def test_cleanup_refreshes_main_before_reading_retained_manifest(tmp_path, run_cleanup):
    log = tmp_path / "git.log"
    result = run_cleanup()
    assert result.returncode == 0, result.stderr
    assert "--recovery-feed-sha" not in result.stdout
    assert "--max-delete-files 1000" in result.stdout
    assert "--max-delete-bytes 250000000" in result.stdout
    assert "--max-scan-bytes 450000000" in result.stdout
    assert log.read_text().splitlines() == [
        "fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main",
        "show origin/main:docs/data/manifest.json",
    ]
    rejected = run_cleanup(FAIL_FETCH="1")
    assert rejected.returncode != 0
    assert log.read_text().splitlines() == [
        "fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main"
    ]


def test_recovery_requires_pinned_feed_and_uses_explicit_limits(tmp_path, run_cleanup):
    sha = "a" * 40
    result = run_cleanup(RECOVERY_FEED_SHA=sha)
    assert result.returncode == 0, result.stderr
    commands = (tmp_path / "git.log").read_text().splitlines()
    assert any(c.startswith("rev-parse ") and "refs/remotes/origin/feed" in c for c in commands)
    assert f"merge-base --is-ancestor {sha} HEAD" in commands
    (plan,) = (line for line in result.stdout.splitlines() if "src.public_cleanup plan " in line)
    assert f"--recovery-feed-sha {sha}" in plan
    assert "--max-delete-files 3000" in plan
    assert "--max-delete-bytes 1300000000" in plan
    assert "--max-scan-bytes 1500000000" in plan
    assert "src.public_cleanup apply " in result.stdout
    assert "read_site(" in result.stdout


@pytest.mark.parametrize(
    "overrides",
    [
        {"GITHUB_EVENT_NAME": "schedule"},
        {"RECOVERY_FEED_SHA": "A" * 40, "TEST_FEED_SHA": "A" * 40},
        {"RECOVERY_FEED_SHA": "a" * 39, "TEST_FEED_SHA": "a" * 39},
        {"TEST_FEED_SHA": "b" * 40},
        {"FAIL_ANCESTRY": "1"},
    ],
)
def test_invalid_recovery_refused_before_cleanup(run_cleanup, overrides):
    result = run_cleanup(**{"RECOVERY_FEED_SHA": "a" * 40, **overrides})
    assert result.returncode != 0
    assert "src.public_cleanup" not in result.stdout
