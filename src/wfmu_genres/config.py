import tomllib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DB_PATH = DATA_DIR / "wfmu.db"
DOCS_DIR = PROJECT_ROOT / "docs"
TEMPLATES_DIR = PROJECT_ROOT / "templates"

USER_CONFIG_PATH = Path.home() / ".config" / "wfmu-genres" / "config.toml"

BASE_URL = "https://wfmu.org"
USER_AGENT = "wfmu-genre-project/1.0 (personal project)"

CRAWL_DELAY = 2.0  # seconds between requests to WFMU
MUSICBRAINZ_DELAY = 1.0  # seconds between MusicBrainz requests (their policy)
MUSICBRAINZ_BASE = "https://musicbrainz.org/ws/2"
MUSICBRAINZ_MIN_SCORE = 80


def load_user_config() -> dict:
    if USER_CONFIG_PATH.exists():
        with open(USER_CONFIG_PATH, "rb") as f:
            return tomllib.load(f)
    return {}


def get_lastfm_api_key() -> str | None:
    cfg = load_user_config()
    return cfg.get("lastfm", {}).get("api_key")
