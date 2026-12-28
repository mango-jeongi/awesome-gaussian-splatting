"""Candidate accounting and conflict review without loss of approved data."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from src.contracts import FieldEvidence
from src.curation import archive_paper
from src.enricher import MultiProviderEnricher
from src.extractors.arxiv import ArxivExtractor
from src.ingestion import prepare_ingestion
from src.relevance import RelevancePolicy
from src.schema import PaperDatabase, PaperRecord


def enricher():
    return MultiProviderEnricher(Path(__file__).resolve().parents[1] / "config" / "taxonomy.yaml")


def test_every_candidate_has_one_disposition_and_conflicts_do_not_abort_others():
    kept = PaperRecord(
        id="curated",
        arxiv_id="2401.00001",
        doi="10.1000/kept",
        title="Gaussian Splatting original fixture",
        published_date="2024-01-01",
    )
    db = PaperDatabase(papers=[kept], total_count=1)
    records = [
        PaperRecord(
            arxiv_id="2401.00002",
            title="Gaussian Splatting new accepted fixture",
            published_date="2024-01-02",
        ),
        PaperRecord(
            arxiv_id="2401.00003",
            title="Clinical ultrasound training fixture",
            published_date="2024-01-03",
        ),
        PaperRecord(
            arxiv_id="2401.00004",
            title="Neural radiance field foundation fixture",
            published_date="2024-01-04",
        ),
        PaperRecord(
            arxiv_id="2401.00001",
            doi="10.1000/contradiction",
            title="Gaussian Splatting identifier conflict",
            published_date="2024-01-01",
        ),
    ]
    before = db.model_dump()
    candidate, report = prepare_ingestion(db, records, RelevancePolicy(), enricher())
    assert db.model_dump() == before
    assert candidate.total_count == 2
    assert report["outcomes"] == {"include": 1, "exclude": 1, "review": 2}
    assert len(report["dispositions"]) == len(records)
    assert candidate.get("curated").doi == "10.1000/kept"
    assert candidate.get("2401.00002") is not None
    assert candidate.get("2401.00003") is None
    replay, replayed = prepare_ingestion(candidate, records, RelevancePolicy(), enricher())
    assert replay.model_dump() == candidate.model_dump()
    assert replayed["inserted_canonical_records"] == 0
    assert replayed["operations"]["unchanged"] == 1


def test_archived_exclusion_and_active_topic_disagreement_remain_reviewable():
    db = PaperDatabase(
        papers=[
            PaperRecord(
                id="removed", arxiv_id="2401.00001", title="Gaussian Splatting excluded fixture"
            ),
            PaperRecord(
                id="active", arxiv_id="2401.00002", title="Gaussian Splatting active fixture"
            ),
        ],
        total_count=2,
    )
    archive_paper(
        db,
        "removed",
        disposition="excluded",
        reason="Fixture reviewed exclusion",
        evidence=[FieldEvidence(source="fixture", value="scope exclusion")],
        reviewed_by="fixture reviewer",
        reviewed_at=datetime(2026, 11, 8, tzinfo=UTC),
    )
    records = [
        PaperRecord(arxiv_id="2401.00001", title="Gaussian Splatting source replay"),
        PaperRecord(arxiv_id="2401.00002", title="Unrelated medical source revision"),
    ]
    candidate, report = prepare_ingestion(db, records, RelevancePolicy(), enricher())
    assert candidate.model_dump() == db.model_dump()
    assert report["outcomes"] == {"include": 0, "exclude": 1, "review": 1}
    assert candidate.get("active") is not None
    assert "removed" in candidate.archive


def test_all_conflicting_records_leave_database_unchanged():
    record = PaperRecord(
        id="stable", arxiv_id="2401.00001", doi="10.1000/one", title="Gaussian Splatting fixture"
    )
    db = PaperDatabase(papers=[record], total_count=1)
    bad = PaperRecord(arxiv_id=record.arxiv_id, doi="10.1000/two", title=record.title)
    before = db.model_dump()
    candidate, report = prepare_ingestion(db, [bad], RelevancePolicy(), enricher())
    assert candidate.model_dump() == before
    assert report["outcomes"]["review"] == 1


def arxiv_revision(
    rev,
    title="Gaussian Splatting Rendering",
    abstract="We propose a rendering method for Gaussian splatting.",
    names=("Ava First", "Ben Last"),
    day=None,
):
    authors = "".join(f"<author><name>{n}</name></author>" for n in names)
    body = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
    <id>http://arxiv.org/abs/2401.00001v{rev}</id>
    <title>{title}</title><summary>{abstract}</summary>{authors}
    <published>2024-01-01T01:00:00Z</published><updated>2024-01-{day or rev:02d}T01:00:00Z</updated>
    </entry></feed>"""
    (rec,) = ArxivExtractor.parse_atom_xml(body)
    return rec


