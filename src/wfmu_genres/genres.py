"""Phase 2: Look up artist genres via MusicBrainz and Last.fm."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import requests
import tyro

from wfmu_genres.config import (
    MUSICBRAINZ_BASE,
    MUSICBRAINZ_DELAY,
    MUSICBRAINZ_MIN_SCORE,
    USER_AGENT,
    get_lastfm_api_key,
)
from wfmu_genres.db import init_db
from wfmu_genres.normalize import normalize_genre

session = requests.Session()
session.headers["User-Agent"] = USER_AGENT


# --- MusicBrainz ---


def mb_search_artist(name: str) -> dict | None:
    """Search MusicBrainz for an artist. Returns best match or None."""
    time.sleep(MUSICBRAINZ_DELAY)
    resp = session.get(
        f"{MUSICBRAINZ_BASE}/artist",
        params={"query": name, "limit": 3, "fmt": "json"},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()

    artists = data.get("artists", [])
    if not artists:
        return None

    best = artists[0]
    score = best.get("score", 0)
    if score < MUSICBRAINZ_MIN_SCORE:
        return None

    return {"mbid": best["id"], "name": best.get("name", ""), "score": score}


def mb_get_genres(mbid: str) -> list[dict]:
    """Fetch genres/tags for an artist from MusicBrainz."""
    time.sleep(MUSICBRAINZ_DELAY)
    resp = session.get(
        f"{MUSICBRAINZ_BASE}/artist/{mbid}",
        params={"inc": "genres+tags", "fmt": "json"},
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()

    genres = []
    # MusicBrainz has both 'genres' and 'tags'
    for g in data.get("genres", []):
        name = normalize_genre(g.get("name", ""))
        if name:
            genres.append({"genre": name, "count": g.get("count", 0)})

    for t in data.get("tags", []):
        name = normalize_genre(t.get("name", ""))
        if name:
            # Don't duplicate genres already found
            if not any(g["genre"] == name for g in genres):
                genres.append({"genre": name, "count": t.get("count", 0)})

    return genres


# --- Last.fm ---


def lastfm_get_genres(artist_name: str, api_key: str) -> list[dict]:
    """Fetch top tags for an artist from Last.fm."""
    time.sleep(0.2)  # Last.fm allows 5 req/sec
    resp = session.get(
        "https://ws.audioscrobbler.com/2.0/",
        params={
            "method": "artist.gettoptags",
            "artist": artist_name,
            "api_key": api_key,
            "format": "json",
        },
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()

    if "error" in data:
        return []

    genres = []
    for tag in data.get("toptags", {}).get("tag", []):
        name = normalize_genre(tag.get("name", ""))
        count = int(tag.get("count", 0))
        if name and count > 0:
            genres.append({"genre": name, "count": count})

    return genres


# --- Main pipeline ---


def lookup_artist(
    name_normalized: str,
    conn,
    now: str,
    lastfm_api_key: str | None = None,
) -> None:
    """Look up a single artist via MusicBrainz (+ optionally Last.fm) and store results."""
    # Try MusicBrainz first
    mb_result = None
    mb_genres = []
    try:
        mb_result = mb_search_artist(name_normalized)
        if mb_result:
            mb_genres = mb_get_genres(mb_result["mbid"])
    except requests.RequestException as e:
        print(f"    MusicBrainz error for {name_normalized!r}: {e}")

    # Store artist record
    conn.execute(
        """INSERT OR REPLACE INTO artists (name_normalized, mbid, mb_name, mb_score, looked_up_at)
           VALUES (?, ?, ?, ?, ?)""",
        (
            name_normalized,
            mb_result["mbid"] if mb_result else None,
            mb_result["name"] if mb_result else None,
            mb_result["score"] if mb_result else None,
            now,
        ),
    )

    # Store MusicBrainz genres
    for g in mb_genres:
        conn.execute(
            """INSERT OR REPLACE INTO artist_genres (artist_name_normalized, genre, tag_count, source)
               VALUES (?, ?, ?, 'musicbrainz')""",
            (name_normalized, g["genre"], g["count"]),
        )

    # Try Last.fm if we have a key and got few MB genres
    if lastfm_api_key and len(mb_genres) < 3:
        try:
            lfm_genres = lastfm_get_genres(name_normalized, lastfm_api_key)
            for g in lfm_genres:
                conn.execute(
                    """INSERT OR REPLACE INTO artist_genres (artist_name_normalized, genre, tag_count, source)
                       VALUES (?, ?, ?, 'lastfm')""",
                    (name_normalized, g["genre"], g["count"]),
                )
        except requests.RequestException as e:
            print(f"    Last.fm error for {name_normalized!r}: {e}")

    conn.commit()


@dataclass
class Args:
    """Look up artist genres via MusicBrainz and Last.fm."""

    force: bool = False
    """Re-lookup all artists, ignoring looked_up_at timestamps."""
    lastfm_api_key: str | None = None
    """Last.fm API key. Can also be set via LASTFM_API_KEY env var."""
    limit: int = 0
    """Limit number of artists to look up (0 = no limit, useful for testing)."""


def main() -> None:
    args = tyro.cli(Args)
    conn = init_db()
    now = datetime.now(timezone.utc).isoformat()

    lastfm_key = args.lastfm_api_key or os.environ.get("LASTFM_API_KEY") or get_lastfm_api_key()
    if lastfm_key:
        print("Last.fm API key found, will use as secondary source")
    else:
        print("No Last.fm API key, using MusicBrainz only")

    # Get unique artists from tracks
    if args.force:
        artists = conn.execute(
            "SELECT DISTINCT artist_normalized FROM tracks WHERE artist_normalized != '' ORDER BY artist_normalized"
        ).fetchall()
    else:
        artists = conn.execute(
            """SELECT DISTINCT t.artist_normalized
               FROM tracks t
               LEFT JOIN artists a ON t.artist_normalized = a.name_normalized
               WHERE t.artist_normalized != '' AND a.looked_up_at IS NULL
               ORDER BY t.artist_normalized"""
        ).fetchall()

    total = len(artists)
    if args.limit > 0:
        artists = artists[: args.limit]

    print(f"Found {total} unique artists to look up ({len(artists)} will be processed)")

    for i, row in enumerate(artists):
        name = row["artist_normalized"]
        lookup_artist(name, conn, now, lastfm_key)

        if (i + 1) % 100 == 0 or i == len(artists) - 1:
            # Progress report
            with_genres = conn.execute(
                "SELECT COUNT(DISTINCT artist_name_normalized) as c FROM artist_genres"
            ).fetchone()["c"]
            looked_up = conn.execute(
                "SELECT COUNT(*) as c FROM artists WHERE looked_up_at IS NOT NULL"
            ).fetchone()["c"]
            print(f"  [{i+1}/{len(artists)}] Looked up: {looked_up}, With genres: {with_genres}")

    # Final summary
    total_artists = conn.execute(
        "SELECT COUNT(DISTINCT artist_normalized) as c FROM tracks WHERE artist_normalized != ''"
    ).fetchone()["c"]
    looked_up = conn.execute("SELECT COUNT(*) as c FROM artists WHERE looked_up_at IS NOT NULL").fetchone()["c"]
    with_genres = conn.execute(
        "SELECT COUNT(DISTINCT artist_name_normalized) as c FROM artist_genres"
    ).fetchone()["c"]
    total_genre_tags = conn.execute("SELECT COUNT(*) as c FROM artist_genres").fetchone()["c"]

    print(f"\n=== Done ===")
    print(f"  Total unique artists: {total_artists}")
    print(f"  Looked up: {looked_up}")
    print(f"  With genre data: {with_genres} ({100*with_genres/max(looked_up,1):.1f}%)")
    print(f"  Total genre tags: {total_genre_tags}")

    conn.close()


if __name__ == "__main__":
    main()
