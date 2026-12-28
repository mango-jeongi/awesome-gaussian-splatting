"""Replay frozen NeurIPS workshop schedules without downloading any paper or event page."""

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import datetime
from html import unescape
from pathlib import Path

from src.public import compact
from src.run_receipts import run_receipt

# These are organizer announcements, not proceedings or complete lists of papers.
ANNOUNCEMENTS = {
    2021: "2021/08/20/neurips-2021-workshop-announcement/",
    2022: "2022/07/17/announcing-the-neurips-2022-workshops/",
    2023: "2023/07/13/announcing-the-neurips-2023-workshops/",
    2024: "2024/08/02/announcing-the-neurips-2024-workshops/",
    2025: "2025/11/10/neurips-cdmx-2025-accepted-workshops-and-tutorials/",
    2026: "2026/08/10/announcing-the-neurips-2026-workshops/",
}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def text(value):
    return " ".join(unescape(value).split())


def parse_schedule(raw, year):
    """Check both event identifiers and the displayed type on each organizer card."""
    page = raw.decode("utf-8")
    if (
        re.findall(r"<title>([^<]*)</title>", page) != [f"NeurIPS {year} Schedule"]
        or "Filtering for Workshops" not in page
        or 'id="successful-page-load"' not in page
        or not page.rstrip().endswith("</html>")
    ):
        raise ValueError("Wrong or incomplete workshop schedule")
    blocks = page.split('<div class="showDetailBtn"')[1:]
    if (
        not blocks
        or len(blocks) != page.count('id="maincard_')
        or len(blocks) != page.count('class="maincardBody"')
    ):
        raise ValueError("Incomplete workshop card inventory")
    events = {}
    for block in blocks:
        wrapper = re.match(
            r'\s+data-event-id="([1-9][0-9]*)">\s*<div class="maincard narrower workshop" id="maincard_([0-9]+)">',
            block,
        )
        if not wrapper or wrapper[1] != wrapper[2] or wrapper[1] in events:
            raise ValueError("Invalid, mismatched or repeated event ID")
        # Some cards have a second type heading describing the parent session.
        heading = re.match(
            r"""\s*<div class=['"][^'"]*\bmaincardType['"]>([^<]+)</div>""", block[wrapper.end() :]
        )
        names = re.findall(r'<div class="maincardBody">([^<]*)</div>', block)
        if not heading or len(names) != 1 or not text(names[0]):
            raise ValueError("Missing or ambiguous workshop card metadata")
        kind = text(heading[1])
        if kind not in {"Workshop", "Oral"}:
            raise ValueError(f"Unknown schedule event type: {kind}")
        events[wrapper[1]] = {"kind": kind, "title": text(names[0])}
    if not any(item["kind"] == "Workshop" for item in events.values()):
        raise ValueError("Schedule contains no workshops")
    return events


def compare_announcement(raw, year, workshops):
    page = raw.decode("utf-8")
    if year == 2025:
        # This announcement covers Mexico City only. Stop before the tutorials.
        section = page.partition("Mexico City Workshops on Sunday")[2]
        section, boundary, _ = section.partition("Mexico City Tutorials")
        links = re.findall(r'<p [^>]*><a href="([^"]+)">([^<]+)</a></p>', section)
        matches = []
        for url, name in links:
            direct = re.fullmatch(
                r"https://neurips\.cc/virtual/2025/loc/mexico-city/workshop/(\d+)", url
            )
            if direct:
                matches.append(direct[1])
            else:
                hits = [key for key, title in workshops.items() if title == text(name)]
                if len(hits) != 1:
                    raise ValueError("Ambiguous regional workshop title")
                matches.extend(hits)
        if (
            not boundary
            or not matches
            or len(set(matches)) != len(matches)
            or set(matches) - workshops.keys()
        ):
            raise ValueError("Incomplete regional announcement")
        return {"scope": "Mexico City only", "matched_ids": sorted(matches)}
    totals = set(re.findall(r"accepted\s+(\d+)\s+workshops", page, flags=re.I))
    if len(totals) != 1:
        raise ValueError("No unique workshop acceptance count")
    accepted = int(totals.pop())
    result = {"scope": "announced acceptances", "accepted": accepted}
    cancelled = set()
    if year in (2021, 2022):
        link = rf"https://(?:nips|neurips)\.cc/(?:Conferences/{year}/Schedule\?showEvent=|virtual/{year}/workshop/)([0-9]+)"
        announced = set(re.findall(link, page))
        cancelled = set(
            re.findall(
                r'<p><del>[^<]*<a href="' + link + r'">[^<]+</a>\s*</del>[^<]*CANCELLED</p>', page
            )
        )
        if (
            len(announced) != accepted
            or announced - cancelled != workshops.keys()
            or cancelled - announced
        ):
            raise ValueError("Schedule and announcement IDs disagree")
        result.update(cancelled_ids=sorted(cancelled), matched_active_ids=len(workshops))
    if accepted - len(cancelled) != len(workshops):
        raise ValueError("Unexplained workshop count discrepancy")
    return result


