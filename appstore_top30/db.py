"""SQLite storage helpers."""

import sqlite3
from contextlib import closing
from datetime import date as date_type
from datetime import timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS apps (
    app_id INTEGER PRIMARY KEY,
    bundle_id TEXT,
    name TEXT NOT NULL,
    developer TEXT,
    icon_url TEXT,
    first_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    region TEXT NOT NULL,
    country TEXT NOT NULL,
    chart_type TEXT NOT NULL,
    genre_id TEXT NOT NULL,
    genre_name TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(date, region, country, chart_type, genre_id)
);

CREATE TABLE IF NOT EXISTS rankings (
    snapshot_id INTEGER NOT NULL,
    rank_no INTEGER NOT NULL,
    app_id INTEGER NOT NULL,
    name TEXT,
    developer TEXT,
    price_amount REAL,
    currency TEXT,
    rating REAL,
    rating_count INTEGER,
    PRIMARY KEY (snapshot_id, rank_no),
    FOREIGN KEY (snapshot_id) REFERENCES snapshots(id) ON DELETE CASCADE,
    FOREIGN KEY (app_id) REFERENCES apps(app_id)
);

CREATE INDEX IF NOT EXISTS idx_rankings_snapshot ON rankings(snapshot_id);
CREATE INDEX IF NOT EXISTS idx_rankings_app ON rankings(app_id);

CREATE TABLE IF NOT EXISTS play_apps (
    package_name TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    developer TEXT,
    icon_url TEXT,
    first_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS play_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    region TEXT NOT NULL,
    country TEXT NOT NULL,
    chart_type TEXT NOT NULL,
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(date, region, country, chart_type, category_id)
);

CREATE TABLE IF NOT EXISTS play_rankings (
    snapshot_id INTEGER NOT NULL,
    rank_no INTEGER NOT NULL,
    package_name TEXT NOT NULL,
    name TEXT,
    developer TEXT,
    price_amount REAL,
    currency TEXT,
    rating REAL,
    rating_count INTEGER,
    PRIMARY KEY (snapshot_id, rank_no),
    FOREIGN KEY (snapshot_id) REFERENCES play_snapshots(id) ON DELETE CASCADE,
    FOREIGN KEY (package_name) REFERENCES play_apps(package_name)
);

CREATE INDEX IF NOT EXISTS idx_play_rankings_snapshot ON play_rankings(snapshot_id);
CREATE INDEX IF NOT EXISTS idx_play_rankings_app ON play_rankings(package_name);
CREATE INDEX IF NOT EXISTS idx_snapshots_lookup ON snapshots(date, country, chart_type, genre_id);
CREATE INDEX IF NOT EXISTS idx_play_snapshots_lookup ON play_snapshots(date, country, chart_type, category_id);
CREATE INDEX IF NOT EXISTS idx_snapshots_date_country ON snapshots(date, country, chart_type);
CREATE INDEX IF NOT EXISTS idx_play_snapshots_date_country ON play_snapshots(date, country, chart_type);
CREATE INDEX IF NOT EXISTS idx_rankings_app_lookup ON rankings(app_id, snapshot_id);
CREATE INDEX IF NOT EXISTS idx_play_rankings_app_lookup ON play_rankings(package_name, snapshot_id);