def staged(old, new):
    db = PaperDatabase(papers=[old], total_count=1)
    before = db.model_dump()
    original = new.model_dump()
    candidate, report = prepare_ingestion(db, [new], RelevancePolicy(), enricher())
    assert db.model_dump() == before and new.model_dump() == original
    (row,) = report["dispositions"]
    return db, candidate, row


def reviewed(p):
    data = p.model_dump()
    data["source"] = "manual"
    data["id"] = "stable:curated"
    for field in ("title", "authors", "first_author", "abstract", "tldr"):
        data["metadata_evidence"][field] = [
            FieldEvidence(
                source="manual",
                value=data[field],
                reviewed_at=datetime(2024, 1, 2, tzinfo=UTC),
                reviewed_by="Fixture",
            )
        ]
    return PaperRecord.model_validate(data)


@pytest.mark.parametrize(
    ("old", "new", "field"),
    [
        (arxiv_revision(1), arxiv_revision(2, title="Gaussian Splatting Updated"), "title"),
        (arxiv_revision(1), arxiv_revision(2, abstract="Shorter."), "abstract"),
        (
            arxiv_revision(1),
            arxiv_revision(
                2, abstract="A longer description of a new rendering method for Gaussian splatting."
            ),
            "abstract",
        ),
        (arxiv_revision(1), arxiv_revision(2, names=("Ben Last", "Ava First")), "authors"),
        (arxiv_revision(1), arxiv_revision(2, day=1, names=("Bob First", "Ben Last")), "authors"),
        (
            arxiv_revision(2),
            arxiv_revision(1, abstract="An obsolete and much longer rendering method description."),
            "abstract",
        ),
        (
            reviewed(arxiv_revision(1)),
            arxiv_revision(2, title="Gaussian Splatting Updated"),
            "title",
        ),
        (arxiv_revision(1), arxiv_revision(2, abstract="", names=()), "abstract"),
    ],
    ids=["title", "shorter", "longer", "reordered", "same-day", "stale", "reviewed", "incomplete"],
)
def test_revision_requires_atomic_review(old, new, field):
    db, result, row = staged(old, new)
    assert (row["outcome"], row["operation"], row["canonical_id"]) == ("review", "none", old.id)
    assert field in row["reason"]
    assert result.model_dump() == db.model_dump()
    with pytest.raises(ValueError, match="revision"):
        db.upsert([new])
    assert db.papers == [old] and not db.aliases


def test_unchanged_can_advance_with_both_evidence_records():
    old, new = arxiv_revision(1), arxiv_revision(2)
    _, result, row = staged(old, new)
    assert (row["outcome"], row["operation"]) == ("include", "updated")
    merged = result.papers[0]
    assert merged.updated_date == new.updated_date
    assert (
        merged.metadata_evidence["published_date"]
        == old.metadata_evidence["published_date"] + new.metadata_evidence["published_date"]
    )
    _, replay, row = staged(merged, new)
    assert row["operation"] == "unchanged" and replay.papers == [merged]


def test_unknown_backfill_allowed():
    old, new = arxiv_revision(1, names=(), abstract=""), arxiv_revision(2)
    _, result, row = staged(old, new)
    assert row["outcome"] == "include"
    assert (result.papers[0].authors, result.papers[0].abstract) == (new.authors, new.abstract)


def test_unrelated_good_record_proceeds():
    old, new = arxiv_revision(1), arxiv_revision(2, names=("Ben Last", "Ava First"))
    db = PaperDatabase(papers=[old], total_count=1)
    unrelated = PaperRecord(arxiv_id="2401.00002", title="Gaussian Splatting Alternative Method")
    result, report = prepare_ingestion(db, [new, unrelated], RelevancePolicy(), enricher())
    assert report["outcomes"] == {"review": 1, "include": 1, "exclude": 0}
    assert result.get(old.id) == old and result.get(unrelated.id)
    assert db.papers == [old]
