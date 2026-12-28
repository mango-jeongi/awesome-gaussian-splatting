"""Exercise the offline migration rehearsal with a separate legacy checkout."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts.qa import storage_rehearsal as rehearsal
from src.contracts import FieldEvidence
from src.curation import archive_paper
from src.observations import SignalStore
from src.openalex_cache import OpenAlexCache
from src.schema import PaperDatabase, PaperRecord
from src.workers.review import ReviewedExtractionStore


@pytest.fixture
def source(tmp_path):
    data = tmp_path / "external/data"
    signals = data / "signals"
    (signals / "history").mkdir(parents=True)
    (data / "extraction").mkdir()
    baseline = Path(__file__).resolve().parents[1] / "data/baselines/seed-a235a1e.json"
    source = data / "papers.json"
    source.write_bytes(baseline.read_bytes())
    (signals / "openalex-cache.json").write_text(OpenAlexCache().model_dump_json())
    for name in ("semanticscholar", "huggingface"):
        (signals / f"{name}.json").write_text(SignalStore(provider=name).model_dump_json())
    (signals / "semanticscholar-history.json").write_text('{"samples":[]}')
    (signals / "history/2026-11.json").write_text('{"observed_at":"2026-11-03T08:05:00Z"}')
    (data / "extraction/reviewed.json").write_text(ReviewedExtractionStore().model_dump_json())
    return source


def test_external_snapshot_rehearses_only_adjacent_sidecars(source, tmp_path):
    stage = tmp_path / "stage"
    before = rehearsal.source_inventory(source)
    rehearsal.main(["--source", str(source), "--workdir", str(stage)])
    report = json.loads((stage / "rehearsal.json").read_bytes())
    assert rehearsal.source_inventory(source) == before
    assert report["source_raw_sha256"] == before.pop(Path("papers.json"))
    assert report["typed_provider_sidecars_preserved"] == {
        (Path("data") / name).as_posix(): sha for name, sha in before.items()
    }
    assert Path("signals/history/2026-11.json") in before
    for name, expected in before.items():
        assert rehearsal.digest(stage / "data" / name) == expected
    assert report["v1_v2_generated_bytes_equal"]
    assert report["rollback_restored_exact_model"]


@pytest.mark.parametrize("target", ["source", "docs", "stage", "existing", "workdir", "linked"])
def test_unsafe_outputs_refused_before_staging(source, tmp_path, target):
    stage = tmp_path / "stage"
    report = tmp_path / "report.json"
    if target == "source":
        report = source
    elif target == "docs":
        report = source.parent.parent / "docs/report.json"
    elif target == "stage":
        report = stage / "data/manifest.json"
    elif target == "existing":
        report.write_text("preserve")
    elif target == "workdir":
        stage = source.parent / "scratch"
    else:
        report.symlink_to(source)
    before = rehearsal.source_inventory(source)
    with pytest.raises(SystemExit):
        rehearsal.main(["--source", str(source), "--workdir", str(stage), "--report", str(report)])
    assert not stage.exists()
    assert rehearsal.source_inventory(source) == before
    if target == "existing":
        assert report.read_text() == "preserve"


def test_incomplete_external_snapshot_does_not_use_checkout_cache(source, tmp_path):
    (source.parent / "signals/openalex-cache.json").unlink()
    with pytest.raises(ValueError, match="Missing or unsafe rehearsal input"):
        rehearsal.main(["--source", str(source), "--workdir", str(tmp_path / "stage")])


def test_changed_input_refuses_report(source, tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    build = rehearsal.build_artifacts

    def change_history(*args):
        (source.parent / "signals/history/new.json").write_text("[]")
        return build(*args)

    monkeypatch.setattr(rehearsal, "build_artifacts", change_history)
    with pytest.raises(ValueError, match="inputs changed"):
        rehearsal.main(["--source", str(source), "--workdir", str(stage)])
    assert not (stage / "rehearsal.json").exists()


def citation_pair():
    return PaperDatabase(
        total_count=2,
        papers=[
            PaperRecord(id="a", title="Citing paper", db_references=["b"]),
            PaperRecord(id="b", title="Cited paper", db_citations=["a"], db_citation_count=1),
        ],
    )


def exclude(db, key, *, merge=False):
    archive_paper(
        db,
        key,
        disposition="merged" if merge else "excluded",
        merged_into="b" if merge else None,
        reason="Reviewed fixture",
        evidence=[FieldEvidence(source="fixture", value="review")],
        reviewed_by="reviewer",
        reviewed_at=datetime(2026, 11, 8, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("keys", "evidence"),
    [
        (("a",), "source.db_references"),
        (("b",), "target.db_citations"),
        (("a", "b"), "source.db_references"),
        (("b", "a"), "target.db_citations"),
    ],
)
def test_removed_edge_keeps_archived_direction(keys, evidence):
    db = citation_pair()
    for key in keys:
        exclude(db, key)
    [change] = rehearsal.account_removed_edges(db, {("a", "b")})
    assert change["excluded_ids"] == sorted(keys)
    assert change["evidence"] == [evidence]
    with pytest.raises(ValueError, match="No archived evidence"):
        rehearsal.account_removed_edges(db, {("b", "a")})


def test_removed_edge_rejects_active_missing_or_merged_endpoints():
    db = citation_pair()
    with pytest.raises(ValueError, match="Unexplained baseline edge loss"):
        rehearsal.account_removed_edges(db, {("a", "b")})
    exclude(db, "a", merge=True)
    with pytest.raises(ValueError, match="Unexplained baseline edge loss"):
        rehearsal.account_removed_edges(db, {("a", "b")})
    db = citation_pair()
    exclude(db, "a")
    with pytest.raises(ValueError, match="Unexplained baseline edge loss"):
        rehearsal.account_removed_edges(db, {("a", "unknown")})
    db.archive["a"]["paper"]["db_references"] = []
    with pytest.raises(ValueError, match="No archived evidence"):
        rehearsal.account_removed_edges(db, {("a", "b")})
