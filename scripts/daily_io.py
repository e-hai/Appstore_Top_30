"""Streaming JSONL + zstd/gzip I/O helpers for daily partitioned storage.

Zero external Python dependencies: uses the system `zstd` CLI for `.jsonl.zst`
streams and checks exit codes strictly so truncated archives never pass silently.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Iterable, Iterator

DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STORE_SUFFIXES = (".jsonl.zst", ".jsonl.gz", ".jsonl")


def iter_jsonl(path: Path) -> Iterator[dict]:
    """Yield parsed JSON objects from a `.jsonl`, `.jsonl.gz`, or `.jsonl.zst` file."""
    name = path.name
    if name.endswith(".zst"):
        proc = subprocess.Popen(
            ["zstd", "-dc", "--", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None
        assert proc.stderr is not None
        try:
            for raw_line in proc.stdout:
                line = raw_line.decode("utf-8").strip()
                if line:
                    yield json.loads(line)
        except Exception:
            proc.kill()
            proc.wait()
            raise
        finally:
            proc.stdout.close()
        stderr_bytes = proc.stderr.read()
        proc.stderr.close()
        rc = proc.wait()
        if rc != 0:
            err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"zstd decompression failed for {path} (exit {rc}): {err_msg}")
    elif name.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if line:
                    yield json.loads(line)
    else:
        with path.open("r", encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if line:
                    yield json.loads(line)


def write_jsonl_atomic(path: Path, blocks: Iterable[dict]) -> int:
    """Stream JSON blocks to `path` atomically, compressing via zstd/gzip as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    count = 0
    try:
        if path.name.endswith(".zst"):
            proc = subprocess.Popen(
                ["zstd", "-T0", "-3", "-f", "-q", "-o", str(tmp_path)],
                stdin=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            assert proc.stdin is not None
            assert proc.stderr is not None
            try:
                for block in blocks:
                    payload = (json.dumps(block, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                    proc.stdin.write(payload)
                    count += 1
                proc.stdin.close()
            except Exception:
                proc.kill()
                proc.wait()
                raise
            stderr_bytes = proc.stderr.read()
            proc.stderr.close()
            rc = proc.wait()
            if rc != 0:
                err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"zstd compression failed for {path} (exit {rc}): {err_msg}")
        elif path.name.endswith(".gz"):
            with gzip.open(tmp_path, "wt", encoding="utf-8", compresslevel=6) as handle:
                for block in blocks:
                    handle.write(json.dumps(block, ensure_ascii=False, separators=(",", ":")) + "\n")
                    count += 1
        else:
            with tmp_path.open("w", encoding="utf-8") as handle:
                for block in blocks:
                    handle.write(json.dumps(block, ensure_ascii=False, separators=(",", ":")) + "\n")
                    count += 1

        os.replace(tmp_path, path)
        return count
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def find_store_file(day_dir: Path, store: str) -> Path | None:
    """Return the first existing store archive/file inside `day_dir`."""
    for suffix in STORE_SUFFIXES:
        candidate = day_dir / f"{store}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def find_meta_file(day_dir: Path, store: str) -> Path | None:
    """Return the first existing app metadata archive/file inside `day_dir`."""
    for suffix in STORE_SUFFIXES:
        candidate = day_dir / f"app_meta_{store}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def find_reviews_file(day_dir: Path, store: str) -> Path | None:
    """Return the first existing review archive/file inside `day_dir`."""
    for suffix in STORE_SUFFIXES:
        candidate = day_dir / f"reviews_{store}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def list_daily_dates(daily_dir: Path) -> list[str]:
    """Return sorted `YYYY-MM-DD` directory names containing at least one store file."""
    if not daily_dir.is_dir():
        return []
    dates: list[str] = []
    for entry in daily_dir.iterdir():
        if not entry.is_dir() or not DATE_DIR_RE.match(entry.name):
            continue
        if find_store_file(entry, "app_store") is not None or find_store_file(entry, "play") is not None:
            dates.append(entry.name)
    return sorted(dates)
