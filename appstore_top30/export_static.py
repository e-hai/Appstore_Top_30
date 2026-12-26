"""Static Site & JSON API Generator for GitHub Pages (github.io)."""

import json
import logging
import os
import re
import shutil
import sqlite3
import urllib.parse
from datetime import date as _date
from datetime import timedelta
from pathlib import Path

from . import analyze, category_intel, config, db

LOGGER = logging.getLogger(__name__)

# Matching: {store}_{country}_{chart}[_{genre}]_{date}.json
RANK_FILE_RE = re.compile(
    r"^(?P<store>app_store|play)_(?P<country>[a-z]{2})_"
    r"(?P<chart>free|paid|grossing)(?:_(?P<genre>[A-Za-z0-9]+))?_"
    r"(?P<date>\d{4}-\d{2}-\d{2})\.json$"
)

# Matching: {store}_{date}.json  (per-day market summary)
SUMMARY_FILE_RE = re.compile(
    r"^(?P<store>app_store|play)_(?P<date>\d{4}-\d{2}-\d{2})\.json$"
)

# How many observed days feed avg_rank / std_dev / sharpe_ratio.
QUANT_WINDOW = 30

# How many points each /api/trend file keeps per app. Trend files are cumulative;
# without a cap they grow forever and eventually dominate the repo size.
TREND_POINTS = 90
TREND_MAX_APPS = 100
TREND_STALE_DAYS = 30


def cap_trend_points(trends: dict[str, list[dict]], limit: int = TREND_POINTS) -> dict[str, list[dict]]:
    """Keep only the most recent ``limit`` observations per app."""
    if limit <= 0:
        return trends
    for aid in list(trends.keys()):
        pts = sorted(trends[aid], key=lambda p: p.get("date", ""))[-limit:]
        if pts:
            trends[aid] = pts
        else:
            trends.pop(aid, None)
    return trends


def prune_trend_entries(
    trends: dict[str, list[dict]],
    latest_date: str | None = None,
    stale_days: int = TREND_STALE_DAYS,
    max_apps: int = TREND_MAX_APPS,
    active_ids: list[str] | None = None,
) -> dict[str, list[dict]]:
    """Strip unused fields, drop stale apps, and cap total apps per trend file."""
    cutoff = None
    if latest_date and stale_days > 0:
        cutoff = (_date.fromisoformat(latest_date) - timedelta(days=stale_days)).isoformat()

    cleaned: dict[str, list[dict]] = {}
    for aid, pts in trends.items():
        if not pts:
            continue
        stripped = [
            {k: v for k, v in p.items() if k != "genres"}
            for p in pts
            if isinstance(p, dict) and p.get("date")
        ]
        if not stripped:
            continue
        if cutoff and max(p["date"] for p in stripped) < cutoff:
            continue
        cleaned[str(aid)] = stripped

    if max_apps > 0 and len(cleaned) > max_apps:
        ordered_keys: list[str] = []
        chosen: set[str] = set()
        if active_ids:
            for aid in active_ids:
                key = str(aid)
                if key in cleaned and key not in chosen:
                    ordered_keys.append(key)
                    chosen.add(key)
                    if len(ordered_keys) >= max_apps:
                        break
        if len(ordered_keys) < max_apps:
            remaining = [
                (key, pts)
                for key, pts in cleaned.items()
                if key not in chosen
            ]
            # Sort by newest point date desc, point count desc, app_id asc
            remaining.sort(
                key=lambda item: (
                    -int(max(p["date"] for p in item[1]).replace("-", "")),
                    -len(item[1]),
                    item[0],
                )
            )
            for key, _pts in remaining[: max_apps - len(ordered_keys)]:
                ordered_keys.append(key)
        pruned = {key: cleaned[key] for key in ordered_keys}
    else:
        pruned = cleaned

    trends.clear()
    trends.update(pruned)
    return trends


def prune_old_exports(api_dir: Path, keep_days: int) -> int:
    """Delete ranking/summary JSON files older than the keep window.

    The full history stays in the SQLite database (backed up to Drive) and in the
    monthly archive releases; the Pages site only serves a rolling window so the
    repository never approaches the 1 GB Pages limit.
    """
    if keep_days <= 0:
        return 0
    rankings_dir = api_dir / "rankings"
    summary_dir = api_dir / "summary"
    dates: set[str] = set()
    if rankings_dir.is_dir():
        for p in rankings_dir.iterdir():
            m = RANK_FILE_RE.search(p.name)
            if m:
                dates.add(m.group("date"))
    if not dates:
        return 0
    cutoff = (_date.fromisoformat(max(dates)) - timedelta(days=keep_days - 1)).isoformat()
    removed = 0
    for folder, pattern in ((rankings_dir, RANK_FILE_RE), (summary_dir, SUMMARY_FILE_RE)):
        if not folder.is_dir():
            continue
        for p in folder.iterdir():
            m = pattern.search(p.name)
            if m and p.is_file() and m.group("date") < cutoff:
                p.unlink()
                removed += 1
    if removed:
        LOGGER.info("Pruned %d exported files older than %s", removed, cutoff)
    return removed


def build_export_index(rankings_dir: Path) -> dict[str, dict[str, list[Path]]]:
    """Index already-exported ranking files by store and date.

    The published JSON files are the canonical state of what the site showed on
    a given day, so the day-over-day comparison must be able to read them even
    when the local database has no earlier snapshot (CI always starts empty).
    """
    index: dict[str, dict[str, list[Path]]] = {"app_store": {}, "play": {}}
    if not rankings_dir.is_dir():
        return index
    for path in rankings_dir.glob("*.json"):
        match = RANK_FILE_RE.match(path.name)
        if not match:
            continue
        index.setdefault(match.group("store"), {}).setdefault(
            match.group("date"), []
        ).append(path)
    return index


def find_previous_export_date(
    index: dict[str, dict[str, list[Path]]], store: str, date: str
) -> str | None:
    """Return the newest exported date strictly before `date`."""
    earlier = [d for d in index.get(store, {}) if d < date]
    return max(earlier) if earlier else None


def load_exported_day(
    index: dict[str, dict[str, list[Path]]], store: str, date: str
) -> dict[tuple[str, str, str], list[dict]]:
    """Rebuild the same (country, chart, genre) -> rows map from published JSON."""
    grouped: dict[tuple[str, str, str], list[dict]] = {}
    default_genre = "all" if store == "play" else "36"
    for path in sorted(index.get(store, {}).get(date, [])):
        match = RANK_FILE_RE.match(path.name)
        if not match:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning("could not read published snapshot %s: %s", path, exc)
            continue
        rows = []
        for row in payload.get("rows", []):
            if row.get("curr_rank") is None:
                continue
            rows.append(
                {
                    "rank_no": row["curr_rank"],
                    "app_id": str(row.get("app_id")),
                    "name": row.get("name"),
                    "developer": row.get("developer"),
                    "icon_url": row.get("icon_url"),
                    "genre_id": str(row.get("genre_id")),
                    "genre_name": row.get("genre_name"),
                    "price_amount": row.get("price_amount"),
                    "currency": row.get("price_currency"),
                    "rating": row.get("rating"),
                    "rating_count": row.get("rating_count"),
                }
            )
        if not rows:
            continue
        genre_key = match.group("genre")
        if genre_key is None:
            grouped[(match.group("country"), match.group("chart"), "_overall")] = rows
            if str(rows[0].get("genre_id")) == default_genre:
                grouped[(match.group("country"), match.group("chart"), default_genre)] = rows
        else:
            grouped[(match.group("country"), match.group("chart"), genre_key)] = rows
    return grouped


