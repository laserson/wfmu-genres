"""Phase 4: Generate static HTML schedule with genre tags."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone

import tyro
from jinja2 import Environment, FileSystemLoader

from wfmu_genres.config import DOCS_DIR, TEMPLATES_DIR
from wfmu_genres.db import init_db

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Hours in display order: 6am through 5am (next day)
HOURS = list(range(6, 24)) + list(range(0, 6))

HOUR_LABELS = {
    0: "12am", 1: "1am", 2: "2am", 3: "3am", 4: "4am", 5: "5am",
    6: "6am", 7: "7am", 8: "8am", 9: "9am", 10: "10am", 11: "11am",
    12: "12pm", 13: "1pm", 14: "2pm", 15: "3pm", 16: "4pm", 17: "5pm",
    18: "6pm", 19: "7pm", 20: "8pm", 21: "9pm", 22: "10pm", 23: "11pm",
}


def parse_time_slot(time_slot: str) -> tuple[int, int] | None:
    """Parse a time slot string into (start_hour, duration_hours).

    Returns None if unparseable.
    """
    SLOT_MAP = {
        "3-6am": (3, 3),
        "6-9am": (6, 3),
        "9-11am": (9, 2),
        "9am-Noon": (9, 3),
        "11am-1pm": (11, 2),
        "Noon-3pm": (12, 3),
        "1-3pm": (13, 2),
        "3-5pm": (15, 2),
        "3-6pm": (15, 3),
        "5-6pm": (17, 1),
        "6-7pm": (18, 1),
        "6-8pm": (18, 2),
        "6-9pm": (18, 3),
        "7-8pm": (19, 1),
        "8-9pm": (20, 1),
        "8-10pm": (20, 2),
        "9pm-Mid": (21, 3),
        "10pm-Mid": (22, 2),
        "Mid-3am": (0, 3),
    }
    return SLOT_MAP.get(time_slot)


def genre_color(name: str) -> str:
    """Generate a consistent HSL color for a genre name."""
    h = int(hashlib.md5(name.encode()).hexdigest()[:8], 16) % 360
    return f"hsl({h}, 55%, 45%)"


def build_template_data(conn) -> dict:
    """Build all data needed for the template."""
    shows = conn.execute("SELECT * FROM shows ORDER BY code").fetchall()

    all_genre_names = set()
    all_shows_list = []

    # grid[(hour, day)] = {"show": show_data, "rowspan": N}
    # covered: set of (hour, day) cells that are spanned by a show above
    grid: dict[tuple[int, str], dict] = {}
    covered: set[tuple[int, str]] = set()

    for show in shows:
        code = show["code"]
        time_slot = show["time_slot"]
        day = show["day"]

        parsed = parse_time_slot(time_slot)
        if parsed is None:
            continue
        start_hour, duration = parsed

        # Get genres for this show
        genres_rows = conn.execute(
            "SELECT genre, score, rank FROM show_genres WHERE show_code = ? ORDER BY rank",
            (code,),
        ).fetchall()

        genres = []
        genre_names = []
        for g in genres_rows:
            name = g["genre"]
            genres.append(
                {
                    "name": name,
                    "pct": f"{g['score']:.0%}",
                    "color": genre_color(name),
                }
            )
            genre_names.append(name)
            all_genre_names.add(name)

        # Get track/artist counts
        stats = conn.execute(
            """SELECT COUNT(*) as track_count, COUNT(DISTINCT artist_normalized) as artist_count
               FROM tracks t JOIN episodes e ON t.episode_id = e.id
               WHERE e.show_code = ?""",
            (code,),
        ).fetchone()

        show_data = {
            "code": code,
            "name": show["name"],
            "host": show["host"],
            "day": day,
            "time_slot": time_slot,
            "url": show["url"],
            "genres": genres,
            "genre_names": genre_names,
            "track_count": stats["track_count"],
            "artist_count": stats["artist_count"],
        }
        all_shows_list.append(show_data)

        grid[(start_hour, day)] = {"show": show_data, "rowspan": duration}
        for offset in range(1, duration):
            covered.add(((start_hour + offset) % 24, day))

    # Flat list of all shows for the table view, sorted by day then time
    day_order = {d: i for i, d in enumerate(DAYS)}
    all_shows = sorted(
        all_shows_list,
        key=lambda s: (day_order.get(s["day"], 99), s["time_slot"]),
    )

    # Sort all genres alphabetically for filter bar
    all_genres = sorted(
        [{"name": g, "color": genre_color(g)} for g in all_genre_names],
        key=lambda x: x["name"],
    )

    return {
        "grid": grid,
        "covered": covered,
        "all_shows": all_shows,
        "all_genres": all_genres,
        "days": DAYS,
        "hours": HOURS,
        "hour_labels": HOUR_LABELS,
        "season": "September 2025 – June 2026",
        "generated_at": datetime.now(timezone.utc).strftime("%B %d, %Y"),
    }


@dataclass
class Args:
    """Generate static HTML schedule page."""

    output: str = ""
    """Output path (default: docs/index.html)."""


def main() -> None:
    args = tyro.cli(Args)
    conn = init_db()

    output_path = args.output or str(DOCS_DIR / "index.html")
    DOCS_DIR.mkdir(parents=True, exist_ok=True)

    print("=== Building template data ===")
    data = build_template_data(conn)
    print(f"  Shows in grid: {len(data['grid'])}")
    print(f"  Genres: {len(data['all_genres'])}")

    print("=== Rendering HTML ===")
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)))
    env.filters["format_number"] = lambda n: f"{n:,}"
    template = env.get_template("schedule.html.j2")
    html = template.render(**data)

    with open(output_path, "w") as f:
        f.write(html)

    print(f"  Written to {output_path} ({len(html):,} bytes)")
    conn.close()


if __name__ == "__main__":
    main()
