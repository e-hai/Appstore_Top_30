"""Objective day-over-day category trend analyzer backed by SQLite snapshots."""

import sqlite3

from . import config


def _heat_score(rank_no: int) -> int:
    return max(1, config.TOP_N + 1 - int(rank_no))


def _format_country_display(country_code: str) -> str:
    code = (country_code or "us").lower()
    name = config.country_name(code)
    upper = code.upper()
    return f"{name} ({upper})" if name != upper else upper


def _category_display_name(store: str, cat_id: str, raw_name: str | None) -> str:
    if store == "play":
        return config.play_category_display_name(cat_id, raw_name)
    return config.genre_display_name(cat_id, raw_name)


def _format_growth_score(heat_delta: int, seats_delta: int) -> str:
    heat_part = f"{heat_delta:+d} 热度"
    if seats_delta != 0:
        return f"{heat_part} · {seats_delta:+d} 席"
    return heat_part


def _empty_result(
    date: str,
    country_lower: str,
    country_display: str,
    store: str,
    prev_date: str | None = None,
) -> dict:
    return {
        "date": date,
        "prev_date": prev_date,
        "country": country_lower,
        "country_display": country_display,
        "store": store,
        "rising_categories": [],
        "declining_categories": [],
    }


def analyze_category_trends(
    conn: sqlite3.Connection | None,
    date: str,
    country: str = "us",
    store: str = "app_store",
) -> dict:
    """Compute top 3 rising and declining categories from real overall chart data."""
    country_lower = (country or "us").lower()
    country_display = _format_country_display(country_lower)
    store_key = "play" if store == "play" else "app_store"

    if conn is None or not date:
        return _empty_result(date, country_lower, country_display, store_key)

    if store_key == "play":
        snap_table = "play_snapshots"
        rank_table = "play_rankings"
        cat_id_col = "category_id"
        cat_name_col = "category_name"
        app_id_col = "package_name"
        overall_id = "all"
        ignored_ids = {"all", "APPLICATION"}
        parent_game_id = "GAME"
    else:
        snap_table = "snapshots"
        rank_table = "rankings"
        cat_id_col = "genre_id"
        cat_name_col = "genre_name"
        app_id_col = "app_id"
        overall_id = config.GENRE_ROOT_ID
        ignored_ids = {config.GENRE_ROOT_ID}
        parent_game_id = config.GAMES_GENRE_ID

    try:
        prev_row = conn.execute(
            f"SELECT MAX(date) FROM {snap_table} WHERE country = ? AND date < ?",
            (country_lower, date),
        ).fetchone()
        prev_date = prev_row[0] if prev_row and prev_row[0] else None
        if not prev_date:
            return _empty_result(date, country_lower, country_display, store_key)

        rows = conn.execute(
            f"""
            SELECT s.date, s.chart_type, s.{cat_id_col}, s.{cat_name_col},
                   r.rank_no, r.{app_id_col}, r.name
            FROM {rank_table} r
            JOIN {snap_table} s ON s.id = r.snapshot_id
            WHERE s.country = ? AND s.date IN (?, ?)
            """,
            (country_lower, date, prev_date),
        ).fetchall()
    except sqlite3.Error:
        return _empty_result(date, country_lower, country_display, store_key)

    leaf_best: dict[str, tuple[int, str]] = {}
    game_parent_seen: set[str] = set()
    cat_raw_names: dict[str, str] = {}
    overall_curr: dict[tuple[str, str], tuple[int, str]] = {}
    overall_prev: dict[tuple[str, str], tuple[int, str]] = {}
    curr_charts: set[str] = set()
    prev_charts: set[str] = set()

    for row in rows:
        date_val, chart_type, raw_cat_id, raw_cat_name, rank_no, raw_app_id, raw_name = row
        if raw_cat_id is None or raw_app_id is None or rank_no is None:
            continue
        cat_id = str(raw_cat_id)
        app_id = str(raw_app_id)
        rank_int = int(rank_no)
        app_name = str(raw_name or "").strip()

        if raw_cat_name and (cat_id not in cat_raw_names or date_val == date):
            cat_raw_names[cat_id] = str(raw_cat_name)

        if cat_id == overall_id:
            if date_val == date:
                curr_charts.add(chart_type)
                overall_curr[(chart_type, app_id)] = (rank_int, app_name)
            elif date_val == prev_date:
                prev_charts.add(chart_type)
                overall_prev[(chart_type, app_id)] = (rank_int, app_name)
            continue

        if cat_id in ignored_ids:
            continue
        if cat_id == parent_game_id:
            game_parent_seen.add(app_id)
            continue

        candidate = (rank_int, cat_id)
        existing = leaf_best.get(app_id)
        if existing is None or candidate < existing:
            leaf_best[app_id] = candidate

    overlapping_charts = sorted(curr_charts & prev_charts)
    if not overlapping_charts:
        return _empty_result(date, country_lower, country_display, store_key, prev_date=prev_date)

    overlapping_set = set(overlapping_charts)
    charts_zh = "、".join(config.CHART_TYPES.get(c, c) for c in overlapping_charts)

    def _primary_category(app_id: str) -> str | None:
        leaf = leaf_best.get(app_id)
        if leaf is not None:
            return leaf[1]
        if app_id in game_parent_seen:
            return parent_game_id
        return None

    stats: dict[str, dict] = {}
    all_slots = (
        {slot for slot in overall_curr if slot[0] in overlapping_set}
        | {slot for slot in overall_prev if slot[0] in overlapping_set}
    )

    for chart_type, app_id in all_slots:
        cat_id = _primary_category(app_id)
        if cat_id is None:
            continue

        curr_entry = overall_curr.get((chart_type, app_id))
        prev_entry = overall_prev.get((chart_type, app_id))

        bucket = stats.setdefault(
            cat_id,
            {
                "seats_curr": 0,
                "seats_prev": 0,
                "heat_curr": 0,
                "heat_prev": 0,
                "new_count": 0,
                "left_count": 0,
                "up_count": 0,
                "down_count": 0,
                "apps": {},
            },
        )
        app_stat = bucket["apps"].setdefault(
            app_id,
            {
                "name": "",
                "net_delta": 0,
                "best_curr_rank": None,
                "best_prev_rank": None,
            },
        )

        curr_score = 0
        prev_score = 0
        if curr_entry is not None:
            curr_rank, curr_name = curr_entry
            curr_score = _heat_score(curr_rank)
            bucket["seats_curr"] += 1
            bucket["heat_curr"] += curr_score
            if curr_name:
                app_stat["name"] = curr_name
            if app_stat["best_curr_rank"] is None or curr_rank < app_stat["best_curr_rank"]:
                app_stat["best_curr_rank"] = curr_rank
        if prev_entry is not None:
            prev_rank, prev_name = prev_entry
            prev_score = _heat_score(prev_rank)
            bucket["seats_prev"] += 1
            bucket["heat_prev"] += prev_score
            if not app_stat["name"] and prev_name:
                app_stat["name"] = prev_name
            if app_stat["best_prev_rank"] is None or prev_rank < app_stat["best_prev_rank"]:
                app_stat["best_prev_rank"] = prev_rank

        app_stat["net_delta"] += curr_score - prev_score

        if curr_entry is not None and prev_entry is None:
            bucket["new_count"] += 1
        elif curr_entry is None and prev_entry is not None:
            bucket["left_count"] += 1
        elif curr_entry is not None and prev_entry is not None:
            if curr_entry[0] < prev_entry[0]:
                bucket["up_count"] += 1
            elif curr_entry[0] > prev_entry[0]:
                bucket["down_count"] += 1

    def _pick_representative_apps(apps: dict[str, dict], rising: bool) -> list[str]:
        if rising:
            ordered = sorted(
                apps.items(),
                key=lambda item: (
                    -item[1]["net_delta"],
                    item[1]["best_curr_rank"] if item[1]["best_curr_rank"] is not None else 999,
                    item[0],
                ),
            )
        else:
            ordered = sorted(
                apps.items(),
                key=lambda item: (
                    item[1]["net_delta"],
                    item[1]["best_prev_rank"] if item[1]["best_prev_rank"] is not None else 999,
                    item[0],
                ),
            )
        names: list[str] = []
        seen: set[str] = set()
        for _app_id, info in ordered:
            name = info["name"]
            if name and name not in seen:
                seen.add(name)
                names.append(name)
                if len(names) >= 4:
                    break
        return names

    def _build_card(rank: int, cat_id: str, bucket: dict, badge_cls: str) -> dict:
        seats_curr = bucket["seats_curr"]
        seats_prev = bucket["seats_prev"]
        seats_delta = seats_curr - seats_prev
        heat_curr = bucket["heat_curr"]
        heat_prev = bucket["heat_prev"]
        heat_delta = heat_curr - heat_prev
        return {
            "rank": rank,
            "category_id": cat_id,
            "category_name": _category_display_name(store_key, cat_id, cat_raw_names.get(cat_id)),
            "growth_score": _format_growth_score(heat_delta, seats_delta),
            "badge_cls": badge_cls,
            "representative_apps": _pick_representative_apps(bucket["apps"], rising=(badge_cls == "up")),
            "summary": (
                f"总榜席位 {seats_prev} → {seats_curr}（{seats_delta:+d}），"
                f"综合热度分 {heat_prev} → {heat_curr}（{heat_delta:+d}）。"
            ),
            "recommendation": (
                f"统计口径：{prev_date} → {date} 总榜（{charts_zh}），"
                f"新进 {bucket['new_count']} 席、上升 {bucket['up_count']} 席、"
                f"下滑 {bucket['down_count']} 席、跌出 {bucket['left_count']} 席。"
            ),
            "news_reports": [],
            "heat_curr": heat_curr,
            "heat_prev": heat_prev,
            "heat_delta": heat_delta,
            "seats_curr": seats_curr,
            "seats_prev": seats_prev,
            "seats_delta": seats_delta,
        }

    rising_items = sorted(
        (
            (cat_id, bucket)
            for cat_id, bucket in stats.items()
            if (bucket["heat_curr"] - bucket["heat_prev"]) > 0
        ),
        key=lambda item: (
            -(item[1]["heat_curr"] - item[1]["heat_prev"]),
            -(item[1]["seats_curr"] - item[1]["seats_prev"]),
            -item[1]["heat_curr"],
            item[0],
        ),
    )[:3]

    declining_items = sorted(
        (
            (cat_id, bucket)
            for cat_id, bucket in stats.items()
            if (bucket["heat_curr"] - bucket["heat_prev"]) < 0
        ),
        key=lambda item: (
            item[1]["heat_curr"] - item[1]["heat_prev"],
            item[1]["seats_curr"] - item[1]["seats_prev"],
            -item[1]["heat_prev"],
            item[0],
        ),
    )[:3]

    return {
        "date": date,
        "prev_date": prev_date,
        "country": country_lower,
        "country_display": country_display,
        "store": store_key,
        "rising_categories": [
            _build_card(idx + 1, cat_id, bucket, "up")
            for idx, (cat_id, bucket) in enumerate(rising_items)
        ],
        "declining_categories": [
            _build_card(idx + 1, cat_id, bucket, "down")
            for idx, (cat_id, bucket) in enumerate(declining_items)
        ],
    }
