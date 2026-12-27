"""Rehearse full-corpus storage parity and failures in an isolated directory."""

import argparse
import hashlib
import json
import shutil
from pathlib import Path

import src.storage as storage
from src.builder import build_artifacts
from src.curation import validate_archive
from src.public_signals import public_signals
from src.public_trending import public_trending
from src.ranking import RankingConfig
from src.schema import PaperDatabase, PaperRecord
from src.storage import _encode


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_inventory(source: Path) -> dict[Path, str]:
    """Bind the legacy catalog and the provider/review inputs used by its builder."""
    data = source.parent
    signals = data / "signals"
    if signals.is_symlink() or (data / "extraction").is_symlink():
        raise ValueError("Linked source directories are unsafe for rehearsal")
    inputs = {
        source,
        data / "extraction/reviewed.json",
        signals / "openalex-cache.json",
        signals / "semanticscholar.json",
        signals / "huggingface.json",
    }
    for path in signals.rglob("*"):
        if path.is_symlink():
            raise ValueError("Linked provider inputs are unsafe for rehearsal")
        if path.suffix == ".json":
            inputs.add(path)
    for path in inputs:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or unsafe rehearsal input: {path}")
    return {path.relative_to(data): digest(path) for path in sorted(inputs)}


def account_removed_edges(db: PaperDatabase, missing: set[tuple[str, str]]) -> list[dict]:
    """Require a reviewed exclusion and a preserved copy of each lost directed edge."""
    archive = validate_archive(db).entries
    active = {paper.id for paper in db.papers}
    removed = []
    for source, target in sorted(missing):
        endpoints = {source, target}
        excluded = endpoints - active
        if not excluded or any(
            key not in archive or archive[key].disposition != "excluded" for key in excluded
        ):
            raise ValueError(f"Unexplained baseline edge loss: {source} -> {target}")
        # An earlier exclusion can remove the reverse link before the second
        # endpoint is archived. One directionally correct archive copy suffices.
        evidence = []
        if source in excluded and target in archive[source].paper.db_references:
            evidence.append("source.db_references")
        if target in excluded and source in archive[target].paper.db_citations:
            evidence.append("target.db_citations")
        if not evidence:
            raise ValueError(f"No archived evidence for baseline edge: {source} -> {target}")
        removed.append(
            {
                "source": source,
                "target": target,
                "disposition": "Reviewed exclusion with archived citation evidence",
                "excluded_ids": sorted(excluded),
                "evidence": evidence,
            }
        )
    return removed


