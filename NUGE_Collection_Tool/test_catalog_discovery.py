from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import nuge_tool as core
import nuge_catalog_discovery as catalog


class CatalogDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / "data"
        self.reports = self.root / "reports"
        self.data.mkdir()
        self.reports.mkdir()
        self.sources_path = self.data / "sources.json"
        self.wishlist = [
            {
                "id": "pokemon-red-gba",
                "title": "Pokemon Red",
                "aliases": ["Pokémon Red"],
                "platform": "GameBoyAdvance",
                "distribution_type": "unspecified",
            },
            {
                "id": "pokemon-blue-gba",
                "title": "Pokemon Blue",
                "aliases": ["Pokémon Blue"],
                "platform": "GameBoyAdvance",
                "distribution_type": "unspecified",
            },
        ]
        self.source = {
            "id": "fixture-source",
            "url": "https://example.test/",
            "label": "fixture",
            "authorized_by_user": True,
            "enabled": True,
        }
        self.sources_path.write_text(json.dumps({"sources": [self.source]}), encoding="utf-8")

    @staticmethod
    def result(url, content_type, body, headers=None):
        return core.FetchResult(
            status=200,
            final_url=url,
            headers={"content-type": content_type, **(headers or {})},
            data=body,
        )

    def run_scan(self, fetcher_class, config=None):
        with patch.object(core, "DATA_DIR", self.data), \
             patch.object(core, "REPORT_DIR", self.reports), \
             patch.object(core, "SOURCES_PATH", self.sources_path), \
             patch.object(core, "load_wishlist", return_value=self.wishlist), \
             patch.object(core, "SafeFetcher", fetcher_class):
            with redirect_stdout(StringIO()):
                return catalog.scan_catalog_sources(core, config or {
                    "catalog_cache_ttl_hours": 24,
                    "catalog_max_wp_pages": 3,
                    "catalog_max_sitemap_files": 4,
                    "catalog_max_index_pages": 3,
                    "catalog_max_requests_per_source": 20,
                    "catalog_request_delay_ms": 0,
                    "catalog_request_timeout_seconds": 5,
                })

    def test_wordpress_rest_indexes_posts_without_following_game_files(self):
        requests = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requests.append(url)
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/wp-json/wp/v2/posts":
                    page = int(core.urllib.parse.parse_qs(parsed.query)["page"][0])
                    items = [
                        {
                            "title": {"rendered": "Pokemon Red"},
                            "link": "https://example.test/pokemon-red/",
                            "slug": "pokemon-red",
                            "excerpt": {"rendered": "Game catalog entry"},
                        },
                        {
                            "title": {"rendered": "Unrelated Review"},
                            "link": "https://example.test/review/",
                            "slug": "review",
                            "excerpt": {"rendered": "Not a wishlist title"},
                        },
                    ] if page == 1 else [
                        {
                            "title": {"rendered": "Pokemon Blue"},
                            "link": "https://example.test/pokemon-blue/",
                            "slug": "pokemon-blue",
                            "excerpt": {"rendered": "Another catalog entry"},
                        }
                    ]
                    headers = {"x-wp-totalpages": "2"}
                    return CatalogDiscoveryTests.result(url, "application/json", json.dumps(items).encode(), headers)
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher)
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        titles = {item["game_title"] for item in index["entries"]}
        self.assertEqual(titles, {"Pokemon Red", "Pokemon Blue"})
        self.assertEqual(summaries[0]["wordpress_records_examined"], 3)
        self.assertEqual(summaries[0]["matches"], 2)
        self.assertEqual(len(requests), 2)
        # The index stores listing page URLs, never direct binary download URLs.
        self.assertTrue(all(url.endswith("/") for item in index["entries"] for url in item["page_urls"]))
        self.assertTrue(all(item["status"] == "catalog_only" for item in index["entries"]))

    def test_sitemap_slug_matches_only_exact_wishlist_titles_and_skips_external_hosts(self):
        requests = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requests.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/wp-json/wp/v2/posts":
                    raise core.SafeNetworkError("not wordpress")
                if path == "/robots.txt":
                    return CatalogDiscoveryTests.result(url, "text/plain",
                        b"Sitemap: https://example.test/post-sitemap.xml\n")
                if path == "/post-sitemap.xml":
                    xml = (
                        '<urlset><url><loc>https://example.test/pokemon-red/</loc></url>'
                        '<url><loc>https://example.test/about/</loc></url>'
                        '<url><loc>https://cdn.example.test/pokemon-blue/</loc></url></urlset>'
                    ).encode()
                    return CatalogDiscoveryTests.result(url, "application/xml", xml)
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher)
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual({item["game_title"] for item in index["entries"]}, {"Pokemon Red"})
        self.assertEqual(summaries[0]["external_urls_skipped"], 1)
        self.assertNotIn("cdn.example.test", "\n".join(requests))
        self.assertEqual(summaries[0]["sitemap_page_urls_seen"], 2)

    def test_incomplete_wordpress_pagination_falls_back_to_sitemap(self):
        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/wp-json/wp/v2/posts":
                    page = int(core.urllib.parse.parse_qs(parsed.query)["page"][0])
                    if page == 1:
                        items = [{
                            "title": {"rendered": "Pokemon Red"},
                            "link": "https://example.test/pokemon-red/",
                            "slug": "pokemon-red",
                            "excerpt": {"rendered": "Catalog record"},
                        }]
                        return CatalogDiscoveryTests.result(
                            url, "application/json", json.dumps(items).encode(),
                            {"x-wp-totalpages": "2"},
                        )
                    raise core.SafeNetworkError("simulated page-two timeout")
                if parsed.path == "/robots.txt":
                    return CatalogDiscoveryTests.result(
                        url, "text/plain",
                        b"Sitemap: https://example.test/post-sitemap.xml\n",
                    )
                if parsed.path == "/post-sitemap.xml":
                    xml = (
                        "<urlset><url><loc>https://example.test/pokemon-blue/</loc></url></urlset>"
                    ).encode()
                    return CatalogDiscoveryTests.result(url, "application/xml", xml)
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher)
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual({item["game_title"] for item in index["entries"]}, {"Pokemon Red", "Pokemon Blue"})
        self.assertTrue(summaries[0]["wordpress_pages_truncated"])

    def test_catalog_cache_skips_repeat_network_requests(self):
        calls = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                calls.append(url)
                if core.urllib.parse.urlsplit(url).path == "/wp-json/wp/v2/posts":
                    items = [{
                        "title": {"rendered": "Pokemon Red"},
                        "link": "https://example.test/pokemon-red/",
                        "slug": "pokemon-red",
                        "excerpt": {"rendered": "Catalog record"},
                    }]
                    return CatalogDiscoveryTests.result(url, "application/json", json.dumps(items).encode())
                raise core.SafeNetworkError("not available")

        self.run_scan(FakeFetcher)
        first_run_calls = len(calls)
        self.assertGreater(first_run_calls, 0)
        self.run_scan(FakeFetcher)
        self.assertEqual(len(calls), first_run_calls)
        cache = json.loads((self.data / "catalog_cache.json").read_text(encoding="utf-8"))
        self.assertTrue(cache["entries"])

    def test_catalog_results_and_report_are_checkpoints_not_download_candidates(self):
        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/wp-json/wp/v2/posts":
                    return CatalogDiscoveryTests.result(
                        url, "application/json",
                        json.dumps([{
                            "title": {"rendered": "Pokemon Red"},
                            "link": "https://example.test/pokemon-red/",
                            "excerpt": {"rendered": "Catalog record"},
                            "slug": "pokemon-red",
                        }]).encode(),
                    )
                raise core.SafeNetworkError("not available")

        self.run_scan(FakeFetcher)
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual(len(index["entries"]), 1)
        self.assertTrue(list(self.reports.glob("catalog_discovery_*.json")))
        self.assertFalse((self.data / "discoveries.json").exists())
        self.assertEqual(index["entries"][0]["status"], "catalog_only")
        self.assertEqual(index["entries"][0]["identity_status"], "catalog_title_match_not_file_verification")

    def test_html_index_parser_is_bounded_and_does_not_use_legacy_link_parser(self):
        class NeverUseLegacyParser:
            def __init__(self, *args, **kwargs):
                raise AssertionError("Catalog pages must use the lean bounded parser.")

        body = ("<html><title>Catalog</title>" +
                "".join(f'<a href="/games/item-{i}/">Item {i}</a>' for i in range(1800)) +
                '<a href="/game.zip">Direct file</a></html>').encode()
        result = CatalogDiscoveryTests.result("https://example.test/", "text/html", body)
        with patch.object(core, "LinkParser", NeverUseLegacyParser):
            payload = catalog._parse_html_index(result, core)
        self.assertEqual(payload["page_title"], "Catalog")
        self.assertEqual(len(payload["links"]), catalog.MAX_HTML_LINKS)
        self.assertFalse(any(item["href"].endswith(".zip") for item in payload["links"]))

    def test_html_fallback_only_follows_relevant_same_host_index_pages(self):
        requested = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path.startswith("/wp-json/") or path in {"/robots.txt", "/sitemap.xml", "/feed/", "/rss.xml", "/feed.xml"}:
                    raise core.SafeNetworkError("unsupported")
                if path == "/":
                    body = (
                        '<a href="/games/">Games catalog</a>'
                        '<a href="/privacy/">Privacy</a>'
                        '<a href="/pokemon-red/">Pokemon Red</a>'
                        '<a href="https://external.example/pokemon-blue/">External</a>'
                    ).encode()
                    return CatalogDiscoveryTests.result(url, "text/html", body)
                if path == "/games/":
                    body = b'<a href="/pokemon-blue/">Pokemon Blue</a><a href="/pokemon-red.zip">Download archive</a>'
                    return CatalogDiscoveryTests.result(url, "text/html", body)
                raise core.SafeNetworkError("not found")

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_wp_pages": 1,
            "catalog_max_sitemap_files": 1,
            "catalog_max_index_pages": 2,
            "catalog_max_requests_per_source": 20,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual({item["game_title"] for item in index["entries"]}, {"Pokemon Red", "Pokemon Blue"})
        self.assertIn("https://example.test/games/", requested)
        self.assertNotIn("https://external.example/pokemon-blue/", requested)
        self.assertNotIn("https://example.test/pokemon-red.zip", requested)
        self.assertGreaterEqual(summaries[0]["html_index_pages_examined"], 2)
        cache = json.loads((self.data / "catalog_cache.json").read_text(encoding="utf-8"))
        self.assertNotIn("pokemon-red.zip", json.dumps(cache).casefold())