def inventory(root, checkpoint_sha256):
    raw = (root / "checkpoint.json").read_bytes()
    if digest(raw) != checkpoint_sha256:
        raise ValueError("Capture checkpoint digest mismatch")
    attempts = json.loads(raw)["attempts"]
    by_id = {a["id"]: a for a in attempts}
    if len(by_id) != len(attempts):
        raise ValueError("Duplicate capture identifier")

    def load(key, url):
        entry = by_id.get(key)
        if (
            not entry
            or entry["url"] != url
            or entry["status"] != "retained"
            or entry["http_status"] != 200
            or entry["curl_exit"] != 0
        ):
            raise ValueError(f"Missing or held source: {key}")
        stamp = datetime.fromisoformat(entry["finish"])
        if stamp.utcoffset() is None:
            raise ValueError("Source observation lacks time zone")
        path = root / (key + ".body")
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != entry["bytes"]
            or entry["bytes"] > 4500000
        ):
            raise ValueError(f"Invalid retained body: {key}")
        body = path.read_bytes()
        if digest(body) != entry["body_sha256"]:
            raise ValueError(f"Retained source digest mismatch: {key}")
        return body, dict(url=url, sha256=digest(body), observed_at=entry["finish"])

    editions = []
    for year in range(2020, 2027):
        raw, source = load(
            f"schedule{year}", f"https://neurips.cc/Conferences/{year}/Schedule?type=Workshop"
        )
        cards = parse_schedule(raw, year)
        workshops = {k: v["title"] for k, v in cards.items() if v["kind"] == "Workshop"}
        other = {k: v for k, v in cards.items() if k not in workshops}
        item = dict(
            year=year,
            schedule=source,
            scheduled=len(workshops),
            workshop_ids=sorted(workshops),
            titles_sha256=digest(compact(workshops)),
            other_events=other,
        )
        if year in ANNOUNCEMENTS:
            blog, proof = load(f"blog{year}", "https://blog.neurips.cc/" + ANNOUNCEMENTS[year])
            item["announcement"] = {**proof, **compare_announcement(blog, year, workshops)}
        editions.append(item)
    report = dict(
        editions=editions,
        scheduled=sum(x["scheduled"] for x in editions),
        other_types=dict(Counter(v["kind"] for x in editions for v in x["other_events"].values())),
        scope="Organizer schedules identify workshop events. Paper inventories and scope decisions remain pending.",
    )
    report["run_receipt"] = run_receipt(
        "venue.neurips_workshops",
        inputs={"checkpoint": checkpoint_sha256, "parser": digest(Path(__file__).read_bytes())},
        outputs={"schedule_review": digest(compact(report))},
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-dir", type=Path, required=True)
    parser.add_argument("--checkpoint-sha256", required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            inventory(args.capture_dir, args.checkpoint_sha256),
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
    )
