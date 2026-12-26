"""Local queue generation, bounded execution, and strict result validation."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from src.workers.queue import ExtractionLimits, ExtractionQueue, ExtractionResult
from src.workers.runner import cache_pdf, worker_pass


def main(argv=None):
    parser = argparse.ArgumentParser(prog="papers-worker")
    sub = parser.add_subparsers(dest="command", required=True)
    enqueue = sub.add_parser("enqueue")
    enqueue.add_argument("--queue", type=Path, required=True)
    enqueue.add_argument("--cache", type=Path, required=True)
    enqueue.add_argument("--pdf", type=Path, required=True)
    enqueue.add_argument("--paper-id", required=True)
    enqueue.add_argument("--source-url", required=True)
    enqueue.add_argument("--max-pages", type=int, default=100)
    enqueue.add_argument("--max-bytes", type=int, default=50_000_000)
    enqueue.add_argument("--timeout", type=int, default=120)
    enqueue.add_argument("--llama-config", type=Path)
    run = sub.add_parser("pass")
    run.add_argument("--queue", type=Path, required=True)
    run.add_argument("--cache", type=Path, required=True)
    run.add_argument("--max-jobs", type=int, default=1)
    run.add_argument("--llama-config", type=Path)
    validate = sub.add_parser("validate-result")
    validate.add_argument("result", type=Path)
    review_parser = sub.add_parser("review-import")
    review_parser.add_argument("--data", type=Path, required=True)
    review_parser.add_argument("--ledger", type=Path, required=True)
    review_parser.add_argument("--result", type=Path, required=True)
    review_parser.add_argument("--pdf", type=Path, required=True)
    review_parser.add_argument("--review", type=Path, required=True)
    review_parser.add_argument("--dry-run", action="store_true")
    coverage_parser = sub.add_parser("coverage")
    coverage_parser.add_argument("--data", type=Path, required=True)
    coverage_parser.add_argument(
        "--queue",
        type=Path,
        action="append",
        default=[],
        help="Existing queue directory containing queue.json; repeat for multiple queues",
    )
    coverage_parser.add_argument("--reviewed", type=Path)
    coverage_parser.add_argument("--local-sources", type=Path)
    coverage_parser.add_argument("--prior-data", type=Path)
    coverage_parser.add_argument("--prior-coverage", type=Path)
    coverage_parser.add_argument(
        "--prior-reviewed-sha256", help="Trusted digest of the unchanged review ledger"
    )
    coverage_parser.add_argument(
        "--prior-sha256", help="Trusted SHA-256 of the prior coverage file"
    )
    coverage_parser.add_argument("--extractor-version", required=True)
    coverage_parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "enqueue":
        from src.workers.pdf_parser import extractor_version

        if args.llama_config:
            from src.workers.llama_parser import LlamaConfig
            from src.workers.llama_parser import extractor_version as llama_version

            config = LlamaConfig.model_validate_json(args.llama_config.read_bytes())
            version = llama_version(config)
        else:
            version = extractor_version()
        limits = ExtractionLimits(
            max_pages=args.max_pages, max_bytes=args.max_bytes, timeout_seconds=args.timeout
        )
        digest = cache_pdf(args.pdf, args.cache, limits)
        job = ExtractionQueue(args.queue).enqueue(
            args.paper_id, digest, version, args.source_url, limits=limits
        )
        print(json.dumps({"job_key": job.key, "state": job.state, "pdf_sha256": digest}))
    elif args.command == "pass":
        print(
            json.dumps(
                worker_pass(
                    ExtractionQueue(args.queue),
                    args.cache,
                    max_jobs=args.max_jobs,
                    llama_config=args.llama_config,
                )
            )
        )
    elif args.command == "coverage":
        from src.schema import PaperDatabase
        from src.workers.coverage import ExtractionCoverage, retain_terminal_jobs, scan_coverage
        from src.workers.review import ReviewedExtractionStore

        for path in args.queue:
            if not path.is_dir() or not (path / "queue.json").is_file():
                parser.error(
                    f"--queue requires an existing queue directory containing queue.json: {path}"
                )
        ledger = args.reviewed.read_bytes() if args.reviewed else None
        reviewed = (
            ReviewedExtractionStore.model_validate_json(ledger) if ledger is not None else None
        )
        local_sources = (
            json.loads(args.local_sources.read_text(encoding="utf-8"))
            if args.local_sources
            else None
        )
        db = PaperDatabase.load(args.data)
        coverage = scan_coverage(
            db,
            [ExtractionQueue(path) for path in args.queue],
            extractor_version=args.extractor_version,
            reviewed=reviewed,
            local_sources=local_sources,
        )
        retained = []
        if any(
            x is not None
            for x in (
                args.prior_data,
                args.prior_coverage,
                args.prior_sha256,
                args.prior_reviewed_sha256,
            )
        ):
            if not (
                args.prior_data
                and args.prior_coverage
                and args.prior_sha256
                and args.prior_reviewed_sha256
                and reviewed
            ):
                parser.error(
                    "Retention requires --prior-data, --prior-coverage, --prior-sha256, --prior-reviewed-sha256 and --reviewed"
                )
            if args.output.exists():
                parser.error("Write reconciled coverage to a new file for review")
            if hashlib.sha256(ledger).hexdigest() != args.prior_reviewed_sha256:
                parser.error("Prior reviewed ledger SHA-256 mismatch")
            raw = args.prior_coverage.read_bytes()
            if hashlib.sha256(raw).hexdigest() != args.prior_sha256:
                parser.error("Prior inventory SHA-256 mismatch")
            coverage, retained = retain_terminal_jobs(
                coverage,
                db,
                prior=ExtractionCoverage.model_validate_json(raw),
                prior_db=PaperDatabase.load(args.prior_data),
                reviewed=reviewed,
            )
        coverage.save(args.output)
        print(
            json.dumps(
                {
                    "records": len(coverage.records),
                    "summary": coverage.summary,
                    "source_tasks": len(coverage.source_tasks),
                    "retained_historical_jobs": retained,
                }
            )
        )
    elif args.command == "review-import":
        from src.workers.review import ExtractionReview, import_review

        review = ExtractionReview.model_validate_json(args.review.read_bytes())
        print(
            json.dumps(
                import_review(
                    data_path=args.data,
                    ledger_path=args.ledger,
                    result_path=args.result,
                    pdf_path=args.pdf,
                    review=review,
                    dry_run=args.dry_run,
                )
            )
        )
    else:
        result = ExtractionResult.model_validate_json(args.result.read_bytes())
        print(
            json.dumps(
                {
                    "job_key": result.job_key,
                    "page_count": result.page_count,
                    "candidates": len(result.candidates),
                    "review_required": True,
                }
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
