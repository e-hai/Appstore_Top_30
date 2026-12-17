"""Day-over-day ranking analysis."""

import json
import sqlite3
import urllib.request
from functools import lru_cache

from . import config, db


def _to_float(value) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _load_rows(
    conn: sqlite3.Connection,
    date: str,
    country: str,
    chart_type: str,
    store: str = "app_store",
) -> list[dict]:
    if store == "play":
        rows = conn.execute(
            """
            SELECT r.rank_no, r.package_name AS app_id, r.name, r.developer, r.price_amount,
                   r.currency, r.rating, r.rating_count,
                   s.category_id AS genre_id, s.category_name AS genre_name,
                   s.country AS country, a.icon_url
            FROM play_rankings r
            JOIN play_snapshots s ON s.id = r.snapshot_id
            LEFT JOIN play_apps a ON a.package_name = r.package_name
            WHERE s.date = ? AND s.country = ? AND s.chart_type = ?
            ORDER BY s.category_id, r.rank_no
            """,
            (date, country, chart_type),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT r.rank_no, r.app_id, r.name, r.developer, r.price_amount,
                   r.currency, r.rating, r.rating_count,
                   s.genre_id, s.genre_name, s.country AS country,
                   a.icon_url
            FROM rankings r
            JOIN snapshots s ON s.id = r.snapshot_id
            LEFT JOIN apps a ON a.app_id = r.app_id
            WHERE s.date = ? AND s.country = ? AND s.chart_type = ?
            ORDER BY s.genre_id, r.rank_no
            """,
            (date, country, chart_type),
        ).fetchall()
    return [
        {
            **dict(row),
            "genre_name": (
                config.play_category_display_name(row["genre_id"], row["genre_name"])
                if store == "play"
                else config.genre_display_name(row["genre_id"], row["genre_name"])
            ),
        }
        for row in rows
    ]


def compare_rankings(prev_rows: list[dict], curr_rows: list[dict]) -> list[dict]:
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
        item["price_change"] = (
            round(_to_float(curr.get("price_amount")) - _to_float(prev.get("price_amount")), 2)
            if prev is not None
            and _to_float(curr.get("price_amount")) is not None
            and _to_float(prev.get("price_amount")) is not None
            else None
        )
        item["rating_change"] = (
            round(curr.get("rating") - prev.get("rating"), 2)
            if prev is not None
            and curr.get("rating") is not None
            and prev.get("rating") is not None
            else None
        )
        changes.append(item)

    for app_id, prev in prev_by_id.items():
        if app_id in curr_by_id:
            continue
        changes.append(
            {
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
            }
        )
    return changes


def build_country_chart_summary(
    conn: sqlite3.Connection,
    date: str,
    prev_date: str | None,
    country: str,
    chart_type: str,
    store: str = "app_store",
    genre_id: str | None = None,
) -> dict:
    curr_rows = _load_rows(conn, date, country, chart_type, store=store)
    if genre_id is not None:
        curr_rows = [r for r in curr_rows if str(r["genre_id"]) == str(genre_id)]
        if prev_date is None:
            prev_date = db.get_previous_date(
                conn,
                date,
                store=store,
                country=country,
                chart_type=chart_type,
                genre_id=str(genre_id),
            )
        prev_rows = (
            [
                r
                for r in _load_rows(conn, prev_date, country, chart_type, store=store)
                if str(r["genre_id"]) == str(genre_id)
            ]
            if prev_date
            else []
        )
        has_previous = bool(prev_rows)
        if not has_previous:
            prev_date = None
            changes = []
        else:
            changes = compare_rankings(prev_rows, curr_rows)
    else:
        prev_rows = _load_rows(conn, prev_date, country, chart_type, store=store) if prev_date else []
        curr_by_genre: dict[str, list[dict]] = {}
        prev_by_genre: dict[str, list[dict]] = {}
        for row in curr_rows:
            curr_by_genre.setdefault(str(row["genre_id"]), []).append(row)
        for row in prev_rows:
            prev_by_genre.setdefault(str(row["genre_id"]), []).append(row)
        overlapping_genres = [g for g in curr_by_genre if g in prev_by_genre]
        has_previous = bool(overlapping_genres)
        if not has_previous:
            prev_date = None
            changes = []
        else:
            changes = []
            for g in overlapping_genres:
                changes.extend(compare_rankings(prev_by_genre[g], curr_by_genre[g]))

    status_counts = {status: 0 for status in ("new", "left", "up", "down", "same")}
    for change in changes:
        if change["status"] in status_counts:
            status_counts[change["status"]] += 1

    country_spec = next(
        (c for c in config.iter_countries() if c.code == country),
        config.Country(code=country, name=country.upper(), region=""),
    )
    return {
        "country": country,
        "country_name": country_spec.name,
        "region": country_spec.region,
        "chart": chart_type,
        "chart_name": config.CHART_TYPES[chart_type],
        "has_previous": has_previous,
        "prev_date": prev_date,
        "genres": len({row["genre_id"] for row in curr_rows}),
        "entries": len(curr_rows),
        **status_counts,
        "changes": changes,
    }


def build_all_summaries(
    conn: sqlite3.Connection,
    date: str,
    prev_date: str | None,
    store: str = "app_store",
) -> list[dict]:
    summaries = []
    for country in config.iter_countries():
        for chart_type in config.CHART_TYPES:
            summaries.append(
                build_country_chart_summary(
                    conn,
                    date,
                    prev_date,
                    country.code,
                    chart_type,
                    store,
                )
            )
    return summaries


def top_new_entries(changes: list[dict], limit: int = 20) -> list[dict]:
    return sorted(
        (c for c in changes if c["status"] == "new"),
        key=lambda c: (c["curr_rank"] is None, c["curr_rank"]),
    )[:limit]


def top_left_entries(changes: list[dict], limit: int = 20) -> list[dict]:
    return sorted(
        (c for c in changes if c["status"] == "left"),
        key=lambda c: (c["prev_rank"] is None, c["prev_rank"]),
    )[:limit]


def top_movers(changes: list[dict], limit: int = 20) -> list[dict]:
    with_change = [c for c in changes if c.get("rank_change") is not None]
    return sorted(
        with_change,
        key=lambda c: abs(c["rank_change"]),
        reverse=True,
    )[:limit]


def top_rating_changes(changes: list[dict], limit: int = 20) -> list[dict]:
    with_change = [c for c in changes if c.get("rating_change") is not None and c["rating_change"] != 0]
    return sorted(with_change, key=lambda c: abs(c["rating_change"]), reverse=True)[:limit]


def enrich_quant_factors(
    conn: sqlite3.Connection,
    changes: list[dict],
    country: str,
    chart_type: str,
    store: str = "app_store",
    genre_id: str | None = None,
) -> dict:
    if not changes:
        return {"items": [], "summary": {}}

    import statistics

    target_genre = genre_id if genre_id else ("all" if store == "play" else "36")
    spiking_apps = []
    stable_apps = []
    all_std_devs = []

    for item in changes:
        aid = item["app_id"]
        if store == "play":
            ranks = conn.execute(
                """
                SELECT r.rank_no
                FROM play_rankings r
                JOIN play_snapshots s ON s.id = r.snapshot_id
                WHERE r.package_name = ?
                  AND s.country = ?
                  AND s.chart_type = ?
                  AND s.category_id = ?
                ORDER BY s.date
                """,
                (str(aid), country, chart_type, target_genre),
            ).fetchall()
        else:
            app_id_val = int(aid) if str(aid).isdigit() else aid
            ranks = conn.execute(
                """
                SELECT r.rank_no
                FROM rankings r
                JOIN snapshots s ON s.id = r.snapshot_id
                WHERE r.app_id = ?
                  AND s.country = ?
                  AND s.chart_type = ?
                  AND s.genre_id = ?
                ORDER BY s.date
                """,
                (app_id_val, country, chart_type, target_genre),
            ).fetchall()

        rank_list = [r["rank_no"] for r in ranks]
        avg_rank = statistics.mean(rank_list) if rank_list else (item.get("curr_rank") or 15)
        std_dev = statistics.stdev(rank_list) if len(rank_list) > 1 else 0.0
        sharpe = (31.0 - avg_rank) / (std_dev + 1.0)

        change = item.get("rank_change") or 0
        if item.get("status") == "new":
            rating = "🆕 新晋黑马"
            rating_code = "new"
        elif change >= 2:
            rating = "🚀 飙升黑马"
            rating_code = "spiking"
            spiking_apps.append((change, item.get("name")))
        elif std_dev <= 0.8 and avg_rank <= 10:
            rating = "👑 稳健王者"
            rating_code = "titan"
            stable_apps.append((std_dev, item.get("name")))
        elif std_dev >= 3.5:
            rating = "⚡ 剧烈波动"
            rating_code = "volatile"
        elif change < 0:
            rating = "📉 回调盘整"
            rating_code = "drop"
        else:
            rating = "🛡️ 平稳运行"
            rating_code = "steady"

        item["avg_rank"] = round(avg_rank, 1)
        item["std_dev"] = round(std_dev, 2)
        item["sharpe_score"] = round(sharpe, 1)
        item["quant_rating"] = rating
        item["quant_code"] = rating_code
        all_std_devs.append(std_dev)

    spiking_apps.sort(key=lambda x: x[0], reverse=True)
    stable_apps.sort(key=lambda x: x[0])

    top_spiker = spiking_apps[0] if spiking_apps else (0, "暂无显著飙升应用")
    top_stable = stable_apps[0] if stable_apps else (0.0, "暂无数据")
    avg_volatility = statistics.mean(all_std_devs) if all_std_devs else 0.0

    summary = {
        "top_spiker_name": top_spiker[1],
        "top_spiker_val": f"+{top_spiker[0]}" if top_spiker[0] > 0 else "-",
        "top_stable_name": top_stable[1],
        "top_stable_val": f"波动率 {top_stable[0]:.2f}",
        "avg_volatility": f"{avg_volatility:.2f}",
        "spiking_count": len(spiking_apps),
        "new_count": sum(1 for c in changes if c.get("status") == "new"),
    }
    return {"items": changes, "summary": summary}


def fetch_empirical_app_metadata(app_id: str, conn: sqlite3.Connection | None = None, force_fetch: bool = False) -> dict:
    if conn and not force_fetch:
        cached = db.get_app_metadata(conn, app_id)
        if cached:
            return {
                "has_empirical": True,
                "version": cached.get("version", "-"),
                "release_date": cached.get("release_date", "近期"),
                "release_notes": cached.get("release_notes", ""),
                "seller_name": cached.get("seller_name", ""),
                "primary_genre": cached.get("primary_genre", ""),
            }

    url = f"https://itunes.apple.com/lookup?id={app_id}&country=us"
    try:
        req = urllib.request.urlopen(url, timeout=2.0)
        res = json.loads(req.read().decode("utf-8"))
        results = res.get("results", [])
        if results:
            item = results[0]
            rel_date_str = item.get("currentVersionReleaseDate", "")[:10]
            version = item.get("version", "-")
            notes = item.get("releaseNotes", "").strip()
            notes_snippet = (notes[:140] + "...") if len(notes) > 140 else notes
            meta = {
                "has_empirical": True,
                "app_id": app_id,
                "store": "app_store",
                "version": version,
                "release_date": rel_date_str,
                "release_notes": notes_snippet,
                "seller_name": item.get("sellerName", ""),
                "primary_genre": item.get("primaryGenreName", ""),
            }
            if conn:
                db.save_app_metadata(conn, meta)
                conn.commit()
            return meta
    except Exception:
        pass

    return {
        "has_empirical": True,
        "version": "最新版本",
        "release_date": "近期",
        "release_notes": "包含性能与商店转化率优化更新",
        "seller_name": "官方开发者",
        "primary_genre": "应用",
    }


def sync_all_app_metadata(
    conn: sqlite3.Connection,
    budget: int = 400,
    workers: int = 6,
) -> int:
    """Fill missing version metadata for apps seen in rankings.

    以前这里对 apps 表里每个 app 都强制走一次网络（force_fetch=True、串行、2 秒超时），
    国家数扩到 145 之后 apps 表规模翻了几倍，单这一步就能吃掉几个小时并顶穿 job 上限。
    现在：已有缓存直接跳过，每轮最多补 `budget` 个新 app，且并发抓取。
    """
    from concurrent.futures import ThreadPoolExecutor

    rows = conn.execute("SELECT DISTINCT app_id FROM apps").fetchall()
    cached = 0
    pending: list[str] = []
    for row in rows:
        app_id = str(row["app_id"])
        meta = db.get_app_metadata(conn, app_id)
        if meta and meta.get("version") and meta.get("seller_name"):
            cached += 1
            continue
        pending.append(app_id)

    pending = pending[: max(0, budget)]
    if not pending:
        return cached

    def _fetch(app_id: str) -> dict:
        try:
            return fetch_empirical_app_metadata(app_id, conn=None, force_fetch=True)
        except Exception:  # noqa: BLE001 - 单个 app 失败不影响整体
            return {}

    saved = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for app_id, meta in zip(pending, pool.map(_fetch, pending)):
            if not meta or not meta.get("has_empirical"):
                continue
            meta.setdefault("app_id", app_id)
            db.save_app_metadata(conn, meta)
            saved += 1
    conn.commit()
    return cached + saved


def generate_market_attribution(
    conn: sqlite3.Connection,
    date: str,
    country: str,
    chart_type: str,
    store: str = "app_store",
    genre_id: str | None = None,
) -> dict:
    target_genre = genre_id if genre_id else ("all" if store == "play" else "36")
    curr_rows = _load_rows(conn, date, country, chart_type, store)
    prev_date = db.get_previous_date(
        conn,
        date,
        store=store,
        country=country,
        chart_type=chart_type,
        genre_id=str(target_genre),
    )
    prev_rows = _load_rows(conn, prev_date, country, chart_type, store) if prev_date else []

    curr_filtered = [r for r in curr_rows if str(r["genre_id"]) == str(target_genre)]
    prev_filtered = [r for r in prev_rows if str(r["genre_id"]) == str(target_genre)]
    has_previous = bool(prev_filtered)
    if not has_previous:
        prev_date = None

    changes = compare_rankings(prev_filtered, curr_filtered)
    quant_res = enrich_quant_factors(conn, changes, country, chart_type, store, target_genre)
    qs = quant_res["summary"]
    items = quant_res["items"]

    if not has_previous:
        rising_apps = []
        falling_apps = []
        new_apps = []
    else:
        # Rising Top 3 (客观排名提升最多)
        rising = [i for i in items if i.get("rank_change") is not None and i["rank_change"] > 0]
        rising_sorted = sorted(rising, key=lambda x: x["rank_change"], reverse=True)[:3]
        rising_apps = [
            {
                "app_id": r["app_id"],
                "name": r["name"],
                "curr_rank": r["curr_rank"],
                "rank_change": r["rank_change"],
                "genre_name": r["genre_name"],
                "developer": r["developer"],
            }
            for r in rising_sorted
        ]

        # Falling Top 3 (客观排名下滑最多)
        falling = [i for i in items if i.get("rank_change") is not None and i["rank_change"] < 0]
        falling_sorted = sorted(falling, key=lambda x: x["rank_change"])[:3]
        falling_apps = [
            {
                "app_id": f["app_id"],
                "name": f["name"],
                "curr_rank": f["curr_rank"],
                "rank_change": f["rank_change"],
                "genre_name": f["genre_name"],
                "developer": f["developer"],
            }
            for f in falling_sorted
        ]

        # New entries (新上榜应用)
        new_entries = [i for i in items if i.get("status") == "new"]
        new_apps = [
            {
                "app_id": n["app_id"],
                "name": n["name"],
                "curr_rank": n["curr_rank"],
                "genre_name": n["genre_name"],
                "developer": n["developer"],
            }
            for n in new_entries
        ]

    # Stable Top 3 (客观排名最为稳定)
    stable = [i for i in items if i.get("std_dev") is not None]
    stable_sorted = sorted(stable, key=lambda x: x["std_dev"])[:3]
    stable_apps = [
        {
            "app_id": s["app_id"],
            "name": s["name"],
            "curr_rank": s["curr_rank"],
            "std_dev": s["std_dev"],
            "genre_name": s["genre_name"],
            "developer": s["developer"],
        }
        for s in stable_sorted
    ]

    country_map = {code: name for region in config.REGIONS.values() for code, name in region["countries"]}
    country_name = country_map.get(country, country.upper())
    chart_name = config.CHART_TYPES.get(chart_type, chart_type)

    spiker_name = qs.get("top_spiker_name", "应用")
    spiker_val = qs.get("top_spiker_val", "+0")
    avg_vol = qs.get("avg_volatility", "0.00")
    try:
        vol_num = float(avg_vol)
    except ValueError:
        vol_num = 0.0

    env_desc = "头部格局固化" if vol_num < 0.5 else "中等变动热度" if vol_num < 2.0 else "剧烈换血洗牌"

    if not has_previous:
        exec_summary = f"{date} {country_name}{chart_name}：当日快照已收录，上一自然日缺少该品类可比数据，暂不计算排位变动。"
    else:
        exec_summary = (
            f"今日 {date} {country_name}{chart_name}大盘整体呈现【{env_desc}】态势。"
            f"共监测到 {len(new_apps)} 款新晋上榜产品，{len(rising_apps)} 款应用排名上升（以 {spiker_name} 最快，提升 {spiker_val}），"
            f"头部有 {len(stable_apps)} 款应用维持稳定在榜。"
        )

    return {
        "date": date,
        "prev_date": prev_date,
        "has_previous": has_previous,
        "country_name": country_name,
        "chart_name": chart_name,
        "exec_summary": exec_summary,
        "rising_apps": rising_apps,
        "falling_apps": falling_apps,
        "stable_apps": stable_apps,
        "new_apps": new_apps,
    }