def load_dated_rank_series(
    conn: sqlite3.Connection,
    store: str,
    country: str,
    chart_type: str,
    genre_id: str,
    until_date: str,
) -> dict[str, list[tuple[str, int]]]:
    """Return real (date, rank) history per app up to ``until_date``."""
    if store == "play":
        sql = """
            SELECT r.package_name AS app_id, s.date AS date, r.rank_no AS rank_no
            FROM play_rankings r
            JOIN play_snapshots s ON s.id = r.snapshot_id
            WHERE s.country = ? AND s.chart_type = ? AND s.category_id = ? AND s.date <= ?
            ORDER BY s.date
        """
    else:
        sql = """
            SELECT r.app_id AS app_id, s.date AS date, r.rank_no AS rank_no
            FROM rankings r
            JOIN snapshots s ON s.id = r.snapshot_id
            WHERE s.country = ? AND s.chart_type = ? AND s.genre_id = ? AND s.date <= ?
            ORDER BY s.date
        """
    series: dict[str, list[tuple[str, int]]] = {}
    try:
        rows = conn.execute(sql, (country, chart_type, genre_id, until_date)).fetchall()
    except sqlite3.Error as exc:
        LOGGER.warning("rank series query failed (%s/%s/%s): %s", country, chart_type, genre_id, exc)
        return series
    for row in rows:
        series.setdefault(str(row["app_id"]), []).append((str(row["date"]), int(row["rank_no"])))
    return series


def slice_rank_series(
    dated_series: dict[str, list[tuple[str, int]]],
    until_date: str,
    window: int = QUANT_WINDOW,
) -> dict[str, list[int]]:
    """Slice a dated rank series up to ``until_date``, keeping newest ``window`` points."""
    sliced: dict[str, list[int]] = {}
    for app_id, points in dated_series.items():
        ranks = [rank for d, rank in points if d <= until_date][-window:]
        if ranks:
            sliced[app_id] = ranks
    return sliced


def load_rank_series(
    conn: sqlite3.Connection,
    store: str,
    country: str,
    chart_type: str,
    genre_id: str,
    until_date: str,
    window: int = 30,
) -> dict[str, list[int]]:
    """Return real rank history per app for one chart, newest `window` points."""
    dated = load_dated_rank_series(conn, store, country, chart_type, genre_id, until_date)
    return slice_rank_series(dated, until_date, window=window)


def attach_quant_factors(
    items: list[dict], series: dict[str, list[int]], window: int
) -> None:
    """Fill rank statistics from the real series; leave None when unknown.

    Nothing is estimated: an app needs at least two observed days before any
    statistic is published.
    """
    for item in items:
        ranks = series.get(str(item.get("app_id")))
        if not ranks or len(ranks) < 2:
            item["avg_rank"] = None
            item["std_dev"] = None
            item["sharpe_ratio"] = None
            item["quant_window_days"] = len(ranks) if ranks else 0
            continue
        n = len(ranks)
        avg_rank = sum(ranks) / n
        std_dev = (sum((r - avg_rank) ** 2 for r in ranks) / (n - 1)) ** 0.5
        # Rank score: #1 -> TOP_N, last place -> 1. Morning-to-volatility ratio.
        scores = [(config.TOP_N + 1) - r for r in ranks]
        score_avg = sum(scores) / n
        score_std = (sum((s - score_avg) ** 2 for s in scores) / (n - 1)) ** 0.5
        item["avg_rank"] = round(avg_rank, 2)
        item["std_dev"] = round(std_dev, 2)
        item["sharpe_ratio"] = round(score_avg / score_std, 2) if score_std > 0 else None
        item["quant_window_days"] = n
        if item.get("status") != "new" and std_dev <= 0.8 and avg_rank <= 10:
            item["quant_rating"] = "👑 稳健王者"
            item["quant_rating_code"] = "titan"


def build_quant_summary(items: list[dict], attribution: dict) -> dict:
    """Volatility is the mean of the real per-app standard deviations."""
    stds = [i["std_dev"] for i in items if i.get("std_dev") is not None]
    return {
        "avg_volatility": round(sum(stds) / len(stds), 2) if stds else None,
        "volatility_sample": len(stds),
        "spiking_count": len(attribution.get("rising_apps", [])),
        "stable_count": len(attribution.get("stable_apps", [])),
        "new_count": len(attribution.get("new_apps", [])),
    }


def generate_dates_json(
    conn: sqlite3.Connection,
    existing_dates_path: Path | None = None,
    summary_dir: Path | None = None,
    keep_since: str | None = None,
) -> dict:
    grouped: dict[str, dict] = {}

    # 1. Load from existing dates.json if present
    if existing_dates_path and existing_dates_path.is_file():
        try:
            old_data = json.loads(existing_dates_path.read_text(encoding="utf-8"))
            for item in old_data.get("dates", []):
                if isinstance(item, dict) and "date" in item:
                    grouped[item["date"]] = item
        except Exception as exc:
            LOGGER.warning("Could not read existing dates.json: %s", exc)

    # 2. Discover dates from existing summary JSON files if available
    if summary_dir and summary_dir.is_dir():
        for f in summary_dir.glob("*.json"):
            parts = f.stem.split("_")
            if len(parts) >= 2 and parts[-1].count("-") == 2:
                d = parts[-1]
                store = "_".join(parts[:-1])
                item = grouped.setdefault(
                    d,
                    {"date": d, "stores": {}, "countries": 0, "snapshots": 0, "entries": 0},
                )
                if store not in item["stores"]:
                    item["stores"][store] = {"countries": 0, "snapshots": 0, "entries": 0}

    # 3. Query current database connection
    rows = conn.execute(
        """
        SELECT date, store,
               COUNT(DISTINCT country) AS countries,
               COUNT(*) AS snapshots,
               COALESCE(SUM(entries), 0) AS entries
        FROM (
            SELECT s.date AS date, 'app_store' AS store, s.country AS country, s.id AS id,
                   (SELECT COUNT(*) FROM rankings r WHERE r.snapshot_id = s.id) AS entries
            FROM snapshots s
            UNION ALL
            SELECT s.date AS date, 'play' AS store, s.country AS country, s.id AS id,
                   (SELECT COUNT(*) FROM play_rankings r WHERE r.snapshot_id = s.id) AS entries
            FROM play_snapshots s
        )
        GROUP BY date, store
        ORDER BY date
        """
    ).fetchall()

    for row in rows:
        d = row["date"]
        item = grouped.setdefault(
            d,
            {"date": d, "stores": {}, "countries": 0, "snapshots": 0, "entries": 0},
        )
        existing_store = item["stores"].get(row["store"]) or {}
        existing_snaps = int(existing_store.get("snapshots") or 0)
        existing_entries = int(existing_store.get("entries") or 0)
        existing_countries = int(existing_store.get("countries") or 0)
        if int(row["snapshots"]) >= existing_snaps and int(row["entries"]) >= existing_entries:
            item["stores"][row["store"]] = {
                "countries": max(int(row["countries"]), existing_countries),
                "snapshots": int(row["snapshots"]),
                "entries": int(row["entries"]),
            }
        item["countries"] = max(
            [int(item.get("countries") or 0)]
            + [int(s.get("countries") or 0) for s in item["stores"].values()]
        )
        item["snapshots"] = sum(int(s.get("snapshots") or 0) for s in item["stores"].values())
        item["entries"] = sum(int(s.get("entries") or 0) for s in item["stores"].values())

    sorted_dates = sorted(grouped.values(), key=lambda x: x["date"])
    if keep_since:
        sorted_dates = [d for d in sorted_dates if d["date"] >= keep_since]
    return {"dates": sorted_dates}


