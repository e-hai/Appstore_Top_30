import unittest
from unittest.mock import patch

from appstore_top30 import scraper


SAMPLE_ENTRY = {
    "im:name": {"label": "Sample App"},
    "im:image": [
        {"label": "icon-53.png", "attributes": {"height": "53"}},
        {"label": "icon-100.png", "attributes": {"height": "100"}},
    ],
    "im:price": {
        "label": "Free",
        "attributes": {"amount": "0.00", "currency": "USD"},
    },
    "id": {
        "label": "https://apps.apple.com/us/app/sample/id123",
        "attributes": {"im:id": "123", "im:bundleId": "com.example.sample"},
    },
    "im:artist": {"label": "Example Developer"},
}


class ScraperTest(unittest.TestCase):
    def test_parse_feed_entry(self):
        parsed = scraper.parse_feed_entry(SAMPLE_ENTRY, rank=7)
        self.assertEqual(parsed["app_id"], 123)
        self.assertEqual(parsed["bundle_id"], "com.example.sample")
        self.assertEqual(parsed["name"], "Sample App")
        self.assertEqual(parsed["developer"], "Example Developer")
        self.assertEqual(parsed["icon_url"], "icon-100.png")
        self.assertEqual(parsed["price_amount"], 0.0)
        self.assertEqual(parsed["currency"], "USD")
        self.assertEqual(parsed["rank"], 7)

    def test_select_genres(self):
        genre_map = {
            "36": {"id": "36", "name": "App Store", "parent": None},
            "6000": {"id": "6000", "name": "Business", "parent": "36"},
            "6014": {"id": "6014", "name": "Games", "parent": "36"},
            "7001": {"id": "7001", "name": "Action", "parent": "6014"},
            "7002": {"id": "7002", "name": "Adventure", "parent": "6014"},
        }
        selected = scraper.select_genres(genre_map)
        self.assertEqual([g["id"] for g in selected], ["36", "6000", "6014", "7001", "7002"])

    def test_fetch_ratings_captures_extended_app_metadata(self):
        fake_payload = {
            "results": [
                {
                    "trackId": 6448311069,
                    "bundleId": "com.openai.chat",
                    "trackName": "ChatGPT",
                    "artistId": 1684349733,
                    "artistName": "OpenAI OpCo, LLC",
                    "sellerName": "OpenAI OpCo, LLC",
                    "sellerUrl": "https://openai.com",
                    "description": "Full official description",
                    "releaseDate": "2023-05-18T07:00:00Z",
                    "currentVersionReleaseDate": "2026-12-20T18:00:00Z",
                    "version": "1.2026.350",
                    "releaseNotes": "Bug fixes and improvements.",
                    "contentAdvisoryRating": "12+",
                    "primaryGenreName": "Productivity",
                    "genres": ["Productivity", "Reference"],
                    "genreIds": ["6007", "6006"],
                    "artworkUrl100": "https://img/icon.png",
                    "price": 0.0,
                    "currency": "USD",
                    "averageUserRating": 4.82,
                    "userRatingCount": 13000000,
                }
            ]
        }
        with patch.object(scraper, "_http_get_json", return_value=fake_payload):
            details = scraper.fetch_ratings("us", {6448311069})
        item = details[6448311069]
        self.assertEqual(item["artist_id"], "1684349733")
        self.assertEqual(item["artist_name"], "OpenAI OpCo, LLC")
        self.assertEqual(item["seller_name"], "OpenAI OpCo, LLC")
        self.assertEqual(item["seller_url"], "https://openai.com")
        self.assertEqual(item["description"], "Full official description")
        self.assertEqual(item["release_date"], "2023-05-18T07:00:00Z")
        self.assertEqual(item["current_version_release_date"], "2026-12-20T18:00:00Z")
        self.assertEqual(item["version"], "1.2026.350")
        self.assertEqual(item["release_notes"], "Bug fixes and improvements.")
        self.assertEqual(item["content_advisory_rating"], "12+")
        self.assertEqual(item["primary_genre_name"], "Productivity")
        self.assertEqual(item["genres"], ["Productivity", "Reference"])
        self.assertEqual(item["genre_ids"], ["6007", "6006"])


if __name__ == "__main__":
    unittest.main()
