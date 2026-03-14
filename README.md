# WFMU Genre Schedule

Crawls WFMU playlist archives, identifies genres via MusicBrainz, and generates a static HTML schedule page with genre tags for each show.

## Pipeline

```
wfmu-crawl → wfmu-mb-download → wfmu-mb-import → wfmu-genre-map → wfmu-aggregate → wfmu-render
```

All intermediate data is stored in `data/wfmu.db` (SQLite). Every step is resumable — safe to kill and restart.

### Step 1 — Crawl WFMU playlists

Fetches the schedule, episode lists, and track listings from wfmu.org.

```
uv run wfmu-crawl
```

- ~2s delay between requests (~2 hours for all episodes)
- On restart, skips episodes already scraped
- Use `--older-than N` to re-scrape tracks older than N days
- Use `--force` to re-crawl everything from scratch
- Use `--years 2024 2025` to control which past seasons to include (default: 2025)

### Step 2 — Download MusicBrainz dumps

Downloads artist and release-group JSON dumps from MusicBrainz (~1 GB each). Can run concurrently with the crawler.

```
uv run wfmu-mb-download
```

Files are saved to `data/musicbrainz/` and only downloaded once. Use `--entities artist` to skip release groups.

### Step 3 — Import genres from dumps

Joins the MusicBrainz JSONL files against the tracks in the SQLite DB using DuckDB. Can be re-run as more tracks come in from the crawler — only processes artists not yet looked up.

```
uv run wfmu-mb-import
```

Use `--no-release-group` to skip album-level genres (faster).

### Step 4 — Build genre hub map

Genres from MusicBrainz are very specific (Post-Punk, Shoegaze, Desert Blues, etc.). This step groups them into ~17 broad hub categories (Rock, Electronic, Jazz, Latin, etc.) using co-occurrence analysis: for each specific genre, it finds which broad genre's artists overlap the most.

```
uv run wfmu-genre-map
```

This writes `data/genre_hub_map.json`. The file can be hand-edited — any entry you change from `"auto": true` to `"auto": false` will be preserved on re-runs. Re-running the command adds mappings for newly discovered genres without overwriting your manual edits.

To regenerate from scratch (discarding all manual edits):

```
uv run wfmu-genre-map --reset
```

The hub list (Rock, Electronic, Jazz, etc.) is defined in `src/wfmu_genres/genre_map.py` as `DEFAULT_HUBS`. To add a new hub, add it there and re-run. To change an individual genre's assignment, edit the JSON file directly.

**How the co-occurrence algorithm works:** For each specific genre (e.g., "Shoegaze"), it looks at all artists tagged with that genre and checks what fraction of them also carry each hub tag (e.g., "Rock"). The hub with the highest fraction (recall) wins. This means the data decides what's "broad" — no manual taxonomy needed.

### Step 5 — Aggregate genres per show

Computes TF-IDF weighted genre scores for each show based on artist play counts. By default, rolls up specific genres to their hub categories using the genre hub map from step 4.

```
uv run wfmu-aggregate --force
```

Use `--no-use-hubs` to skip rollup and get the raw specific genres instead. Use `--top-n 3` to keep fewer genres per show.

The output includes both the hub genre and the top sub-genre within it (e.g., "Rock: Prog Rock") so you get both the broad category and the distinctive flavor.

### Step 6 — Render HTML

Generates `docs/index.html` — a static schedule page with genre pills and filtering.

```
uv run wfmu-render
```

## How the scoring works

### Genre hub mapping (step 4)

MusicBrainz tags are very granular (Post-Punk, Shoegaze, Desert Blues, etc.). We roll these up into ~17 broad "hub" categories using **co-occurrence analysis** on the artist-genre graph:

For each specific genre *g*, we compute its **recall** against each hub *h*:

```
recall(g, h) = |artists(g) ∩ artists(h)| / |artists(g)|
```

i.e., the fraction of artists tagged with genre *g* who are also tagged with hub *h*. The hub with the highest recall wins. For example, 94% of "Classic Rock" artists also have the "Rock" tag, so Classic Rock → Rock.

The hub list itself is a small curated set (~17 items). The assignment of hundreds of specific genres to those hubs is fully automatic via the recall metric. Manual overrides can be saved in `data/genre_hub_map.json` and are preserved across re-runs.

### TF-IDF scoring (step 5)

Each show gets scored using TF-IDF over its artists' genre tags:

**TF (Term Frequency)** — raw genre signal per show:

```
TF(genre, show) = Σ_artist tag_count(genre, artist) × play_count(artist, show)
```

For each artist played on a show, multiply how strongly MusicBrainz tags them with a genre (`tag_count`) by how often they appear on that show (`play_count`). Sum across all artists. When using hub rollup, the genre is first mapped to its hub before accumulation.

**IDF (Inverse Document Frequency)** — penalizes genres common across many shows:

```
IDF(genre) = log(total_shows / (shows_containing_genre + 1))
```

A genre that appears in 60 of 70 shows gets a low IDF (~0.15). A genre in only 2 shows gets a high IDF (~3.6). This ensures shows are tagged with what makes them *distinctive*, not just what's most common.

**Final score:**

```
score(genre, show) = TF(genre, show) × IDF(genre)
normalized_score = score / Σ scores_for_show
```

Top N genres (default 5) are kept per show, stored with their percentage and top sub-genre.

**Edge cases:**
- Shows with no tracks (talk shows) → tagged as `Talk/Variety`
- Shows with tracks but no genre matches → tagged as `Unknown`
- Only genres appearing in ≥10 distinct artists are considered (filters junk tags)

## Configuration

Last.fm API key (used as a supplementary genre source via the `wfmu-genres` API-based lookup):

```toml
# ~/.config/wfmu-genres/config.toml
[lastfm]
api_key = "..."
shared_secret = "..."
```

## Data

- `data/wfmu.db` — SQLite database (gitignored)
- `data/musicbrainz/` — MusicBrainz JSON dumps (gitignored)
- `data/genre_hub_map.json` — genre-to-hub mapping (committed, hand-editable)
- `docs/index.html` — generated output (committed, served via GitHub Pages)

## Schedule

Current season: September 2025 – June 2026

## Note

This project was developed with [Claude Code](https://claude.com/claude-code). YMMV.