def generate_openapi_spec(base_url: str = "https://e-hai.github.io/Appstore_Top_30") -> dict:
    """Generate OpenAPI 3.0.3 specification for static JSON API endpoints."""
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "App Store & Google Play Top 30 开放数据 API",
            "version": "1.0.0",
            "description": (
                "全球 145 个国家/地区（39 个核心市场含细分品类 + 106 个长尾市场总榜）"
                "App Store 与 Google Play 每日榜单 Top 30、"
                "品类大盘趋势与客观排位异动分析数据开放接口。\n\n"
                "### 接入特性\n"
                "- **零依赖 & 纯静态**：所有接口均为预构建的标准 JSON 静态文件，依托全球 CDN 托管。\n"
                "- **跨域支持**：全量支持 CORS (`Access-Control-Allow-Origin: *`)，前端与后端可直接发起 HTTP GET 请求。\n"
                "- **零鉴权**：开放式访问，无需 API Key 或 Token。"
            ),
            "contact": {
                "name": "App Store Top 30 Project",
                "url": base_url,
            },
        },
        "servers": [
            {
                "url": base_url,
                "description": "GitHub Pages 线上生产环境 (带全球 CDN 加速)",
            },
            {
                "url": ".",
                "description": "当前相对路径环境",
            },
        ],
        "paths": {
            "/api/dates.json": {
                "get": {
                    "summary": "获取可用历史抓取日期列表",
                    "description": "返回平台已收录的所有历史日期清单及 App Store / Google Play 的抓取统计指标。",
                    "responses": {
                        "200": {
                            "description": "成功返回可用日期列表",
                            "content": {
                                "application/json": {
                                    "example": {
                                        "dates": [
                                            {
                                                "date": "2026-10-30",
                                                "countries": 145,
                                                "snapshots": 11121,
                                                "entries": 301969,
                                                "stores": {
                                                    "app_store": {"countries": 139, "snapshots": 5234, "entries": 152585},
                                                    "play": {"countries": 145, "snapshots": 5887, "entries": 149384}
                                                }
                                            }
                                        ]
                                    }
                                }
                            }
                        }
                    }
                }
            },
            "/api/meta_{store}.json": {
                "get": {
                    "summary": "获取商店元数据定义 (支持地区、国家、榜单与分类)",
                    "parameters": [
                        {
                            "name": "store",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "enum": ["app_store", "play"]},
                            "description": "目标应用商店代码 (`app_store` 或 `play`)"
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "成功返回元数据字典"
                        }
                    }
                }
            },
            "/api/rankings/{store}_{country}_{chart}_{date}.json": {
                "get": {
                    "summary": "获取指定总榜维度的 Top 30 完整排名与归因分析",
                    "parameters": [
                        {"name": "store", "in": "path", "required": True, "schema": {"type": "string", "enum": ["app_store", "play"]}},
                        {"name": "country", "in": "path", "required": True, "schema": {"type": "string", "example": "us"}, "description": "ISO 两位国家代码 (如 us, jp, kr, gb, de 等)"},
                        {"name": "chart", "in": "path", "required": True, "schema": {"type": "string", "enum": ["grossing", "free", "paid"]}, "description": "榜单类型 (畅销榜/免费榜/付费榜)"},
                        {"name": "date", "in": "path", "required": True, "schema": {"type": "string", "example": "2026-10-30"}, "description": "数据日期 YYYY-MM-DD"}
                    ],
                    "responses": {
                        "200": {
                            "description": "返回当期 Top 30 排行榜明细、排名较昨日异动、量化统计及商业归因分析"
                        }
                    }
                }
            },
            "/api/rankings/{store}_{country}_{chart}_{genre_id}_{date}.json": {
                "get": {
                    "summary": "获取指定细分分类 (如游戏总榜) 的 Top 30 详细排名",
                    "parameters": [
                        {"name": "store", "in": "path", "required": True, "schema": {"type": "string", "enum": ["app_store", "play"]}},
                        {"name": "country", "in": "path", "required": True, "schema": {"type": "string", "example": "us"}},
                        {"name": "chart", "in": "path", "required": True, "schema": {"type": "string", "enum": ["grossing", "free", "paid"]}},
                        {"name": "genre_id", "in": "path", "required": True, "schema": {"type": "string", "example": "6014"}, "description": "分类 ID (App Store 游戏榜为 `6014`，Google Play 游戏榜为 `GAME`)"},
                        {"name": "date", "in": "path", "required": True, "schema": {"type": "string", "example": "2026-10-30"}}
                    ],
                    "responses": {
                        "200": {
                            "description": "返回该分类 Top 30 应用榜单明细"
                        }
                    }
                }
            },
            "/api/summary/{store}_{date}.json": {
                "get": {
                    "summary": "获取全天各国家大盘异动与异动概览",
                    "parameters": [
                        {"name": "store", "in": "path", "required": True, "schema": {"type": "string", "enum": ["app_store", "play"]}},
                        {"name": "date", "in": "path", "required": True, "schema": {"type": "string", "example": "2026-10-30"}}
                    ],
                    "responses": {
                        "200": {
                            "description": "成功返回当天全天各国家新晋、上升、下降应用统计"
                        }
                    }
                }
            },
            "/api/trend/{store}_{country}_{chart}.json": {
                "get": {
                    "summary": "获取各主要应用的历史排位时间序列",
                    "parameters": [
                        {"name": "store", "in": "path", "required": True, "schema": {"type": "string", "enum": ["app_store", "play"]}},
                        {"name": "country", "in": "path", "required": True, "schema": {"type": "string", "example": "us"}},
                        {"name": "chart", "in": "path", "required": True, "schema": {"type": "string", "enum": ["grossing", "free", "paid"]}}
                    ],
                    "responses": {
                        "200": {
                            "description": "返回该国家/榜单活跃 Top 100 应用（近 30 天内在榜，单应用最多保留 90 天）的多日最佳排位历史轨迹"
                        }
                    }
                }
            },
            "/api/category_trends/{store}_{country}.json": {
                "get": {
                    "summary": "获取细分品类热度分布与增长大盘",
                    "parameters": [
                        {"name": "store", "in": "path", "required": True, "schema": {"type": "string", "enum": ["app_store", "play"]}},
                        {"name": "country", "in": "path", "required": True, "schema": {"type": "string", "example": "us"}}
                    ],
                    "responses": {
                        "200": {
                            "description": "返回 39 个核心市场基于日环比总榜席位与热度分变动计算的飙升与回调细分品类 Top 3"
                        }
                    }
                }
            },
            "/api/footprint/{store}.json": {
                "get": {
                    "summary": "获取最新一天全部应用在全球 145 个国家/地区的上榜分布索引",
                    "parameters": [
                        {"name": "store", "in": "path", "required": True, "schema": {"type": "string", "enum": ["app_store", "play"]}}
                    ],
                    "responses": {
                        "200": {
                            "description": "返回按 app_id 索引的 [country, chart, genre_id, rank] 上榜元组列表"
                        }
                    }
                }
            },
            "/api/app_meta/{store}.json": {
                "get": {
                    "summary": "获取最新一天应用轻量级规范元数据索引（不含 description / release_notes 长文本）",
                    "parameters": [
                        {"name": "store", "in": "path", "required": True, "schema": {"type": "string", "enum": ["app_store", "play"]}}
                    ],
                    "responses": {
                        "200": {
                            "description": "返回按 app_id 索引的开发者 ID（Play 统一映射到 artist_id）、主体名、官网 URL、首发/更新日期、版本号、年龄分级、主副分类等轻量化元数据；Play 端额外包含 short_description、support_email、privacy_policy_url、rating_count、histogram（1★–5★ 分布）、installs、real_installs、iap_range、ad_supported。完整 description 与 release_notes 保存在 Google Drive 按日分区 app_meta_{store}.jsonl.zst 中"
                        }
                    }
                }
            },
            "/api/review_summary/{store}.json": {
                "get": {
                    "summary": "获取最新评论星级分布与差评占比摘要（不含评论正文与作者信息）",
                    "parameters": [
                        {"name": "store", "in": "path", "required": True, "schema": {"type": "string", "enum": ["app_store", "play"]}}
                    ],
                    "responses": {
                        "200": {
                            "description": "返回按 app_id -> country 索引的 sample_count、avg_rating、star_counts（1★–5★）、negative_ratio（1–2★占比）、one_star_ratio、positive_ratio（4–5★占比）与 latest_review_at；完整增量评论正文仅保存在私有 Google Drive 按日分区 reviews_{store}.jsonl.zst 中"
                        }
                    }
                }
            }
        }
    }


