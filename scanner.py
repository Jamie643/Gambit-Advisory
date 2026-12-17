#!/usr/bin/env python3
"""
SportyBet Nigeria — Morning Pre-Match Scanner (No Staking)
Strategy: "Draw or Any Clean Sheet" -> Selection: "No" @ Decimal Odds <= 1.95

Fetches upcoming pre-match football fixtures from SportyBet Nigeria's public
factsCenter endpoints over the next `lookahead_hours`, applies strict youth/reserve/
academy (with EFL Trophy exception) and non-league/amateur exclusions, filters
active markets matching the configured name/ID, selection, and max decimal odds,
prints a readable WAT (UTC+1) summary, appends unique matches to
daily_picks_log.csv, and sends the list to Telegram if configured.
"""

from __future__ import annotations

import csv
import json
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from tabulate import tabulate

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
CSV_LOG_PATH = BASE_DIR / "daily_picks_log.csv"

WAT = timezone(timedelta(hours=1))  # West Africa Time (UTC+1)

UPCOMING_EVENTS_URL = "https://www.sportybet.com/api/ng/factsCenter/pcUpcomingEvents"
EVENT_DETAIL_URL = "https://www.sportybet.com/api/ng/factsCenter/event"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.sportybet.com/ng/sport/football",
    "Origin": "https://www.sportybet.com",
    "clientid": "web",
    "operid": "2",
    "platform": "web",
}

CSV_COLUMNS = [
    "date_scanned",
    "kickoff_time",
    "game_id",
    "competition",
    "match",
    "odds",
    "status",
    "ft_score",
]

YOUTH_KEYWORDS = [
    r"\bu17\b",
    r"\bu18\b",
    r"\bu19\b",
    r"\bu20\b",
    r"\bu21\b",
    r"\bu23\b",
    r"\byouth\b",
    r"\bjunior\b",
    r"\breserves\b",
    r"\breserve\b",
    r"\bdevelopment\b",
    r"\bacademy\b",
]
YOUTH_PATTERN = re.compile("|".join(YOUTH_KEYWORDS), re.IGNORECASE)

AMATEUR_LEAGUE_KEYWORDS = [
    "national league north",
    "national league south",
    "isthmian",
    "southern league",
    "northern premier",
    "amateur",
    "regional cup",
]

