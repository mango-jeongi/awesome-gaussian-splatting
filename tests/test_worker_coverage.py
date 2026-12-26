import hashlib
import json
from datetime import UTC, datetime

import pytest

from src.schema import PaperDatabase, PaperRecord
from src.workers.__main__ import main
from src.workers.coverage import ExtractionCoverage, retain_terminal_jobs, scan_coverage
from src.workers.queue import ExtractedCandidate, ExtractionQueue, ExtractionResult
from src.workers.review import CandidateDecision, ReviewedCandidate, ReviewedExtractionStore


def test_full_active_inventory_pending_and_unavailable(tmp_path):
    db = PaperDatabase(
        papers=[
            PaperRecord(id="p", title="Available method", pdf_url="https://example.org/p.pdf"),
            PaperRecord(id="q", title="No PDF method"),
        ],
        total_count=2,
    )
    report = scan_coverage(db, [], extractor_version="v1")
    assert report.summary == {"queued": 1, "unavailable": 1}
    assert report.records["p"]["job_key"] is None
    assert report.records["p"]["source_task_id"] in report.source_tasks
    assert report.source_tasks[report.records["p"]["source_task_id"]].identity_verification_required
    path = tmp_path / "coverage.json"
    report.save(path)
    before = path.read_bytes(), path.stat().st_mtime_ns
    scan_coverage(db, [], extractor_version="v1").save(path)
    assert before == (path.read_bytes(), path.stat().st_mtime_ns)
    assert "not a global availability" in report.records["q"]["reason"]


def test_processed_requires_valid_result_and_active_version(tmp_path):
    queue = ExtractionQueue(tmp_path / "queue")
    digest = hashlib.sha256(b"fixture").hexdigest()
    job = queue.enqueue("p", digest, "v1", "fixture")
    lease = queue.claim()
    queue.finish(
        job.key,
        lease.lease_token,
        ExtractionResult(
            job_key=job.key,
            paper_id="p",
            pdf_sha256=digest,
            extractor_version="v1",
            completed_at=datetime.now(UTC),
            page_count=1,
        ),
    )
    db = PaperDatabase(papers=[PaperRecord(id="p", title="Processed method")], total_count=1)
    report = scan_coverage(db, [queue], extractor_version="v1")
    assert (
        report.records["p"]["state"] == "processed" and report.records["p"]["accepted_cells"] == 0
    )
    assert scan_coverage(db, [queue], extractor_version="v2").summary == {"unavailable": 1}
    (queue.root / "results" / f"{job.key}.json").write_text("{}")
    with pytest.raises(ValueError):
        scan_coverage(db, [queue], extractor_version="v1")


def test_unsupported_input_and_local_source_review_task(tmp_path):
    queue = ExtractionQueue(tmp_path / "queue")
    job = queue.enqueue("p", "a" * 64, "v1", "fixture")
    lease = queue.claim()
    queue.fail(job.key, lease.lease_token, "size_limit")
    db = PaperDatabase(
        papers=[
            PaperRecord(id="p", title="Oversized method"),
            PaperRecord(id="q", title="Local candidate"),
        ],
        total_count=2,
    )
    report = scan_coverage(
        db, [queue], extractor_version="v1", local_sources={"q": ["file:///local/candidate.pdf"]}
    )
    assert report.summary == {"unsupported": 1, "queued": 1}
    assert "size_limit" in report.records["p"]["reason"]
    assert report.records["q"]["job_key"] is None


@pytest.mark.parametrize("kind", ["queue_file", "missing", "empty_directory"])
def test_coverage_cli_rejects_invalid_queue_without_writing_report(tmp_path, capsys, kind):
    queue = tmp_path / "queue"
    if kind == "queue_file":
        queue.write_text('{"schema_version":"1.0.0","jobs":{}}')
    elif kind == "empty_directory":
        queue.mkdir()
    output = tmp_path / "coverage.json"
    with pytest.raises(SystemExit) as error:
        main(
            [
                "coverage",
                "--data",
                str(tmp_path / "not-read.json"),
                "--queue",
                str(queue),
                "--extractor-version",
                "v1",
                "--output",
                str(output),
            ]
        )
    assert error.value.code == 2
    assert "existing queue directory containing queue.json" in capsys.readouterr().err
    assert not output.exists()


