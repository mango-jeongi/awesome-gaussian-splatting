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


def test_cleanup_refreshes_main_before_reading_retained_manifest(tmp_path):
    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / "bin"
    binary.mkdir()
    commands = {
        "du": '#!/bin/sh\nprintf "200000001\\tdocs\\n"\n',
        "uv": '#!/bin/sh\ncase "$*" in *MAX_BYTES*) echo 200000000;; esac\n',
        "git": (
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$TEST_GIT_LOG"\n'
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
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_RUN_ID": "1",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    subprocess.run(
        ["bash", str(root / ".github/feed-public-budget.sh")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert log.read_text().splitlines() == [
        "fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main",
        "show origin/main:docs/data/manifest.json",
    ]
    log.unlink()
    rejected = subprocess.run(
        ["bash", str(root / ".github/feed-public-budget.sh")],
        cwd=tmp_path,
        env={**env, "FAIL_FETCH": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert rejected.returncode != 0
    assert log.read_text().splitlines() == [
        "fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main"
    ]