ALLOWED_EXCEPTIONS = [
    "efl trophy",
]


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Load scan and filter settings from config.json."""
    if not path.exists():
        raise FileNotFoundError(f"Missing {path.name} in {path.parent}.")
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def is_excluded_fixture(
    competition: str,
    home_team: str,
    away_team: str,
    config: dict[str, Any],
) -> tuple[bool, str]:
    """Return (True, reason) if fixture matches youth/reserve/academy or amateur filters."""
    comp_lower = competition.lower()
    combined_text = f"{competition} {home_team} {away_team}"

    allowed_exceptions = [
        e.lower() for e in config.get("allowed_competition_exceptions", ALLOWED_EXCEPTIONS)
    ]
    if any(exc in comp_lower for exc in allowed_exceptions):
        return False, ""

    if YOUTH_PATTERN.search(combined_text):
        return True, "youth/reserve/academy"

    amateur_terms = [
        t.lower() for t in config.get("excluded_amateur_keywords", AMATEUR_LEAGUE_KEYWORDS)
    ]
    for term in amateur_terms:
        if term in comp_lower:
            return True, f"amateur/non-league ({term})"

    return False, ""


def polite_delay(min_sec: float, max_sec: float) -> None:
    """Sleep briefly between requests to avoid hammering endpoints."""
    if max_sec > 0:
        time.sleep(random.uniform(min(min_sec, max_sec), max(min_sec, max_sec)))


def parse_kickoff_wat(estimate_start_time: Any) -> datetime | None:
    """Convert epoch milliseconds to a timezone-aware WAT (UTC+1) datetime."""
    if estimate_start_time is None:
        return None
    try:
        ts_seconds = float(estimate_start_time) / 1000.0
        return datetime.fromtimestamp(ts_seconds, tz=timezone.utc).astimezone(WAT)
    except (TypeError, ValueError, OSError):
        return None


def extract_competition_name(event: dict[str, Any]) -> str:
    """Extract 'Category - Tournament' label from SportyBet event metadata."""
    sport_info = event.get("sport") or {}
    category = (sport_info.get("category") or {}).get("name") or ""
    tournament = ((sport_info.get("category") or {}).get("tournament") or {}).get("name") or ""
    if category and tournament:
        return f"{category} - {tournament}"
    return tournament or category or "Unknown Competition"


def fetch_upcoming_football_events(
    session: requests.Session,
    lookahead_hours: int,
    min_delay: float,
    max_delay: float,
    max_pages: int = 15,
    page_size: int = 100,
) -> list[dict[str, Any]]:
    """Fetch pre-match football fixtures starting within `lookahead_hours`."""
    now_wat = datetime.now(WAT)
    cutoff_wat = now_wat + timedelta(hours=lookahead_hours)
    collected: list[dict[str, Any]] = []

    for page in range(1, max_pages + 1):
        params = {
            "sportId": "sr:sport:1",
            "marketId": "1,18,10,29,11,26,36,14",
            "pageSize": str(page_size),
            "pageNum": str(page),
            "_t": str(int(time.time() * 1000)),
        }
        resp = None
        try:
            resp = session.get(UPCOMING_EVENTS_URL, params=params, timeout=20)
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError) as exc:
            status = resp.status_code if resp is not None else "unavailable"
            content_type = (
                resp.headers.get("Content-Type", "unavailable")
                if resp is not None
                else "unavailable"
            )
            snippet = (resp.text if resp is not None else str(exc))[:200].replace("\n", " ")
            print(
                f"[DEBUG] Upcoming events page {page}: HTTP {status}, "
                f"Content-Type={content_type}, body={snippet!r}"
            )
            print(f"[WARN] Upcoming events page {page} failed: {exc}")
            break

        if page == 1 and isinstance(payload, dict) and not payload.get("data"):
            print(f"bizCode: {payload.get('bizCode')}")
            print(f"message: {payload.get('message')}")
            print(f"innerMsg: {payload.get('innerMsg')}")

        data = (payload.get("data") or {}) if isinstance(payload, dict) else {}
        tournaments = (data.get("tournaments") or []) if isinstance(data, dict) else []
        if page == 1 or not tournaments:
            if isinstance(payload, dict):
                summary = f"top-level keys={list(payload)[:20]}"
            else:
                snippet = resp.text[:200].replace("\n", " ")
                summary = f"body={snippet!r}"
            print(
                f"[DEBUG] Upcoming events page {page}: HTTP {resp.status_code}, "
                f"Content-Type={resp.headers.get('Content-Type', 'unavailable')}, {summary}"
            )
        if not tournaments:
            break

        page_event_count = 0
        for tournament in tournaments:
            for event in tournament.get("events") or []:
                page_event_count += 1

                if event.get("status") not in (0, "0", None):
                    continue
                if event.get("matchStatus") and str(event.get("matchStatus")).lower() not in (
                    "not start",
                    "not_started",
                    "0",
                ):
                    continue

                kickoff_wat = parse_kickoff_wat(event.get("estimateStartTime"))
                if kickoff_wat is None:
                    continue
                if not (now_wat <= kickoff_wat <= cutoff_wat):
                    continue

                collected.append(event)

        if page_event_count < page_size:
            break

        polite_delay(min_delay, max_delay)

    return collected


def fetch_event_markets(session: requests.Session, event_id: str) -> list[dict[str, Any]]:
    """Fetch full market list for a pre-match football event."""
    params = {
        "eventId": event_id,
        "productId": "3",
        "_t": str(int(time.time() * 1000)),
    }
    try:
        resp = session.get(EVENT_DETAIL_URL, params=params, timeout=20)
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data") or {}
        return data.get("markets") or []
    except (requests.RequestException, ValueError) as exc:
        print(f"[WARN] Markets fetch failed for {event_id}: {exc}")
        return []


def find_target_market_odds(
    markets: list[dict[str, Any]],
    target_market_name: str,
    target_selection: str,
    max_odds: float,
    optional_market_id: str | None = None,
) -> float | None:
    """Return active decimal odds <= max_odds for the target market & selection."""
    target_name_norm = target_market_name.strip().lower()
    target_sel_norm = target_selection.strip().lower()

    for market in markets:
        market_id = str(market.get("id") or "")
        desc = str(market.get("desc") or market.get("name") or "").strip().lower()

        id_match = bool(optional_market_id) and market_id == str(optional_market_id)
        name_match = desc == target_name_norm
        if not (id_match or name_match):
            continue

        if market.get("status") not in (0, "0", None):
            return None

        for outcome in market.get("outcomes") or []:
            sel_desc = str(outcome.get("desc") or outcome.get("name") or "").strip().lower()
            if sel_desc != target_sel_norm:
                continue
            if outcome.get("isActive") in (0, "0", False):
                return None

            try:
                odds = float(outcome.get("odds"))
            except (TypeError, ValueError):
                return None

            if 1.0 < odds <= max_odds:
                return odds

    return None


def append_picks_to_csv(picks: list[dict[str, Any]], csv_path: Path = CSV_LOG_PATH) -> int:
    """Append qualifying picks to daily_picks_log.csv without duplicating game_id."""
    existing_ids: set[str] = set()
    file_exists = csv_path.exists()

    if file_exists:
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                gid = str(row.get("game_id") or "").strip()
                if gid:
                    existing_ids.add(gid)

    date_scanned = datetime.now(WAT).strftime("%Y-%m-%d %H:%M WAT")
    written = 0

    with csv_path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        if not file_exists:
            writer.writeheader()

        for pick in picks:
            gid = str(pick["game_id"])
            if gid in existing_ids:
                continue
            writer.writerow(
                {
                    "date_scanned": date_scanned,
                    "kickoff_time": pick["kickoff_time"],
                    "game_id": gid,
                    "competition": pick["competition"],
                    "match": pick["match"],
                    "odds": f"{pick['odds']:.2f}",
                    "status": "PENDING",
                    "ft_score": "",
                }
            )
            existing_ids.add(gid)
            written += 1

    return written


def send_telegram_picks(picks: list[dict[str, Any]], header_line: str) -> None:
    """Send qualifying picks list to Telegram if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID exist."""
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        print("[INFO] Telegram secrets not configured; skipping Telegram message.")
        return

    lines = [header_line, ""]
    for idx, p in enumerate(picks, start=1):
        lines.append(
            f"{idx}. {p['match']} ({p['competition']})\n"
            f"   Kickoff: {p['kickoff_time']} WAT | ID: {p['game_id']} | "
            f"{p['selection']} @ {p['odds']:.2f}"
        )

    message = "\n".join(lines)[:4000]
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={
                "chat_id": chat_id,
                "text": message,
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        resp.raise_for_status()
        print("[INFO] Telegram notification sent.")
    except requests.RequestException as exc:
        print(f"[WARN] Telegram send failed: {exc}")


def main() -> None:
    load_dotenv()
    config = load_config()

    max_odds = float(config.get("max_odds", 1.95))
    lookahead_hours = int(config.get("lookahead_hours", 24))
    target_market = str(config.get("market_name", "Draw or Any Clean Sheet"))
    target_selection = str(config.get("selection_name", "No"))
    optional_market_id = config.get("market_id") or None
    min_delay = float(config.get("min_delay_seconds", 1.0))
    max_delay = float(config.get("max_delay_seconds", 2.0))
    max_pages = int(config.get("max_pages", 15))
    notify_empty = bool(config.get("notify_empty", False))

    print(
        f"Scanning SportyBet NG pre-match football ({lookahead_hours}h) | "
        f"{target_market} -> {target_selection} <= {max_odds:.2f}"
    )

    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)

    events = fetch_upcoming_football_events(
        session=session,
        lookahead_hours=lookahead_hours,
        min_delay=min_delay,
        max_delay=max_delay,
        max_pages=max_pages,
    )
    print(f"Pre-match football fixtures in window: {len(events)}")

    picks: list[dict[str, Any]] = []
    excluded_count = 0

    for idx, event in enumerate(events, start=1):
        event_id = str(event.get("eventId") or "").strip()
        game_id = str(event.get("gameId") or event_id).strip()
        home_team = str(event.get("homeTeamName") or "Home").strip()
        away_team = str(event.get("awayTeamName") or "Away").strip()
        competition = extract_competition_name(event)

        excluded, _ = is_excluded_fixture(competition, home_team, away_team, config)
        if excluded:
            excluded_count += 1
            continue

        kickoff_wat = parse_kickoff_wat(event.get("estimateStartTime"))
        if kickoff_wat is None:
            continue

        markets = fetch_event_markets(session, event_id)
        odds = find_target_market_odds(
            markets=markets,
            target_market_name=target_market,
            target_selection=target_selection,
            max_odds=max_odds,
            optional_market_id=optional_market_id,
        )
        if odds is not None:
            picks.append(
                {
                    "kickoff_time": kickoff_wat.strftime("%Y-%m-%d %H:%M"),
                    "game_id": game_id,
                    "competition": competition,
                    "match": f"{home_team} vs. {away_team}",
                    "selection": target_selection,
                    "odds": odds,
                }
            )

        if idx < len(events):
            polite_delay(min_delay, max_delay)

    picks.sort(key=lambda item: (item["kickoff_time"], item["odds"]))
    print(f"Scan complete | Excluded: {excluded_count} | Qualifying matches: {len(picks)}")

    if not picks:
        print("No qualifying matches found.")
        if notify_empty:
            send_telegram_picks(
                [],
                f"SportyBet NG ({lookahead_hours}h): 0 qualifying matches for "
                f"{target_market} -> {target_selection} <= {max_odds:.2f}.",
            )
        return

    table_rows = [
        [
            p["kickoff_time"],
            p["game_id"],
            p["competition"],
            p["match"],
            f"{p['selection']} @ {p['odds']:.2f}",
        ]
        for p in picks
    ]
    headers = ["Kickoff (WAT)", "Game ID", "Competition", "Match", "Selection & Odds"]
    print("\n" + tabulate(table_rows, headers=headers, tablefmt="grid"))

    added = append_picks_to_csv(picks)
    print(f"CSV updated ({added} new row(s) in {CSV_LOG_PATH.name}).")

    send_telegram_picks(
        picks,
        f"SportyBet NG Qualifying Matches ({len(picks)}) — {target_market} -> {target_selection} <= {max_odds:.2f}:",
    )


if __name__ == "__main__":
    main()
