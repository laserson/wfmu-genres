"""Phase 1: Crawl WFMU schedule, episode lists, and track listings."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests
import tyro
from bs4 import BeautifulSoup

from wfmu_genres.config import BASE_URL, CRAWL_DELAY, USER_AGENT
from wfmu_genres.db import init_db, normalize_artist_name

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

session = requests.Session()
session.headers["User-Agent"] = USER_AGENT


def fetch(url: str, retries: int = 3) -> str:
    """Fetch a URL with polite delay and retry on 5xx errors."""
    time.sleep(CRAWL_DELAY)
    for attempt in range(retries):
        resp = session.get(url, timeout=30)
        if resp.status_code < 500:
            resp.raise_for_status()
            return resp.text
        # 5xx error — back off and retry
        wait = CRAWL_DELAY * (2 ** (attempt + 1))
        print(f"    HTTP {resp.status_code} for {url}, retrying in {wait:.0f}s...")
        time.sleep(wait)
    resp.raise_for_status()
    return resp.text  # unreachable but makes type checker happy


# --- Phase 1a: Schedule ---


def scrape_schedule(html: str) -> list[dict]:
    """Parse the WFMU schedule table into a list of show dicts."""
    soup = BeautifulSoup(html, "lxml")
    table = soup.find("table")
    rows = table.find_all("tr")

    grid: dict[tuple[int, int], bool] = {}
    shows: list[dict] = []
    seen_codes: set[str] = set()

    for html_row_idx, row in enumerate(rows):
        col_offset = 0
        for cell in row.find_all(["td", "th"]):
            while (html_row_idx, col_offset) in grid:
                col_offset += 1

            colspan = int(cell.get("colspan", 1))
            rowspan = int(cell.get("rowspan", 1))

            cell_classes = cell.get("class", [])
            if "program" in cell_classes:
                code_span = cell.find("span", class_="KDBFavIcon")
                code = code_span["id"].replace("KDBprogram-", "") if code_span else None

                if code and code not in seen_codes:
                    seen_codes.add(code)
                    title_link = cell.find("a", class_="show-title-link")
                    name = title_link.get_text(strip=True) if title_link else ""
                    url = title_link["href"] if title_link else ""

                    djs = cell.find("span", class_="djs")
                    host = djs.get_text(strip=True).removeprefix("with").strip() if djs else ""

                    time_span = cell.find("span", class_="program_time")
                    time_slot = time_span.get_text(strip=True) if time_span else ""

                    day_idx = col_offset - 1  # first column is hour label
                    day = DAYS[day_idx] if 0 <= day_idx < 7 else ""

                    shows.append(
                        {
                            "code": code,
                            "name": name,
                            "host": host,
                            "day": day,
                            "time_slot": time_slot,
                            "url": url,
                        }
                    )

            for dr in range(rowspan):
                for dc in range(colspan):
                    grid[(html_row_idx + dr, col_offset + dc)] = True
            col_offset += colspan

    return shows


# --- Phase 1b: Episode lists ---


def scrape_episodes(html: str, show_code: str) -> list[dict]:
    """Parse an episode list page into episode dicts."""
    soup = BeautifulSoup(html, "lxml")
    showlist = soup.find("div", class_="showlist")
    if not showlist:
        return []

    episodes = []
    for li in showlist.find_all("li"):
        text = li.get_text(strip=True)

        # Skip fill-in episodes
        if "filled in" in text.lower():
            continue

        # Extract episode ID from playlist link
        pl_link = li.find("a", href=re.compile(r"/playlists/shows/(\d+)"))
        if not pl_link:
            continue
        href = pl_link["href"]
        m = re.search(r"/playlists/shows/(\d+)", href)
        if not m:
            continue
        ep_id = int(m.group(1))

        # Extract date
        date_match = re.match(r"([A-Z][a-z]+ \d+, \d{4}):", text)
        date = date_match.group(1) if date_match else None

        # Title is in a <b> tag (if present)
        b_tag = li.find("b")
        title = b_tag.get_text(strip=True) if b_tag else ""

        episodes.append(
            {
                "id": ep_id,
                "show_code": show_code,
                "date": date,
                "title": title,
                "url": f"/playlists/shows/{ep_id}",
            }
        )

    return episodes


# --- Phase 1c: Track listings ---


def scrape_tracks(html: str, episode_id: int) -> list[dict]:
    """Parse a playlist page for track data."""
    soup = BeautifulSoup(html, "lxml")
    table = soup.find("table", id="drop_table")
    if not table:
        return []

    tracks = []
    for pos, row in enumerate(table.find_all("tr")):
        tds = row.find_all("td")
        if len(tds) < 6:
            continue

        artist = tds[0].get_text(strip=True)
        if not artist:
            continue  # skip non-music rows

        track_name = tds[1].get_text(strip=True)
        # Track cell often has "TrackName→..." suffix, clean it
        track_name = track_name.split("\u2192")[0] if "\u2192" in track_name else track_name
        # Also clean up the song title format "Song Title" by "Artist"
        track_name = re.sub(r'"([^"]+)".*', r"\1", track_name) if track_name.startswith('"') else track_name

        album = tds[2].get_text(strip=True)
        label = tds[3].get_text(strip=True)
        year = tds[4].get_text(strip=True)

        tracks.append(
            {
                "episode_id": episode_id,
                "position": pos,
                "artist": artist,
                "track": track_name,
                "album": album,
                "label": label,
                "year": year,
                "artist_normalized": normalize_artist_name(artist),
            }
        )

    return tracks


# --- Main CLI ---


@dataclass
class Args:
    """Crawl WFMU playlists and store in SQLite."""

    force: bool = False
    """Re-crawl everything from scratch."""
    older_than: int = 0
    """Re-crawl episodes whose tracks were scraped more than this many days ago. 0 means only scrape new episodes."""
    years: list[int] = field(default_factory=lambda: [2025])
    """Additional years to scrape (besides current season)."""


def main() -> None:
    args = tyro.cli(Args)
    conn = init_db()
    now = datetime.now(timezone.utc).isoformat()

    # Compute cutoff for --older-than
    if args.older_than > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=args.older_than)).isoformat()
    else:
        cutoff = None

    # Phase 1a: Scrape schedule (always refresh — it's one request)
    print("=== Scraping schedule ===")
    html = fetch(f"{BASE_URL}/table")
    shows = scrape_schedule(html)
    for show in shows:
        conn.execute(
            """INSERT OR REPLACE INTO shows (code, name, host, day, time_slot, url, scraped_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (show["code"], show["name"], show["host"], show["day"], show["time_slot"], show["url"], now),
        )
    conn.commit()
    print(f"  Saved {len(shows)} shows")

    # Phase 1b: Scrape episode lists
    print("\n=== Scraping episode lists ===")
    all_shows = conn.execute("SELECT code, name FROM shows").fetchall()
    total_episodes = 0

    for i, show in enumerate(all_shows):
        code = show["code"]
        name = show["name"]
        # Build URLs: current season + additional years
        urls = [f"{BASE_URL}/playlists/{code}"]
        for year in args.years:
            urls.append(f"{BASE_URL}/playlists/{code}{year}")

        show_ep_count = 0
        for url in urls:
            try:
                html = fetch(url)
                episodes = scrape_episodes(html, code)
                for ep in episodes:
                    # Skip if already exists and not forcing
                    if not args.force:
                        exists = conn.execute(
                            "SELECT id FROM episodes WHERE id = ?", (ep["id"],)
                        ).fetchone()
                        if exists:
                            continue
                    conn.execute(
                        """INSERT OR REPLACE INTO episodes (id, show_code, date, title, url, episode_scraped_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (ep["id"], ep["show_code"], ep["date"], ep["title"], ep["url"], now),
                    )
                    show_ep_count += 1
                conn.commit()
            except requests.HTTPError as e:
                if e.response.status_code == 404:
                    continue  # Year page doesn't exist
                raise

        total_episodes += show_ep_count
        print(f"  [{i+1}/{len(all_shows)}] {code} ({name}): {show_ep_count} new episodes")

    total_in_db = conn.execute("SELECT COUNT(*) as c FROM episodes").fetchone()["c"]
    print(f"  Total episodes in DB: {total_in_db}")

    # Phase 1c: Scrape track listings
    print("\n=== Scraping track listings ===")
    if args.force:
        episodes_to_scrape = conn.execute("SELECT id, show_code FROM episodes").fetchall()
    elif cutoff:
        # Scrape episodes never scraped OR scraped before the cutoff
        episodes_to_scrape = conn.execute(
            "SELECT id, show_code FROM episodes WHERE tracks_scraped_at IS NULL OR tracks_scraped_at < ?",
            (cutoff,),
        ).fetchall()
    else:
        # Only scrape episodes that have never had their tracks scraped
        episodes_to_scrape = conn.execute(
            "SELECT id, show_code FROM episodes WHERE tracks_scraped_at IS NULL"
        ).fetchall()

    print(f"  {len(episodes_to_scrape)} episodes to scrape")

    for i, ep in enumerate(episodes_to_scrape):
        ep_id = ep["id"]
        try:
            html = fetch(f"{BASE_URL}/playlists/shows/{ep_id}")
            tracks = scrape_tracks(html, ep_id)

            # Clear old tracks for this episode before inserting
            conn.execute("DELETE FROM tracks WHERE episode_id = ?", (ep_id,))

            for track in tracks:
                conn.execute(
                    """INSERT INTO tracks (episode_id, position, artist, track, album, label, year, artist_normalized)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        track["episode_id"],
                        track["position"],
                        track["artist"],
                        track["track"],
                        track["album"],
                        track["label"],
                        track["year"],
                        track["artist_normalized"],
                    ),
                )

            # Mark episode tracks as scraped
            conn.execute("UPDATE episodes SET tracks_scraped_at = ? WHERE id = ?", (now, ep_id))
            conn.commit()

            print(f"  [{i+1}/{len(episodes_to_scrape)}] Episode {ep_id}: {len(tracks)} tracks")

        except requests.HTTPError as e:
            print(f"  [{i+1}/{len(episodes_to_scrape)}] Episode {ep_id}: HTTP {e.response.status_code}, skipping")
            # Still mark as scraped so we don't retry on every run
            conn.execute("UPDATE episodes SET tracks_scraped_at = ? WHERE id = ?", (now, ep_id))
            conn.commit()

    # Summary
    track_count = conn.execute("SELECT COUNT(*) as c FROM tracks").fetchone()["c"]
    artist_count = conn.execute("SELECT COUNT(DISTINCT artist_normalized) as c FROM tracks").fetchone()["c"]
    print(f"\n=== Done ===")
    print(f"  Shows: {len(all_shows)}")
    print(f"  Episodes: {total_in_db}")
    print(f"  Tracks: {track_count}")
    print(f"  Unique artists: {artist_count}")

    conn.close()


if __name__ == "__main__":
    main()
