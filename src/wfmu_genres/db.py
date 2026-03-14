import sqlite3
from pathlib import Path

from wfmu_genres.config import DATA_DIR, DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS shows (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    host TEXT,
    day TEXT,
    time_slot TEXT,
    url TEXT,
    scraped_at TEXT
);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY,  -- WFMU's numeric playlist ID
    show_code TEXT NOT NULL REFERENCES shows(code),
    date TEXT,
    title TEXT,
    url TEXT,
    episode_scraped_at TEXT,  -- when found on the show's episode list page
    tracks_scraped_at TEXT    -- when the track listing was fetched and parsed
);

CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id INTEGER NOT NULL REFERENCES episodes(id),
    position INTEGER,
    artist TEXT,
    track TEXT,
    album TEXT,
    label TEXT,
    year TEXT,
    artist_normalized TEXT
);

CREATE TABLE IF NOT EXISTS artists (
    name_normalized TEXT PRIMARY KEY,
    mbid TEXT,
    mb_name TEXT,
    mb_score INTEGER,
    looked_up_at TEXT
);

CREATE TABLE IF NOT EXISTS artist_genres (
    artist_name_normalized TEXT NOT NULL REFERENCES artists(name_normalized),
    genre TEXT NOT NULL,
    tag_count INTEGER DEFAULT 0,
    source TEXT DEFAULT 'musicbrainz',
    PRIMARY KEY (artist_name_normalized, genre, source)
);

CREATE TABLE IF NOT EXISTS show_genres (
    show_code TEXT NOT NULL REFERENCES shows(code),
    genre TEXT NOT NULL,
    score REAL NOT NULL,
    rank INTEGER,
    PRIMARY KEY (show_code, genre)
);

CREATE INDEX IF NOT EXISTS idx_tracks_episode ON tracks(episode_id);
CREATE INDEX IF NOT EXISTS idx_tracks_artist_norm ON tracks(artist_normalized);
CREATE INDEX IF NOT EXISTS idx_episodes_show ON episodes(show_code);
CREATE INDEX IF NOT EXISTS idx_artist_genres_artist ON artist_genres(artist_name_normalized);
"""


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply any needed schema migrations to an existing DB."""
    # Check if episodes table has old 'scraped_at' column
    cols = {row[1] for row in conn.execute("PRAGMA table_info(episodes)").fetchall()}
    if "scraped_at" in cols and "episode_scraped_at" not in cols:
        conn.execute("ALTER TABLE episodes RENAME COLUMN scraped_at TO episode_scraped_at")
        conn.commit()
    if "tracks_scraped_at" not in cols:
        conn.execute("ALTER TABLE episodes ADD COLUMN tracks_scraped_at TEXT")
        conn.commit()


def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = get_connection(db_path)
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def normalize_artist_name(name: str) -> str:
    """Normalize artist name for deduplication."""
    name = name.strip()
    name = " ".join(name.split())  # collapse whitespace
    name = name.lower()
    # Strip leading "the "
    if name.startswith("the "):
        name = name[4:]
    return name
