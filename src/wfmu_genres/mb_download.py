"""Download and extract MusicBrainz JSON dumps."""

from __future__ import annotations

import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

import requests
import tyro

from wfmu_genres.config import DATA_DIR

MB_JSON_BASE = "http://ftp.musicbrainz.org/pub/musicbrainz/data/json-dumps"
DEFAULT_ENTITIES = ["artist", "release-group"]


def get_latest_dump_date() -> str:
    resp = requests.get(f"{MB_JSON_BASE}/LATEST", timeout=10)
    resp.raise_for_status()
    return resp.text.strip()


def download_dump(entity: str, dump_date: str, dest_dir: Path) -> Path:
    """Download a MusicBrainz JSON dump tar.xz. Returns path to file."""
    dest = dest_dir / f"{entity}.tar.xz"
    if dest.exists():
        print(f"  {dest.name} already exists, skipping")
        return dest
    url = f"{MB_JSON_BASE}/{dump_date}/{entity}.tar.xz"
    print(f"  Downloading {url}...")
    subprocess.run(["curl", "-L", "-o", str(dest), "--progress-bar", url], check=True)
    print(f"  Saved to {dest} ({dest.stat().st_size / 1e9:.2f} GB)")
    return dest


def extract_jsonl(tar_path: Path, entity: str, dest_dir: Path) -> Path:
    """Extract the JSONL file from a MusicBrainz tar.xz dump."""
    jsonl_path = dest_dir / f"{entity}.jsonl"
    if jsonl_path.exists():
        print(f"  {jsonl_path.name} already exists, skipping")
        return jsonl_path
    print(f"  Extracting {entity} from {tar_path.name}...")
    with tarfile.open(tar_path, "r:xz") as tar:
        member = tar.getmember(f"mbdump/{entity}")
        f = tar.extractfile(member)
        if f is None:
            raise RuntimeError(f"Could not extract mbdump/{entity}")
        with open(jsonl_path, "wb") as out:
            while chunk := f.read(1024 * 1024):
                out.write(chunk)
    print(f"  Extracted {jsonl_path.name} ({jsonl_path.stat().st_size / 1e6:.0f} MB)")
    return jsonl_path


@dataclass
class Args:
    """Download and extract MusicBrainz JSON dumps to data/musicbrainz/."""

    entities: list[str] = field(default_factory=lambda: DEFAULT_ENTITIES)
    """Entities to download (default: artist release-group)."""
    dump_date: str = ""
    """Dump date e.g. '20260225-001001'. Auto-detected if empty."""
    no_extract: bool = False
    """Download only, skip extraction."""


def main() -> None:
    args = tyro.cli(Args)

    mb_dir = DATA_DIR / "musicbrainz"
    mb_dir.mkdir(parents=True, exist_ok=True)

    if args.dump_date:
        dump_date = args.dump_date
    else:
        print("Checking latest MusicBrainz dump...")
        dump_date = get_latest_dump_date()
    print(f"Using dump: {dump_date}\n")

    for entity in args.entities:
        print(f"=== {entity} ===")
        tar_path = download_dump(entity, dump_date, mb_dir)
        if not args.no_extract:
            extract_jsonl(tar_path, entity, mb_dir)
        print()

    print("Done. Run wfmu-mb-import to load genres into the database.")


if __name__ == "__main__":
    main()
