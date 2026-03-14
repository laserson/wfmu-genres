"""Import genres from local MusicBrainz JSON dumps into SQLite using DuckDB.

Run wfmu-mb-download first to get the JSONL files.
Can be re-run as more tracks are crawled — only looks up artists not yet in
the artists table.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import tyro

from wfmu_genres.config import DATA_DIR
from wfmu_genres.db import init_db
from wfmu_genres.normalize import normalize_genre


def get_sqlite_path(conn) -> str:
    return conn.execute("PRAGMA database_list").fetchone()[2]


def _parse_genre_list(items: list | None) -> list[tuple[str, int]]:
    """Parse a list of genre/tag dicts (possibly JSON strings) into (name, count) pairs."""
    result = []
    if not items:
        return result
    for item in items:
        if isinstance(item, str):
            item = json.loads(item)
        if not isinstance(item, dict):
            continue
        raw = item.get("name", "")
        count = item.get("count", 0)
        normalized = normalize_genre(raw)
        if normalized and count > 0:
            result.append((normalized, count))
    return result


def import_artist_genres(artist_jsonl: Path, conn, now: str) -> None:
    """Join MusicBrainz artist JSONL against our tracks and load genres into SQLite."""
    print("  Setting up DuckDB...")
    duck = duckdb.connect()
    duck.execute("INSTALL sqlite; LOAD sqlite;")
    duck.execute(
        f"ATTACH '{get_sqlite_path(conn)}' AS wfmu (TYPE sqlite, READ_ONLY);"
    )

    # Only look up artists not yet in the artists table
    duck.execute("""
        CREATE TEMP TABLE our_artists AS
        SELECT DISTINCT t.artist_normalized AS name
        FROM wfmu.tracks t
        LEFT JOIN wfmu.artists a ON t.artist_normalized = a.name_normalized
        WHERE t.artist_normalized != ''
          AND a.name_normalized IS NULL
    """)
    artist_count = duck.execute("SELECT COUNT(*) FROM our_artists").fetchone()[0]
    print(f"  {artist_count} artists not yet looked up")

    if artist_count == 0:
        print("  Nothing to do.")
        duck.close()
        return

    print("  Joining against MusicBrainz artist dump (this may take a minute)...")
    result = duck.execute(f"""
        WITH mb AS (
            SELECT
                id AS mbid,
                name AS mb_name,
                CASE
                    WHEN lower(name) LIKE 'the %' THEN trim(lower(substr(name, 5)))
                    ELSE trim(lower(name))
                END AS name_normalized,
                genres,
                tags
            FROM read_json_auto(
                '{artist_jsonl}',
                columns={{
                    id: 'VARCHAR',
                    name: 'VARCHAR',
                    genres: 'JSON[]',
                    tags: 'JSON[]'
                }},
                format='newline_delimited',
                maximum_object_size=104857600
            )
        )
        SELECT oa.name, mb.mbid, mb.mb_name, mb.genres, mb.tags
        FROM our_artists oa
        JOIN mb ON oa.name = mb.name_normalized
    """).fetchall()
    duck.close()

    print(f"  Matched {len(result)} artists, writing to SQLite...")
    artists_with_genres = 0
    total_tags = 0

    for name_normalized, mbid, mb_name, genres_json, tags_json in result:
        conn.execute(
            """INSERT OR REPLACE INTO artists (name_normalized, mbid, mb_name, mb_score, looked_up_at)
               VALUES (?, ?, ?, 100, ?)""",
            (name_normalized, mbid, mb_name, now),
        )
        genre_names: set[str] = set()
        for genre, count in _parse_genre_list(genres_json):
            genre_names.add(genre)
            conn.execute(
                """INSERT OR REPLACE INTO artist_genres (artist_name_normalized, genre, tag_count, source)
                   VALUES (?, ?, ?, 'musicbrainz')""",
                (name_normalized, genre, count),
            )
            total_tags += 1
        # Tags may have additional entries not already in genres
        for genre, count in _parse_genre_list(tags_json):
            if genre not in genre_names:
                genre_names.add(genre)
                conn.execute(
                    """INSERT OR REPLACE INTO artist_genres (artist_name_normalized, genre, tag_count, source)
                       VALUES (?, ?, ?, 'musicbrainz')""",
                    (name_normalized, genre, count),
                )
                total_tags += 1
        if genre_names:
            artists_with_genres += 1

    # Mark unmatched artists as looked up (so we don't retry them on next run)
    conn.execute(
        """INSERT OR IGNORE INTO artists (name_normalized, looked_up_at)
           SELECT DISTINCT t.artist_normalized, ?
           FROM tracks t
           LEFT JOIN artists a ON t.artist_normalized = a.name_normalized
           WHERE t.artist_normalized != '' AND a.name_normalized IS NULL""",
        (now,),
    )

    conn.commit()
    print(f"  Artists with genres: {artists_with_genres} / {len(result)} matched")
    print(f"  Genre tags inserted: {total_tags}")


def import_release_group_genres(rg_jsonl: Path, conn, now: str) -> None:
    """Join MusicBrainz release-group JSONL against our tracks and load genres."""
    print("  Setting up DuckDB...")
    duck = duckdb.connect()
    duck.execute("INSTALL sqlite; LOAD sqlite;")
    duck.execute(
        f"ATTACH '{get_sqlite_path(conn)}' AS wfmu (TYPE sqlite, READ_ONLY);"
    )

    duck.execute("""
        CREATE TEMP TABLE our_albums AS
        SELECT DISTINCT
            artist_normalized AS artist_name,
            lower(trim(album)) AS album_name
        FROM wfmu.tracks
        WHERE artist_normalized != '' AND album != ''
    """)
    album_count = duck.execute("SELECT COUNT(*) FROM our_albums").fetchone()[0]
    print(f"  {album_count} unique (artist, album) pairs in tracks")

    print("  Joining against MusicBrainz release-group dump (this may take a minute)...")
    result = duck.execute(f"""
        WITH rg AS (
            SELECT
                lower(trim(title)) AS album_name,
                CASE
                    WHEN lower(artist_credit.name) LIKE 'the %'
                    THEN trim(lower(substr(artist_credit.name, 5)))
                    ELSE trim(lower(artist_credit.name))
                END AS artist_normalized,
                genres,
                tags
            FROM read_json_auto(
                '{rg_jsonl}',
                columns={{
                    title: 'VARCHAR',
                    artist_credit: 'STRUCT(name VARCHAR)',
                    genres: 'JSON[]',
                    tags: 'JSON[]'
                }},
                format='newline_delimited',
                maximum_object_size=104857600
            )
            WHERE genres IS NOT NULL OR tags IS NOT NULL
        )
        SELECT oa.artist_name, rg.genres, rg.tags
        FROM our_albums oa
        JOIN rg ON oa.artist_name = rg.artist_normalized
                AND oa.album_name = rg.album_name
    """).fetchall()
    duck.close()

    print(f"  Matched {len(result)} release groups, writing to SQLite...")
    total_tags = 0
    for artist_name, genres_json, tags_json in result:
        seen: set[str] = set()
        for genre, count in _parse_genre_list(genres_json) + _parse_genre_list(tags_json):
            if genre in seen:
                continue
            seen.add(genre)
            conn.execute(
                """INSERT OR REPLACE INTO artist_genres (artist_name_normalized, genre, tag_count, source)
                   VALUES (?, ?, ?, 'musicbrainz-release')""",
                (artist_name, genre, count),
            )
            total_tags += 1
    conn.commit()
    print(f"  Release-group genre tags inserted: {total_tags}")


@dataclass
class Args:
    """Load genres from local MusicBrainz JSONL dumps into SQLite."""

    no_artist: bool = False
    """Skip artist genre import."""
    no_release_group: bool = False
    """Skip release-group genre import."""
    force: bool = False
    """Re-import all artists, clearing existing artist_genres data first."""


def main() -> None:
    args = tyro.cli(Args)
    conn = init_db()
    now = datetime.now(timezone.utc).isoformat()

    if args.force:
        print("Clearing existing artist and genre data...")
        conn.execute("DELETE FROM artist_genres")
        conn.execute("DELETE FROM artists")
        conn.commit()

    mb_dir = DATA_DIR / "musicbrainz"

    if not args.no_artist:
        artist_jsonl = mb_dir / "artist.jsonl"
        if not artist_jsonl.exists():
            raise FileNotFoundError(f"{artist_jsonl} not found — run wfmu-mb-download first")
        print("=== Importing artist genres ===")
        import_artist_genres(artist_jsonl, conn, now)

    if not args.no_release_group:
        rg_jsonl = mb_dir / "release-group.jsonl"
        if not rg_jsonl.exists():
            raise FileNotFoundError(f"{rg_jsonl} not found — run wfmu-mb-download first")
        print("\n=== Importing release-group genres ===")
        import_release_group_genres(rg_jsonl, conn, now)

    print("\n=== Summary ===")
    total_artists = conn.execute(
        "SELECT COUNT(DISTINCT artist_normalized) FROM tracks WHERE artist_normalized != ''"
    ).fetchone()[0]
    looked_up = conn.execute(
        "SELECT COUNT(*) FROM artists WHERE looked_up_at IS NOT NULL"
    ).fetchone()[0]
    with_genres = conn.execute(
        "SELECT COUNT(DISTINCT artist_name_normalized) FROM artist_genres"
    ).fetchone()[0]
    total_tags = conn.execute("SELECT COUNT(*) FROM artist_genres").fetchone()[0]

    print(f"  Unique artists in tracks:  {total_artists}")
    print(f"  Matched in MusicBrainz:    {looked_up}")
    print(f"  Artists with genre data:   {with_genres} ({100*with_genres/max(total_artists,1):.1f}%)")
    print(f"  Total genre tags:          {total_tags}")

    conn.close()


if __name__ == "__main__":
    main()