def main(argv=None):
    if not __debug__:
        raise RuntimeError("Storage rehearsal needs Python assertions enabled")
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workdir", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--source",
        type=Path,
        default=root / "data/papers.json",
        help="Legacy catalog alongside its signals/ and extraction/reviewed.json",
    )
    args = parser.parse_args(argv)
    if (
        args.source.is_symlink()
        or args.workdir.is_symlink()
        or (args.report and args.report.is_symlink())
    ):
        parser.error("Use unlinked source, work and report paths")
    stage = args.workdir.resolve()
    source = args.source.resolve()
    report_path = (args.report or stage / "rehearsal.json").resolve()
    protected = (root / "data", root / "docs", source.parent, source.parent.parent / "docs")
    for candidate in (stage, report_path):
        if candidate == root or any(candidate.is_relative_to(p) for p in protected):
            parser.error("Use isolated work/report paths outside canonical data and deployed docs")
    if stage.exists() and (not stage.is_dir() or any(stage.iterdir())):
        parser.error("Use a new or empty work directory")
    if (
        report_path.exists()
        or stage.is_relative_to(report_path)
        or any(report_path.is_relative_to(stage / name) for name in ("legacy", "data", "v1", "v2"))
    ):
        parser.error("Use a new report path outside the rehearsal inputs and builds")

    inputs = source_inventory(source)
    frozen = stage / "legacy" / source.name
    data = stage / "data"
    manifest = data / "manifest.json"
    for name, expected in inputs.items():
        target = frozen.parent / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source.parent / name, target)
        if digest(target) != expected:
            raise ValueError(f"Rehearsal input changed during copy: {name}")
        if target != frozen:
            (data / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(target, data / name)
    if json.loads(frozen.read_bytes()).get("schema_version") != "1.0.0":
        parser.error("Rehearsal requires a legacy v1 catalog")
    legacy = PaperDatabase.load(frozen)
    snapshot = storage.write_store(legacy, manifest)
    loaded = storage.load_store(manifest)
    assert loaded.model_dump() == legacy.model_dump()
    config = RankingConfig.load(root / "config/ranking.yaml")
    assert public_signals(legacy, frozen.parent / "signals") == public_signals(
        loaded, data / "signals"
    )
    assert public_trending(legacy, frozen.parent / "signals", config) == public_trending(
        loaded, data / "signals", config
    )

    def inventory():
        return {
            str(p.relative_to(stage)): (digest(p), p.stat().st_mtime_ns)
            for p in data.rglob("*.json")
        }

    before = inventory()
    loaded.save(manifest)
    assert inventory() == before
    for name, path in [("v1", frozen), ("v2", manifest)]:
        dest = stage / name
        dest.mkdir(exist_ok=True)
        build_artifacts(
            path, root / "config/taxonomy.yaml", dest / "README.md", dest / "papers.json"
        )

    def artifacts(name):
        return {
            str(p.relative_to(stage / name)): digest(p)
            for p in (stage / name).rglob("*")
            if p.is_file() and not p.name.endswith(".lock")
        }

    assert artifacts("v1") == artifacts("v2")
    public_before = artifacts("v2")
    build_artifacts(
        manifest, root / "config/taxonomy.yaml", stage / "v2/README.md", stage / "v2/papers.json"
    )
    assert artifacts("v2") == public_before
    baseline_bytes = manifest.read_bytes()
    first = storage.load_store(manifest)
    stale = storage.load_store(manifest)
    first.upsert(
        [
            PaperRecord(
                id="rehearsal:first",
                title="Gaussian splatting isolated writer fixture",
                published_date="2026-11-10",
            )
        ]
    )
    first.save(manifest)
    advanced = manifest.read_bytes()
    stale.upsert(
        [
            PaperRecord(
                id="rehearsal:stale",
                title="Gaussian splatting stale writer fixture",
                published_date="2026-11-10",
            )
        ]
    )
    try:
        stale.save(manifest)
    except storage.ConcurrentWriteError:
        pass
    else:
        raise AssertionError("Stale writer accepted")
    assert (
        manifest.read_bytes() == advanced
        and storage.load_store(manifest).get("rehearsal:first") is not None
    )
    storage._atomic_write(manifest, baseline_bytes)
    assert storage.load_store(manifest).model_dump() == legacy.model_dump()
    shard = data / snapshot["shards"][0]["path"]
    assert shard.resolve().is_relative_to(stage.resolve())
    raw = shard.read_bytes()
    try:
        storage._atomic_write(shard, b"{}")
        try:
            storage.load_store(manifest)
        except ValueError:
            pass
        else:
            raise AssertionError("Corrupt shard accepted")
        shard.unlink()
        try:
            storage.load_store(manifest)
        except FileNotFoundError:
            pass
        else:
            raise AssertionError("Missing shard accepted")
    finally:
        storage._atomic_write(shard, raw)
    interrupted = storage.load_store(manifest)
    interrupted.upsert(
        [
            PaperRecord(
                id="rehearsal:interrupted",
                title="Gaussian splatting interrupted stage fixture",
                published_date="2026-11-10",
            )
        ]
    )
    real_publish = storage._publish_component
    injected = []

    def fail_after_component(component_root, prefix, value):
        result = real_publish(component_root, prefix, value)
        if not injected:
            injected.append("data/" + result["path"])
            raise OSError("Intentional staged-write interruption")
        return result

    storage._publish_component = fail_after_component
    try:
        try:
            interrupted.save(manifest)
        except OSError:
            pass
        else:
            raise AssertionError("Failure injection not exercised")
    finally:
        storage._publish_component = real_publish
    assert (
        injected
        and manifest.read_bytes() == baseline_bytes
        and storage.load_store(manifest).model_dump() == legacy.model_dump()
    )
    base = json.loads((root / "data/baselines/seed-a235a1e.json").read_bytes())
    old_edges = {(p["id"], t) for p in base["papers"] for t in p.get("db_references", [])}
    edges = {(p.id, t) for p in legacy.papers for t in p.db_references}
    removed = account_removed_edges(legacy, old_edges - edges)
    if source_inventory(source) != inputs or source_inventory(frozen) != inputs:
        raise ValueError("Rehearsal inputs changed before verification completed")
    source_hash = inputs.pop(Path(source.name))
    if any(digest(data / name) != expected for name, expected in inputs.items()):
        raise ValueError("Migrated sidecars differ from the source snapshot")
    report = {
        "source_raw_sha256": source_hash,
        "source_records": legacy.total_count,
        "v2_monthly_shards": len(snapshot["shards"]),
        "v2_content_sha256": snapshot["content_sha256"],
        "all_record_fields_order_aliases_archive_equal": True,
        "typed_provider_sidecars_preserved": {
            (Path("data") / name).as_posix(): expected for name, expected in inputs.items()
        },
        "public_provider_and_trending_payloads_equal": True,
        "public_build_file_count": len(public_before),
        "v1_v2_generated_bytes_equal": True,
        "noop_store_bytes_and_mtimes_equal": True,
        "noop_build_bytes_equal": True,
        "stale_writer_refused": True,
        "accepted_concurrent_update_preserved": True,
        "rollback_restored_exact_model": True,
        "missing_and_corrupt_shards_refused": True,
        "interrupted_stage_preserved_manifest": True,
        "injected_unreferenced_component": injected[0],
        "baseline_edges": len(old_edges),
        "active_edges_preserved": len(old_edges & edges),
        "removed_edges_accounted": removed,
        "new_edges": len(edges - old_edges),
        "canonical_modified": False,
        "writer_defaults_switched": False,
        "remote_writers_verified": False,
        "scope": "Isolated full-corpus rehearsal; canonical activation and remote rollout remain pending.",
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("xb") as stream:
        stream.write(_encode(report))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