@pytest.fixture
def history(tmp_path):
    papers = [
        PaperRecord(id="p", title="Parsed paper", pdf_url="https://example.org/p.pdf"),
        PaperRecord(id="q", title="Oversized paper"),
    ]
    prior_db = PaperDatabase(papers=papers, total_count=2)
    queue = ExtractionQueue(tmp_path / "old")
    job = queue.enqueue("p", "a" * 64, "v1", "fixture")
    cell = ExtractedCandidate(
        kind="numeric_cell", page=1, bbox=(0, 0, 1, 1), confidence=0.5, raw_value="42"
    )
    lease = queue.claim()
    queue.finish(
        job.key,
        lease.lease_token,
        ExtractionResult(
            job_key=job.key,
            paper_id=job.paper_id,
            pdf_sha256=job.pdf_sha256,
            extractor_version="v1",
            completed_at=datetime.now(UTC),
            page_count=1,
            candidates=[cell],
        ),
    )
    item = ReviewedCandidate(
        paper_id=job.paper_id,
        job_key=job.key,
        pdf_sha256=job.pdf_sha256,
        result_sha256=queue.load().jobs[job.key].result_sha256,
        source_url=job.source_url,
        original=cell,
        decision=CandidateDecision(
            candidate_index=0,
            disposition="rejected",
            reason="Missing unit",
            source_checked=True,
            reviewed_by="Fixture reviewer",
            reviewed_at=datetime.now(UTC),
        ),
    )
    reviewed = ReviewedExtractionStore(records={f"{job.key}:0": item})
    queue.enqueue("q", "b" * 64, "v1", "fixture")
    lease = queue.claim()
    queue.fail(lease.key, lease.lease_token, "size_limit")
    prior = scan_coverage(prior_db, [queue], extractor_version="v1", reviewed=reviewed)
    new = PaperRecord(id="r", title="New paper", pdf_url="https://example.org/r.pdf")
    db = PaperDatabase(papers=[*papers, new], total_count=3)
    return db, dict(prior=prior, prior_db=prior_db, reviewed=reviewed)


def test_retain_only_missing_terminal_jobs_and_keep_new_source_task(history, tmp_path):
    db, inputs = history
    current = scan_coverage(db, [], extractor_version="v1")
    before = current.model_dump()
    result, retained = retain_terminal_jobs(current, db, **inputs)
    assert retained == ["p", "q"]
    assert result.summary == {"processed": 1, "unsupported": 1, "queued": 1}
    assert result.source_content_sha256 == current.source_content_sha256
    assert {k: result.records[k] for k in retained} == inputs["prior"].records
    assert result.records["p"]["rejected_candidates"] == 1
    assert result.records["r"] == current.records["r"]
    assert set(result.source_tasks) == {current.records["r"]["source_task_id"]}
    assert current.model_dump() == before
    live = scan_coverage(
        db, [ExtractionQueue(tmp_path / "old")], extractor_version="v1", reviewed=inputs["reviewed"]
    )
    assert retain_terminal_jobs(live, db, **inputs) == (live, [])
    assert live == result


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("paper", "changed or removed paper"),
        ("version", "extractor versions"),
        ("catalog_hash", "catalog or summary"),
        ("missing_key", "lacks job evidence"),
        ("wrong_pdf", "terminal job binding"),
        ("accepted_cells", "reviewed decisions"),
        ("rejected_candidates", "reviewed decisions"),
        ("conflict", "Conflicting current"),
        ("missing_pending", "Pending parser job"),
    ],
)
def test_refuse_unverified_job_retention(history, tmp_path, change, message):
    db, inputs = history
    prior = inputs["prior"]
    row = prior.records["p"]
    queues = []
    if change == "paper":
        db.papers[0] = db.papers[0].model_copy(update={"pdf_url": "https://example.org/new.pdf"})
    elif change == "catalog_hash":
        prior.source_content_sha256 = "0" * 64
    elif change == "missing_key":
        row["job_key"] = None
    elif change == "wrong_pdf":
        row["pdf_sha256"] = "c" * 64
    elif change in ("accepted_cells", "rejected_candidates"):
        row[change] += 1
    elif change in ("conflict", "missing_pending"):
        queue = ExtractionQueue(tmp_path / "new")
        queue.enqueue("p", "c" * 64, "v1", "fixture")
        if change == "conflict":
            lease = queue.claim()
            queue.fail(lease.key, lease.lease_token, "page_limit")
            queues.append(queue)
        else:
            inputs["prior"] = scan_coverage(inputs["prior_db"], [queue], extractor_version="v1")
    current = scan_coverage(db, queues, extractor_version="v2" if change == "version" else "v1")
    with pytest.raises(ValueError, match=message):
        retain_terminal_jobs(current, db, **inputs)


