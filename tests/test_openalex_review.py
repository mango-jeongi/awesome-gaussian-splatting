"""An explicit identity rejection must fence every projection without destroying evidence."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from src.contracts import FieldEvidence
from src.coverage import SnapshotInputs, _providers
from src.extractors.citations import apply_cached_citations, enrich_database_citations
from src.extractors.openalex import OpenAlexWork
from src.observations import SignalStore
from src.openalex_cache import OpenAlexCache, refresh_openalex
from src.public_signals import public_signals
from src.public_trending import public_trending
from src.ranking import RankingConfig, rank_trending
from src.schema import PaperDatabase, PaperRecord

NOW = datetime(2026, 11, 9, tzinfo=UTC)


def fixture():
    held = PaperRecord(
        id="held",
        title="Distinct conference work",
        doi="10.1234/conference",
        published_date="2026-10-01",
        published_date_precision="day",
        date_placement="observed",
        metadata_evidence={
            "openalex_id": [
                FieldEvidence(
                    source="identity review", value=None, reviewed_by="reviewer", reviewed_at=NOW
                )
            ]
        },
    )
    other = PaperRecord(id="other", title="Unrelated", openalex_id="https://openalex.org/W2")
    cache = OpenAlexCache()
    for when in [NOW - timedelta(days=28), NOW]:
        cache.record(
            held.id,
            OpenAlexWork(
                id="https://openalex.org/W1",
                cited_by_count=4 if when == NOW else 1,
                referenced_works=[other.openalex_id],
            ),
            when,
        )
    cache.record(
        other.id,
        OpenAlexWork(
            id=other.openalex_id, cited_by_count=9, referenced_works=["https://openalex.org/W1"]
        ),
        NOW,
    )
    return PaperDatabase(papers=[held, other], total_count=2), cache


def test_reviewed_null_hides_stale_cache_and_graph_without_losing_history(tmp_path):
    db, cache = fixture()
    source = tmp_path / "data/signals"
    source.mkdir(parents=True)
    path = source / "openalex-cache.json"
    cache.save(path)
    before = path.read_bytes()
    db._signal_stores["openalex"] = cache.signals
    projected, counts = _providers(SnapshotInputs(tmp_path), db, NOW)
    assert len(projected.history) == 1
    assert counts["openalex"]["fresh_successful_values"] == 1
    assert counts["openalex"]["velocity_statuses"]["no_observations"] == 1
    assert counts["openalex"]["latest_attempt_statuses"] == {"ambiguous": 1, "ok": 1}
    assert apply_cached_citations(db, cache)["total_edges"] == 0
    assert db.get("held").openalex_id is None
    assert db.get("held").referenced_works == []
    assert db.get("other").citation_count == 9
    for directory in (source, tmp_path):
        signals = public_signals(db, directory)["papers"]
        assert signals["held"]["openalex"]["status"] == "ambiguous"
        assert signals["held"]["openalex"]["citation_count"] is None
        assert signals["other"]["openalex"]["citation_count"] == 9
    hf = SignalStore(provider="huggingface")
    report = rank_trending(db.papers, cache, hf, now=NOW, config=RankingConfig())
    row = next(r for r in report["papers"] if r["paper_id"] == "held")
    assert row["score"] is None and row["velocity"]["status"] == "no_observations"
    db.last_updated = NOW.isoformat()
    assert (
        public_trending(db, source, RankingConfig())["providers"]["openalex"]["papers"]["held"][
            "score"
        ]
        is None
    )
    assert cache.model_dump() == OpenAlexCache.load(path).model_dump()
    assert path.read_bytes() == before and len(cache.history) == 3


def test_reviewed_null_blocks_refresh_and_explicit_client_but_unmatched_is_eligible(tmp_path):
    db, cache = fixture()
    p = db.papers[0]
    path = tmp_path / "cache.json"
    cache.save(path)
    before = path.read_bytes()
    report = refresh_openalex([p], path, object(), now=NOW + timedelta(days=60), cache_only=True)
    assert report["due"] == 0 and report["identity_holds"] == 1
    client = SimpleNamespace(requests=0, cost_usd=0)
    assert refresh_openalex([p], path, client, now=NOW + timedelta(days=60))["attempted"] == 0
    assert path.read_bytes() == before
    assert (
        enrich_database_citations(PaperDatabase(papers=[p], total_count=1), client=object())[
            "enriched_papers"
        ]
        == 0
    )
    plain = PaperRecord(id="unknown", title="Unmatched")
    assert refresh_openalex([plain], path, object(), now=NOW, cache_only=True)["due"] == 1
