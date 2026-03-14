"""Phase 3: Aggregate genres per show from artist genre data."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import tyro

from wfmu_genres.db import init_db
from wfmu_genres.genre_map import GENRE_HUB_MAP_PATH, get_hub_for_genre, load_genre_hub_map


def aggregate_show_genres(
    conn,
    min_genre_artists: int = 10,
    genre_hub_map: dict | None = None,
    top_n: int = 5,
) -> dict[str, list[dict]]:
    """Compute TF-IDF weighted genre scores for each show.

    TF  = sum(tag_count * artist_play_count_in_show) for each genre
    IDF = log(total_shows / shows_containing_genre) — penalizes genres
          that appear in many shows (e.g. Rock, Jazz) and boosts ones
          that are distinctive to a particular show (e.g. Reggae, Zydeco)

    If genre_hub_map is provided, genres are rolled up to their hub
    categories before scoring. The top sub-genre within each hub is
    also tracked.

    Returns dict of show_code -> sorted list of {genre, score, rank, sub_genre?}.
    """
    shows = conn.execute("SELECT code, name FROM shows").fetchall()
    n_shows = len(shows)

    # Build set of genres that meet the minimum artist count threshold
    valid_genres: set[str] = {
        row[0]
        for row in conn.execute(
            "SELECT genre FROM artist_genres GROUP BY genre HAVING COUNT(DISTINCT artist_name_normalized) >= ?",
            (min_genre_artists,),
        ).fetchall()
    }
    print(f"  {len(valid_genres)} genres meet min_genre_artists >= {min_genre_artists}")

    use_hubs = genre_hub_map is not None and "_hubs" in genre_hub_map

    # --- Pass 1: compute raw TF scores for every show ---
    raw_scores: dict[str, dict[str, float]] = {}   # show_code -> {genre -> tf}
    # When using hubs, also track sub-genre contributions
    sub_genre_scores: dict[str, dict[str, dict[str, float]]] = {}  # show -> hub -> {sub -> tf}
    coverages: dict[str, float] = {}

    for show in shows:
        code = show["code"]

        artist_counts = conn.execute(
            """SELECT t.artist_normalized, COUNT(*) as play_count
               FROM tracks t
               JOIN episodes e ON t.episode_id = e.id
               WHERE e.show_code = ? AND t.artist_normalized != ''
               GROUP BY t.artist_normalized""",
            (code,),
        ).fetchall()

        if not artist_counts:
            raw_scores[code] = {}
            coverages[code] = 0.0
            continue

        genre_scores: dict[str, float] = defaultdict(float)
        sub_scores: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        artists_with_genres = 0

        for row in artist_counts:
            genres = conn.execute(
                "SELECT genre, tag_count FROM artist_genres WHERE artist_name_normalized = ?",
                (row["artist_normalized"],),
            ).fetchall()
            if genres:
                artists_with_genres += 1
                for g in genres:
                    if g["genre"] in valid_genres:
                        tf = max(g["tag_count"], 1) * row["play_count"]
                        if use_hubs:
                            hub = get_hub_for_genre(g["genre"], genre_hub_map)
                            if hub is None:
                                continue  # skip unmapped genres
                            genre_scores[hub] += tf
                            sub_scores[hub][g["genre"]] += tf
                        else:
                            genre_scores[g["genre"]] += tf

        raw_scores[code] = dict(genre_scores)
        sub_genre_scores[code] = {h: dict(subs) for h, subs in sub_scores.items()}
        coverages[code] = artists_with_genres / len(artist_counts)

    # --- Pass 2: compute IDF for each genre ---
    genre_show_counts: dict[str, int] = defaultdict(int)
    for scores in raw_scores.values():
        for genre in scores:
            genre_show_counts[genre] += 1

    def idf(genre: str) -> float:
        return math.log(n_shows / (genre_show_counts[genre] + 1))

    # --- Pass 3: apply IDF, rank, store results ---
    results = {}

    for show in shows:
        code = show["code"]

        if not raw_scores[code]:
            if coverages[code] == 0.0:
                results[code] = [{"genre": "Talk/Variety", "score": 1.0, "rank": 1}]
            else:
                results[code] = [{"genre": "Unknown", "score": 1.0, "rank": 1}]
            continue

        tfidf: dict[str, float] = {
            genre: tf * idf(genre)
            for genre, tf in raw_scores[code].items()
        }

        total = sum(tfidf.values())
        top = sorted(tfidf.items(), key=lambda x: x[1], reverse=True)[:top_n]

        show_results = []
        for rank, (genre, score) in enumerate(top, 1):
            entry: dict = {"genre": genre, "score": round(score / total, 4), "rank": rank}
            # Add top sub-genre if using hubs
            if use_hubs and code in sub_genre_scores:
                subs = sub_genre_scores[code].get(genre, {})
                if subs:
                    top_sub = max(subs, key=subs.get)
                    if top_sub != genre:  # don't repeat if sub == hub
                        entry["sub_genre"] = top_sub
            show_results.append(entry)

        results[code] = show_results

        coverage_pct = 100 * coverages[code]
        if coverage_pct < 30:
            print(f"  WARNING: {code} ({show['name']}) has low genre coverage: {coverage_pct:.0f}%")

    return results


@dataclass
class Args:
    """Aggregate artist genres into per-show genre scores."""

    force: bool = False
    """Recompute all show genres."""
    min_genre_artists: int = 10
    """Only use genres that appear in at least this many artists in the dataset. Filters junk/hyper-niche tags."""
    use_hubs: bool = True
    """Roll up genres to hub categories using the genre hub map."""
    top_n: int = 5
    """Number of top genres to keep per show."""


def main() -> None:
    args = tyro.cli(Args)
    conn = init_db()

    if args.force:
        conn.execute("DELETE FROM show_genres")
        conn.commit()

    genre_hub_map = None
    if args.use_hubs:
        genre_hub_map = load_genre_hub_map()
        if not genre_hub_map:
            print(f"  No genre hub map found at {GENRE_HUB_MAP_PATH}")
            print(f"  Run 'wfmu-genre-map' first, or use --no-use-hubs")
            return
        print(f"  Using genre hub map ({len(genre_hub_map) - 1} genres mapped)")

    print("=== Aggregating genres per show ===")
    results = aggregate_show_genres(
        conn,
        min_genre_artists=args.min_genre_artists,
        genre_hub_map=genre_hub_map,
        top_n=args.top_n,
    )

    # Store results
    # Add sub_genre column if it doesn't exist
    try:
        conn.execute("ALTER TABLE show_genres ADD COLUMN sub_genre TEXT")
    except Exception:
        pass  # column already exists

    for code, genres in results.items():
        conn.execute("DELETE FROM show_genres WHERE show_code = ?", (code,))
        for g in genres:
            conn.execute(
                "INSERT INTO show_genres (show_code, genre, score, rank, sub_genre) VALUES (?, ?, ?, ?, ?)",
                (code, g["genre"], g["score"], g["rank"], g.get("sub_genre")),
            )
    conn.commit()

    # Summary
    print(f"\n=== Results ===")
    shows = conn.execute("SELECT code, name FROM shows ORDER BY code").fetchall()
    for show in shows:
        genres = conn.execute(
            "SELECT genre, score, sub_genre FROM show_genres WHERE show_code = ? ORDER BY rank",
            (show["code"],),
        ).fetchall()
        parts = []
        for g in genres:
            if g["sub_genre"]:
                parts.append(f"{g['genre']}: {g['sub_genre']} ({g['score']:.0%})")
            else:
                parts.append(f"{g['genre']} ({g['score']:.0%})")
        print(f"  {show['code']} {show['name']:40s} {', '.join(parts)}")

    conn.close()


if __name__ == "__main__":
    main()