@pytest.fixture
def retention_args(history, tmp_path):
    db, inputs = history
    db.save(tmp_path / "papers.json")
    inputs["prior_db"].save(tmp_path / "prior.json")
    inventory = tmp_path / "inventory.json"
    inputs["prior"].save(inventory)
    ledger = tmp_path / "reviewed.json"
    ledger.write_text(inputs["reviewed"].model_dump_json())
    return [
        "coverage",
        "--data",
        str(tmp_path / "papers.json"),
        "--extractor-version",
        "v1",
        "--prior-data",
        str(tmp_path / "prior.json"),
        "--prior-coverage",
        str(inventory),
        "--prior-sha256",
        hashlib.sha256(inventory.read_bytes()).hexdigest(),
        "--reviewed",
        str(ledger),
        "--prior-reviewed-sha256",
        hashlib.sha256(ledger.read_bytes()).hexdigest(),
    ]


def test_reconciled_cli_replays_identically_and_refuses_overwrite(retention_args, tmp_path, capsys):
    first = tmp_path / "result.json"
    for output in (first, tmp_path / "replay.json"):
        main([*retention_args, "--output", str(output)])
        receipt = json.loads(capsys.readouterr().out)
        assert receipt["retained_historical_jobs"] == ["p", "q"]
        assert receipt["source_tasks"] == 1
        assert ExtractionCoverage.model_validate_json(output.read_bytes()).summary == {
            "processed": 1,
            "unsupported": 1,
            "queued": 1,
        }
        assert output.read_bytes() == first.read_bytes()
    before = first.read_bytes(), first.stat().st_mtime_ns
    with pytest.raises(SystemExit) as exc:
        main([*retention_args, "--output", str(first)])
    assert exc.value.code == 2
    assert (first.read_bytes(), first.stat().st_mtime_ns) == before


@pytest.mark.parametrize("option", ["--prior-sha256", "--prior-reviewed-sha256"])
@pytest.mark.parametrize("missing", [True, False])
def test_retention_cli_requires_both_trusted_digests(retention_args, tmp_path, option, missing):
    pos = retention_args.index(option)
    if missing:
        del retention_args[pos : pos + 2]
    else:
        retention_args[pos + 1] = "0" * 64
    output = tmp_path / "refused.json"
    with pytest.raises(SystemExit) as exc:
        main([*retention_args, "--output", str(output)])
    assert exc.value.code == 2
    assert not output.exists()


def test_retention_allows_only_derived_graph_drift(history):
    db, inputs = history
    db.papers[0] = db.papers[0].model_copy(update={"db_citations": ["r"], "db_citation_count": 1})
    current = scan_coverage(db, [], extractor_version="v1")
    assert retain_terminal_jobs(current, db, **inputs)[1] == ["p", "q"]
    db.papers[0] = db.papers[0].model_copy(update={"title": "Retitled paper"})
    current = scan_coverage(db, [], extractor_version="v1")
    with pytest.raises(ValueError, match="changed or removed paper"):
        retain_terminal_jobs(current, db, **inputs)
