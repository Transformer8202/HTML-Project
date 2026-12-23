from __future__ import annotations

import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import nuge_tool as core
import nuge_free_mode as free_mode


class FreeModeTests(unittest.TestCase):
    def test_free_scan_defaults_to_catalog_first_without_ai_or_legacy_crawl(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config = {"max_pages_per_source": 25, "max_crawl_depth": 2}
            with patch.object(core, "CONFIG_PATH", config_path), \
                 patch.object(free_mode, "scan_catalog_sources", return_value=(0, [{"status": "fixture"}])) as catalog_scan, \
                 patch.object(core, "scan_sources_static") as static_scan, \
                 patch.dict(os.environ, {"OPENAI_API_KEY": "must-not-be-read"}):
                result = free_mode.run_free_scan(core, config)

            self.assertEqual(result, (0, [{"status": "fixture"}]))
            catalog_scan.assert_called_once()
            static_scan.assert_not_called()
            effective = catalog_scan.call_args.args[1]
            self.assertEqual(effective["free_discovery_engine"], "catalog_first")
            self.assertEqual(effective["catalog_max_requests_per_source"], 60)
            self.assertEqual(effective["catalog_failure_cache_ttl_minutes"], 60)
            self.assertEqual(effective["catalog_cache_ttl_hours"], 72)
            self.assertNotIn("catalog_max_wp_pages", effective)
            self.assertNotIn("catalog_max_sitemap_files", effective)
            self.assertNotIn("catalog_max_index_pages", effective)
            self.assertEqual(config["max_pages_per_source"], 25)
            self.assertEqual(config["max_crawl_depth"], 2)
            self.assertTrue(config_path.is_file())

    def test_free_scan_migrates_legacy_24_hour_cache_default_to_72_once(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"catalog_cache_ttl_hours": 24}
            with patch.object(core, "CONFIG_PATH", Path(directory) / "config.json"), \\
                 patch.object(free_mode, "scan_catalog_sources", return_value=(0, [])) as catalog_scan:
                free_mode.run_free_scan(core, config)
                self.assertEqual(config["catalog_cache_ttl_hours"], 72)
                self.assertEqual(config["catalog_cache_ttl_migration_version"], 1)

                # The migration is one-time; a later intentional user choice wins.
                config["catalog_cache_ttl_hours"] = 24
                free_mode.run_free_scan(core, config)
                self.assertEqual(catalog_scan.call_args.args[1]["catalog_cache_ttl_hours"], 24)

    def test_free_scan_preserves_custom_cache_ttl_during_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"catalog_cache_ttl_hours": 96}
            with patch.object(core, "CONFIG_PATH", Path(directory) / "config.json"), \\
                 patch.object(free_mode, "scan_catalog_sources", return_value=(0, [])) as catalog_scan:
                free_mode.run_free_scan(core, config)
            self.assertEqual(config["catalog_cache_ttl_hours"], 96)
            self.assertEqual(config["catalog_cache_ttl_migration_version"], 1)
            self.assertEqual(catalog_scan.call_args.args[1]["catalog_cache_ttl_hours"], 96)

    def test_free_scan_migrates_legacy_default_budget_from_30_to_60_once(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"catalog_max_requests_per_source": 30}
            with patch.object(core, "CONFIG_PATH", Path(directory) / "config.json"), \
                 patch.object(free_mode, "scan_catalog_sources", return_value=(0, [])) as catalog_scan:
                free_mode.run_free_scan(core, config)

            self.assertEqual(catalog_scan.call_args.args[1]["catalog_max_requests_per_source"], 60)
            self.assertEqual(config["catalog_max_requests_per_source"], 60)
            self.assertEqual(config["catalog_request_budget_migration_version"], 1)

    def test_free_scan_preserves_custom_budget_during_migration_and_afterward(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config = {"catalog_max_requests_per_source": 45}
            with patch.object(core, "CONFIG_PATH", config_path), \
                 patch.object(free_mode, "scan_catalog_sources", return_value=(0, [])) as catalog_scan:
                free_mode.run_free_scan(core, config)
                self.assertEqual(config["catalog_max_requests_per_source"], 45)
                self.assertEqual(config["catalog_request_budget_migration_version"], 1)

                # Once migrated, a user can intentionally set a lower budget.
                config["catalog_max_requests_per_source"] = 30
                free_mode.run_free_scan(core, config)
                self.assertEqual(catalog_scan.call_args.args[1]["catalog_max_requests_per_source"], 30)

    def test_free_scan_ignores_api_key_and_does_not_call_legacy_crawler(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(core, "CONFIG_PATH", Path(directory) / "config.json"), \
                 patch.object(free_mode, "scan_catalog_sources", return_value=(0, [])) as catalog_scan, \
                 patch.object(core, "scan_sources_static") as static_scan, \
                 patch.dict(os.environ, {"OPENAI_API_KEY": "must-not-trigger-an-api-call"}):
                self.assertEqual(free_mode.run_free_scan(core, {}), (0, []))
            catalog_scan.assert_called_once()
            static_scan.assert_not_called()

    def test_legacy_static_mode_is_explicit_and_preserves_old_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config = {
                "free_discovery_engine": "legacy_static",
                "free_max_pages_per_source": 37,
                "free_max_crawl_depth": 3,
            }
            with patch.object(core, "CONFIG_PATH", config_path), \
                 patch.object(core, "scan_sources_static", return_value=(0, [])) as static_scan:
                free_mode.run_free_scan(core, config)
            effective = static_scan.call_args.args[0]
            self.assertEqual(effective["max_pages_per_source"], 37)
            self.assertEqual(effective["max_crawl_depth"], 3)

    def test_install_routes_core_to_catalog_first_mode_and_hardened_extractor(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"

            class DummyCore:
                VERSION = "1.3.2"
                USER_AGENT = "old-agent"
                scan_sources_static = staticmethod(lambda config: (1, [{"status": "fixture"}]))
                CONFIG_PATH = config_path
                atomic_json = staticmethod(lambda path, data: None)

            dummy = DummyCore()
            with patch.object(free_mode, "scan_catalog_sources", return_value=(0, [])) as catalog_scan:
                free_mode.install(dummy)
                self.assertEqual(dummy.VERSION, "1.4.17")
                self.assertIn("1.4.17", dummy.USER_AGENT)
                self.assertIs(dummy.extract_zip_safely, free_mode.extract_zip_safely)
                self.assertTrue(dummy._nuge_free_mode_installed)
                self.assertEqual(dummy.scan_sources({}), (0, []))
                catalog_scan.assert_called_once()
                self.assertIs(catalog_scan.call_args.args[0], dummy)
                self.assertEqual(
                    catalog_scan.call_args.args[1]["free_discovery_engine"],
                    "catalog_first",
                )
                installed_scan = dummy.scan_sources
                free_mode.install(dummy)
                self.assertIs(dummy.scan_sources, installed_scan)

    def test_process_downloads_uses_hardened_extractor_end_to_end(self):
        import json
        import zipfile
        from unittest.mock import patch

        rom = bytearray(1024 * 1024)
        rom[0x04:0xA0] = core.GBA_LOGO
        rom[0xA0:0xAC] = b"FIXTURE GAME"
        rom[0xAC:0xB0] = b"FGME"
        rom[0xB0:0xB2] = b"01"
        rom[0xB2] = 0x96
        rom[0xBD] = (-sum(rom[0xA0:0xBD]) - 0x19) & 0xFF
        archive_buffer = tempfile.SpooledTemporaryFile()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("Fixture Homebrew.gba", bytes(rom))
        archive_buffer.seek(0)
        archive_bytes = archive_buffer.read()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage = root / "staging"
            stage.mkdir(parents=True, exist_ok=True)
            other_instance_stage = stage / "extract_other_instance"
            other_instance_stage.mkdir()
            reports = root / "reports"
            library = root / "library"
            discoveries = root / "discoveries.json"
            sources = root / "sources.json"
            candidate = {
                "id": "fixture-zip-001",
                "url": "https://example.test/Fixture Homebrew.zip",
                "source_id": "fixture-source",
                "source_label": "fixture",
                "game_title": "Fixture Homebrew",
                "filename": "Fixture Homebrew.zip",
                "extension": ".zip",
                "platform_hint": "GameBoyAdvance",
                "confidence": 99,
                "evidence": "synthetic local integration fixture",
                "distribution_type": "homebrew",
                "status": "discovered",
            }
            discoveries.write_text(json.dumps({"candidates": [candidate]}), encoding="utf-8")
            sources.write_text(json.dumps({"sources": [{
                "id": "fixture-source", "url": "https://example.test/",
                "authorized_by_user": True, "enabled": True
            }]}), encoding="utf-8")

            class FixtureFetcher:
                def __init__(self, *args, **kwargs):
                    pass

                def fetch_to_path(self, url, destination, limit):
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if len(archive_bytes) > limit:
                        raise AssertionError("Fixture unexpectedly exceeds download limit.")
                    destination.write_bytes(archive_bytes)
                    return core.FetchResult(
                        status=200,
                        final_url=url,
                        headers={"content-type": "application/zip"},
                        path=str(destination),
                        size=len(archive_bytes),
                    )

            wishlist = [{
                "id": "fixture-homebrew",
                "title": "Fixture Homebrew",
                "aliases": [],
                "platform": "GameBoyAdvance",
                "distribution_type": "homebrew",
            }]
            candidate["game_id"] = wishlist[0]["id"]
            candidate["wishlist_key"] = core.wishlist_entry_key(wishlist[0])
            discoveries.write_text(json.dumps({"candidates": [candidate]}), encoding="utf-8")
            from contextlib import ExitStack
            with ExitStack() as stack:
                stack.enter_context(patch.object(core, "STAGING_DIR", stage))
                stack.enter_context(patch.object(core, "REPORT_DIR", reports))
                stack.enter_context(patch.object(core, "DISCOVERIES_PATH", discoveries))
                stack.enter_context(patch.object(core, "SOURCES_PATH", sources))
                stack.enter_context(patch.object(core, "SafeFetcher", FixtureFetcher))
                stack.enter_context(patch.object(core, "extract_zip_safely", free_mode.extract_zip_safely))
                stack.enter_context(patch.object(core, "load_wishlist", return_value=wishlist))
                stack.enter_context(patch("builtins.input", return_value="y"))
                core.process_downloads({
                    "library_dir": str(library),
                    "max_download_mb": 4,
                    "max_unpacked_mb": 4,
                    "max_archive_ratio": 120,
                    "auto_import_structurally_valid": True,
                    "request_delay_ms": 0,
                })

            imported = library / "GameBoyAdvance" / "Fixture Homebrew.gba"
            self.assertTrue(imported.is_file())
            self.assertEqual(imported.read_bytes(), bytes(rom))
            saved = json.loads(discoveries.read_text(encoding="utf-8"))
            self.assertEqual(saved["candidates"][0]["status"], "imported")

            # A second archive containing only the already-imported image is
            # a duplicate, not a quarantined archive.
            duplicate_candidate = dict(candidate)
            duplicate_candidate.update({
                "id": "fixture-zip-duplicate",
                "status": "discovered",
            })
            discoveries.write_text(json.dumps({"candidates": [duplicate_candidate]}), encoding="utf-8")
            core.process_downloads({
                "library_dir": str(library),
                "max_download_mb": 4,
                "max_unpacked_mb": 4,
                "max_archive_ratio": 120,
                "auto_import_structurally_valid": True,
                "request_delay_ms": 0,
            })
            duplicate_saved = json.loads(discoveries.read_text(encoding="utf-8"))
            self.assertEqual(duplicate_saved["candidates"][0]["status"], "duplicate")
            self.assertIn("1 duplicate(s)", duplicate_saved["candidates"][0]["result"])
            self.assertFalse(list(stage.glob("*.part.zip")))
            self.assertTrue(other_instance_stage.is_dir())
            self.assertEqual(list(stage.glob("extract_*")), [other_instance_stage])



class SitemapCrawlerTests(unittest.TestCase):
    @staticmethod
    def result(url: str, content_type: str, body: bytes) -> core.FetchResult:
        return core.FetchResult(
            status=200,
            final_url=url,
            headers={"content-type": content_type},
            data=body,
        )

    def test_robots_sitemap_is_seeded_and_external_sitemap_host_is_skipped(self):
        requested = []

        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/robots.txt":
                    return SitemapCrawlerTests.result(
                        url, "text/plain",
                        b"User-agent: *\nSitemap: https://example.test/catalog-sitemap.xml\n"
                        b"Sitemap: https://cdn.example.test/external.xml\n",
                    )
                if path == "/catalog-sitemap.xml":
                    return SitemapCrawlerTests.result(
                        url, "application/xml",
                        b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                        b"<url><loc>https://example.test/catalog/page-1</loc></url></urlset>",
                    )
                if path == "/catalog/page-1":
                    return SitemapCrawlerTests.result(
                        url, "text/html", b"<html><title>Catalog</title><body>Catalog page</body></html>"
                    )
                return SitemapCrawlerTests.result(url, "text/html", b"<html></html>")

        source = {
            "id": "fixture",
            "url": "https://example.test/",
            "label": "fixture",
            "authorized_by_user": True,
        }
        output = StringIO()
        with redirect_stdout(output):
            found, summary = core.discover_source(
                source, [], {"max_pages_per_source": 500, "max_crawl_depth": 8, "request_delay_ms": 0},
                FakeFetcher(),
            )
        progress = output.getvalue()
        self.assertIn("Checking robots.txt", progress)
        self.assertIn("Sitemap 1/1", progress)
        self.assertIn("[crawl] Page", progress)
        self.assertEqual(found, [])
        self.assertIn("https://example.test/catalog-sitemap.xml", requested)
        self.assertIn("https://example.test/catalog/page-1", requested)
        self.assertFalse(any("cdn.example.test" in url for url in requested))
        self.assertEqual(summary["sitemap_urls_discovered"], 1)
        self.assertEqual(summary["sitemap_pages_queued"], 1)
        self.assertEqual(summary["external_sitemaps_skipped"], 1)
        self.assertEqual(summary["pages_scanned"], 3)

    def test_source_bootstrap_timeouts_do_not_abort_later_sources(self):
        import json
        from contextlib import ExitStack

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources_path = root / "sources.json"
            discoveries_path = root / "discoveries.json"
            reports_path = root / "reports"
            sources_path.write_text(json.dumps({"sources": [
                {
                    "id": "slow-source",
                    "url": "https://slow.example/",
                    "label": "slow source",
                    "authorized_by_user": True,
                    "enabled": True,
                },
                {
                    "id": "working-source",
                    "url": "https://working.example/",
                    "label": "working source",
                    "authorized_by_user": True,
                    "enabled": True,
                },
            ]}), encoding="utf-8")

            requests = []

            class FakeFetcher:
                def __init__(self, *args, **kwargs):
                    pass

                def fetch_bytes(self, url, limit, accept_html=False):
                    parsed = core.urllib.parse.urlsplit(url)
                    host, path = parsed.hostname, parsed.path
                    requests.append((host, path))
                    if host == "slow.example":
                        if path in {"/robots.txt", "/sitemap.xml", "/"}:
                            raise TimeoutError("read operation timed out")
                    if path == "/robots.txt":
                        return SitemapCrawlerTests.result(url, "text/plain", b"User-agent: *\n")
                    if path == "/sitemap.xml":
                        return SitemapCrawlerTests.result(url, "application/xml", b"<urlset/>")
                    if path == "/":
                        return SitemapCrawlerTests.result(
                            url, "text/html", b'<html><a href="/catalog">Catalog</a></html>'
                        )
                    return SitemapCrawlerTests.result(url, "text/html", b"<html>Catalog</html>")

            wishlist = [{
                "id": "example",
                "title": "Example",
                "aliases": [],
                "platform": "",
                "distribution_type": "unspecified",
            }]
            with ExitStack() as stack:
                stack.enter_context(patch.object(core, "SOURCES_PATH", sources_path))
                stack.enter_context(patch.object(core, "DISCOVERIES_PATH", discoveries_path))
                stack.enter_context(patch.object(core, "REPORT_DIR", reports_path))
                stack.enter_context(patch.object(core, "load_wishlist", return_value=wishlist))
                stack.enter_context(patch.object(core, "SafeFetcher", FakeFetcher))
                pending, summaries = core.scan_sources_static({
                    "max_pages_per_source": 20,
                    "max_crawl_depth": 2,
                    "request_delay_ms": 0,
                })

            self.assertEqual(pending, 0)
            self.assertEqual(len(summaries), 2)
            self.assertEqual(summaries[0]["status"], "scan_failed")
            self.assertTrue(any("TimeoutError" in error for error in summaries[0]["bootstrap_errors"]))
            self.assertIn(("working.example", "/"), requests)
            self.assertEqual(summaries[1]["pages_scanned"], 3)
            self.assertFalse(summaries[1]["pages_failed"])

    def test_atom_feed_link_href_is_followed(self):
        requested = []

        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/robots.txt":
                    return SitemapCrawlerTests.result(url, "text/plain", b"User-agent: *\n")
                if path == "/sitemap.xml":
                    return SitemapCrawlerTests.result(
                        url, "application/xml",
                        b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><link href="/feed/page-1"/></entry></feed>',
                    )
                return SitemapCrawlerTests.result(url, "text/html", b"<html></html>")

        source = {
            "id": "fixture",
            "url": "https://example.test/",
            "authorized_by_user": True,
        }
        _, summary = core.discover_source(
            source, [], {"max_pages_per_source": 100, "max_crawl_depth": 4, "request_delay_ms": 0},
            FakeFetcher(),
        )
        self.assertIn("https://example.test/feed/page-1", requested)
        self.assertGreaterEqual(summary["pages_scanned"], 3)


    def test_redirected_plain_text_xml_sitemap_is_parsed_by_content(self):
        requested = []

        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/robots.txt":
                    return SitemapCrawlerTests.result(url, "text/plain", b"User-agent: *\n")
                if path == "/sitemap.xml":
                    return SitemapCrawlerTests.result(
                        "https://example.test/sitemaps/current", "text/plain",
                        b'<urlset><url><loc>https://example.test/catalog/redirected</loc></url></urlset>',
                    )
                return SitemapCrawlerTests.result(url, "text/html", b"<html></html>")

        source = {
            "id": "fixture",
            "url": "https://example.test/",
            "authorized_by_user": True,
        }
        _, summary = core.discover_source(
            source, [], {"max_pages_per_source": 100, "max_crawl_depth": 4, "request_delay_ms": 0},
            FakeFetcher(),
        )
        self.assertIn("https://example.test/catalog/redirected", requested)
        self.assertGreaterEqual(summary["pages_scanned"], 3)


    def test_sitemap_url_matching_queued_homepage_does_not_replace_homepage_response(self):
        root_requests = []

        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                path = core.urllib.parse.urlsplit(url).path
                if path == "/robots.txt":
                    return SitemapCrawlerTests.result(
                        url, "text/plain", b"Sitemap: https://example.test/\n"
                    )
                if path == "/":
                    root_requests.append(url)
                    if len(root_requests) == 1:
                        return SitemapCrawlerTests.result(
                            url, "application/xml", b"<urlset/>"
                        )
                    return SitemapCrawlerTests.result(
                        url, "text/html", b"<html><body>Real homepage</body></html>"
                    )
                return SitemapCrawlerTests.result(url, "text/html", b"<html></html>")

        source = {
            "id": "fixture",
            "url": "https://example.test/",
            "authorized_by_user": True,
        }
        _, summary = core.discover_source(
            source, [], {"max_pages_per_source": 100, "max_crawl_depth": 4, "request_delay_ms": 0},
            FakeFetcher(),
        )
        self.assertEqual(len(root_requests), 2)
        self.assertEqual(summary["pages_scanned"], 1)
        self.assertEqual(summary["links_found"], 0)

    def test_free_crawler_can_scan_more_than_one_hundred_pages(self):
        requested = []
        page_count = 120

        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/robots.txt":
                    return SitemapCrawlerTests.result(url, "text/plain", b"User-agent: *\n")
                if path == "/sitemap.xml":
                    return SitemapCrawlerTests.result(url, "application/xml", b"<urlset/>")
                if path == "/":
                    links = "".join(f'<a href="/page-{i}">Page {i}</a>' for i in range(page_count))
                    return SitemapCrawlerTests.result(url, "text/html", f"<html>{links}</html>".encode())
                return SitemapCrawlerTests.result(url, "text/html", b"<html></html>")

        source = {
            "id": "fixture",
            "url": "https://example.test/",
            "authorized_by_user": True,
        }
        _, summary = core.discover_source(
            source, [], {"max_pages_per_source": 500, "max_crawl_depth": 1, "request_delay_ms": 0},
            FakeFetcher(),
        )
        self.assertEqual(summary["pages_scanned"], page_count + 2)
        self.assertEqual(summary["pages_attempted"], page_count + 2)
        self.assertEqual(summary["same_site_links_queued"], page_count)
        self.assertEqual(summary["scan_completeness"], "complete_within_configured_limits")

    def test_free_crawler_supports_depth_beyond_legacy_four(self):
        requested = []

        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/robots.txt":
                    return SitemapCrawlerTests.result(url, "text/plain", b"User-agent: *\n")
                if path == "/sitemap.xml":
                    return SitemapCrawlerTests.result(url, "application/xml", b"<urlset/>")
                if path.startswith("/p"):
                    number = int(path[2:])
                    if number < 7:
                        body = f'<html><a href="/p{number + 1}">Next</a></html>'.encode()
                    else:
                        body = b"<html>Last</html>"
                    return SitemapCrawlerTests.result(url, "text/html", body)
                return SitemapCrawlerTests.result(url, "text/html", b'<html><a href="/p1">Start</a></html>')

        source = {
            "id": "fixture",
            "url": "https://example.test/",
            "authorized_by_user": True,
        }
        _, summary = core.discover_source(
            source, [], {"max_pages_per_source": 100, "max_crawl_depth": 8, "request_delay_ms": 0},
            FakeFetcher(),
        )
        self.assertIn("https://example.test/p7", requested)
        self.assertEqual(summary["max_depth"], 8)
        self.assertEqual(summary["depth_limit_reached"], False)


class CrawlEfficiencyTests(unittest.TestCase):
    @staticmethod
    def result(url: str, body: bytes) -> core.FetchResult:
        return core.FetchResult(
            status=200,
            final_url=url,
            headers={"content-type": "text/html"},
            data=body,
        )

    def test_link_parser_bounds_container_and_anchor_text(self):
        parser = core.LinkParser()
        parser.feed("<article class='game-card'>" + ("Long listing description " * 1000))
        self.assertEqual(len(parser.stack), 1)
        self.assertLessEqual(len(parser.stack[0]["text"]), core.LinkParser.MAX_CONTAINER_TEXT)

        parser.feed('<a href="/games/example">Example Game</a></article>')
        self.assertEqual(len(parser.links), 1)
        self.assertLessEqual(len(parser.links[0]["text"]), core.LinkParser.MAX_ANCHOR_TEXT)
        self.assertLessEqual(len(parser.links[0]["context"]), 1200)

    def test_crawler_prioritizes_game_listing_urls_over_category_pages(self):
        requested = []

        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/":
                    body = (
                        '<html><a href="/category/games">All games</a>'
                        '<a href="/games/pokemon-red">Pokémon Red</a></html>'
                    ).encode()
                else:
                    body = b"<html><body>Listing page</body></html>"
                return CrawlEfficiencyTests.result(url, body)

        source = {
            "id": "fixture",
            "url": "https://example.test/",
            "label": "fixture",
            "authorized_by_user": True,
        }
        with redirect_stdout(StringIO()):
            _, summary = core.discover_source(
                source,
                [],
                {
                    "enable_sitemap_discovery": False,
                    "max_pages_per_source": 3,
                    "max_crawl_depth": 1,
                    "request_delay_ms": 0,
                },
                FakeFetcher(),
            )

        crawled_paths = [
            core.urllib.parse.urlsplit(url).path
            for url in requested
        ]
        self.assertEqual(crawled_paths, ["/", "/games/pokemon-red", "/category/games"])
        self.assertEqual(summary["pages_scanned"], 3)


class SafeZipTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stage = self.root / "staging"
        self.config = {
            "max_unpacked_mb": 4,
            "max_archive_ratio": 120,
        }

    def make_zip(self, name: str, entries: list[tuple[str, bytes]]) -> Path:
        archive_path = self.root / name
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED) as archive:
            for member_name, payload in entries:
                archive.writestr(member_name, payload)
        return archive_path

    def test_valid_rom_member_extracts_and_preserves_original_member_name(self):
        payload = b"fixture-rom-data"
        archive = self.make_zip("valid.zip", [("folder/Test Game.gba", payload), ("readme.txt", b"readme")])
        members, warnings = free_mode.extract_zip_safely(archive, self.stage, self.config)
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0].original_name, "folder/Test Game.gba")
        self.assertEqual(members[0].path.read_bytes(), payload)
        self.assertEqual(warnings, [])

    def test_two_archives_created_in_same_second_get_distinct_extraction_directories(self):
        archive = self.make_zip("repeat.zip", [("Test.gba", b"test-rom")])
        first, _ = free_mode.extract_zip_safely(archive, self.stage, self.config)
        second, _ = free_mode.extract_zip_safely(archive, self.stage, self.config)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertNotEqual(first[0].path.parent, second[0].path.parent)

    def test_path_traversal_absolute_and_windows_drive_paths_are_rejected(self):
        archive = self.make_zip("unsafe.zip", [
            ("../escape.gba", b"bad"),
            ("/absolute.gba", b"bad"),
            (r"C:\outside.gba", b"bad"),
            (r"\\server\share\outside.gba", b"bad"),
        ])
        members, warnings = free_mode.extract_zip_safely(archive, self.stage, self.config)
        self.assertEqual(members, [])
        self.assertGreaterEqual(len(warnings), 4)
        self.assertFalse((self.root / "escape.gba").exists())
        self.assertFalse((self.root / "outside.gba").exists())

    def test_symlink_member_is_rejected(self):
        archive_path = self.root / "symlink.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            info = zipfile.ZipInfo("linked.gba")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, b"target")
        members, warnings = free_mode.extract_zip_safely(archive_path, self.stage, self.config)
        self.assertEqual(members, [])
        self.assertTrue(any("non-regular" in warning for warning in warnings))

    def test_encrypted_member_is_rejected_without_password_attempt(self):
        archive_path = self.make_zip("encrypted.zip", [("secret.gba", b"rom")])
        raw = bytearray(archive_path.read_bytes())
        local_offset = raw.find(b"PK\x03\x04")
        flags_offset = local_offset + 6
        flags = int.from_bytes(raw[flags_offset:flags_offset + 2], "little") | 0x1
        raw[flags_offset:flags_offset + 2] = flags.to_bytes(2, "little")
        central_offset = raw.find(b"PK\x01\x02")
        central_flags_offset = central_offset + 8
        central_flags = int.from_bytes(raw[central_flags_offset:central_flags_offset + 2], "little") | 0x1
        raw[central_flags_offset:central_flags_offset + 2] = central_flags.to_bytes(2, "little")
        archive_path.write_bytes(raw)
        members, warnings = free_mode.extract_zip_safely(archive_path, self.stage, self.config)
        self.assertEqual(members, [])
        self.assertTrue(any("encrypted" in warning for warning in warnings))

    def test_corrupt_member_crc_is_rejected_and_partial_file_removed(self):
        archive_path = self.make_zip("crc.zip", [("corrupt.gba", b"rom-payload")])
        with zipfile.ZipFile(archive_path, "r") as archive:
            info = archive.getinfo("corrupt.gba")
        raw = bytearray(archive_path.read_bytes())
        name_len = int.from_bytes(raw[info.header_offset + 26:info.header_offset + 28], "little")
        extra_len = int.from_bytes(raw[info.header_offset + 28:info.header_offset + 30], "little")
        data_offset = info.header_offset + 30 + name_len + extra_len
        raw[data_offset] ^= 0xFF
        archive_path.write_bytes(raw)

        members, warnings = free_mode.extract_zip_safely(archive_path, self.stage, self.config)
        self.assertEqual(members, [])
        self.assertTrue(any("damaged or unsupported" in warning for warning in warnings))
        self.assertEqual(list(self.stage.glob("extract_*")), [])

    def test_total_unpacked_limit_counts_only_successfully_extracted_members(self):
        one_mb = b"A" * (768 * 1024)
        archive = self.make_zip("total.zip", [
            ("first.gba", one_mb),
            ("second.gba", one_mb),
        ])
        members, warnings = free_mode.extract_zip_safely(
            archive, self.stage, {"max_unpacked_mb": 1, "max_archive_ratio": 120}
        )
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0].path.stat().st_size, len(one_mb))
        self.assertTrue(any("total extracted size" in warning for warning in warnings))

    def test_archive_with_too_many_entries_is_rejected_and_cleaned(self):
        archive_path = self.root / "too-many.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            for index in range(free_mode.MAX_ZIP_ENTRIES + 1):
                archive.writestr(f"readme-{index}.txt", b"x")
        members, warnings = free_mode.extract_zip_safely(archive_path, self.stage, self.config)
        self.assertEqual(members, [])
        self.assertTrue(any("too many entries" in warning for warning in warnings))
        self.assertEqual(list(self.stage.glob("extract_*")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