def generate_footprint_json(
    day_map: dict[tuple[str, str, str], list[dict]],
    store: str,
    date: str,
) -> dict:
    """Build a compact per-app global footprint index and lightweight app metadata."""
    allowed_genres = {"all", "GAME"} if store == "play" else {config.GENRE_ROOT_ID, config.GAMES_GENRE_ID}
    apps: dict[str, list[list]] = {}
    meta: dict[str, list[str]] = {}
    meta_is_us: set[str] = set()
    for (country, chart_type, genre_id), rows in day_map.items():
        if genre_id not in allowed_genres:
            continue
        for row in rows:
            aid = str(row["app_id"])
            apps.setdefault(aid, []).append(
                [country, chart_type, str(genre_id), int(row["rank_no"])]
            )
            name = str(row.get("name") or "")
            dev = str(row.get("developer") or "")
            icon = str(row.get("icon_url") or "")
            if aid not in meta:
                meta[aid] = [name, dev, icon]
            elif country == "us" and aid not in meta_is_us:
                meta[aid] = [name or meta[aid][0], dev or meta[aid][1], icon or meta[aid][2]]
            else:
                if not meta[aid][0] and name:
                    meta[aid][0] = name
                if not meta[aid][1] and dev:
                    meta[aid][1] = dev
                if not meta[aid][2] and icon:
                    meta[aid][2] = icon
            if country == "us":
                meta_is_us.add(aid)
    for entries in apps.values():
        entries.sort(key=lambda e: (e[3], e[0], e[1], e[2]))
    return {"store": store, "date": date, "apps": apps, "meta": meta}


def generate_app_meta_json(
    conn: sqlite3.Connection,
    store: str,
    fallback_date: str = "",
) -> dict:
    """Build lightweight latest-day app metadata index (excludes description & release_notes)."""
    try:
        rows = conn.execute(
            """
            SELECT app_id, name, bundle_id, artist_id, artist_name,
                   seller_name, seller_url, release_date,
                   current_version_release_date, version,
                   content_advisory_rating, primary_genre,
                   genres, genre_ids, source_country, snapshot_date,
                   short_description, support_email, privacy_policy_url,
                   rating_count, histogram, installs, real_installs,
                   iap_range, ad_supported
            FROM app_metadata
            WHERE store = ?
            ORDER BY app_id
            """,
            (store,),
        ).fetchall()
    except sqlite3.OperationalError:
        return {"store": store, "date": fallback_date, "count": 0, "apps": {}}

    apps: dict[str, dict] = {}
    max_date = ""
    for row in rows:
        snap_date = str(row[15] or "")
        if snap_date > max_date:
            max_date = snap_date
        entry = {
            "name": str(row[1] or ""),
            "bundle_id": str(row[2] or ""),
            "artist_id": str(row[3] or ""),
            "artist_name": str(row[4] or ""),
            "seller_name": str(row[5] or ""),
            "seller_url": str(row[6] or ""),
            "release_date": str(row[7] or ""),
            "current_version_release_date": str(row[8] or ""),
            "version": str(row[9] or ""),
            "content_advisory_rating": str(row[10] or ""),
            "primary_genre_name": str(row[11] or ""),
            "genres": db.decode_meta_list(row[12]),
            "genre_ids": db.decode_meta_list(row[13]),
            "source_country": str(row[14] or ""),
            "snapshot_date": snap_date,
        }
        if store == "play":
            entry["short_description"] = str(row[16] or "")
            entry["support_email"] = str(row[17] or "")
            entry["privacy_policy_url"] = str(row[18] or "")
            entry["rating_count"] = db._to_optional_int(row[19])
            entry["histogram"] = db.decode_meta_int_list(row[20])
            entry["installs"] = str(row[21] or "")
            entry["real_installs"] = db._to_optional_int(row[22])
            entry["iap_range"] = str(row[23] or "")
            entry["ad_supported"] = db._to_optional_bool(row[24])
        else:
            if row[16]:
                entry["short_description"] = str(row[16])
            if row[17]:
                entry["support_email"] = str(row[17])
            if row[18]:
                entry["privacy_policy_url"] = str(row[18])
            if row[19] is not None:
                entry["rating_count"] = db._to_optional_int(row[19])
            hist = db.decode_meta_int_list(row[20])
            if hist:
                entry["histogram"] = hist
            if row[21]:
                entry["installs"] = str(row[21])
            if row[22] is not None:
                entry["real_installs"] = db._to_optional_int(row[22])
            if row[23]:
                entry["iap_range"] = str(row[23])
            if row[24] is not None:
                entry["ad_supported"] = db._to_optional_bool(row[24])
        apps[str(row[0])] = entry
    return {
        "store": store,
        "date": max_date or fallback_date,
        "count": len(apps),
        "apps": apps,
    }