CREATE TABLE IF NOT EXISTS app_metadata (
    app_id TEXT PRIMARY KEY,
    store TEXT NOT NULL,
    name TEXT,
    bundle_id TEXT,
    artist_id TEXT,
    artist_name TEXT,
    seller_name TEXT,
    seller_url TEXT,
    short_description TEXT,
    description TEXT,
    support_email TEXT,
    privacy_policy_url TEXT,
    rating_count INTEGER,
    histogram TEXT,
    installs TEXT,
    real_installs INTEGER,
    iap_range TEXT,
    ad_supported INTEGER,
    release_date TEXT,
    current_version_release_date TEXT,
    version TEXT,
    release_notes TEXT,
    content_advisory_rating TEXT,
    primary_genre TEXT,
    genres TEXT,
    genre_ids TEXT,
    source_country TEXT,
    snapshot_date TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_summaries (
    store TEXT NOT NULL,
    app_id TEXT NOT NULL,
    country TEXT NOT NULL,
    fetched_date TEXT NOT NULL,
    sample_count INTEGER NOT NULL,
    avg_rating REAL,
    star_counts TEXT,
    negative_count INTEGER NOT NULL,
    negative_ratio REAL,
    one_star_ratio REAL,
    positive_ratio REAL,
    latest_review_at TEXT,
    seen_review_ids TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (store, app_id, country)
);
"""

APP_METADATA_COLUMNS = (
    "app_id",
    "store",
    "name",
    "bundle_id",
    "artist_id",
    "artist_name",
    "seller_name",
    "seller_url",
    "short_description",
    "description",
    "support_email",
    "privacy_policy_url",
    "rating_count",
    "histogram",
    "installs",
    "real_installs",
    "iap_range",
    "ad_supported",
    "release_date",
    "current_version_release_date",
    "version",
    "release_notes",
    "content_advisory_rating",
    "primary_genre",
    "genres",
    "genre_ids",
    "source_country",
    "snapshot_date",
    "updated_at",
)

APP_METADATA_COLUMN_TYPES = {
    "rating_count": "INTEGER",
    "real_installs": "INTEGER",
    "ad_supported": "INTEGER",
}

_META_SCALAR_HEAL_FIELDS = (
    "name",
    "bundle_id",
    "artist_id",
    "artist_name",
    "seller_name",
    "seller_url",
    "short_description",
    "description",
    "support_email",
    "privacy_policy_url",
    "installs",
    "iap_range",
    "release_date",
    "current_version_release_date",
    "version",
    "release_notes",
    "content_advisory_rating",
    "primary_genre",
    "source_country",
)

_META_NULLABLE_INT_FIELDS = (
    "rating_count",
    "real_installs",
    "ad_supported",
)

_META_LIST_FIELDS = ("genres", "genre_ids", "histogram")


def _encode_meta_list(value) -> str:
    import json

    if value is None or value == "":
        return ""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ""
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return json.dumps([str(x) for x in parsed if x is not None and str(x) != ""], ensure_ascii=False, separators=(",", ":"))
        except json.JSONDecodeError:
            pass
        return json.dumps([text], ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, (list, tuple)):
        return json.dumps([str(x) for x in value if x is not None and str(x) != ""], ensure_ascii=False, separators=(",", ":"))
    return ""


def decode_meta_list(value) -> list[str]:
    import json

    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(x) for x in value if x is not None and str(x) != ""]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if x is not None and str(x) != ""]
        except json.JSONDecodeError:
            return [text]
    return []


def _encode_meta_int_list(value) -> str:
    import json

    ints = decode_meta_int_list(value)
    if not ints:
        return ""
    return json.dumps(ints, separators=(",", ":"))


def decode_meta_int_list(value) -> list[int]:
    import json

    if value is None or value == "":
        return []
    raw = value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[int] = []
    for item in raw:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            return []
    return out


def _to_optional_int(value) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_optional_bool(value) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        return None


def normalize_app_meta_record(meta: dict) -> dict:
    """Normalize an app metadata dict into canonical field names."""
    from datetime import datetime, timezone

    snapshot_date = str(meta.get("snapshot_date") or meta.get("date") or "")
    updated_at = str(meta.get("updated_at") or meta.get("fetched_at") or "")
    if not updated_at:
        updated_at = datetime.now(timezone.utc).isoformat()

    artist_id = meta.get("artist_id")
    if artist_id is None or artist_id == "":
        artist_id = meta.get("developer_id")
    artist_name = meta.get("artist_name")
    if artist_name is None or artist_name == "":
        artist_name = meta.get("developer")
    short_description = meta.get("short_description")
    if short_description is None or short_description == "":
        short_description = meta.get("summary")
    support_email = meta.get("support_email")
    if support_email is None or support_email == "":
        support_email = meta.get("developer_email")
    current_ver_date = meta.get("current_version_release_date")
    if current_ver_date is None or current_ver_date == "":
        current_ver_date = meta.get("updated") or meta.get("updated_at_store")
    content_rating = meta.get("content_advisory_rating")
    if content_rating is None or content_rating == "":
        content_rating = meta.get("content_rating")
    primary_genre = meta.get("primary_genre")
    if primary_genre is None or primary_genre == "":
        primary_genre = meta.get("primary_genre_name")

    return {
        "app_id": str(meta.get("app_id", "")),
        "store": str(meta.get("store") or "app_store"),
        "name": str(meta.get("name") or ""),
        "bundle_id": str(meta.get("bundle_id") or ""),
        "artist_id": str(artist_id or ""),
        "artist_name": str(artist_name or ""),
        "seller_name": str(meta.get("seller_name") or ""),
        "seller_url": str(meta.get("seller_url") or ""),
        "short_description": str(short_description or ""),
        "description": str(meta.get("description") or ""),
        "support_email": str(support_email or ""),
        "privacy_policy_url": str(meta.get("privacy_policy_url") or ""),
        "rating_count": _to_optional_int(meta.get("rating_count")),
        "histogram": decode_meta_int_list(meta.get("histogram")),
        "installs": str(meta.get("installs") or ""),
        "real_installs": _to_optional_int(meta.get("real_installs")),
        "iap_range": str(meta.get("iap_range") or ""),
        "ad_supported": _to_optional_bool(meta.get("ad_supported")),
        "release_date": str(meta.get("release_date") or ""),
        "current_version_release_date": str(current_ver_date or ""),
        "version": str(meta.get("version") or ""),
        "release_notes": str(meta.get("release_notes") or ""),
        "content_advisory_rating": str(content_rating or ""),
        "primary_genre": str(primary_genre or ""),
        "genres": decode_meta_list(meta.get("genres")),
        "genre_ids": decode_meta_list(meta.get("genre_ids")),
        "source_country": str(meta.get("source_country") or "").lower(),
        "snapshot_date": snapshot_date,
        "updated_at": updated_at,
    }


def meta_record_to_block(rec: dict) -> dict:
    """Convert a normalized app_metadata record into a JSONL partition block."""
    block = {
        "record_type": "app_meta",
        "store": rec["store"],
        "date": rec["snapshot_date"],
        "app_id": rec["app_id"],
        "source_country": rec["source_country"],
        "fetched_at": rec["updated_at"],
        "name": rec["name"],
        "bundle_id": rec["bundle_id"],
        "artist_id": rec["artist_id"],
        "artist_name": rec["artist_name"],
        "seller_name": rec["seller_name"],
        "seller_url": rec["seller_url"],
        "description": rec["description"],
        "release_date": rec["release_date"],
        "current_version_release_date": rec["current_version_release_date"],
        "version": rec["version"],
        "release_notes": rec["release_notes"],
        "content_advisory_rating": rec["content_advisory_rating"],
        "primary_genre_name": rec["primary_genre"],
        "genres": rec["genres"],
        "genre_ids": rec["genre_ids"],
    }
    if rec["store"] == "play" or rec.get("short_description"):
        block["short_description"] = rec["short_description"]
    if rec["store"] == "play" or rec.get("support_email"):
        block["support_email"] = rec["support_email"]
    if rec["store"] == "play" or rec.get("privacy_policy_url"):
        block["privacy_policy_url"] = rec["privacy_policy_url"]
    if rec["store"] == "play" or rec.get("rating_count") is not None:
        block["rating_count"] = rec["rating_count"]
    if rec["store"] == "play" or rec.get("histogram"):
        block["histogram"] = rec["histogram"]
    if rec["store"] == "play" or rec.get("installs"):
        block["installs"] = rec["installs"]
    if rec["store"] == "play" or rec.get("real_installs") is not None:
        block["real_installs"] = rec["real_installs"]
    if rec["store"] == "play" or rec.get("iap_range"):
        block["iap_range"] = rec["iap_range"]
    if rec["store"] == "play" or rec.get("ad_supported") is not None:
        block["ad_supported"] = rec["ad_supported"]
    return block


def _incoming_meta_wins(existing: dict, incoming: dict) -> bool:
    """Return True if incoming should own localized canonical fields over existing."""
    from . import config

    ex_date = existing.get("snapshot_date") or ""
    in_date = incoming.get("snapshot_date") or ""
    if in_date != ex_date:
        return in_date > ex_date

    ex_rank = config.meta_country_rank(existing.get("source_country"))
    in_rank = config.meta_country_rank(incoming.get("source_country"))
    if in_rank != ex_rank:
        return in_rank < ex_rank

    ex_has_desc = bool(existing.get("description"))
    in_has_desc = bool(incoming.get("description"))
    if in_has_desc != ex_has_desc:
        return in_has_desc

    return (incoming.get("updated_at") or "") >= (existing.get("updated_at") or "")


def merge_canonical_app_metadata(existing: dict | None, incoming: dict) -> dict:
    """Merge two app metadata records by snapshot date and storefront priority."""
    inc = normalize_app_meta_record(incoming)
    if existing is None:
        return inc
    cur = normalize_app_meta_record(existing)

    if _incoming_meta_wins(cur, inc):
        winner, loser = inc, cur
    else:
        winner, loser = cur, inc

    merged = dict(winner)
    for field in _META_SCALAR_HEAL_FIELDS:
        if not merged.get(field) and loser.get(field):
            merged[field] = loser[field]
    for field in _META_NULLABLE_INT_FIELDS:
        if merged.get(field) is None and loser.get(field) is not None:
            merged[field] = loser[field]
    for field in _META_LIST_FIELDS:
        if not merged.get(field) and loser.get(field):
            merged[field] = list(loser[field])
    if not merged.get("snapshot_date") and loser.get("snapshot_date"):
        merged["snapshot_date"] = loser["snapshot_date"]
    if not merged.get("updated_at") and loser.get("updated_at"):
        merged["updated_at"] = loser["updated_at"]
    return merged


def _meta_sql_params(rec: dict) -> tuple:
    ad_val = None if rec["ad_supported"] is None else (1 if rec["ad_supported"] else 0)
    return (
        rec["app_id"],
        rec["store"],
        rec["name"],
        rec["bundle_id"],
        rec["artist_id"],
        rec["artist_name"],
        rec["seller_name"],
        rec["seller_url"],
        rec["short_description"],
        rec["description"],
        rec["support_email"],
        rec["privacy_policy_url"],
        rec["rating_count"],
        _encode_meta_int_list(rec["histogram"]),
        rec["installs"],
        rec["real_installs"],
        rec["iap_range"],
        ad_val,
        rec["release_date"],
        rec["current_version_release_date"],
        rec["version"],
        rec["release_notes"],
        rec["content_advisory_rating"],
        rec["primary_genre"],
        _encode_meta_list(rec["genres"]),
        _encode_meta_list(rec["genre_ids"]),
        rec["source_country"],
        rec["snapshot_date"],
        rec["updated_at"],
    )


def save_app_metadata(conn: sqlite3.Connection, meta: dict) -> None:
    """Save or update empirical app metadata to local database without clobbering rich fields."""
    rec = normalize_app_meta_record(meta)
    conn.execute(
        """
        INSERT INTO app_metadata (
            app_id, store, name, bundle_id, artist_id, artist_name,
            seller_name, seller_url, short_description, description,
            support_email, privacy_policy_url, rating_count, histogram,
            installs, real_installs, iap_range, ad_supported,
            release_date, current_version_release_date, version, release_notes,
            content_advisory_rating, primary_genre, genres, genre_ids,
            source_country, snapshot_date, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(app_id) DO UPDATE SET
            store = COALESCE(NULLIF(excluded.store, ''), app_metadata.store),
            name = COALESCE(NULLIF(excluded.name, ''), app_metadata.name),
            bundle_id = COALESCE(NULLIF(excluded.bundle_id, ''), app_metadata.bundle_id),
            artist_id = COALESCE(NULLIF(excluded.artist_id, ''), app_metadata.artist_id),
            artist_name = COALESCE(NULLIF(excluded.artist_name, ''), app_metadata.artist_name),
            seller_name = COALESCE(NULLIF(excluded.seller_name, ''), app_metadata.seller_name),
            seller_url = COALESCE(NULLIF(excluded.seller_url, ''), app_metadata.seller_url),
            short_description = COALESCE(NULLIF(excluded.short_description, ''), app_metadata.short_description),
            description = COALESCE(NULLIF(excluded.description, ''), app_metadata.description),
            support_email = COALESCE(NULLIF(excluded.support_email, ''), app_metadata.support_email),
            privacy_policy_url = COALESCE(NULLIF(excluded.privacy_policy_url, ''), app_metadata.privacy_policy_url),
            rating_count = COALESCE(excluded.rating_count, app_metadata.rating_count),
            histogram = COALESCE(NULLIF(excluded.histogram, ''), app_metadata.histogram),
            installs = COALESCE(NULLIF(excluded.installs, ''), app_metadata.installs),
            real_installs = COALESCE(excluded.real_installs, app_metadata.real_installs),
            iap_range = COALESCE(NULLIF(excluded.iap_range, ''), app_metadata.iap_range),
            ad_supported = COALESCE(excluded.ad_supported, app_metadata.ad_supported),
            release_date = COALESCE(NULLIF(excluded.release_date, ''), app_metadata.release_date),
            current_version_release_date = COALESCE(NULLIF(excluded.current_version_release_date, ''), app_metadata.current_version_release_date),
            version = COALESCE(NULLIF(excluded.version, ''), app_metadata.version),
            release_notes = COALESCE(NULLIF(excluded.release_notes, ''), app_metadata.release_notes),
            content_advisory_rating = COALESCE(NULLIF(excluded.content_advisory_rating, ''), app_metadata.content_advisory_rating),
            primary_genre = COALESCE(NULLIF(excluded.primary_genre, ''), app_metadata.primary_genre),
            genres = COALESCE(NULLIF(excluded.genres, ''), app_metadata.genres),
            genre_ids = COALESCE(NULLIF(excluded.genre_ids, ''), app_metadata.genre_ids),
            source_country = COALESCE(NULLIF(excluded.source_country, ''), app_metadata.source_country),
            snapshot_date = COALESCE(NULLIF(excluded.snapshot_date, ''), app_metadata.snapshot_date),
            updated_at = COALESCE(NULLIF(excluded.updated_at, ''), app_metadata.updated_at)
        """,
        _meta_sql_params(rec),
    )


def upsert_canonical_app_metadata(conn: sqlite3.Connection, meta: dict) -> None:
    """Persist app metadata using canonical storefront priority and field self-healing."""
    existing = get_app_metadata(conn, str(meta.get("app_id", "")))
    merged = merge_canonical_app_metadata(existing, meta)
    conn.execute(
        """
        INSERT INTO app_metadata (
            app_id, store, name, bundle_id, artist_id, artist_name,
            seller_name, seller_url, short_description, description,
            support_email, privacy_policy_url, rating_count, histogram,
            installs, real_installs, iap_range, ad_supported,
            release_date, current_version_release_date, version, release_notes,
            content_advisory_rating, primary_genre, genres, genre_ids,
            source_country, snapshot_date, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(app_id) DO UPDATE SET
            store = excluded.store,
            name = excluded.name,
            bundle_id = excluded.bundle_id,
            artist_id = excluded.artist_id,
            artist_name = excluded.artist_name,
            seller_name = excluded.seller_name,
            seller_url = excluded.seller_url,
            short_description = excluded.short_description,
            description = excluded.description,
            support_email = excluded.support_email,
            privacy_policy_url = excluded.privacy_policy_url,
            rating_count = excluded.rating_count,
            histogram = excluded.histogram,
            installs = excluded.installs,
            real_installs = excluded.real_installs,
            iap_range = excluded.iap_range,
            ad_supported = excluded.ad_supported,
            release_date = excluded.release_date,
            current_version_release_date = excluded.current_version_release_date,
            version = excluded.version,
            release_notes = excluded.release_notes,
            content_advisory_rating = excluded.content_advisory_rating,
            primary_genre = excluded.primary_genre,
            genres = excluded.genres,
            genre_ids = excluded.genre_ids,
            source_country = excluded.source_country,
            snapshot_date = excluded.snapshot_date,
            updated_at = excluded.updated_at
        """,
        _meta_sql_params(merged),
    )


def get_app_metadata(conn: sqlite3.Connection, app_id: str) -> dict | None:
    """Retrieve app metadata from local database."""
    row = conn.execute(
        "SELECT * FROM app_metadata WHERE app_id = ?", (str(app_id),)
    ).fetchone()
    if row:
        data = dict(row)
        data["genres"] = decode_meta_list(data.get("genres"))
        data["genre_ids"] = decode_meta_list(data.get("genre_ids"))
        data["histogram"] = decode_meta_int_list(data.get("histogram"))
        data["ad_supported"] = _to_optional_bool(data.get("ad_supported"))
        return data
    return None


def _migrate_app_metadata(conn: sqlite3.Connection) -> None:
    existing_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(app_metadata)").fetchall()
    }
    if not existing_cols:
        return
    for col in APP_METADATA_COLUMNS:
        if col not in existing_cols:
            col_type = APP_METADATA_COLUMN_TYPES.get(col, "TEXT")
            conn.execute(f"ALTER TABLE app_metadata ADD COLUMN {col} {col_type}")


def upsert_review_summary(conn: sqlite3.Connection, summary: dict) -> None:
    """Insert or update a per-(store, app_id, country) review summary record."""
    conn.execute(
        """
        INSERT INTO review_summaries (
            store, app_id, country, fetched_date, sample_count, avg_rating,
            star_counts, negative_count, negative_ratio, one_star_ratio,
            positive_ratio, latest_review_at, seen_review_ids, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(store, app_id, country) DO UPDATE SET
            fetched_date = excluded.fetched_date,
            sample_count = excluded.sample_count,
            avg_rating = excluded.avg_rating,
            star_counts = excluded.star_counts,
            negative_count = excluded.negative_count,
            negative_ratio = excluded.negative_ratio,
            one_star_ratio = excluded.one_star_ratio,
            positive_ratio = excluded.positive_ratio,
            latest_review_at = excluded.latest_review_at,
            seen_review_ids = excluded.seen_review_ids,
            updated_at = excluded.updated_at
        """,
        (
            str(summary["store"]),
            str(summary["app_id"]),
            str(summary["country"]).lower(),
            str(summary["fetched_date"]),
            int(summary["sample_count"]),
            summary.get("avg_rating"),
            _encode_meta_int_list(summary.get("star_counts")),
            int(summary.get("negative_count", 0)),
            summary.get("negative_ratio"),
            summary.get("one_star_ratio"),
            summary.get("positive_ratio"),
            str(summary.get("latest_review_at") or ""),
            _encode_meta_list(summary.get("seen_review_ids")),
            str(summary.get("updated_at") or ""),
        ),
    )


def get_review_summaries(conn: sqlite3.Connection, store: str) -> dict[tuple[str, str], dict]:
    """Return {(app_id, country): summary_dict} for a store."""
    try:
        rows = conn.execute(
            """
            SELECT store, app_id, country, fetched_date, sample_count, avg_rating,
                   star_counts, negative_count, negative_ratio, one_star_ratio,
                   positive_ratio, latest_review_at, seen_review_ids, updated_at
            FROM review_summaries
            WHERE store = ?
            """,
            (store,),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}

    out: dict[tuple[str, str], dict] = {}
    for row in rows:
        item = {
            "store": str(row[0]),
            "app_id": str(row[1]),
            "country": str(row[2]).lower(),
            "fetched_date": str(row[3] or ""),
            "sample_count": int(row[4] or 0),
            "avg_rating": float(row[5]) if row[5] is not None else None,
            "star_counts": decode_meta_int_list(row[6]),
            "negative_count": int(row[7] or 0),
            "negative_ratio": float(row[8]) if row[8] is not None else None,
            "one_star_ratio": float(row[9]) if row[9] is not None else None,
            "positive_ratio": float(row[10]) if row[10] is not None else None,
            "latest_review_at": str(row[11] or ""),
            "seen_review_ids": decode_meta_list(row[12]),
            "updated_at": str(row[13] or ""),
        }
        out[(item["app_id"], item["country"])] = item
    return out


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(db_path)) as conn:
        conn.executescript(SCHEMA)
        _migrate_app_metadata(conn)
        conn.commit()


def count_snapshots(
    conn: sqlite3.Connection,
    date: str,
    countries: list[str],
    charts: list[str],
) -> int:
    """Count existing snapshots for a date, countries, and chart types."""
    if not countries or not charts:
        return 0
    placeholders_countries = ",".join("?" for _ in countries)
    placeholders_charts = ",".join("?" for _ in charts)
    row = conn.execute(
        f"""
        SELECT COUNT(*) AS cnt FROM snapshots
        WHERE date = ? AND country IN ({placeholders_countries}) AND chart_type IN ({placeholders_charts})
        """,
        (date, *countries, *charts),
    ).fetchone()
    return int(row["cnt"]) if row else 0


def count_covered_country_charts(
    conn: sqlite3.Connection,
    date: str,
    countries: list[str],
    charts: list[str],
    store: str = "app_store",
) -> int:
    """Count distinct (country, chart) pairs that already have a snapshot."""
    if not countries or not charts:
        return 0
    table = "snapshots" if store == "app_store" else "play_snapshots"
    placeholders_countries = ",".join("?" for _ in countries)
    placeholders_charts = ",".join("?" for _ in charts)
    row = conn.execute(
        f"""
        SELECT COUNT(*) AS cnt FROM (
            SELECT DISTINCT country, chart_type FROM {table}
            WHERE date = ? AND country IN ({placeholders_countries})
              AND chart_type IN ({placeholders_charts})
        )
        """,
        (date, *countries, *charts),
    ).fetchone()
    return int(row["cnt"]) if row else 0


def count_play_snapshots(
    conn: sqlite3.Connection,
    date: str,
    countries: list[str],
    charts: list[str],
) -> int:
    """Count existing Google Play snapshots for a date, countries, and chart types."""
    if not countries or not charts:
        return 0
    placeholders_countries = ",".join("?" for _ in countries)
    placeholders_charts = ",".join("?" for _ in charts)
    row = conn.execute(
        f"""
        SELECT COUNT(*) AS cnt FROM play_snapshots
        WHERE date = ? AND country IN ({placeholders_countries}) AND chart_type IN ({placeholders_charts})
        """,
        (date, *countries, *charts),
    ).fetchone()
    return int(row["cnt"]) if row else 0


def clear_snapshots(
    conn: sqlite3.Connection,
    date: str,
    countries: list[str],
    charts: list[str],
) -> None:
    """Remove snapshots for a date before a fresh fetch to avoid stale data."""
    if not countries or not charts:
        return
    placeholders_countries = ",".join("?" for _ in countries)
    placeholders_charts = ",".join("?" for _ in charts)
    with conn:
        conn.execute(
            f"""
            DELETE FROM snapshots
            WHERE date = ? AND country IN ({placeholders_countries}) AND chart_type IN ({placeholders_charts})
            """,
            (date, *countries, *charts),
        )


def replace_snapshot(
    conn: sqlite3.Connection,
    date: str,
    region: str,
    country: str,
    chart_type: str,
    genre_id: str,
    genre_name: str,
    rows: list[dict],
    fetched_at: str,
) -> None:
    """Replace one chart/genre snapshot for a date in a single transaction."""
    with conn:
        for row in rows:
            conn.execute(
                """
                INSERT INTO apps (app_id, bundle_id, name, developer, icon_url, first_seen)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(app_id) DO UPDATE SET
                    bundle_id = COALESCE(NULLIF(excluded.bundle_id, ''), apps.bundle_id),
                    name = COALESCE(NULLIF(excluded.name, ''), apps.name),
                    developer = COALESCE(NULLIF(excluded.developer, ''), apps.developer),
                    icon_url = COALESCE(NULLIF(excluded.icon_url, ''), apps.icon_url)
                """,
                (
                    row["app_id"],
                    row.get("bundle_id"),
                    row.get("name"),
                    row.get("developer"),
                    row.get("icon_url"),
                    date,
                ),
            )

        conn.execute(
            """
            INSERT INTO snapshots (date, region, country, chart_type, genre_id, genre_name, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, region, country, chart_type, genre_id)
            DO UPDATE SET genre_name = excluded.genre_name, fetched_at = excluded.fetched_at
            """,
            (date, region, country, chart_type, genre_id, genre_name, fetched_at),
        )
        snapshot_id = conn.execute(
            """
            SELECT id FROM snapshots
            WHERE date = ? AND region = ? AND country = ? AND chart_type = ? AND genre_id = ?
            """,
            (date, region, country, chart_type, genre_id),
        ).fetchone()["id"]

        conn.execute("DELETE FROM rankings WHERE snapshot_id = ?", (snapshot_id,))
        conn.executemany(
            """
            INSERT INTO rankings
                (snapshot_id, rank_no, app_id, name, developer, price_amount, currency, rating, rating_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    snapshot_id,
                    row["rank"],
                    row["app_id"],
                    row.get("name"),
                    row.get("developer"),
                    row.get("price_amount"),
                    row.get("currency"),
                    row.get("rating"),
                    row.get("rating_count"),
                )
                for row in rows
            ],
        )


def clear_play_snapshots(
    conn: sqlite3.Connection,
    date: str,
    countries: list[str],
    charts: list[str],
) -> None:
    """Remove Google Play snapshots for a date before a fresh fetch."""
    if not countries or not charts:
        return
    placeholders_countries = ",".join("?" for _ in countries)
    placeholders_charts = ",".join("?" for _ in charts)
    with conn:
        conn.execute(
            f"""
            DELETE FROM play_snapshots
            WHERE date = ? AND country IN ({placeholders_countries}) AND chart_type IN ({placeholders_charts})
            """,
            (date, *countries, *charts),
        )


def replace_play_snapshot(
    conn: sqlite3.Connection,
    date: str,
    region: str,
    country: str,
    chart_type: str,
    category_id: str,
    category_name: str,
    rows: list[dict],
    fetched_at: str,
) -> None:
    """Replace one Google Play chart/category snapshot in a single transaction."""
    with conn:
        for row in rows:
            conn.execute(
                """
                INSERT INTO play_apps (package_name, name, developer, icon_url, first_seen)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(package_name) DO UPDATE SET
                    name = COALESCE(NULLIF(excluded.name, ''), play_apps.name),
                    developer = COALESCE(NULLIF(excluded.developer, ''), play_apps.developer),
                    icon_url = COALESCE(NULLIF(excluded.icon_url, ''), play_apps.icon_url)
                """,
                (
                    row["app_id"],
                    row.get("name"),
                    row.get("developer"),
                    row.get("icon_url"),
                    date,
                ),
            )

        conn.execute(
            """
            INSERT INTO play_snapshots (date, region, country, chart_type, category_id, category_name, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, region, country, chart_type, category_id)
            DO UPDATE SET category_name = excluded.category_name, fetched_at = excluded.fetched_at
            """,
            (date, region, country, chart_type, category_id, category_name, fetched_at),
        )
        snapshot_id = conn.execute(
            """
            SELECT id FROM play_snapshots
            WHERE date = ? AND region = ? AND country = ? AND chart_type = ? AND category_id = ?
            """,
            (date, region, country, chart_type, category_id),
        ).fetchone()["id"]

        conn.execute("DELETE FROM play_rankings WHERE snapshot_id = ?", (snapshot_id,))
        conn.executemany(
            """
            INSERT INTO play_rankings
                (snapshot_id, rank_no, package_name, name, developer, price_amount, currency, rating, rating_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    snapshot_id,
                    row["rank"],
                    row["app_id"],
                    row.get("name"),
                    row.get("developer"),
                    row.get("price_amount"),
                    row.get("currency"),
                    row.get("rating"),
                    row.get("rating_count"),
                )
                for row in rows
            ],
        )


def list_dates(conn: sqlite3.Connection, store: str = "app_store") -> list[str]:
    table = "snapshots" if store == "app_store" else "play_snapshots"
    rows = conn.execute(f"SELECT DISTINCT date FROM {table} ORDER BY date").fetchall()
    return [row["date"] for row in rows]


def get_latest_date(conn: sqlite3.Connection, store: str = "app_store") -> str | None:
    table = "snapshots" if store == "app_store" else "play_snapshots"
    row = conn.execute(f"SELECT MAX(date) AS d FROM {table}").fetchone()
    return row["d"] if row and row["d"] else None


def get_previous_date(
    conn: sqlite3.Connection,
    date: str,
    store: str = "app_store",
    country: str | None = None,
    chart_type: str | None = None,
    genre_id: str | None = None,
) -> str | None:
    table = "snapshots" if store == "app_store" else "play_snapshots"
    if country is None and chart_type is None and genre_id is None:
        row = conn.execute(
            f"SELECT MAX(date) AS d FROM {table} WHERE date < ?", (date,)
        ).fetchone()
        return row["d"] if row and row["d"] else None

    prev_cal = (date_type.fromisoformat(date) - timedelta(days=1)).isoformat()
    genre_col = "genre_id" if store == "app_store" else "category_id"
    clauses = ["date = ?"]
    params: list[str] = [prev_cal]
    if country is not None:
        clauses.append("country = ?")
        params.append(country)
    if chart_type is not None:
        clauses.append("chart_type = ?")
        params.append(chart_type)
    if genre_id is not None:
        clauses.append(f"{genre_col} = ?")
        params.append(str(genre_id))
    where_sql = " AND ".join(clauses)
    row = conn.execute(
        f"SELECT 1 FROM {table} WHERE {where_sql} LIMIT 1",
        params,
    ).fetchone()
    return prev_cal if row else None


def snapshot_counts(conn: sqlite3.Connection, date: str, store: str = "app_store") -> dict:
    if store == "app_store":
        snapshot_table, ranking_table, snapshot_col = "snapshots", "rankings", "snapshot_id"
    else:
        snapshot_table, ranking_table, snapshot_col = "play_snapshots", "play_rankings", "snapshot_id"
    snapshot_count = conn.execute(
        f"SELECT COUNT(*) AS n FROM {snapshot_table} WHERE date = ?", (date,)
    ).fetchone()["n"]
    entry_count = conn.execute(
        f"""
        SELECT COUNT(*) AS n
        FROM {ranking_table} r JOIN {snapshot_table} s ON s.id = r.{snapshot_col}
        WHERE s.date = ?
        """,
        (date,),
    ).fetchone()["n"]
    country_count = conn.execute(
        f"SELECT COUNT(DISTINCT country) AS n FROM {snapshot_table} WHERE date = ?", (date,)
    ).fetchone()["n"]
    return {
        "snapshots": snapshot_count,
        "entries": entry_count,
        "countries": country_count,
    }
