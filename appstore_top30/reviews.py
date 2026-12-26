"""Targeted user review collection for Apple App Store and Google Play.

Live-verified upstream endpoints:
- Apple App Store: Atom RSS XML (the /json variant currently returns an empty feed).
  https://itunes.apple.com/{country}/rss/customerreviews/page=1/id={app_id}/sortby=mostrecent/xml
- Google Play: internal batchexecute RPC `UsvDTd` sorted by newest (2).
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date as date_type
from datetime import datetime, timedelta, timezone

from . import config, db, play_scraper, scraper

LOGGER = logging.getLogger(__name__)

ATOM_NS = "http://www.w3.org/2005/Atom"
ITUNES_NS = "http://itunes.apple.com/rss"
NS_MAP = {"atom": ATOM_NS, "im": ITUNES_NS}

REVIEW_COUNTRY_PRIORITY = ("us", "jp", "kr", "gb", "de", "fr", "ca", "au", "tw", "hk", "sg")
MAX_SEEN_REVIEW_IDS = 200


class ReviewFetchError(RuntimeError):
    pass


def review_country_rank(country: str | None) -> tuple[int, str]:
    code = (country or "").lower()
    if code in REVIEW_COUNTRY_PRIORITY:
        return (REVIEW_COUNTRY_PRIORITY.index(code), code)
    if code in config.CORE_COUNTRY_CODES:
        return (20, code)
    return (30, code)


def _epoch_to_iso(seconds) -> str:
    try:
        return datetime.fromtimestamp(float(seconds), tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def _xml_text(elem: ET.Element, tag: str) -> str:
    node = elem.find(tag, NS_MAP)
    if node is None or node.text is None:
        return ""
    return node.text.strip()


def parse_ios_reviews_xml(xml_text: str) -> list[dict]:
    """Parse Apple App Store Atom RSS XML reviews into normalized dicts."""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ReviewFetchError(f"invalid iOS reviews XML: {exc}") from exc

    reviews: list[dict] = []
    for entry in root.findall("atom:entry", NS_MAP):
        review_id = _xml_text(entry, "atom:id")
        rating_raw = _xml_text(entry, "im:rating")
        if not review_id or not rating_raw:
            continue
        try:
            rating = int(rating_raw)
        except ValueError:
            continue
        if not 1 <= rating <= 5:
            continue

        content_text = ""
        for c_node in entry.findall("atom:content", NS_MAP):
            if c_node.attrib.get("type") == "text":
                content_text = (c_node.text or "").strip()
                break

        vote_raw = _xml_text(entry, "im:voteCount")
        try:
            vote_count = int(vote_raw) if vote_raw else 0
        except ValueError:
            vote_count = 0

        author = ""
        author_node = entry.find("atom:author/atom:name", NS_MAP)
        if author_node is not None and author_node.text:
            author = author_node.text.strip()

        reviews.append({
            "review_id": review_id,
            "rating": rating,
            "title": _xml_text(entry, "atom:title"),
            "content": content_text,
            "author": author,
            "version": _xml_text(entry, "im:version"),
            "vote_count": vote_count,
            "created_at": _xml_text(entry, "atom:updated"),
            "reply_content": "",
            "reply_at": "",
        })
    return reviews


def fetch_ios_reviews(app_id: str, country: str = "us", limit: int = 50) -> list[dict]:
    """Fetch newest App Store reviews for one app in one storefront (Atom XML)."""
    cc = (country or "us").lower()
    url = (
        f"https://itunes.apple.com/{cc}/rss/customerreviews"
        f"/page=1/id={urllib.parse.quote(str(app_id))}/sortby=mostrecent/xml"
    )
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            scraper.RATE_LIMITER.wait()
            req = urllib.request.Request(url, headers={"User-Agent": scraper.USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            return parse_ios_reviews_xml(body)[:limit]
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ReviewFetchError) as exc:
            last_error = exc
            time.sleep(scraper._backoff_seconds(attempt, exc))
    raise ReviewFetchError(f"failed to fetch iOS reviews for {app_id} ({cc}): {last_error}")


def parse_play_reviews_response(text: str) -> list[dict]:
    """Parse Google Play batchexecute `UsvDTd` response into normalized review dicts."""
    lines = text.split("\n")
    if len(lines) < 4:
        raise ReviewFetchError("unexpected Google Play reviews batchexecute response")
    try:
        outer = json.loads(lines[3])
        inner_str = outer[0][2]
        if not inner_str:
            return []
        payload = json.loads(inner_str)
    except (json.JSONDecodeError, IndexError, TypeError) as exc:
        raise ReviewFetchError(f"failed to decode Play reviews payload: {exc}") from exc

    raw_reviews = payload[0] if isinstance(payload, list) and payload and isinstance(payload[0], list) else []
    reviews: list[dict] = []
    for rev in raw_reviews:
        if not isinstance(rev, list) or len(rev) < 5:
            continue
        review_id = rev[0]
        rating_raw = rev[2]
        if not isinstance(review_id, str) or not review_id or rating_raw is None:
            continue
        try:
            rating = int(rating_raw)
        except (TypeError, ValueError):
            continue
        if not 1 <= rating <= 5:
            continue

        author_node = rev[1]
        author = str(author_node[0]) if isinstance(author_node, list) and author_node and author_node[0] else ""
        content = str(rev[4] or "").strip() if len(rev) > 4 and rev[4] is not None else ""

        ts_node = rev[5] if len(rev) > 5 else None
        created_at = _epoch_to_iso(ts_node[0]) if isinstance(ts_node, list) and ts_node else ""

        vote_raw = rev[6] if len(rev) > 6 else 0
        try:
            vote_count = int(vote_raw) if vote_raw is not None else 0
        except (TypeError, ValueError):
            vote_count = 0

        reply_content = ""
        reply_at = ""
        reply_node = rev[7] if len(rev) > 7 else None
        if isinstance(reply_node, list) and len(reply_node) >= 2:
            if reply_node[1] is not None:
                reply_content = str(reply_node[1]).strip()
            if len(reply_node) >= 3 and isinstance(reply_node[2], list) and reply_node[2]:
                reply_at = _epoch_to_iso(reply_node[2][0])

        version_raw = rev[10] if len(rev) > 10 else None
        version = str(version_raw) if version_raw else ""

        reviews.append({
            "review_id": review_id,
            "rating": rating,
            "title": "",
            "content": content,
            "author": author,
            "version": version,
            "vote_count": vote_count,
            "created_at": created_at,
            "reply_content": reply_content,
            "reply_at": reply_at,
        })
    return reviews


def fetch_play_reviews(package_name: str, country: str = "us", limit: int = 50) -> list[dict]:
    """Fetch newest Google Play reviews for one package in one storefront."""
    cc = (country or "us").lower()
    hl = urllib.parse.quote(config.play_language(cc))
    inner_arg = json.dumps(
        [None, None, [2, 2, [int(limit), None, None], None, []], [str(package_name), 7]],
        separators=(",", ":"),
    )
    outer_req = json.dumps([[["UsvDTd", inner_arg, None, "generic"]]], separators=(",", ":"))
    body = "f.req=" + urllib.parse.quote(outer_req, safe="")
    url = (
        f"{play_scraper.BATCH_ENDPOINT}?rpcids=UsvDTd"
        f"&source-path=%2Fstore%2Fapps%2Fdetails&hl={hl}&gl={cc}&rt=c"
    )
    try:
        resp_text = play_scraper._http_post(url, body, timeout=20, retries=2)
    except play_scraper.FetchError as exc:
        raise ReviewFetchError(f"failed to fetch Play reviews for {package_name} ({cc}): {exc}") from exc
    return parse_play_reviews_response(resp_text)[:limit]


def build_review_summary(
    store: str,
    app_id: str,
    country: str,
    date: str,
    reviews: list[dict],
    existing_seen_ids: list[str] | None = None,
    updated_at: str = "",
) -> tuple[dict, list[dict]]:
    """Compute sentiment summary and filter out previously seen review IDs."""
    star_counts = [0, 0, 0, 0, 0]
    rating_sum = 0
    latest_at = ""
    for rev in reviews:
        r = int(rev["rating"])
        if 1 <= r <= 5:
            star_counts[r - 1] += 1
            rating_sum += r
        ts = str(rev.get("created_at") or "")
        if ts and ts > latest_at:
            latest_at = ts

    sample_count = len(reviews)
    negative_count = star_counts[0] + star_counts[1]
    positive_count = star_counts[3] + star_counts[4]

    if sample_count > 0:
        avg_rating = round(rating_sum / sample_count, 2)
        negative_ratio = round(negative_count / sample_count, 4)
        one_star_ratio = round(star_counts[0] / sample_count, 4)
        positive_ratio = round(positive_count / sample_count, 4)
    else:
        avg_rating = None
        negative_ratio = None
        one_star_ratio = None
        positive_ratio = None

    prior_ids = list(existing_seen_ids or [])
    prior_set = set(prior_ids)
    new_reviews: list[dict] = []
    fresh_ids: list[str] = []
    for rev in reviews:
        rid = str(rev["review_id"])
        fresh_ids.append(rid)
        if rid not in prior_set:
            prior_set.add(rid)
            tagged = {
                "record_type": "review",
                "store": store,
                "app_id": str(app_id),
                "country": country.lower(),
                "collected_date": date,
                **rev,
            }
            new_reviews.append(tagged)

    # Keep newest IDs first, then prior IDs, capped for compact summary storage.
    seen_merged: list[str] = []
    seen_dedup: set[str] = set()
    for rid in fresh_ids + prior_ids:
        if rid and rid not in seen_dedup:
            seen_dedup.add(rid)
            seen_merged.append(rid)
            if len(seen_merged) >= MAX_SEEN_REVIEW_IDS:
                break

    summary = {
        "record_type": "review_summary",
        "store": store,
        "app_id": str(app_id),
        "country": country.lower(),
        "fetched_date": date,
        "sample_count": sample_count,
        "avg_rating": avg_rating,
        "star_counts": star_counts,
        "negative_count": negative_count,
        "negative_ratio": negative_ratio,
        "one_star_ratio": one_star_ratio,
        "positive_ratio": positive_ratio,
        "latest_review_at": latest_at,
        "seen_review_ids": seen_merged,
        "updated_at": updated_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return summary, new_reviews


def select_review_targets(
    conn,
    store: str,
    date: str,
    budget: int = 300,
    stale_days: int = 7,
) -> list[dict]:
    """Select prioritized (app_id, country) targets from core overall & games Top 30."""
    if budget <= 0:
        return []

    if store == "play":
        snap_table, rank_table = "play_snapshots", "play_rankings"
        cat_col, app_col = "category_id", "package_name"
        allowed_genres = ("all", "GAME")
    else:
        snap_table, rank_table = "snapshots", "rankings"
        cat_col, app_col = "genre_id", "app_id"
        allowed_genres = (config.GENRE_ROOT_ID, config.GAMES_GENRE_ID)

    core_countries = sorted(config.CORE_COUNTRY_CODES)
    c_ph = ",".join("?" for _ in core_countries)
    g_ph = ",".join("?" for _ in allowed_genres)

    curr_rows = conn.execute(
        f"""
        SELECT s.country, s.chart_type, s.{cat_col}, r.{app_col}, r.rank_no
        FROM {rank_table} r
        JOIN {snap_table} s ON s.id = r.snapshot_id
        WHERE s.date = ?
          AND s.country IN ({c_ph})
          AND s.{cat_col} IN ({g_ph})
        """,
        (date, *core_countries, *allowed_genres),
    ).fetchall()
    if not curr_rows:
        return []

    prev_date = db.get_previous_date(conn, date, store=store)
    prev_ranks: dict[tuple[str, str, str, str], int] = {}
    prev_charts: set[tuple[str, str, str]] = set()
    if prev_date:
        prev_rows = conn.execute(
            f"""
            SELECT s.country, s.chart_type, s.{cat_col}, r.{app_col}, r.rank_no
            FROM {rank_table} r
            JOIN {snap_table} s ON s.id = r.snapshot_id
            WHERE s.date = ?
              AND s.country IN ({c_ph})
              AND s.{cat_col} IN ({g_ph})
            """,
            (prev_date, *core_countries, *allowed_genres),
        ).fetchall()
        for p_country, p_chart, p_genre, p_app, p_rank in prev_rows:
            chart_key = (str(p_country).lower(), str(p_chart), str(p_genre))
            prev_charts.add(chart_key)
            prev_ranks[(*chart_key, str(p_app))] = int(p_rank)

    # Aggregate best signals per (app_id, country)
    pair_info: dict[tuple[str, str], dict] = {}
    for c_country, c_chart, c_genre, c_app, c_rank in curr_rows:
        country = str(c_country).lower()
        chart = str(c_chart)
        genre = str(c_genre)
        app_id = str(c_app)
        rank_no = int(c_rank)
        chart_key = (country, chart, genre)
        is_new = False
        rank_change = 0
        if chart_key in prev_charts:
            prev_r = prev_ranks.get((*chart_key, app_id))
            if prev_r is None:
                is_new = True
            else:
                rank_change = prev_r - rank_no

        info = pair_info.setdefault(
            (app_id, country),
            {"is_new": False, "max_rank_change": 0, "best_rank": rank_no},
        )
        if is_new:
            info["is_new"] = True
        if rank_change > info["max_rank_change"]:
            info["max_rank_change"] = rank_change
        if rank_no < info["best_rank"]:
            info["best_rank"] = rank_no

    existing_map = db.get_review_summaries(conn, store)
    cutoff = (date_type.fromisoformat(date) - timedelta(days=stale_days)).isoformat()

    candidates: list[tuple[tuple, dict]] = []
    for (app_id, country), info in pair_info.items():
        existing = existing_map.get((app_id, country))
        if existing and existing["fetched_date"] == date:
            continue
        mover = info["is_new"] or info["max_rank_change"] >= 3
        if mover:
            bucket = 0
        elif existing is None:
            bucket = 1
        elif existing["fetched_date"] < cutoff:
            bucket = 2
        else:
            continue

        sort_key = (bucket, review_country_rank(country), info["best_rank"], app_id)
        candidates.append((
            sort_key,
            {
                "store": store,
                "app_id": app_id,
                "country": country,
                "existing_seen_ids": existing["seen_review_ids"] if existing else [],
            },
        ))

    candidates.sort(key=lambda item: item[0])
    return [item[1] for item in candidates[:budget]]


def collect_store_reviews(
    conn,
    store: str,
    date: str,
    budget: int = 300,
    stale_days: int = 7,
    limit: int = 50,
    workers: int = 2,
    max_seconds: float = 240.0,
) -> tuple[list[dict], list[dict]]:
    """Collect incremental reviews & sentiment summaries for one store."""
    targets = select_review_targets(conn, store=store, date=date, budget=budget, stale_days=stale_days)
    if not targets:
        return [], []

    fetcher = fetch_play_reviews if store == "play" else fetch_ios_reviews
    worker_count = max(1, workers)
    batch_size = worker_count * 4
    deadline = time.monotonic() + max_seconds
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    all_summaries: list[dict] = []
    all_new_reviews: list[dict] = []

    def _run_one(target: dict) -> tuple[dict, list[dict] | None, Exception | None]:
        try:
            revs = fetcher(target["app_id"], country=target["country"], limit=limit)
            return target, revs, None
        except Exception as exc:  # noqa: BLE001 - single app error must not abort batch
            return target, None, exc

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        for start in range(0, len(targets), batch_size):
            if time.monotonic() >= deadline:
                LOGGER.info(
                    "%s review collection hit soft deadline (%.0fs); completed %d/%d",
                    store,
                    max_seconds,
                    len(all_summaries),
                    len(targets),
                )
                break
            chunk = targets[start : start + batch_size]
            futures = [executor.submit(_run_one, t) for t in chunk]
            batch_summaries: list[dict] = []
            for future in as_completed(futures):
                target, revs, err = future.result()
                if err is not None or revs is None:
                    LOGGER.warning(
                        "review fetch failed (%s %s/%s): %s",
                        store,
                        target["app_id"],
                        target["country"],
                        err,
                    )
                    continue
                summary, new_revs = build_review_summary(
                    store=store,
                    app_id=target["app_id"],
                    country=target["country"],
                    date=date,
                    reviews=revs,
                    existing_seen_ids=target["existing_seen_ids"],
                    updated_at=now_iso,
                )
                batch_summaries.append(summary)
                all_new_reviews.extend(new_revs)

            if batch_summaries:
                with conn:
                    for summary in batch_summaries:
                        db.upsert_review_summary(conn, summary)
                all_summaries.extend(batch_summaries)

    return all_summaries, all_new_reviews