def generate_review_summary_json(
    conn: sqlite3.Connection,
    store: str,
    fallback_date: str = "",
) -> dict:
    """Build text-free public review sentiment & negative-ratio summary index."""
    try:
        rows = conn.execute(
            """
            SELECT app_id, country, fetched_date, sample_count, avg_rating,
                   star_counts, negative_ratio, one_star_ratio,
                   positive_ratio, latest_review_at
            FROM review_summaries
            WHERE store = ? AND sample_count > 0
            ORDER BY app_id, country
            """,
            (store,),
        ).fetchall()
    except sqlite3.OperationalError:
        return {"store": store, "date": fallback_date, "count": 0, "apps": {}}

    apps: dict[str, dict[str, dict]] = {}
    max_date = ""
    total = 0
    for row in rows:
        app_id = str(row[0])
        country = str(row[1]).lower()
        fetched_date = str(row[2] or "")
        if fetched_date > max_date:
            max_date = fetched_date
        apps.setdefault(app_id, {})[country] = {
            "fetched_date": fetched_date,
            "sample_count": int(row[3] or 0),
            "avg_rating": float(row[4]) if row[4] is not None else None,
            "star_counts": db.decode_meta_int_list(row[5]),
            "negative_ratio": float(row[6]) if row[6] is not None else None,
            "one_star_ratio": float(row[7]) if row[7] is not None else None,
            "positive_ratio": float(row[8]) if row[8] is not None else None,
            "latest_review_at": str(row[9] or ""),
        }
        total += 1
    return {
        "store": store,
        "date": max_date or fallback_date,
        "count": total,
        "apps": apps,
    }


