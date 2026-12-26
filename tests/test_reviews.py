import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import collect_reviews  # noqa: E402
import daily_io  # noqa: E402
import hydrate_window_db  # noqa: E402
from appstore_top30 import db, export_static, reviews  # noqa: E402

SAMPLE_IOS_XML = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns:im="http://itunes.apple.com/rss" xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>14955590006</id>
    <title>Great AI</title>
    <content type="text">Helps me every single day!</content>
    <im:voteSum>2</im:voteSum>
    <im:voteCount>3</im:voteCount>
    <im:rating>5</im:rating>
    <updated>2026-12-24T21:10:51-07:00</updated>
    <im:version>1.2026.342</im:version>
    <author><name>Alice</name></author>
    <content type="html">&lt;b&gt;Ignored HTML&lt;/b&gt;</content>
  </entry>
  <entry>
    <id>14955566063</id>
    <title>Broken</title>
    <content type="text">Crashes on launch</content>
    <im:voteSum>0</im:voteSum>
    <im:voteCount>1</im:voteCount>
    <im:rating>1</im:rating>
    <updated>2026-12-24T20:59:51-07:00</updated>
    <im:version>1.2026.342</im:version>
    <author><name>Bob</name></author>
  </entry>
  <entry>
    <id>missing-rating</id>
    <title>Should skip</title>
  </entry>
