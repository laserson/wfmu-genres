"""Build and manage the genre-to-hub mapping using co-occurrence analysis.

The mapping is stored as a JSON file (data/genre_hub_map.json) that can be
manually edited. Re-running the build command adds new genres but preserves
manual edits.

Usage:
    wfmu-genre-map              # build/update the mapping
    wfmu-genre-map --reset      # regenerate from scratch (discards edits)
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import tyro

from wfmu_genres.config import DATA_DIR
from wfmu_genres.db import init_db

GENRE_HUB_MAP_PATH = DATA_DIR / "genre_hub_map.json"

# Default hub genres. These are the broad categories we roll up into.
# Chosen to cover the major genre families relevant to WFMU programming.
DEFAULT_HUBS = [
    "Rock",
    "Electronic",
    "Pop",
    "Punk",
    "Hip-Hop",
    "Jazz",
    "Metal",
    "Folk",
    "Ambient",
    "Soul",
    "Classical",
    "Blues",
    "Country",
    "Reggae",
    "Experimental",
    "Funk",
    "Latin",
    "African",
    "Middle Eastern",
]


def build_co_occurrence(conn) -> dict[str, set[str]]:
    """Build artist sets per genre from the database."""
    artists_by_genre: dict[str, set[str]] = defaultdict(set)
    for row in conn.execute(
        "SELECT artist_name_normalized, genre, tag_count FROM artist_genres WHERE tag_count > 0"
    ):
        artists_by_genre[row["genre"]].add(row["artist_name_normalized"])
    return dict(artists_by_genre)


def assign_genre_to_hub(
    genre: str,
    hubs: list[str],
    artists_by_genre: dict[str, set[str]],
) -> tuple[str, float]:
    """Find the best hub for a genre using recall (fraction of genre's artists that also have the hub tag).

    Returns (hub_name, recall_score).
    """
    g_artists = artists_by_genre.get(genre, set())
    if not g_artists:
        return "Other", 0.0

    best_hub = "Other"
    best_recall = 0.0

    for hub in hubs:
        h_artists = artists_by_genre.get(hub, set())
        overlap = len(g_artists & h_artists)
        recall = overlap / len(g_artists)
        if recall > best_recall:
            best_recall = recall
            best_hub = hub

    return best_hub, best_recall


def build_genre_hub_map(
    conn,
    hubs: list[str] | None = None,
    existing_map: dict | None = None,
) -> dict:
    """Build the genre-to-hub mapping.

    Args:
        conn: Database connection.
        hubs: List of hub genre names. Defaults to DEFAULT_HUBS.
        existing_map: Previous mapping to merge with (preserves manual edits).

    Returns:
        Mapping dict with structure:
        {
            "_hubs": ["Rock", "Electronic", ...],
            "Post-Punk": {"hub": "Punk", "recall": 0.42, "auto": true},
            ...
        }
    """
    if hubs is None:
        hubs = DEFAULT_HUBS
    if existing_map is None:
        existing_map = {}

    artists_by_genre = build_co_occurrence(conn)

    # Collect genres to map:
    # 1. Genres from show_genres table (survived normalization + aggregation)
    # 2. Genres already in the existing map (preserves previous work)
    # 3. All normalized genres with enough artists in artist_genres
    all_genres = {
        row[0]
        for row in conn.execute("SELECT DISTINCT genre FROM show_genres").fetchall()
    }
    # Include genres from existing map so manual edits aren't lost
    all_genres |= {k for k in existing_map if k != "_hubs"}

    result = {"_hubs": hubs}

    for genre in sorted(all_genres):
        if genre in ("Talk/Variety", "Unknown"):
            result[genre] = {"hub": genre, "recall": 1.0, "auto": True}
            continue

        # Preserve manual edits
        if genre in existing_map and not existing_map[genre].get("auto", True):
            result[genre] = existing_map[genre]
            continue

        if genre in hubs:
            result[genre] = {"hub": genre, "recall": 1.0, "auto": True}
            continue

        hub, recall = assign_genre_to_hub(genre, hubs, artists_by_genre)
        result[genre] = {"hub": hub, "recall": round(recall, 3), "auto": True}

    return result


def load_genre_hub_map(path: Path | None = None) -> dict:
    """Load the genre hub map from disk. Returns empty dict if not found."""
    path = path or GENRE_HUB_MAP_PATH
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return {}


def save_genre_hub_map(mapping: dict, path: Path | None = None) -> None:
    """Save the genre hub map to disk."""
    path = path or GENRE_HUB_MAP_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(mapping, f, indent=2, ensure_ascii=False)
    print(f"Wrote {path}")


def get_hub_for_genre(genre: str, mapping: dict) -> str | None:
    """Look up the hub for a genre.

    Returns the hub name, or None if the genre is not mapped (should be skipped).
    Genres that are themselves hubs map to themselves.
    """
    if genre in mapping:
        return mapping[genre]["hub"]
    # If it's a hub name, map to itself
    hubs = mapping.get("_hubs", [])
    if genre in hubs:
        return genre
    return None


@dataclass
class Args:
    """Build/update the genre-to-hub mapping using co-occurrence analysis."""

    reset: bool = False
    """Regenerate from scratch, discarding manual edits."""


def main() -> None:
    args = tyro.cli(Args)
    conn = init_db()

    existing = {} if args.reset else load_genre_hub_map()
    old_hubs = existing.get("_hubs", DEFAULT_HUBS)

    mapping = build_genre_hub_map(conn, hubs=old_hubs, existing_map=existing)

    # Summary
    hub_counts: dict[str, list[str]] = defaultdict(list)
    manual_count = 0
    for genre, info in mapping.items():
        if genre == "_hubs":
            continue
        hub_counts[info["hub"]].append(genre)
        if not info.get("auto", True):
            manual_count += 1

    print(f"\n=== Genre Hub Map ===")
    print(f"Hubs: {', '.join(mapping['_hubs'])}")
    print(f"Total genres mapped: {sum(len(v) for v in hub_counts.values())}")
    print(f"Manual overrides: {manual_count}")

    for hub in mapping["_hubs"] + ["Other", "Talk/Variety", "Unknown"]:
        genres = hub_counts.get(hub, [])
        if not genres:
            continue
        print(f"\n{hub} ({len(genres)}):")
        for g in sorted(genres):
            info = mapping[g]
            marker = " [manual]" if not info.get("auto", True) else ""
            recall = info.get("recall", 0)
            if g == hub:
                print(f"  {g} (hub)")
            else:
                print(f"  {g} (recall={recall:.0%}){marker}")

    save_genre_hub_map(mapping)

    # Count new genres vs existing
    if existing:
        old_genres = {k for k in existing if k != "_hubs"}
        new_genres = {k for k in mapping if k != "_hubs"} - old_genres
        if new_genres:
            print(f"\nNew genres added: {', '.join(sorted(new_genres))}")
        else:
            print("\nNo new genres.")

    conn.close()


if __name__ == "__main__":
    main()
