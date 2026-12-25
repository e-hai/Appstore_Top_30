#!/usr/bin/env python3
"""Merge shard JSONL files into compressed per-day store partitions.

Reads one or more shard JSONL/JSONL.ZST files produced by `dump_batch.py`,
deduplicates snapshots by natural key `(region, country, chart_type, list_id)`
keeping the latest `fetched_at`, sorts deterministically, and writes:
  <out_dir>/<YYYY-MM-DD>/app_store.jsonl.zst
  <out_dir>/<YYYY-MM-DD>/play.jsonl.zst
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import daily_io  # noqa: E402
from appstore_top30 import db  # noqa: E402


def _meta_to_block(rec: dict) -> dict:
    return db.meta_record_to_block(rec)


def _normalize_rows(rows: list[dict]) -> list[dict]:
    """Deduplicate by rank (keeping last seen) and sort ascending by integer rank."""
    by_rank: dict[int, dict] = {}
    for row in rows:
        rank = int(row["rank"])
        normalized = dict(row)
        normalized["rank"] = rank
        normalized["app_id"] = str(row["app_id"])
        by_rank[rank] = normalized
    return [by_rank[r] for r in sorted(by_rank)]


def _block_list_id(block: dict) -> str:
    if block["store"] == "play":
        return str(block["category_id"])
    return str(block["genre_id"])


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.{os.getpid()}")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def pack_shards(
    inputs: list[Path],
    out_dir: Path,
    cache_dir: Path | None = None,
    dates_out: Path | None = None,
) -> dict[str, dict[str, tuple[int, int, int]]]:
    """Merge shard files into `<out_dir>/<date>/<store>.jsonl.zst`.

    Returns `{date: {store: (snapshot_count, entry_count, bytes_written)}}`.
    """
    # grouped[(date, store)][(region, country, chart_type, list_id)] = block
    grouped: dict[tuple[str, str], dict[tuple[str, str, str, str], dict]] = {}
    meta_grouped: dict[tuple[str, str], dict[str, dict]] = {}
    total_valid = 0

    for path in inputs:
        if not path.is_file():
            print(f"[warn] skipping missing shard input: {path}", file=sys.stderr)
            continue
        for block in daily_io.iter_jsonl(path):
            if block.get("record_type") == "app_meta":
                app_id = str(block.get("app_id") or "")
                if not app_id:
                    continue
                store = block.get("store") or "app_store"
                if store not in ("app_store", "play"):
                    raise ValueError(f"Unknown store {store!r} in {path}")
                date = str(block.get("date") or block.get("snapshot_date") or "")
                if not date:
                    continue
                meta_bucket = meta_grouped.setdefault((date, store), {})
                meta_bucket[app_id] = db.merge_canonical_app_metadata(meta_bucket.get(app_id), block)
                continue

            rows = block.get("rows") or []
            if not rows:
                continue
            store = block.get("store")
            if store not in ("app_store", "play"):
                raise ValueError(f"Unknown store {store!r} in {path}")
            date = str(block["date"])
            list_id = _block_list_id(block)
            nat_key = (str(block["region"]), str(block["country"]), str(block["chart_type"]), list_id)

            bucket = grouped.setdefault((date, store), {})
            existing = bucket.get(nat_key)
            fetched_at = str(block.get("fetched_at") or "")
            if existing is None or fetched_at >= str(existing.get("fetched_at") or ""):
                cleaned = dict(block)
                cleaned["rows"] = _normalize_rows(rows)
                bucket[nat_key] = cleaned
            total_valid += 1

    if total_valid == 0:
        raise RuntimeError("No non-empty snapshot blocks found across shard inputs")

    summary: dict[str, dict[str, tuple[int, int, int]]] = {}
    all_dates = sorted({date for date, _ in grouped} | {date for date, _ in meta_grouped})

    for date in all_dates:
        summary[date] = {}
        for store in ("app_store", "play"):
            bucket = grouped.get((date, store))
            if bucket:
                ordered_keys = sorted(bucket.keys(), key=lambda k: (k[1], k[2], k[3], k[0]))
                ordered_blocks = [bucket[k] for k in ordered_keys]
                entries = sum(len(b["rows"]) for b in ordered_blocks)

                target = out_dir / date / f"{store}.jsonl.zst"
                written = daily_io.write_jsonl_atomic(target, ordered_blocks)
                size_bytes = target.stat().st_size
                summary[date][store] = (written, entries, size_bytes)

                if cache_dir is not None:
                    cache_target = cache_dir / date / f"{store}.jsonl.zst"
                    _atomic_copy(target, cache_target)

            meta_bucket = meta_grouped.get((date, store))
            if meta_bucket:
                meta_blocks = [_meta_to_block(meta_bucket[aid]) for aid in sorted(meta_bucket)]
                meta_target = out_dir / date / f"app_meta_{store}.jsonl.zst"
                daily_io.write_jsonl_atomic(meta_target, meta_blocks)
                if cache_dir is not None:
                    _atomic_copy(meta_target, cache_dir / date / f"app_meta_{store}.jsonl.zst")

        if cache_dir is not None:
            marker = cache_dir / date / ".synced"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("packed\n", encoding="utf-8")

    if dates_out is not None:
        dates_out.parent.mkdir(parents=True, exist_ok=True)
        dates_out.write_text("\n".join(all_dates) + "\n", encoding="utf-8")

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pack shard JSONL files into daily .jsonl.zst files")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for packed daily folders")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Optional daily cache directory to update")
    parser.add_argument("--dates-out", type=Path, default=None, help="Optional path to write packed YYYY-MM-DD list")
    parser.add_argument("inputs", nargs="+", type=Path, help="Input shard JSONL/JSONL.ZST files")
    args = parser.parse_args(argv)

    summary = pack_shards(
        inputs=args.inputs,
        out_dir=args.out_dir,
        cache_dir=args.cache_dir,
        dates_out=args.dates_out,
    )
    for date in sorted(summary):
        parts = []
        for store in ("app_store", "play"):
            if store in summary[date]:
                snaps, entries, sz = summary[date][store]
                parts.append(f"{store}: {snaps} snaps / {entries} entries ({sz / 1024 / 1024:.2f} MB)")
        print(f"Packed {date}: " + "; ".join(parts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