def generate_meta_json(conn: sqlite3.Connection, date: str | None, store: str) -> dict:
    regions = {
        region: {
            "name": spec["name"],
            "countries": [
                {"code": code, "name": name}
                for code, name in spec["countries"]
            ],
        }
        for region, spec in config.REGIONS.items()
    }
    genres = []
    if date:
        if store == "play":
            rows = conn.execute(
                """
                SELECT DISTINCT category_id, category_name
                FROM play_snapshots
                WHERE date = ?
                ORDER BY category_name
                """,
                (date,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT DISTINCT genre_id, genre_name
                FROM snapshots
                WHERE date = ?
                ORDER BY genre_name
                """,
                (date,),
            ).fetchall()
        seen = {}
        for row in rows:
            genre_id = row[0]
            if genre_id not in seen:
                seen[genre_id] = {
                    "id": genre_id,
                    "name": (
                        config.play_category_display_name(genre_id, row[1])
                        if store == "play"
                        else config.genre_display_name(genre_id, row[1])
                    ),
                }
        genres = sorted(seen.values(), key=lambda item: item["name"])

    return {
        "regions": regions,
        "charts": config.CHART_TYPES,
        "genres": genres,
        "app_genres": (
            [
                {"id": category_id, "name": config.play_category_display_name(category_id)}
                for category_id in config.PLAY_APP_CATEGORY_IDS
            ]
            if store == "play"
            else [
                {"id": genre_id, "name": config.genre_display_name(genre_id)}
                for genre_id in config.APP_CATEGORY_IDS
            ]
        ),
        "game_genres": (
            [
                {"id": category_id, "name": config.play_category_display_name(category_id)}
                for category_id in config.PLAY_GAME_SUBCATEGORY_IDS
            ]
            if store == "play"
            else [
                {"id": genre_id, "name": config.genre_display_name(genre_id)}
                for genre_id in config.GAME_SUBGENRE_IDS
            ]
        ),
        "store": store,
    }


def load_all_rankings_for_date(conn: sqlite3.Connection, date: str, store: str = "app_store") -> dict[tuple[str, str, str], list[dict]]:
    """Bulk load all ranking items for a single day into an in-memory dictionary keyed by (country, chart_type, genre_id)."""
    if store == "play":
        rows = conn.execute(
            """
            SELECT r.rank_no, r.package_name AS app_id, r.name, r.developer, r.price_amount,
                   r.currency, r.rating, r.rating_count,
                   s.category_id AS genre_id, s.category_name AS genre_name,
                   s.country, s.chart_type, a.icon_url
            FROM play_rankings r
            JOIN play_snapshots s ON s.id = r.snapshot_id
            LEFT JOIN play_apps a ON a.package_name = r.package_name
            WHERE s.date = ?
            ORDER BY s.country, s.chart_type, s.category_id, r.rank_no
            """,
            (date,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT r.rank_no, r.app_id, r.name, r.developer, r.price_amount,
                   r.currency, r.rating, r.rating_count,
                   s.genre_id, s.genre_name, s.country, s.chart_type,
                   a.icon_url
            FROM rankings r
            JOIN snapshots s ON s.id = r.snapshot_id
            LEFT JOIN apps a ON a.app_id = r.app_id
            WHERE s.date = ?
            ORDER BY s.country, s.chart_type, s.genre_id, r.rank_no
            """,
            (date,),
        ).fetchall()

    grouped: dict[tuple[str, str, str], list[dict]] = {}
    default_genre = "all" if store == "play" else "36"
    for r in rows:
        d = dict(r)
        country = d["country"]
        chart_type = d["chart_type"]
        genre_id = str(d["genre_id"])
        d["genre_name"] = (
            config.play_category_display_name(d["genre_id"], d["genre_name"])
            if store == "play"
            else config.genre_display_name(d["genre_id"], d["genre_name"])
        )
        if d.get("rating") is not None:
            d["rating"] = round(float(d["rating"]), 2)

        # Store by exact genre_id
        grouped.setdefault((country, chart_type, genre_id), []).append(d)

        # Also store to _overall if it is the default overall genre
        if genre_id == default_genre:
            grouped.setdefault((country, chart_type, "_overall"), []).append(d)

    return grouped


def fast_compare_rankings(prev_rows: list[dict], curr_rows: list[dict]) -> list[dict]:
    has_prev = bool(prev_rows)
    prev_by_id = {str(row["app_id"]): row for row in prev_rows}
    curr_by_id = {str(row["app_id"]): row for row in curr_rows}
    changes: list[dict] = []

    for app_id, curr in curr_by_id.items():
        prev = prev_by_id.get(app_id)
        item = {
            "app_id": str(app_id),
            "name": curr.get("name"),
            "developer": curr.get("developer"),
            "icon_url": curr.get("icon_url"),
            "genre_id": curr.get("genre_id"),
            "genre_name": curr.get("genre_name"),
            "curr_rank": curr["rank_no"],
            "prev_rank": prev["rank_no"] if prev else None,
            "price_amount": curr.get("price_amount"),
            "price_currency": curr.get("currency"),
            "prev_price_amount": prev.get("price_amount") if prev else None,
            "rating": curr.get("rating"),
            "prev_rating": prev.get("rating") if prev else None,
            "rating_count": curr.get("rating_count"),
        }
        if not has_prev:
            item["status"] = "same"
            item["rank_change"] = None
        elif prev is None:
            item["status"] = "new"
            item["rank_change"] = None
        else:
            item["rank_change"] = prev["rank_no"] - curr["rank_no"]
            item["status"] = (
                "same" if item["rank_change"] == 0
                else "up" if item["rank_change"] > 0
                else "down"
            )
        # Statistics are attached later from the real rank series; never faked here.
        item["avg_rank"] = None
        item["std_dev"] = None
        item["sharpe_ratio"] = None
        item["quant_window_days"] = 0
        if item["status"] == "new":
            item["quant_rating"] = "🆕 新晋黑马"
            item["quant_rating_code"] = "new"
        elif (item.get("rank_change") or 0) >= 2:
            item["quant_rating"] = "🚀 飙升黑马"
            item["quant_rating_code"] = "spiking"
        else:
            item["quant_rating"] = "📊 流量平稳"
            item["quant_rating_code"] = "moderate"
        changes.append(item)

    for app_id, prev in prev_by_id.items():
        if app_id in curr_by_id:
            continue
        changes.append({
            "app_id": app_id,
            "name": prev.get("name"),
            "developer": prev.get("developer"),
            "icon_url": prev.get("icon_url"),
            "genre_id": prev.get("genre_id"),
            "genre_name": prev.get("genre_name"),
            "curr_rank": None,
            "prev_rank": prev["rank_no"],
            "price_amount": None,
            "price_currency": prev.get("currency"),
            "prev_price_amount": prev.get("price_amount"),
            "rating": None,
            "prev_rating": prev.get("rating"),
            "rating_count": None,
            "status": "left",
            "rank_change": None,
            "price_change": None,
            "rating_change": None,
        })
    return changes


def build_rich_attribution(
    items: list[dict],
    date: str,
    country_code: str,
    country_name: str,
    chart_type: str,
    has_previous: bool | None = None,
) -> dict:
    """Build concise, objective attribution data without simulated rules or commercial news."""
    no_baseline = (has_previous is False) or (
        bool(items) and sum(1 for i in items if i.get("status") == "new") == len(items)
    )
    rising_all = [i for i in items if (i.get("rank_change") or 0) > 0]
    falling_all = [i for i in items if (i.get("rank_change") or 0) < 0]
    new_all = [] if no_baseline else [i for i in items if i.get("status") == "new"]

    rising_sorted = sorted(rising_all, key=lambda x: x["rank_change"], reverse=True)[:3]
    falling_sorted = sorted(falling_all, key=lambda x: x["rank_change"])[:3]
    stable_sorted = sorted([i for i in items if i.get("curr_rank") and i["curr_rank"] <= 5], key=lambda x: x["curr_rank"])[:3]
    new_sorted = new_all[:3]

    def enrich_app(a):
        return {
            "app_id": str(a["app_id"]),
            "name": a["name"],
            "curr_rank": a["curr_rank"],
            "rank_change": a.get("rank_change"),
            "genre_name": a.get("genre_name"),
            "developer": a.get("developer"),
        }

    rising_apps = [enrich_app(a) for a in rising_sorted]
    falling_apps = [enrich_app(a) for a in falling_sorted]
    stable_apps = [enrich_app(a) for a in stable_sorted]
    new_apps = [enrich_app(a) for a in new_sorted]

    chart_zh = config.CHART_TYPES.get(chart_type, chart_type)
    if no_baseline:
        # Every row has no baseline: publish the snapshot, do not claim movement.
        exec_summary = f"{date} {country_name}{chart_zh}：当日快照已收录，缺少可比前一日的数据，暂不计算排位变动。"
    else:
        exec_summary = (
            f"{date} {country_name}{chart_zh}大盘：{len(new_all)} 款新晋上榜，"
            f"{len(rising_all)} 款排名上升，{len(falling_all)} 款排名下滑。"
        )

    return {
        "date": date,
        "country": country_code,
        "country_name": country_name,
        "chart_name": chart_zh,
        "exec_summary": exec_summary,
        "rising_apps": rising_apps,
        "falling_apps": falling_apps,
        "stable_apps": stable_apps,
        "new_apps": new_apps,
    }


def export_static_site(db_path: Path, out_dir: Path, dates_limit: int = 0, keep_days: int | None = None) -> None:
    """Export complete static website and static JSON API endpoints to out_dir for GitHub Pages."""
    out_dir.mkdir(parents=True, exist_ok=True)
    api_dir = out_dir / "api"
    api_dir.mkdir(parents=True, exist_ok=True)
    static_dir = out_dir / "static"
    static_dir.mkdir(parents=True, exist_ok=True)
    if keep_days is None:
        keep_days = dates_limit if dates_limit and dates_limit > 0 else 0

    # 1. Copy frontend static files (HTML, CSS, JS, API docs)
    src_static = Path(__file__).parent / "static"
    shutil.copy2(src_static / "dashboard.html", out_dir / "index.html")
    shutil.copy2(src_static / "styles.css", static_dir / "styles.css")
    shutil.copy2(src_static / "app.js", static_dir / "app.js")
    if (src_static / "api-docs.html").is_file():
        shutil.copy2(src_static / "api-docs.html", out_dir / "api-docs.html")

    conn = db.connect(db_path)
    try:
        # 2. Export /api/dates.json (with incremental merging of existing historical dates)
        dates_data = generate_dates_json(
            conn,
            existing_dates_path=api_dir / "dates.json",
            summary_dir=api_dir / "summary",
        )
        # Determine which dates to actually export from current DB connection
        db_dates = [
            r[0] for r in conn.execute(
                "SELECT DISTINCT date FROM snapshots UNION SELECT DISTINCT date FROM play_snapshots ORDER BY date"
            ).fetchall()
        ]
        recent_dates = db_dates if (not dates_limit or dates_limit <= 0) else (db_dates[-dates_limit:] if len(db_dates) > dates_limit else db_dates)

        # dates.json must describe exactly what is on disk: publishing 125 dates
        # while only serving 7 days of files is what made the API look broken.
        keep_since = None
        if keep_days and keep_days > 0 and recent_dates:
            keep_since = (
                _date.fromisoformat(max(db_dates)) - timedelta(days=keep_days - 1)
            ).isoformat()
            dates_data["dates"] = [d for d in dates_data["dates"] if d["date"] >= keep_since]
        (api_dir / "dates.json").write_text(json.dumps(dates_data, ensure_ascii=False, indent=2), encoding="utf-8")

        # 2.1 Export /api/openapi.json for third-party developers
        openapi_spec = generate_openapi_spec()
        (api_dir / "openapi.json").write_text(json.dumps(openapi_spec, ensure_ascii=False, indent=2), encoding="utf-8")

        # 3. Export /api/meta for both stores
        for store in ["app_store", "play"]:
            store_dates = [d["date"] for d in dates_data["dates"] if store in d.get("stores", {})]
            latest_store_date = store_dates[-1] if store_dates else "2026-08-19"
            meta_data = generate_meta_json(conn, latest_store_date, store)
            (api_dir / f"meta_{store}.json").write_text(json.dumps(meta_data, ensure_ascii=False, indent=2), encoding="utf-8")

        # 5. Export /api/category_trends for all countries
        for store in ["app_store", "play"]:
            store_dates = [d["date"] for d in dates_data["dates"] if store in d.get("stores", {})]
            latest_store_date = store_dates[-1] if store_dates else "2026-08-19"
            # Long-tail storefronts have no category data, so only core markets
            # get a category_trends file (otherwise we publish 200 empty files).
            for country_spec in config.iter_countries(core_only=True):
                country_code = country_spec.code
                cat_data = category_intel.analyze_category_trends(conn, latest_store_date, country=country_code, store=store)
                cat_path = api_dir / "category_trends"
                cat_path.mkdir(exist_ok=True)
                (cat_path / f"{store}_{country_code}.json").write_text(
                    json.dumps(cat_data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
                )

        # 6. Preload rankings per date into memory cache for lightning-fast JSON exports
        rankings_dir = api_dir / "rankings"
        rankings_dir.mkdir(exist_ok=True)
        summary_dir = api_dir / "summary"
        summary_dir.mkdir(exist_ok=True)
        trend_dir = api_dir / "trend"
        trend_dir.mkdir(exist_ok=True)

        cached_days: dict[tuple[str, str], dict] = {}
        for date in recent_dates:
            for store in ["app_store", "play"]:
                cached_days[(date, store)] = load_all_rankings_for_date(conn, date, store)

        # Export compact latest-day global footprint index for instant app-detail lookup
        footprint_dir = api_dir / "footprint"
        footprint_dir.mkdir(exist_ok=True)
        for store in ("app_store", "play"):
            fp_date = next(
                (d for d in reversed(recent_dates) if cached_days.get((d, store))),
                max(recent_dates) if recent_dates else "",
            )
            if fp_date:
                fp_payload = generate_footprint_json(cached_days.get((fp_date, store), {}), store, fp_date)
                (footprint_dir / f"{store}.json").write_text(
                    json.dumps(fp_payload, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )

        # Export compact lightweight app metadata index (excludes description/release_notes)
        app_meta_dir = api_dir / "app_meta"
        for store in ("app_store", "play"):
            meta_payload = generate_app_meta_json(
                conn,
                store,
                fallback_date=max(recent_dates) if recent_dates else "",
            )
            if meta_payload["count"] > 0:
                app_meta_dir.mkdir(exist_ok=True)
                (app_meta_dir / f"{store}.json").write_text(
                    json.dumps(meta_payload, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )

        # Export text-free public review sentiment & negative-ratio summary
        review_summary_dir = api_dir / "review_summary"
        for store in ("app_store", "play"):
            rev_payload = generate_review_summary_json(
                conn,
                store,
                fallback_date=max(recent_dates) if recent_dates else "",
            )
            if rev_payload["count"] > 0:
                review_summary_dir.mkdir(exist_ok=True)
                (review_summary_dir / f"{store}.json").write_text(
                    json.dumps(rev_payload, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )

        # Day-over-day comparison prefers the newest published snapshot on disk
        # (that is what visitors and crawlers last saw) and falls back to the
        # database only when nothing has been published yet.
        export_index = build_export_index(rankings_dir)
        series_cache: dict[tuple[str, str, str, str], dict[str, list[tuple[str, int]]]] = {}
        max_export_date = max(recent_dates) if recent_dates else ""

        for date in recent_dates:
            for store in ["app_store", "play"]:
                prev_date = db.get_previous_date(conn, date, store=store)
                curr_day_map = cached_days.get((date, store), {})

                disk_prev_date = find_previous_export_date(export_index, store, date)
                if disk_prev_date and (prev_date is None or disk_prev_date > prev_date):
                    prev_date = disk_prev_date
                    prev_day_map = load_exported_day(export_index, store, prev_date)
                    LOGGER.info(
                        "%s/%s: comparing against published snapshot %s", store, date, disk_prev_date
                    )
                else:
                    # prev may fall outside the exported window; load it on demand.
                    if prev_date and (prev_date, store) not in cached_days:
                        cached_days[(prev_date, store)] = load_all_rankings_for_date(conn, prev_date, store)
                    prev_day_map = cached_days.get((prev_date, store), {}) if prev_date else {}

                summaries = []
                for country_spec in config.iter_countries():
                    for chart_type in config.CHART_TYPES.keys():
                        c_rows = curr_day_map.get((country_spec.code, chart_type, "_overall"), [])
                        p_rows = prev_day_map.get((country_spec.code, chart_type, "_overall"), [])
                        has_prev = bool(p_rows)
                        changes = fast_compare_rankings(p_rows, c_rows) if has_prev else []
                        status_counts = {"new": 0, "left": 0, "up": 0, "down": 0, "same": 0}
                        for change in changes:
                            st = change.get("status")
                            if st in status_counts:
                                status_counts[st] += 1
                        summaries.append({
                            "country": country_spec.code,
                            "country_name": country_spec.name,
                            "region": country_spec.region,
                            "chart": chart_type,
                            "chart_name": config.CHART_TYPES[chart_type],
                            "has_previous": has_prev,
                            "prev_date": prev_date,
                            "genres": len({row.get("genre_id") for row in c_rows}),
                            "entries": len(c_rows),
                            **status_counts,
                        })

                sum_payload = {
                    "date": date,
                    "prev_date": prev_date,
                    "counts": db.snapshot_counts(conn, date, store=store),
                    "store": store,
                    "summaries": summaries,
                }
                (summary_dir / f"{store}_{date}.json").write_text(
                    json.dumps(sum_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
                )

                # Export overall and per-genre rankings JSON
                for region_key, spec in config.REGIONS.items():
                    for country_code, country_name in spec["countries"]:
                        for chart_type in config.CHART_TYPES.keys():
                            # 1. Default overall ranking
                            c_rows = curr_day_map.get((country_code, chart_type, "_overall"), [])
                            if c_rows:
                                p_rows = prev_day_map.get((country_code, chart_type, "_overall"), [])
                                changes = fast_compare_rankings(p_rows, c_rows)
                                items = [c for c in changes if c.get("status") != "left"]

                                default_genre = "all" if store == "play" else config.GENRE_ROOT_ID
                                cache_key = (store, country_code, chart_type, default_genre)
                                if cache_key not in series_cache:
                                    series_cache[cache_key] = load_dated_rank_series(
                                        conn, store, country_code, chart_type, default_genre, max_export_date
                                    )
                                attach_quant_factors(
                                    items,
                                    slice_rank_series(series_cache[cache_key], date, QUANT_WINDOW),
                                    QUANT_WINDOW,
                                )

                                attribution = build_rich_attribution(
                                    items, date, country_code, country_name, chart_type, has_previous=bool(p_rows)
                                )

                                rankings_payload = {
                                    "date": date,
                                    "prev_date": prev_date if p_rows else None,
                                    "has_previous": bool(p_rows),
                                    "country": country_code,
                                    "chart": chart_type,
                                    "store": store,
                                    "rows": items,
                                    "quant_summary": build_quant_summary(items, attribution),
                                    "market_attribution": attribution,
                                }
                                (rankings_dir / f"{store}_{country_code}_{chart_type}_{date}.json").write_text(
                                    json.dumps(rankings_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
                                )

                            # 2. Games Top 30 Chart
                            key_genres = {"GAME"} if store == "play" else {config.GAMES_GENRE_ID}
                            for (c_c, c_t, g_id), g_rows in curr_day_map.items():
                                if c_c != country_code or c_t != chart_type or g_id == "_overall" or g_id not in key_genres:
                                    continue
                                p_g_rows = prev_day_map.get((country_code, chart_type, g_id), [])
                                g_changes = fast_compare_rankings(p_g_rows, g_rows)
                                g_items = [c for c in g_changes if c.get("status") != "left"]

                                g_cache_key = (store, country_code, chart_type, g_id)
                                if g_cache_key not in series_cache:
                                    series_cache[g_cache_key] = load_dated_rank_series(
                                        conn, store, country_code, chart_type, g_id, max_export_date
                                    )
                                attach_quant_factors(
                                    g_items,
                                    slice_rank_series(series_cache[g_cache_key], date, QUANT_WINDOW),
                                    QUANT_WINDOW,
                                )

                                g_attr = build_rich_attribution(
                                    g_items, date, country_code, country_name, chart_type, has_previous=bool(p_g_rows)
                                )

                                g_payload = {
                                    "date": date,
                                    "prev_date": prev_date if p_g_rows else None,
                                    "has_previous": bool(p_g_rows),
                                    "country": country_code,
                                    "chart": chart_type,
                                    "store": store,
                                    "genre_id": g_id,
                                    "rows": g_items,
                                    "quant_summary": build_quant_summary(g_items, g_attr),
                                    "market_attribution": g_attr,
                                }
                                (rankings_dir / f"{store}_{country_code}_{chart_type}_{g_id}_{date}.json").write_text(
                                    json.dumps(g_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
                                )

        # 7. Generate comprehensive trend data across all countries and charts
        for store in ["app_store", "play"]:
            store_dates = [d["date"] for d in dates_data["dates"] if store in d.get("stores", {})]
            if not store_dates:
                continue

            for region_key, spec in config.REGIONS.items():
                for country_code, country_name in spec["countries"]:
                    for chart_type in config.CHART_TYPES.keys():
                        def _genre_priority(g_id: str) -> tuple[int, str]:
                            if g_id in ("_overall", "36", "all"):
                                return (0, g_id)
                            if g_id in ("6014", "GAME"):
                                return (1, g_id)
                            return (2, g_id)

                        # Collect active apps prioritizing overall and game charts
                        all_seen_app_ids = []
                        seen_id_set = set()
                        for d in reversed(recent_dates):
                            curr_day_dict = cached_days.get((d, store), {})
                            matching_keys = [
                                (c_c, c_t, g_id)
                                for (c_c, c_t, g_id) in curr_day_dict
                                if c_c == country_code and c_t == chart_type
                            ]
                            matching_keys.sort(key=lambda key: _genre_priority(key[2]))
                            for key in matching_keys:
                                for r in curr_day_dict[key]:
                                    aid = str(r["app_id"])
                                    if aid not in seen_id_set:
                                        seen_id_set.add(aid)
                                        all_seen_app_ids.append(aid)

                        active_app_ids = all_seen_app_ids[:TREND_MAX_APPS]
                        trends = {}
                        for app_id in active_app_ids:
                            points = []
                            for d in recent_dates:
                                curr_day_dict = cached_days.get((d, store), {})
                                matches = []
                                for (c_c, c_t, g_id), rows in curr_day_dict.items():
                                    if c_c == country_code and c_t == chart_type:
                                        for x in rows:
                                            if str(x["app_id"]) == str(app_id):
                                                matches.append(x)
                                if matches:
                                    best_match = min(matches, key=lambda m: (0 if str(m.get("genre_id")) in ("36", "all") else 1, m["rank_no"]))
                                    points.append({
                                        "date": d,
                                        "best_rank": best_match["rank_no"],
                                        "name": best_match.get("name"),
                                    })
                            if points:
                                trends[str(app_id)] = points

                        trend_target_file = trend_dir / f"{store}_{country_code}_{chart_type}.json"
                        # Merge with existing historical trends if available
                        if trend_target_file.is_file():
                            try:
                                old_trend_data = json.loads(trend_target_file.read_text(encoding="utf-8"))
                                old_trends = old_trend_data.get("trends", {})
                                for aid, old_pts in old_trends.items():
                                    if aid in trends:
                                        point_map = {p["date"]: p for p in old_pts if "date" in p}
                                        for new_p in trends[aid]:
                                            point_map[new_p["date"]] = new_p
                                        trends[aid] = sorted(point_map.values(), key=lambda p: p["date"])
                                    else:
                                        trends[aid] = old_pts
                            except Exception as exc:
                                LOGGER.warning("Could not merge existing trend file %s: %s", trend_target_file, exc)

                        # Trend files are cumulative; cap each app's point history
                        # and evict stale or overflow apps so repo size stays bounded.
                        cap_trend_points(trends)
                        prune_trend_entries(
                            trends,
                            latest_date=max_export_date or None,
                            stale_days=TREND_STALE_DAYS,
                            max_apps=TREND_MAX_APPS,
                            active_ids=active_app_ids,
                        )

                        trend_payload = {
                            "app_ids": list(trends.keys()),
                            "store": store,
                            "country": country_code,
                            "chart": chart_type,
                            "trends": trends,
                        }
                        trend_target_file.write_text(
                            json.dumps(trend_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
                        )

        LOGGER.info("Static site exported successfully to %s", out_dir)
    finally:
        conn.close()

    if keep_days and keep_days > 0:
        prune_old_exports(api_dir, keep_days)
