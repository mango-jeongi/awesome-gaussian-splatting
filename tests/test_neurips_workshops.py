"""Validate frozen schedule boundaries without fetching any conference material."""

import json

import pytest

from scripts.qa.neurips_workshops import (
    ANNOUNCEMENTS,
    compare_announcement,
    digest,
    inventory,
    parse_schedule,
)
from src.public import compact
from src.run_receipts import RunReceipt


def card(event="17", kind="Workshop"):
    return f"""<div class="showDetailBtn" data-event-id="{event}">
    <div class="maincard narrower workshop" id="maincard_{event}">
      <div class='float-end maincardHeader maincardType'>{kind}</div>
      <div class="maincardBody">Learning &amp; Vision</div>
      <div class='maincardHeader maincardType'>In <a>Parent</a></div>
    </div></div>"""


def schedule(year, cards):
    return f"""<html><title>NeurIPS {year} Schedule</title>
    <span>Filtering for Workshops</span>
    {cards}
    <div id="successful-page-load">Loaded</div></html>""".encode()


def test_displayed_type_wins_over_wrapper_and_parent():
    page = schedule(2025, card() + card("18", "Oral"))
    assert parse_schedule(page, 2025) == {
        "17": {"kind": "Workshop", "title": "Learning & Vision"},
        "18": {"kind": "Oral", "title": "Learning & Vision"},
    }


@pytest.mark.parametrize(
    "bad",
    [
        schedule(2024, card()),
        schedule(2025, card())[:-12],
        schedule(2025, card() + card()),
        schedule(2025, card().replace("maincard_17", "maincard_12")),
        schedule(2025, card().replace("Learning &amp; Vision", "  ")),
        schedule(2025, card("19", "Other")),
        schedule(2025, card("18", "Oral")),
        schedule(2025, card()).replace(b"Filtering for Workshops", b"All events"),
        schedule(2025, card() + '<div class="maincardBody">No event</div>'),
    ],
)
def test_refuse_unbound_or_malformed_schedules(bad):
    with pytest.raises(ValueError):
        parse_schedule(bad, 2025)


def test_cancellation_requires_explicit_notice_and_matching_active_ids():
    blog = b"""We accepted 2 workshops.
    <a href="https://nips.cc/virtual/2022/workshop/17">First</a>
    <p><del>- <a href="https://nips.cc/virtual/2022/workshop/18">Second</a></del> - CANCELLED</p>"""
    result = compare_announcement(blog, 2022, {"17": "First"})
    assert result["cancelled_ids"] == ["18"] and result["matched_active_ids"] == 1
    with pytest.raises(ValueError):
        compare_announcement(blog.replace(b"CANCELLED", b"TBD"), 2022, {"17": "First"})
    with pytest.raises(ValueError):
        compare_announcement(blog, 2022, {"19": "First"})


def test_region_does_not_supply_global_total_or_include_tutorials():
    article = b"""Mexico City Workshops on Sunday
    <p class="body"><a href="https://example.org">Learning &amp; Vision</a></p>
    Mexico City Tutorials <p class="body"><a href="https://example.org">Other</a></p>"""
    workshops = {"17": "Learning & Vision", "18": "Other"}
    assert compare_announcement(article, 2025, workshops) == {
        "scope": "Mexico City only",
        "matched_ids": ["17"],
    }
    with pytest.raises(ValueError, match="Ambiguous"):
        compare_announcement(article, 2025, {**workshops, "20": "Learning & Vision"})


def test_pinned_inventory_roundtrip_and_rejection(tmp_path):
    attempts = []

    def save(key, url, body):
        (tmp_path / f"{key}.body").write_bytes(body)
        attempts.append(
            dict(
                id=key,
                url=url,
                status="retained",
                http_status=200,
                curl_exit=0,
                finish="2026-12-25T13:00:00Z",
                body_sha256=digest(body),
                bytes=len(body),
            )
        )

    for year in range(2020, 2027):
        save(
            f"schedule{year}",
            f"https://neurips.cc/Conferences/{year}/Schedule?type=Workshop",
            schedule(year, card() + card("18", "Oral")),
        )
        if year in ANNOUNCEMENTS:
            blog = f'accepted 1 workshops <a href="https://nips.cc/Conferences/{year}/Schedule?showEvent=17">Event</a>'
            if year == 2025:
                blog = 'Mexico City Workshops on Sunday <p class="body"><a href="https://example.org">Learning &amp; Vision</a></p> Mexico City Tutorials'
            save(f"blog{year}", "https://blog.neurips.cc/" + ANNOUNCEMENTS[year], blog.encode())
    checkpoint = tmp_path / "checkpoint.json"

    def pin():
        raw = json.dumps({"attempts": attempts}).encode()
        checkpoint.write_bytes(raw)
        return digest(raw)

    sha = pin()
    report = inventory(tmp_path, sha)
    assert report == inventory(tmp_path, sha)
    assert report["scheduled"] == 7 and report["other_types"] == {"Oral": 7}
    envelope = RunReceipt.model_validate(report.pop("run_receipt"))
    assert envelope.outputs["schedule_review"] == digest(compact(report))
    with pytest.raises(ValueError, match="checkpoint"):
        inventory(tmp_path, "0" * 64)
    path = tmp_path / "schedule2020.body"
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"Vision", b"Hacked"))
    with pytest.raises(ValueError, match="source digest"):
        inventory(tmp_path, sha)
    path.write_bytes(raw)
    attempts[0]["status"] = "hold"
    with pytest.raises(ValueError, match="held"):
        inventory(tmp_path, pin())
    attempts.append(attempts[-1])
    with pytest.raises(ValueError, match="Duplicate"):
        inventory(tmp_path, pin())