</feed>
"""


def _make_play_reviews_payload() -> str:
    rev_with_reply = [
        "uuid-1",
        ["Carol", None],
        2,
        None,
        "Too many ads",
        [1798187370, 0],
        4,
        ["Support", "Thanks for feedback!", [1798190000, 0]],
        None,
        None,
        "2.1.0",
    ]
    rev_no_reply = [
        "uuid-2",
        ["Dave", None],
        5,
        None,
        "Works smoothly",
        [1798188000, 0],
        0,
        None,
        None,
        None,
        "2.1.0",
    ]
    inner = [[rev_with_reply, rev_no_reply]]
    line = json.dumps([["wrb.fr", "UsvDTd", json.dumps(inner)]])
    return ")]}'\n\n" + str(len(line)) + "\n" + line + "\n25\n"


def _ios_row(app_id: int, rank: int, name: str) -> dict:
    return {
        "app_id": app_id,
        "rank": rank,
        "name": name,
        "developer": "Dev",
        "bundle_id": f"com.test.{app_id}",
        "icon_url": "https://img/i.png",
        "price_amount": 0.0,
        "currency": "USD",
        "rating": 4.0,
        "rating_count": 100,
    }


class ReviewsTest(unittest.TestCase):
    def test_parse_ios_reviews_xml(self):
        parsed = reviews.parse_ios_reviews_xml(SAMPLE_IOS_XML)
        self.assertEqual(len(parsed), 2)
        first, second = parsed
        self.assertEqual(first["review_id"], "14955590006")
        self.assertEqual(first["rating"], 5)
        self.assertEqual(first["title"], "Great AI")
        self.assertEqual(first["content"], "Helps me every single day!")
        self.assertEqual(first["author"], "Alice")
        self.assertEqual(first["version"], "1.2026.342")
        self.assertEqual(first["vote_count"], 3)
        self.assertEqual(second["review_id"], "14955566063")
        self.assertEqual(second["rating"], 1)
        self.assertEqual(second["content"], "Crashes on launch")
        self.assertEqual(reviews.parse_ios_reviews_xml(""), [])

    def test_parse_play_reviews_response(self):
        parsed = reviews.parse_play_reviews_response(_make_play_reviews_payload())
        self.assertEqual(len(parsed), 2)
        r1, r2 = parsed
        self.assertEqual(r1["review_id"], "uuid-1")
        self.assertEqual(r1["author"], "Carol")
        self.assertEqual(r1["rating"], 2)
        self.assertEqual(r1["content"], "Too many ads")
        self.assertEqual(r1["vote_count"], 4)
        self.assertEqual(r1["version"], "2.1.0")
        self.assertEqual(r1["reply_content"], "Thanks for feedback!")
        self.assertTrue(r1["created_at"].endswith("+00:00"))
        self.assertTrue(r1["reply_at"].endswith("+00:00"))
        self.assertEqual(r2["review_id"], "uuid-2")
        self.assertEqual(r2["rating"], 5)
        self.assertEqual(r2["reply_content"], "")
        self.assertEqual(r2["reply_at"], "")

    def test_select_review_targets_priority_and_freshness(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "targets.db"
            db.init_db(db_path)
            conn = db.connect(db_path)
            try:
                with conn:
                    # Day 1 baseline (us overall)
                    db.replace_snapshot(
                        conn, "2026-12-25", "north_america", "us", "free", "36", "总榜",
                        [
                            _ios_row(1, 1, "Fresh Steady"),
                            _ios_row(2, 2, "Stale Steady"),
                            _ios_row(3, 10, "Spiking Mover"),
                            _ios_row(4, 4, "Already Today"),
                        ],
                        "t1",
                    )
                    # Day 2: 3 jumps 10->3 (+7), 5 is brand-new, 6 is unseen steady, 7 is non-core tail
                    db.replace_snapshot(
                        conn, "2026-12-26", "north_america", "us", "free", "36", "总榜",
                        [
                            _ios_row(1, 1, "Fresh Steady"),
                            _ios_row(2, 2, "Stale Steady"),
                            _ios_row(3, 3, "Spiking Mover"),
                            _ios_row(4, 4, "Already Today"),
                            _ios_row(5, 5, "New Entry"),
                            _ios_row(6, 6, "Unseen"),
                        ],
                        "t2",
                    )
                    # Non-core country (pl) should be excluded
                    db.replace_snapshot(
                        conn, "2026-12-26", "europe", "pl", "free", "36", "总榜",
                        [_ios_row(7, 1, "Tail App")],
                        "t2",
                    )
                    # Non-overall/non-game genre (6015) should be excluded
                    db.replace_snapshot(
                        conn, "2026-12-26", "north_america", "us", "free", "6015", "娱乐",
                        [_ios_row(8, 1, "Subgenre App")],
                        "t2",
                    )
                    # Seed summaries
                    for aid, fdate in (("1", "2026-12-24"), ("2", "2026-12-10"), ("3", "2026-12-24"), ("4", "2026-12-26")):
                        db.upsert_review_summary(
                            conn,
                            {
                                "store": "app_store",
                                "app_id": aid,
                                "country": "us",
                                "fetched_date": fdate,
                                "sample_count": 10,
                                "avg_rating": 4.0,
                                "star_counts": [1, 1, 1, 2, 5],
                                "negative_count": 2,
                                "negative_ratio": 0.2,
                                "one_star_ratio": 0.1,
                                "positive_ratio": 0.7,
                                "latest_review_at": f"{fdate}T00:00:00Z",
                                "seen_review_ids": [f"old-{aid}"],
                                "updated_at": f"{fdate}T00:00:00Z",
                            },
                        )
                # Note: app 6 is new relative to Day 1 so it is also in bucket 0;
                # give app 6 a Day 1 rank 6 so it sits cleanly in bucket 1 (unseen steady).
                with conn:
                    db.replace_snapshot(
                        conn, "2026-12-25", "north_america", "us", "free", "36", "总榜",
                        [
                            _ios_row(1, 1, "Fresh Steady"),
                            _ios_row(2, 2, "Stale Steady"),
                            _ios_row(3, 10, "Spiking Mover"),
                            _ios_row(4, 4, "Already Today"),
                            _ios_row(6, 6, "Unseen"),
                        ],
                        "t1",
                    )

                targets = reviews.select_review_targets(conn, store="app_store", date="2026-12-26", budget=10, stale_days=7)
                # Bucket 0: 3 (spiking +7), 5 (new) | Bucket 1: 6 (unseen) | Bucket 2: 2 (stale)
                # Skipped: 1 (fresh non-mover), 4 (fetched today), 7 (non-core), 8 (subgenre)
                self.assertEqual([t["app_id"] for t in targets], ["3", "5", "6", "2"])
            finally:
                conn.close()

    def test_collect_hydrate_export_incremental_dedup_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_db = tmp_path / "src.db"
            packed = tmp_path / "packed"
            daily_dir = tmp_path / "daily"
            hot_db = tmp_path / "hot.db"
            out_site = tmp_path / "site"

            db.init_db(src_db)
            conn = db.connect(src_db)
            with conn:
                db.replace_snapshot(
                    conn, "2026-12-25", "north_america", "us", "free", "36", "总榜",
                    [_ios_row(100, 1, "Review App")],
                    "2026-12-25T01:00:00Z",
                )
                db.replace_snapshot(
                    conn, "2026-12-26", "north_america", "us", "free", "36", "总榜",
                    [_ios_row(100, 1, "Review App")],
                    "2026-12-26T01:00:00Z",
                )
            conn.close()

            for d in ("2026-12-25", "2026-12-26"):
                daily_io.write_jsonl_atomic(
                    daily_dir / d / "app_store.jsonl.zst",
                    [{
                        "store": "app_store",
                        "date": d,
                        "region": "north_america",
                        "country": "us",
                        "chart_type": "free",
                        "genre_id": "36",
                        "genre_name": "总榜",
                        "fetched_at": f"{d}T01:00:00Z",
                        "rows": [_ios_row(100, 1, "Review App")],
                    }],
                )

            day1_revs = [
                {"review_id": "r1", "rating": 5, "title": "T1", "content": "Love it", "author": "A1", "version": "1.0", "vote_count": 0, "created_at": "2026-12-25T00:00:00Z", "reply_content": "", "reply_at": ""},
                {"review_id": "r2", "rating": 1, "title": "T2", "content": "Terrible", "author": "A2", "version": "1.0", "vote_count": 2, "created_at": "2026-12-25T00:10:00Z", "reply_content": "", "reply_at": ""},
            ]
            with patch.object(reviews, "fetch_ios_reviews", return_value=day1_revs):
                res1 = collect_reviews.collect_and_write(
                    db_path=src_db,
                    packed_dir=packed,
                    date="2026-12-25",
                    cache_dir=daily_dir,
                    stores=["app_store"],
                    budget=10,
                    workers=1,
                )
            self.assertEqual(res1["app_store"]["summaries"], 1)
            self.assertEqual(res1["app_store"]["new_reviews"], 2)

            # Day 2 forces re-collection (stale_days=-1) with r2 (duplicate) + r3 (new)
            day2_revs = [
                day1_revs[1],
                {"review_id": "r3", "rating": 2, "title": "T3", "content": "Needs fix", "author": "A3", "version": "1.1", "vote_count": 0, "created_at": "2026-12-26T00:05:00Z", "reply_content": "", "reply_at": ""},
            ]
            with patch.object(reviews, "fetch_ios_reviews", return_value=day2_revs):
                res2 = collect_reviews.collect_and_write(
                    db_path=src_db,
                    packed_dir=packed,
                    date="2026-12-26",
                    cache_dir=daily_dir,
                    stores=["app_store"],
                    budget=10,
                    stale_days=-1,
                    workers=1,
                )
            self.assertEqual(res2["app_store"]["summaries"], 1)
            self.assertEqual(res2["app_store"]["new_reviews"], 1)

            day2_blocks = list(daily_io.iter_jsonl(packed / "2026-12-26" / "reviews_app_store.jsonl.zst"))
            day2_raw = [b for b in day2_blocks if b.get("record_type") == "review"]
            self.assertEqual([b["review_id"] for b in day2_raw], ["r3"])

            hydrate_window_db.hydrate_window(daily_dir, hot_db, days=30)
            hconn = db.connect(hot_db)
            try:
                summaries = db.get_review_summaries(hconn, "app_store")
                s = summaries[("100", "us")]
                self.assertEqual(s["fetched_date"], "2026-12-26")
                self.assertEqual(s["sample_count"], 2)
                self.assertEqual(s["star_counts"], [1, 1, 0, 0, 0])
                self.assertEqual(s["negative_ratio"], 1.0)
                self.assertEqual(s["one_star_ratio"], 0.5)
                self.assertEqual(s["positive_ratio"], 0.0)
            finally:
                hconn.close()

            export_static.export_static_site(hot_db, out_site, dates_limit=1, keep_days=7)
            pub_path = out_site / "api" / "review_summary" / "app_store.json"
            self.assertTrue(pub_path.is_file())
            raw_pub = pub_path.read_text(encoding="utf-8")
            self.assertNotIn(", ", raw_pub)
            self.assertNotIn("Needs fix", raw_pub)
            self.assertNotIn("Terrible", raw_pub)
            self.assertNotIn("A3", raw_pub)
            pub = json.loads(raw_pub)
            entry = pub["apps"]["100"]["us"]
            self.assertEqual(entry["fetched_date"], "2026-12-26")
            self.assertEqual(entry["negative_ratio"], 1.0)
            self.assertEqual(entry["one_star_ratio"], 0.5)
            self.assertEqual(entry["positive_ratio"], 0.0)
            self.assertNotIn("seen_review_ids", entry)
            self.assertNotIn("content", entry)
            self.assertNotIn("author", entry)


if __name__ == "__main__":
    unittest.main()
