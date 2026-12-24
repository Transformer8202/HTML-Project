import tempfile
import json
import unittest
import zipfile
import zlib
import threading
import time
from contextlib import redirect_stdout
from io import StringIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import nuge_tool as tool


class FormatTests(unittest.TestCase):
    def _gba_fixture(self) -> bytes:
        data = bytearray(1024 * 1024)
        data[0x04:0xA0] = tool.GBA_LOGO
        data[0xA0:0xAC] = b"TEST GAME   "
        data[0xAC:0xB0] = b"TGME"
        data[0xB0:0xB2] = b"01"
        data[0xB2] = 0x96
        data[0xBD] = (-sum(data[0xA0:0xBD]) - 0x19) & 0xFF
        return bytes(data)

    def test_gba_valid_full_logo_and_header_checksum(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.gba"
            p.write_bytes(self._gba_fixture())
            result = tool.validate_rom(p)
            self.assertTrue(result.valid)
            self.assertEqual(result.level, "structurally_valid")

    def test_gba_rejects_modified_last_logo_byte(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.gba"
            data = bytearray(self._gba_fixture())
            data[0x9F] ^= 1
            p.write_bytes(data)
            result = tool.validate_rom(p)
            self.assertFalse(result.valid)
            self.assertIn("logo", result.summary.casefold())

    def test_gba_allows_debug_logo_bits_at_09c(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "debug.gba"
            data = bytearray(self._gba_fixture())
            data[0x9C] ^= 0x84
            p.write_bytes(data)
            result = tool.validate_rom(p)
            self.assertTrue(result.valid)

    def test_gba_rejects_html_disguised_as_rom(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "fake.gba"
            p.write_bytes(b"<!doctype html><html>blocked</html>")
            result = tool.validate_rom(p)
            self.assertFalse(result.valid)

    def test_gb_valid_logo_header_checksum_and_size(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.gb"
            data = bytearray(32 * 1024)
            data[0x104:0x134] = tool.GB_LOGO
            data[0x134:0x13B] = b"TESTGB "
            data[0x148] = 0
            checksum = 0
            for value in data[0x134:0x14D]:
                checksum = (checksum - value - 1) & 0xFF
            data[0x14D] = checksum
            p.write_bytes(data)
            result = tool.validate_rom(p)
            self.assertTrue(result.valid)
            self.assertEqual(result.level, "structurally_valid")
            self.assertTrue(any("non-cryptographic" in x for x in result.details))

    def test_gb_checksum_validation_uses_bounded_reads(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "streamed.gb"
            data = bytearray(32 * 1024)
            data[0x104:0x134] = tool.GB_LOGO
            data[0x134:0x13B] = b"TESTGB "
            data[0x148] = 0
            checksum = 0
            for value in data[0x134:0x14D]:
                checksum = (checksum - value - 1) & 0xFF
            data[0x14D] = checksum
            p.write_bytes(data)
            original_open = Path.open

            class GuardedReader:
                def __init__(self, wrapped):
                    self.wrapped = wrapped
                def __enter__(self):
                    self.wrapped.__enter__()
                    return self
                def __exit__(self, *args):
                    return self.wrapped.__exit__(*args)
                def read(self, size=-1):
                    if size < 0:
                        raise AssertionError("Validator must not read the entire ROM into memory.")
                    return self.wrapped.read(size)
                def __getattr__(self, name):
                    return getattr(self.wrapped, name)

            def guarded_open(path, *args, **kwargs):
                stream = original_open(path, *args, **kwargs)
                if Path(path) == p and args and args[0] == "rb":
                    return GuardedReader(stream)
                return stream

            with patch.object(Path, "open", new=guarded_open):
                result = tool.validate_rom(p)
            self.assertTrue(result.valid)
            self.assertEqual(result.level, "structurally_valid")

    def test_gb_rejects_truncated_declared_size(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "short.gbc"
            data = bytearray(32 * 1024)
            data[0x104:0x134] = tool.GB_LOGO
            data[0x148] = 1  # declares 64 KiB
            checksum = 0
            for value in data[0x134:0x14D]:
                checksum = (checksum - value - 1) & 0xFF
            data[0x14D] = checksum
            p.write_bytes(data)
            self.assertFalse(tool.validate_rom(p).valid)

    def test_n64_byte_order_signature_is_not_enough_for_auto_import(self):
        for suffix, magic in (
            (".z64", b"\x80\x37\x12\x40"),
            (".n64", b"\x80\x37\x12\x40"),
            (".v64", b"\x37\x80\x40\x12"),
        ):
            with self.subTest(suffix=suffix):
                with tempfile.TemporaryDirectory() as d:
                    path = Path(d) / ("incomplete" + suffix)
                    data = bytearray(0x1010)
                    data[:4] = magic
                    path.write_bytes(data)
                    result = tool.validate_rom(path)
                    self.assertTrue(result.valid)
                    self.assertEqual(result.level, "signature_detected")
                    self.assertIn("held from automatic import", result.summary)
                    self.assertFalse(
                        result.level == "structurally_valid",
                        "N64 signature-only files must not enter the permanent library.",
                    )

    def test_nes_truncated_prg_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "short.nes"
            p.write_bytes(b"NES\x1a" + bytes([2, 0]) + bytes(10) + bytes(16 * 1024))
            self.assertFalse(tool.validate_rom(p).valid)


    def test_nds_rejects_blank_header_even_when_extension_and_size_look_valid(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "blank.nds"
            p.write_bytes(bytes(0x10000))
            result = tool.validate_rom(p)
            self.assertFalse(result.valid)
            self.assertIn("title", result.summary.casefold())

    def test_nds_accepts_synthetic_header_with_bounded_nonoverlapping_arm_sections(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "valid.nds"
            data = bytearray(0x10000)
            data[:12] = b"TEST NDS    "
            data[0x0C:0x10] = b"TNDS"
            data[0x10:0x12] = b"01"
            data[0x12] = 0
            data[0x80:0x84] = len(data).to_bytes(4, "little")
            data[0x20:0x24] = (0x4000).to_bytes(4, "little")
            data[0x2C:0x30] = (0x1000).to_bytes(4, "little")
            data[0x30:0x34] = (0x8000).to_bytes(4, "little")
            data[0x3C:0x40] = (0x1000).to_bytes(4, "little")
            p.write_bytes(data)
            result = tool.validate_rom(p)
            self.assertTrue(result.valid)
            self.assertEqual(result.level, "structurally_valid")

    def test_nds_rejects_overlapping_arm_sections(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "overlap.nds"
            data = bytearray(0x10000)
            data[:12] = b"TEST NDS    "
            data[0x0C:0x10] = b"TNDS"
            data[0x10:0x12] = b"01"
            data[0x12] = 0
            data[0x80:0x84] = len(data).to_bytes(4, "little")
            data[0x20:0x24] = (0x4000).to_bytes(4, "little")
            data[0x2C:0x30] = (0x5000).to_bytes(4, "little")
            data[0x30:0x34] = (0x6000).to_bytes(4, "little")
            data[0x3C:0x40] = (0x1000).to_bytes(4, "little")
            p.write_bytes(data)
            result = tool.validate_rom(p)
            self.assertFalse(result.valid)
            self.assertIn("overlap", result.summary.casefold())

class DownloadAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.game = {"id": "homebrew-1", "title": "Example Homebrew", "aliases": [], "platform": "GameBoyAdvance", "distribution_type": "homebrew"}
        self.candidate = {
            "id": "../../outside-directory/escape",
            "url": "https://catalog.example.test/files/example-homebrew.gba",
            "source_id": "source-1", "game_id": "homebrew-1",
            "wishlist_key": tool.wishlist_entry_key(self.game),
            "game_title": "Example Homebrew", "platform_hint": "GameBoyAdvance",
            "distribution_type": "unspecified", "filename": "example-homebrew.gba",
            "extension": ".gba", "confidence": 95,
        }

    def reason(self, game=None, candidate=None, hosts=None):
        selected = game or self.game
        return tool._download_candidate_block_reason(
            candidate or self.candidate, {"source-1"},
            hosts if hosts is not None else {"catalog.example.test"},
            {tool.wishlist_entry_key(selected): selected},
        )

    def test_saved_candidate_cannot_grant_rights_disallowed_by_canonical_wishlist(self):
        game = dict(self.game, distribution_type="unspecified")
        candidate = dict(self.candidate, distribution_type="homebrew")
        self.assertIn("Automatic downloads are disabled", self.reason(game, candidate))

    def test_candidate_metadata_does_not_override_canonical_permission(self):
        self.assertEqual(self.reason(), "")

    def test_external_file_host_requires_separate_authorization(self):
        candidate = dict(self.candidate, url="https://files.other.test/example-homebrew.gba")
        self.assertIn("file host", self.reason(candidate=candidate).casefold())

    def test_saved_extension_and_filename_must_match_url(self):
        candidate = dict(self.candidate, extension=".zip")
        self.assertIn("extension", self.reason(candidate=candidate).casefold())
        candidate = dict(self.candidate, filename="other.gba")
        self.assertIn("filename", self.reason(candidate=candidate).casefold())

    def test_host_allowlist_blocks_redirect_destination_before_dns(self):
        fetcher = tool.SafeFetcher(allowed_hosts={"catalog.example.test"})
        with patch("nuge_tool.resolve_public_ips") as resolve:
            with self.assertRaises(tool.SafeNetworkError):
                fetcher._request("https://evil.example.test/file.gba", {})
            resolve.assert_not_called()
        self.assertFalse(tool.is_same_site_or_subdomain(
            "https://catalog.example.test.evil.invalid/file.gba", "catalog.example.test",
        ))

class DownloadQueueEligibilityTests(unittest.TestCase):
    def setUp(self):
        self.game = {
            "id": "homebrew-1",
            "title": "Example Homebrew",
            "aliases": [],
            "platform": "GameBoyAdvance",
            "distribution_type": "homebrew",
        }
        self.source = {
            "id": "source-1",
            "url": "https://catalog.example.test/",
            "authorized_by_user": True,
            "enabled": True,
        }
        self.candidate = {
            "id": "candidate-1",
            "url": "https://catalog.example.test/files/example-homebrew.gba",
            "source_id": "source-1",
            "game_id": "homebrew-1",
            "wishlist_key": tool.wishlist_entry_key(self.game),
            "game_title": "Example Homebrew",
            "platform_hint": "GameBoyAdvance",
            "filename": "example-homebrew.gba",
            "extension": ".gba",
            "confidence": 95,
            "status": "discovered",
        }

    def test_discovered_and_failed_candidates_share_download_eligibility(self):
        failed = dict(self.candidate, id="candidate-2", status="failed")
        eligible, held, approved_hosts = tool._eligible_download_candidates(
            [self.candidate, failed], [self.source], [self.game],
        )
        self.assertEqual(eligible, [self.candidate, failed])
        self.assertEqual(held, 0)
        self.assertEqual(approved_hosts, {"catalog.example.test"})

    def test_dashboard_excludes_candidates_rejected_by_current_download_checks(self):
        low_confidence = dict(self.candidate, id="low", confidence=84)
        unauthorized = dict(self.candidate, id="unauthorized", source_id="disabled-source")
        restricted_game = dict(self.game, distribution_type="unspecified")
        restricted = dict(self.candidate, id="restricted")
        eligible, held, approved_hosts = tool._eligible_download_candidates(
            [low_confidence, unauthorized, restricted],
            [self.source],
            [self.game, restricted_game],
        )
        self.assertEqual(eligible, [])
        self.assertEqual(held, 2)

    def test_latest_catalog_summary_reads_scan_coverage_not_download_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports"
            reports.mkdir()
            report = {
                "mode": "catalog_metadata_only",
                "scan_status": "complete",
                "wishlist_total": 246,
                "catalog_matches_this_scan": 230,
                "catalog_references_this_scan": 1569,
            }
            (reports / "catalog_discovery_20261223_184116_388606.json").write_text(
                json.dumps(report), encoding="utf-8",
            )
            with patch.object(tool, "REPORT_DIR", reports):
                self.assertEqual(tool._latest_catalog_report_summary(), {
                    "wishlist_total": 246,
                    "wishlist_matched": 230,
                    "catalog_references": 1569,
                    "scan_status": "complete",
                })


class PersistenceHardeningTests(unittest.TestCase):
    def test_report_stamps_have_microsecond_uniqueness(self):
        stamps = {tool.report_stamp() for _ in range(20)}
        self.assertEqual(len(stamps), 20)

    def test_load_json_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            path.write_bytes(b"\xef\xbb\xbf" + b'{"preserved": true}')
            self.assertEqual(tool.load_json(path, {}), {"preserved": True})

    def test_load_json_fails_closed_and_preserves_invalid_data_with_or_without_backup(self):
        bad_inputs = (b'{"truncated": ', b"\xff\xfe\x80")
        for bad_bytes in bad_inputs:
            for with_backup in (False, True):
                with self.subTest(bad_bytes=bad_bytes, with_backup=with_backup):
                    with tempfile.TemporaryDirectory() as d:
                        path = Path(d) / "state.json"
                        path.write_bytes(bad_bytes)
                        backup = path.with_suffix(path.suffix + ".bak")
                        backup_bytes = b'{"last_known_good": true}'
                        if with_backup:
                            backup.write_bytes(backup_bytes)

                        with self.assertRaises(tool.DataFileCorruptionError):
                            tool.load_json(path, {})

                        self.assertEqual(path.read_bytes(), bad_bytes)
                        preserved = list(Path(d).glob("state.json.corrupt.*"))
                        self.assertEqual(len(preserved), 1)
                        self.assertEqual(preserved[0].read_bytes(), bad_bytes)
                        if with_backup:
                            self.assertEqual(backup.read_bytes(), backup_bytes)

    def test_atomic_json_never_rotates_corrupt_primary_over_good_backup(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            bad_bytes = b'{"broken":'
            backup = path.with_suffix(path.suffix + ".bak")
            backup_bytes = b'{"last_known_good": true}'
            path.write_bytes(bad_bytes)
            backup.write_bytes(backup_bytes)

            for _ in range(2):
                with self.assertRaises(tool.DataFileCorruptionError):
                    tool.atomic_json(path, {"replacement": True})

            self.assertEqual(path.read_bytes(), bad_bytes)
            self.assertEqual(backup.read_bytes(), backup_bytes)
            preserved = list(Path(d).glob("state.json.corrupt.*"))
            self.assertGreaterEqual(len(preserved), 1)
            self.assertTrue(all(item.read_bytes() == bad_bytes for item in preserved))

    def test_csv_exports_neutralize_formula_like_remote_text(self):
        for value in ("=HYPERLINK(\\\"https://bad.invalid\\\")", "+cmd|/C calc", "-1+2", "@SUM(A1:A2)", "  =1+1", "\\t@SUM(A1)"):
            with self.subTest(value=value):
                safe = tool._csv_safe_value(value)
                self.assertTrue(safe.startswith("'"))
        self.assertEqual(tool._csv_safe_value("Pokemon Red"), "Pokemon Red")
        self.assertEqual(tool._csv_safe_value(-12), -12)
        self.assertEqual(tool._csv_safe_value(12), 12)

    def test_atomic_json_writes_use_unique_temporary_files(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "state.json"
            errors = []
            def write(index):
                try:
                    for iteration in range(10):
                        tool.atomic_json(path, {"writer": index, "iteration": iteration})
                except Exception as exc:
                    errors.append(exc)
            threads = [threading.Thread(target=write, args=(i,)) for i in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            value = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn(value["writer"], range(4))
            self.assertIn(value["iteration"], range(10))
            self.assertEqual(list(Path(d).glob("*.tmp")), [])

class MenuResilienceTests(unittest.TestCase):
    def test_corrupt_status_summary_does_not_prevent_menu_exit(self):
        output = StringIO()
        with patch.multiple(
            tool,
            library_root=lambda _config: Path("C:/NUGE/library"),
            load_json=unittest.mock.Mock(
                side_effect=tool.DataFileCorruptionError("fixture corruption")
            ),
        ), patch("builtins.input", side_effect=["12"]):
            with redirect_stdout(output):
                tool.menu({"library_dir": "C:/NUGE/library"})
        self.assertIn("Status summary unavailable", output.getvalue())
        self.assertIn("Goodbye.", output.getvalue())

    def test_menu_survives_an_action_error_and_accepts_next_action(self):
        output = StringIO()
        with patch.multiple(
            tool,
            library_root=lambda _config: Path("C:/NUGE/library"),
            load_json=lambda *_args, **_kwargs: {"candidates": []},
            load_wishlist=lambda: [],
            audit_library=unittest.mock.Mock(
                side_effect=OSError("library drive unavailable")
            ),
        ), patch("builtins.input", side_effect=["7", "12"]):
            with redirect_stdout(output):
                tool.menu({"library_dir": "C:/NUGE/library"})
        self.assertIn("Action failed: OSError: library drive unavailable", output.getvalue())
        self.assertIn("Goodbye.", output.getvalue())


class CatalogDownloadStatusTests(unittest.TestCase):
    def test_menu_shows_catalog_coverage_separately_from_direct_download_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = root / "reports"
            reports.mkdir()
            discoveries = root / "discoveries.json"
            discoveries.write_text(json.dumps({"candidates": []}), encoding="utf-8")
            sources = root / "sources.json"
            sources.write_text(json.dumps({"sources": []}), encoding="utf-8")
            (reports / "catalog_discovery_20261223_184116_388606.json").write_text(
                json.dumps({
                    "mode": "catalog_metadata_only",
                    "scan_status": "complete",
                    "wishlist_total": 246,
                    "catalog_matches_this_scan": 230,
                    "catalog_references_this_scan": 1569,
                }),
                encoding="utf-8",
            )
            output = StringIO()
            with patch.multiple(
                tool,
                REPORT_DIR=reports,
                DISCOVERIES_PATH=discoveries,
                SOURCES_PATH=sources,
                library_root=lambda _config: root / "library",
                load_wishlist=lambda: [],
            ), patch("builtins.input", side_effect=["12"]):
                with redirect_stdout(output):
                    tool.menu({"free_discovery_engine": "catalog_first"})
            displayed = output.getvalue()
            self.assertIn("Eligible direct-file downloads: 0", displayed)
            self.assertIn(
                "Latest catalog discovery: 230/246 exact-title matches | 1,569 page references (complete).",
                displayed,
            )
            self.assertNotIn("| Pending:", displayed)

    def test_empty_download_queue_explains_catalog_only_mode_without_scanning_or_fetching(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = root / "reports"
            reports.mkdir()
            discoveries = root / "discoveries.json"
            discoveries.write_text(json.dumps({"candidates": []}), encoding="utf-8")
            sources = root / "sources.json"
            sources.write_text(json.dumps({"sources": []}), encoding="utf-8")
            (reports / "catalog_discovery_20261223_184116_388606.json").write_text(
                json.dumps({
                    "mode": "catalog_metadata_only",
                    "scan_status": "complete",
                    "wishlist_total": 246,
                    "catalog_matches_this_scan": 230,
                    "catalog_references_this_scan": 1569,
                }),
                encoding="utf-8",
            )
            output = StringIO()
            with patch.multiple(
                tool,
                REPORT_DIR=reports,
                DISCOVERIES_PATH=discoveries,
                SOURCES_PATH=sources,
                library_root=lambda _config: root / "library",
                load_manifest=lambda _root: {"entries": []},
                existing_hashes=lambda _root, _manifest: {},
                load_wishlist=lambda: [],
            ), redirect_stdout(output):
                tool.process_downloads({"free_discovery_engine": "catalog_first"})
            displayed = output.getvalue()
            self.assertIn("No eligible direct-file downloads are queued.", displayed)
            self.assertIn("Latest catalog scan: 230/246 exact-title matches; 1,569 page references (complete).", displayed)
            self.assertIn("does not collect game-file URLs", displayed)
            self.assertIn("menu option 9", displayed)


class SingleInstanceLockTests(unittest.TestCase):
    def test_second_process_lock_is_rejected_until_first_releases(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / ".nuge_instance.lock"
            first = tool.SingleInstanceLock(lock_path)
            second = tool.SingleInstanceLock(lock_path)
            self.assertTrue(first.acquire())
            try:
                self.assertFalse(second.acquire())
            finally:
                first.release()

            self.assertTrue(second.acquire())
            second.release()
            self.assertTrue(lock_path.is_file())


class NetworkTransferIntegrityTests(unittest.TestCase):
    def test_fetchers_reject_short_fixed_length_and_truncated_chunked_bodies(self):
        expected = b"complete"
        short = b"partial"

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if self.path == "/short":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", "100")
                    self.end_headers()
                    self.wfile.write(short)
                    self.wfile.flush()
                    self.close_connection = True
                elif self.path == "/chunk-short":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(b"8\r\npartial\r\n")
                    self.wfile.flush()
                    self.close_connection = True
                elif self.path == "/exact":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(expected)))
                    self.end_headers()
                    self.wfile.write(expected)
                else:
                    self.send_error(404)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            fetcher = tool.SafeFetcher(allow_nonstandard_ports=True)
            with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]):
                for endpoint in ("/short", "/chunk-short"):
                    with self.subTest(endpoint=endpoint, method="fetch_bytes"):
                        with self.assertRaises(tool.SafeNetworkError):
                            fetcher.fetch_bytes(base + endpoint, 1024)
                    with self.subTest(endpoint=endpoint, method="fetch_to_path"):
                        with tempfile.TemporaryDirectory() as d:
                            target = Path(d) / "partial.bin"
                            with self.assertRaises(tool.SafeNetworkError):
                                fetcher.fetch_to_path(base + endpoint, target, 1024)
                            self.assertFalse(target.exists())

                exact_result = fetcher.fetch_bytes(base + "/exact", 1024)
                self.assertEqual(exact_result.data, expected)
                with tempfile.TemporaryDirectory() as d:
                    target = Path(d) / "exact.bin"
                    exact_result = fetcher.fetch_to_path(base + "/exact", target, 1024)
                    self.assertEqual(exact_result.size, len(expected))
                    self.assertEqual(target.read_bytes(), expected)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


    def test_slow_trickle_body_cannot_extend_total_request_deadline(self):
        class SlowHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", "3")
                self.end_headers()
                try:
                    self.wfile.write(b"A")
                    self.wfile.flush()
                    time.sleep(3)
                    self.wfile.write(b"B")
                    self.wfile.flush()
                    time.sleep(3)
                    self.wfile.write(b"C")
                    self.wfile.flush()
                except OSError:
                    pass

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/trickle"
            fetcher = tool.SafeFetcher(timeout=5, allow_nonstandard_ports=True)
            started = time.monotonic()
            with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]):
                with self.assertRaises(tool.SafeNetworkError):
                    fetcher.fetch_bytes(url, 1024)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 6.5)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


    def test_legacy_wishlist_reconciliation_runs_once_and_preserves_later_removals(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            app_dir = root / "NUGE_Collection_Tool"
            data_dir = app_dir / "data"
            reports_dir = app_dir / "reports"
            staging_dir = data_dir / "staging"
            app_dir.mkdir()
            data_dir.mkdir(parents=True)
            canonical_path = root / "NUGE_Game_Wishlist.json"
            canonical = {
                "games": [
                    {"title": "Keep This Entry", "platform": "GameBoy"},
                    {"title": "User Removed Entry", "platform": "GameBoyAdvance"},
                ]
            }
            canonical_bytes = json.dumps(canonical).encode("utf-8")
            canonical_path.write_bytes(canonical_bytes)
            wishlist_path = data_dir / "wishlist.json"
            wishlist_path.write_text(
                json.dumps({"games": [{"title": "Keep This Entry", "platform": "GameBoy"}]}),
                encoding="utf-8",
            )
            config_path = app_dir / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            sources_path = data_dir / "sources.json"
            discoveries_path = data_dir / "discoveries.json"

            with patch.multiple(
                tool,
                APP_DIR=app_dir,
                DATA_DIR=data_dir,
                REPORT_DIR=reports_dir,
                STAGING_DIR=staging_dir,
                CONFIG_PATH=config_path,
                WISHLIST_PATH=wishlist_path,
                SOURCES_PATH=sources_path,
                DISCOVERIES_PATH=discoveries_path,
            ):
                first_config = tool.ensure_layout()
                first_titles = [item["title"] for item in tool.load_wishlist()]
                self.assertIn("User Removed Entry", first_titles)
                self.assertTrue(first_config["legacy_wishlist_reconciliation_completed"])

                saved = tool.load_json(wishlist_path, {"games": []})
                saved["games"] = [
                    item for item in saved["games"]
                    if item.get("title") != "User Removed Entry"
                ]
                tool.atomic_json(wishlist_path, saved)

                second_config = tool.ensure_layout()
                second_titles = [item["title"] for item in tool.load_wishlist()]
                self.assertNotIn("User Removed Entry", second_titles)
                self.assertTrue(second_config["legacy_wishlist_reconciliation_completed"])
                self.assertEqual(canonical_path.read_bytes(), canonical_bytes)


class ArchiveTests(unittest.TestCase):
    def test_duplicate_only_archives_are_reported_as_duplicates_not_quarantine(self):
        self.assertEqual(tool._archive_candidate_status(0, 3, 0, 3), "duplicate")
        self.assertEqual(tool._archive_candidate_status(0, 2, 1, 3), "quarantined")
        self.assertEqual(tool._archive_candidate_status(1, 1, 1, 3), "imported")
        self.assertEqual(tool._archive_candidate_status(0, 0, 0, 0), "quarantined")
    def test_valid_zip_member_is_extracted_for_validation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            archive = root / "games.zip"
            data = bytearray(1024 * 1024)
            data[0x04:0xA0] = tool.GBA_LOGO
            data[0xA0:0xAC] = b"ZIP GAME    "
            data[0xAC:0xB0] = b"ZGME"
            data[0xB0:0xB2] = b"01"
            data[0xB2] = 0x96
            data[0xBD] = (-sum(data[0xA0:0xBD]) - 0x19) & 0xFF
            with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("Pokemon Test.gba", data)
                zf.writestr("readme.txt", "not a ROM")
            members, warnings = tool.extract_zip_safely(archive, root / "stage", tool.default_config())
            self.assertEqual(len(members), 1)
            self.assertEqual(tool.validate_rom(members[0].path).level, "structurally_valid")
            self.assertEqual(warnings, [])

    def test_unauthorized_source_never_crawled(self):
        source = {"id": "blocked", "url": "https://example.invalid/", "authorized_by_user": False}
        found, summary = tool.discover_source(source, [{"title": "Example Game", "aliases": []}], {}, tool.SafeFetcher())
        self.assertEqual(found, [])
        self.assertEqual(summary["status"], "blocked")

    def test_sensitive_source_url_is_rejected_before_fetching(self):
        class NeverFetcher:
            def set_allowed_hosts(self, hosts):
                raise AssertionError("Sensitive source URL must be rejected before fetch setup.")
            def fetch_bytes(self, *args, **kwargs):
                raise AssertionError("Sensitive source URL must not be fetched.")
        source = {
            "id": "private", "url": "https://example.test/?access_token=secret",
            "authorized_by_user": True,
        }
        found, summary = tool.discover_source(
            source, [{"title": "Example Game", "aliases": []}], {}, NeverFetcher(),
        )
        self.assertEqual(found, [])
        self.assertEqual(summary["status"], "failed")
        self.assertIn("HTTP(S)", summary["reason"])


class ArchiveBatchIdentityTests(unittest.TestCase):
    @staticmethod
    def gba_fixture(title: bytes, code: bytes) -> bytes:
        data = bytearray(1024 * 1024)
        data[0x04:0xA0] = tool.GBA_LOGO
        data[0xA0:0xAC] = title[:12].ljust(12, b" ")
        data[0xAC:0xB0] = code[:4].ljust(4, b" ")
        data[0xB0:0xB2] = b"01"
        data[0xB2] = 0x96
        data[0xBD] = (-sum(data[0xA0:0xBD]) - 0x19) & 0xFF
        return bytes(data)

    def test_multi_game_archive_uses_each_member_title(self):
        import io
        import json

        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("Pokemon Red.gba", self.gba_fixture(b"POKEMON RED", b"RED1"))
            zf.writestr("Pokemon Blue.gba", self.gba_fixture(b"POKEMON BLUE", b"BLU1"))
        archive_data = archive_buffer.getvalue()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/collection.zip":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(archive_data)))
                    self.end_headers()
                    self.wfile.write(archive_data)
                else:
                    self.send_error(404)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as work:
                work_root = Path(work)
                library = work_root / "library"
                discoveries_file = work_root / "discoveries.json"
                sources_file = work_root / "sources.json"
                staging = work_root / "staging"
                reports = work_root / "reports"
                url = f"http://127.0.0.1:{server.server_port}/collection.zip"
                candidate = {
                    "id": "collection01", "url": url, "source_id": "local",
                    "source_label": "local test source", "game_title": "Pokemon Collection",
                    "filename": "collection.zip", "extension": ".zip",
                    "confidence": 100, "evidence": "test fixture", "status": "discovered",
                    "distribution_type": "homebrew",
                }
                discoveries_file.write_text(json.dumps({"candidates": [candidate]}), encoding="utf-8")
                sources_file.write_text(json.dumps({"sources": [{
                    "id": "local", "url": f"http://127.0.0.1:{server.server_port}/",
                    "authorized_by_user": True, "enabled": True,
                }]}), encoding="utf-8")
                wishlist = [
                    {"title": "Pokemon Collection", "aliases": [], "distribution_type": "homebrew"},
                    {"title": "Pokemon Red", "aliases": [], "distribution_type": "homebrew"},
                    {"title": "Pokemon Blue", "aliases": [], "distribution_type": "homebrew"},
                ]
                candidate["wishlist_key"] = tool.wishlist_entry_key(wishlist[0])
                candidate["game_id"] = str(wishlist[0].get("id", ""))
                discoveries_file.write_text(json.dumps({"candidates": [candidate]}), encoding="utf-8")
                config = {"library_dir": str(library), "max_download_mb": 4, "max_unpacked_mb": 8,
                          "max_archive_ratio": 120, "auto_import_structurally_valid": True}
                real_fetcher = tool.SafeFetcher
                with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]), \
                     patch("nuge_tool.SafeFetcher", side_effect=lambda *a, **kw: real_fetcher(*a, allow_nonstandard_ports=True, **kw)), \
                     patch("nuge_tool.load_wishlist", return_value=wishlist), \
                     patch("builtins.input", return_value="y"), \
                     patch.object(tool, "DISCOVERIES_PATH", discoveries_file), \
                     patch.object(tool, "SOURCES_PATH", sources_file), \
                     patch.object(tool, "STAGING_DIR", staging), \
                     patch.object(tool, "REPORT_DIR", reports):
                    tool.process_downloads(config)
                files = sorted(p.name for p in (library / "GameBoyAdvance").rglob("*.gba"))
                self.assertEqual(files, ["Pokemon Blue.gba", "Pokemon Red.gba"])
                manifest = json.loads((library / tool.MANIFEST_NAME).read_text(encoding="utf-8"))
                titles = {entry["title"] for entry in manifest["entries"]}
                self.assertEqual(titles, {"Pokemon Blue", "Pokemon Red"})
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class WishlistImportTests(unittest.TestCase):
    def test_imports_list_of_titles_and_game_objects_without_platform_names(self):
        legacy = {
            "games": [
                {"title": "Pokemon Red", "platform": {"name": "Game Boy"}},
                {"name": "Pokemon Blue", "platform": "Game Boy"},
                {"title": "The Legend of Zelda", "aliases": ["Zelda"]},
            {"title": "Pokemon Red", "aliases": []},
            {"title": "Pokemon Blue", "aliases": []},
            ],
            "metadata": {"platform": {"name": "Nintendo DS"}},
        }
        result = tool._walk_wishlist_json(legacy)
        titles = {entry["title"] for entry in result}
        self.assertEqual(titles, {"Pokemon Red", "Pokemon Blue", "The Legend of Zelda"})

    def test_top_level_string_list_is_supported(self):
        result = tool._walk_wishlist_json(["Pokemon Red", "Pokemon Blue"])
        self.assertEqual({entry["title"] for entry in result}, {"Pokemon Red", "Pokemon Blue"})

    def test_246_entry_legacy_wishlist_migrates_without_loss(self):
        legacy = {"games": [{"title": f"Test Game {i:03d}", "platform": "GBA"} for i in range(246)]}
        result = tool._walk_wishlist_json(legacy)
        self.assertEqual(len(result), 246)

    def test_token_query_urls_are_rejected(self):
        self.assertTrue(tool.has_sensitive_query("https://example.com/file.gba?token=secret"))
        self.assertFalse(tool.has_sensitive_query("https://example.com/games?category=gba"))


class MatchingTests(unittest.TestCase):
    def setUp(self):
        self.wishlist = [
            {"title": "Pokemon SoulSilver", "aliases": ["Pokemon Silver Soul"]},
            {"title": "Pokemon SoulSilver Randomizer", "aliases": []},
            {"title": "The Legend of Zelda", "aliases": ["Zelda"]},
            {"title": "Pokemon Red", "aliases": []},
            {"title": "Pokemon Blue", "aliases": []},
        ]

    def test_exact_filename_match(self):
        game, score, evidence = tool.match_game("Download", "Pokemon_SoulSilver.gba", "", self.wishlist)
        self.assertEqual(game["title"], "Pokemon SoulSilver")
        self.assertEqual(score, 100)

    def test_listing_parser_keeps_neighboring_cards_separate(self):
        markup = ("<div class='game-grid'>"
                  "<div class='game-card'><h3>Pokemon Red</h3><a href='/red.gba'>Download</a></div>"
                  "<div class='game-card'><h3>Pokemon Blue</h3><a href='/blue.gba'>Download</a></div>"
                  "</div>")
        parser = tool.LinkParser()
        parser.feed(markup)
        red, _, _ = tool.match_game("Download", "red.gba", parser.links[0]["context"], self.wishlist)
        blue, _, _ = tool.match_game("Download", "blue.gba", parser.links[1]["context"], self.wishlist)
        self.assertEqual(red["title"], "Pokemon Red")
        self.assertEqual(blue["title"], "Pokemon Blue")

    def test_randomizer_does_not_match_original(self):
        game, score, _ = tool.match_game("Download", "Pokemon_SoulSilver_Randomizer.gba", "", self.wishlist)
        self.assertIsNotNone(game)
        self.assertEqual(game["title"], "Pokemon SoulSilver Randomizer")

    def test_card_text_match(self):
        game, score, _ = tool.match_game("Download", "game.zip", "Pokemon SoulSilver — English Version", self.wishlist)
        self.assertEqual(game["title"], "Pokemon SoulSilver")
        self.assertEqual(score, 85)

    def test_unlisted_randomizer_does_not_match_base_game(self):
        base_only = [{"title": "Pokemon SoulSilver", "aliases": []}]
        game, _, _ = tool.match_game("Download", "Pokemon_SoulSilver_Randomizer.gba", "", base_only)
        self.assertIsNone(game)

    def test_variant_diagnostic_handles_inserted_randomized_token(self):
        base_only = [{"title": "Pokemon Red", "aliases": []}]
        reason = tool.diagnose_variant_mismatch("Version 1", "Pokemon_Randomized_Red_1.gbc", "", base_only)
        self.assertIsNotNone(reason)
        self.assertIn("modified variant", reason)
        self.assertIn("Pokemon Red", reason)

    def test_variant_diagnostic_does_not_flag_unmodified_filename(self):
        base_only = [{"title": "Pokemon Red", "aliases": []}]
        reason = tool.diagnose_variant_mismatch("Download", "Pokemon_Red.gbc", "", base_only)
        self.assertIsNone(reason)

    def test_emulator_package_is_classified_as_software(self):
        marker = tool.classify_non_game_software("visualboyadvance-m-Mac.zip", "Click here")
        self.assertEqual(marker, "visualboyadvance")

    def test_generic_button_without_context_does_not_match(self):
        game, _, _ = tool.match_game("Download", "download.zip", "", self.wishlist)
        self.assertIsNone(game)

    def test_data_href_button_is_captured_without_bleeding_into_next_link(self):
        parser = tool.LinkParser()
        parser.feed("<div class='game-card'><h3>Pokemon Red</h3><button role='link' data-href='/red.gba'>Download Pokemon Red</button></div>"
                    "<a href='/pokemon-blue.gba'>Download Pokemon Blue</a>")
        self.assertEqual(len(parser.links), 2)
        self.assertEqual(parser.links[0]['href'], '/red.gba')
        self.assertIn('Pokemon Red', parser.links[0]['text'])
        self.assertEqual(parser.links[1]['href'], '/pokemon-blue.gba')

    def test_multiple_titles_in_card_are_ambiguous(self):
        game, _, explanation = tool.match_game("Download", "file.zip", "Pokemon SoulSilver and The Legend of Zelda", self.wishlist)
        self.assertIsNone(game)
        self.assertIn("Ambiguous", explanation)


class SafetyTests(unittest.TestCase):
    def test_obfuscated_numeric_hosts_blocked(self):
        for host in ("2130706433", "0177.0.0.1", "0x7f000001"):
            with self.assertRaises(tool.SafeNetworkError):
                tool.resolve_public_ips(host, 80)

    def test_private_literal_ip_blocked(self):
        with self.assertRaises(tool.SafeNetworkError):
            tool.resolve_public_ips("127.0.0.1", 80)

    def test_special_ip_ranges_and_ipv4_mapped_ipv6_are_blocked(self):
        hosts = (
            "0.0.0.0",
            "10.1.2.3",
            "100.64.0.1",
            "127.0.0.1",
            "169.254.10.20",
            "172.16.0.1",
            "192.168.1.1",
            "192.0.2.1",
            "198.51.100.1",
            "203.0.113.1",
            "224.0.0.1",
            "240.0.0.1",
            "::",
            "::1",
            "::ffff:127.0.0.1",
            "fc00::1",
            "fe80::1",
            "ff02::1",
            "2001:db8::1",
        )
        for host in hosts:
            with self.subTest(host=host):
                with self.assertRaises(tool.SafeNetworkError):
                    tool.resolve_public_ips(host, 443)

    def test_dns_resolution_rejects_a_mixed_public_and_private_answer_set(self):
        public = ("AF_INET", "SOCK_STREAM", 6, "", ("8.8.8.8", 443))
        private = ("AF_INET", "SOCK_STREAM", 6, "", ("127.0.0.1", 443))
        with patch("nuge_tool.socket.getaddrinfo", return_value=[public, private]):
            with self.assertRaises(tool.SafeNetworkError):
                tool.resolve_public_ips("mixed.example.test", 443)

    def test_dns_resolution_accepts_only_public_addresses(self):
        first = ("AF_INET", "SOCK_STREAM", 6, "", ("8.8.8.8", 443))
        second = ("AF_INET", "SOCK_STREAM", 6, "", ("1.1.1.1", 443))
        with patch("nuge_tool.socket.getaddrinfo", return_value=[first, second]):
            self.assertEqual(
                tool.resolve_public_ips("public.example.test", 443),
                ["8.8.8.8", "1.1.1.1"],
            )

    def test_zip_slip_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            archive = root / "bad.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("../../escape.gba", b"not a rom")
            members, warnings = tool.extract_zip_safely(archive, root / "stage", tool.default_config())
            self.assertEqual(members, [])
            self.assertTrue(any("unsafe archive path" in x.casefold() for x in warnings))

    def test_manifest_import_is_non_overwriting_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "library"
            root.mkdir()
            # Use a valid GBA fixture from FormatTests.
            fixture = FormatTests()._gba_fixture()
            staged = Path(d) / "one.gba"
            staged.write_bytes(fixture)
            validation = tool.validate_rom(staged)
            manifest = tool.load_manifest(root)
            hashes = tool.existing_hashes(root, manifest)
            status, _ = tool.import_validated_file(staged, "Test Game", validation, {"source_label": "fixture"}, root, manifest, hashes)
            self.assertEqual(status, "imported")
            self.assertEqual(
                Path(manifest["entries"][0]["relative_path"]),
                Path("GameBoyAdvance") / "Test Game" / "one.gba",
            )
            status2, _ = tool.import_validated_file(staged, "Test Game", validation, {"source_label": "fixture"}, root, manifest, hashes)
            self.assertEqual(status2, "duplicate")
            self.assertEqual(len(list((root / "GameBoyAdvance").rglob("*.gba"))), 1)

    def test_missing_manifest_file_does_not_block_reimport_of_owned_copy(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "library"
            root.mkdir()
            fixture = FormatTests()._gba_fixture()
            staged = Path(d) / "one.gba"
            staged.write_bytes(fixture)
            validation = tool.validate_rom(staged)
            manifest = tool.load_manifest(root)
            hashes = tool.existing_hashes(root, manifest)
            status, _ = tool.import_validated_file(
                staged, "Test Game", validation,
                {"source_label": "fixture"}, root, manifest, hashes,
            )
            self.assertEqual(status, "imported")

            saved_path = root / manifest["entries"][0]["relative_path"]
            self.assertTrue(saved_path.is_file())
            saved_path.unlink()

            hashes_after_loss = tool.existing_hashes(root, manifest)
            self.assertNotIn(tool.sha256_file(staged), hashes_after_loss)
            status_again, message = tool.import_validated_file(
                staged, "Test Game", validation,
                {"source_label": "fixture"}, root, manifest, hashes_after_loss,
            )
            self.assertEqual(status_again, "imported", message)
            self.assertEqual(len(list((root / "GameBoyAdvance").rglob("*.gba"))), 1)



class LocalEndToEndTests(unittest.TestCase):
    @staticmethod
    def gba_fixture() -> bytes:
        data = bytearray(1024 * 1024)
        data[0x04:0xA0] = tool.GBA_LOGO
        data[0xA0:0xAC] = b"TEST GAME   "
        data[0xAC:0xB0] = b"TGME"
        data[0xB0:0xB2] = b"01"
        data[0xB2] = 0x96
        data[0xBD] = (-sum(data[0xA0:0xBD]) - 0x19) & 0xFF
        return bytes(data)

    def test_local_listing_discovery_and_binary_fetch(self):
        rom = self.gba_fixture()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/list":
                    body = (b'<html><body><article class="game-card">'
                            b'<h2>Pokemon Test Homebrew</h2>'
                            b'<a href="/files/pokemon_test_homebrew.gba">Download</a>'
                            + f'<a href="http://localhost:{server.server_port}/files/pokemon_test_homebrew.gba">External mirror</a>'.encode()
                            + b'</article></body></html>')
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/files/pokemon_test_homebrew.gba":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(rom)))
                    self.end_headers()
                    self.wfile.write(rom)
                elif self.path == "/files/fake.gba":
                    body = b"<!doctype html><html>blocked</html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(404)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            root_url = f"http://127.0.0.1:{server.server_port}/list"
            source = {"id": "local", "url": root_url, "label": "local fixture", "authorized_by_user": True}
            wishlist = [{"title": "Pokemon Test Homebrew", "aliases": [], "distribution_type": "homebrew"}]
            with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]):
                candidates, summary = tool.discover_source(source, wishlist, {"max_pages_per_source": 5, "max_crawl_depth": 1}, tool.SafeFetcher(allow_nonstandard_ports=True))
                self.assertEqual(summary["status"], "candidates_found")
                self.assertEqual(len(candidates), 1)
                self.assertEqual(candidates[0]["game_title"], "Pokemon Test Homebrew")
                self.assertGreater(summary["external_intermediate_links_not_followed"], 0)
                staged = Path(tempfile.gettempdir()) / "nuge_local_fixture.part.gba"
                try:
                    result = tool.SafeFetcher(allow_nonstandard_ports=True).fetch_to_path(candidates[0]["url"], staged, 2 * 1024 * 1024)
                    self.assertEqual(result.size, len(rom))
                    valid = tool.validate_rom(staged)
                    self.assertTrue(valid.valid)
                    self.assertEqual(valid.level, "structurally_valid")
                finally:
                    staged.unlink(missing_ok=True)

                # Exercise the real batch processor end-to-end against the local fixture.
                with tempfile.TemporaryDirectory() as work:
                    work_root = Path(work)
                    library = work_root / "library"
                    staging = work_root / "staging"
                    reports = work_root / "reports"
                    discoveries_file = work_root / "discoveries.json"
                    sources_file = work_root / "sources.json"
                    wishlist_file = work_root / "wishlist.json"
                    candidates[0]["id"] = f"../../{work_root.name}/escape"
                    candidates[0]["distribution_type"] = "unspecified"
                    discoveries_file.write_text(__import__("json").dumps({"candidates": candidates}), encoding="utf-8")
                    sources_file.write_text(__import__("json").dumps({"sources": [source]}), encoding="utf-8")
                    wishlist_file.write_text(__import__("json").dumps({"games": wishlist}), encoding="utf-8")
                    candidate_config = {
                        "library_dir": str(library), "request_timeout_seconds": 10,
                        "max_download_mb": 2, "max_unpacked_mb": 4,
                        "max_archive_ratio": 120, "auto_import_structurally_valid": True,
                    }
                    real_fetcher = tool.SafeFetcher
                    with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]), \
                         patch("nuge_tool.SafeFetcher", side_effect=lambda *a, **kw: real_fetcher(*a, allow_nonstandard_ports=True, **kw)), \
                         patch("builtins.input", return_value="y"), \
                         patch.object(tool, "DISCOVERIES_PATH", discoveries_file), \
                         patch.object(tool, "SOURCES_PATH", sources_file), \
                          patch.object(tool, "WISHLIST_PATH", wishlist_file), \
                         patch.object(tool, "STAGING_DIR", staging), \
                         patch.object(tool, "REPORT_DIR", reports):
                        tool.process_downloads(candidate_config)
                    imported = list((library / "GameBoyAdvance").rglob("*.gba"))
                    self.assertEqual(len(imported), 1)
                    saved = __import__("json").loads(discoveries_file.read_text(encoding="utf-8"))
                    self.assertEqual(saved["candidates"][0]["status"], "imported")
                    self.assertEqual(list(staging.iterdir()), [])
                    self.assertFalse((work_root / "escape.part.gba").exists())
                    self.assertTrue((library / tool.MANIFEST_NAME).is_file())
                    self.assertTrue(list(reports.glob("batch_*.txt")))

                fake = Path(tempfile.gettempdir()) / "nuge_local_fake.part.gba"
                try:
                    with self.assertRaises(tool.SafeNetworkError):
                        tool.SafeFetcher(allow_nonstandard_ports=True).fetch_to_path(f"http://127.0.0.1:{server.server_port}/files/fake.gba", fake, 1024 * 1024)
                    self.assertFalse(fake.exists())
                finally:
                    fake.unlink(missing_ok=True)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class WishlistIntegrityRegressionTests(unittest.TestCase):
    def test_platform_aliases_normalize_canonical_nuge_names(self):
        expected = {
            "GameBoyAdvance": "GameBoyAdvance",
            "GameBoyColor": "GameBoyColor",
            "NintendoDS": "NintendoDS",
            "Nintendo3DS": "Nintendo3DS",
            "Nintendo64": "Nintendo64",
            "SuperNintendo": "SuperNintendo",
            "NintendoSwitch": "NintendoSwitch",
            "Switch": "NintendoSwitch",
        }
        for source, target in expected.items():
            with self.subTest(source=source):
                self.assertEqual(tool.platform_group(source), target)

    def test_duplicate_titles_on_different_platforms_are_preserved_and_matched(self):
        games = [
            {"id": "chrono-snes", "title": "Chrono Trigger", "platform": "SNES", "aliases": []},
            {"id": "chrono-nds", "title": "Chrono Trigger", "platform": "NintendoDS", "aliases": []},
            {"id": "zelda-wiiu", "title": "The Legend of Zelda Breath of the Wild", "platform": "WiiU", "aliases": []},
            {"id": "zelda-switch", "title": "The Legend of Zelda Breath of the Wild", "platform": "NintendoSwitch", "aliases": []},
        ]
        parsed = tool._walk_wishlist_json({"games": games})
        self.assertEqual(len(parsed), 4)
        nds, _, _ = tool.match_game("Chrono Trigger Nintendo DS", "chronotrigger.nds", "", parsed)
        snes, _, _ = tool.match_game("Chrono Trigger SNES", "chronotrigger.sfc", "", parsed)
        self.assertEqual(nds["id"], "chrono-nds")
        self.assertEqual(snes["id"], "chrono-snes")

    def test_legacy_242_entries_reconcile_to_canonical_246_without_loss(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            app_dir = root / "NUGE_Collection_Tool"
            app_dir.mkdir()
            source_path = Path(__file__).parent / "NUGE_Game_Wishlist.json"
            canonical_text = source_path.read_text(encoding="utf-8-sig")
            canonical_obj = json.loads(canonical_text)
            (root / "NUGE_Game_Wishlist.json").write_text(canonical_text, encoding="utf-8")

            # Reproduce V1.0's title-only deduplication: same display titles on
            # different consoles collapsed to a single entry.
            old_242 = []
            seen_titles = set()
            for game in tool._walk_wishlist_json(canonical_obj):
                title_key = tool.normalize_text(game["title"])
                if title_key in seen_titles:
                    continue
                seen_titles.add(title_key)
                old_242.append({
                    "title": game["title"],
                    "platform": game.get("platform", ""),
                    "aliases": game.get("aliases", []),
                })
            self.assertEqual(len(old_242), 242)

            wishlist_file = root / "data" / "wishlist.json"
            wishlist_file.parent.mkdir()
            wishlist_file.write_text(json.dumps({"games": old_242}), encoding="utf-8")
            with patch.object(tool, "APP_DIR", app_dir), patch.object(tool, "WISHLIST_PATH", wishlist_file):
                restored = tool.reconcile_legacy_wishlist()
                loaded = tool.load_wishlist()
            self.assertEqual(restored, 4)
            self.assertEqual(len(loaded), 246)
            self.assertEqual(len({tool.wishlist_entry_key(x) for x in loaded}), 246)

    def test_current_canonical_user_wishlist_imports_all_246_entries(self):
        source_path = Path(__file__).parent / "NUGE_Game_Wishlist.json"
        self.assertTrue(source_path.is_file(), "Canonical wishlist fixture must ship with the package.")
        raw = json.loads(source_path.read_text(encoding="utf-8-sig"))
        imported = tool._walk_wishlist_json(raw)
        self.assertEqual(len(raw["games"]), 246)
        self.assertEqual(len(imported), 246)
        self.assertEqual(len({tool.wishlist_entry_key(x) for x in imported}), 246)


class DiscoveryDiagnosticsTests(unittest.TestCase):
    def test_discovery_report_explains_direct_matches_unmatched_and_external_links(self):
        markup = (b"<html><body>"
                  b"<article class='game-card'><h2>Example Homebrew</h2>"
                  b"<a href='/files/example_homebrew.gba'>Download</a></article>"
                  b"<a href='https://cdn.example.invalid/interstitial'>Download mirror</a>"
                  b"<a href='/files/unknown.gbc'>Download unknown</a>"
                  b"<a href='/patches/example.ips'>Official patch</a>"
                  b"</body></html>")
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(markup)))
                self.end_headers()
                self.wfile.write(markup)
            def log_message(self, *_args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            source = {"id": "local", "url": f"http://127.0.0.1:{server.server_port}/", "authorized_by_user": True}
            wishlist = [{"id": "homebrew-1", "title": "Example Homebrew", "platform": "GameBoyAdvance", "aliases": [], "distribution_type": "homebrew"}]
            with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]):
                candidates, summary = tool.discover_source(
                    source, wishlist, {"max_pages_per_source": 5, "max_crawl_depth": 0, "request_delay_ms": 0, "enable_sitemap_discovery": False},
                    tool.SafeFetcher(allow_nonstandard_ports=True),
                )
            self.assertEqual(summary["status"], "candidates_found")
            self.assertEqual(summary["pages_scanned"], 1)
            self.assertEqual(summary["direct_file_links_seen"], 2)
            self.assertEqual(summary["matched_direct_links"], 1)
            self.assertEqual(summary["unmatched_direct_links"], 1)
            self.assertEqual(summary["external_intermediate_links_not_followed"], 1)
            self.assertEqual(summary["patch_file_links_seen"], 1)
            self.assertEqual(candidates[0]["game_id"], "homebrew-1")
            self.assertTrue(summary["samples"]["unmatched_direct_links"])
            self.assertTrue(summary["samples"]["external_intermediate_links"])
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)

    def test_no_links_is_reported_as_no_links_not_success(self):
        markup = b"<html><body><main><h1>JavaScript app</h1><div id='app'></div></main></body></html>"
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(markup)
            def log_message(self, *_args): pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            source = {"id": "local", "url": f"http://127.0.0.1:{server.server_port}/", "authorized_by_user": True}
            with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]):
                candidates, summary = tool.discover_source(source, [{"title": "Example", "aliases": []}], {"max_crawl_depth": 0, "request_delay_ms": 0}, tool.SafeFetcher(allow_nonstandard_ports=True))
            self.assertEqual(candidates, [])
            self.assertEqual(summary["status"], "no_links_detected")
            self.assertIn("JavaScript-rendered", summary["interpretation"])
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)

    def test_unclassified_wishlist_entries_are_not_eligible_for_web_download(self):
        markup = b"<html><body><article class='game-card'><h2>Commercial Example</h2><a href='/files/commercial_example.gba'>Download</a></article></body></html>"
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(markup)
            def log_message(self, *_args): pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            source = {"id": "local", "url": f"http://127.0.0.1:{server.server_port}/", "authorized_by_user": True}
            wishlist = [{"title": "Commercial Example", "platform": "GameBoyAdvance", "aliases": [], "distribution_type": "unspecified"}]
            with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]):
                candidates, summary = tool.discover_source(source, wishlist, {"max_crawl_depth": 0, "request_delay_ms": 0}, tool.SafeFetcher(allow_nonstandard_ports=True))
            self.assertEqual(candidates, [])
            self.assertEqual(summary["status"], "content_scope_not_declared")
            self.assertEqual(summary["blocked_unclassified_downloads"], 1)
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)

    def test_page_attempt_limit_includes_non_html_responses(self):
        calls = []
        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                calls.append(url)
                return tool.FetchResult(200, url, {"content-type": "application/octet-stream"}, data=b"binary")
        source = {"id": "local", "url": "https://example.test/", "authorized_by_user": True}
        found, summary = tool.discover_source(source, [], {"max_pages_per_source": 3, "max_crawl_depth": 2, "enable_sitemap_discovery": False}, FakeFetcher())
        self.assertEqual(found, [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(summary["non_html_pages_skipped"], 1)
        self.assertEqual(summary["status"], "unsupported_content_type")


class DiscoveryDiagnosisPolishTests(unittest.TestCase):
    def _run_page(self, markup: bytes, wishlist: list[dict], max_pages: int = 5):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(markup)
            def log_message(self, *_args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            source = {"id": "diagnosis", "url": f"http://127.0.0.1:{server.server_port}/", "authorized_by_user": True}
            with patch("nuge_tool.resolve_public_ips", return_value=["127.0.0.1"]):
                return tool.discover_source(source, wishlist, {"max_pages_per_source": max_pages, "max_crawl_depth": 2, "request_delay_ms": 0}, tool.SafeFetcher(allow_nonstandard_ports=True))
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)

    def test_only_emulator_zip_is_not_reported_as_game_download(self):
        markup = b"<html><body><article><h2>Emulators for Android and Mac</h2><a href='/visualboyadvance-m-Mac.zip'>Click here</a></article></body></html>"
        found, summary = self._run_page(markup, [{"title": "Pokemon Red", "platform": "GameBoy", "aliases": []}])
        self.assertEqual(found, [])
        self.assertEqual(summary["non_game_software_links"], 1)
        self.assertEqual(summary["status"], "no_game_downloads_detected")

    def test_randomized_base_game_is_diagnosed_but_not_matched(self):
        markup = b"<html><body><article class='game-card'><h2>Randomizer seeds</h2><a href='/Pokemon_Randomized_Red_1.gbc'>Version 1</a></article></body></html>"
        found, summary = self._run_page(markup, [{"title": "Pokemon Red", "platform": "GameBoy", "aliases": []}])
        self.assertEqual(found, [])
        self.assertEqual(summary["variant_mismatch_links"], 1)
        self.assertEqual(summary["status"], "variant_mismatch_only")
        self.assertIn("modified variant", summary["samples"]["variant_mismatch_links"][0]["reason"])

    def test_page_limit_is_explicitly_marked_as_partial(self):
        markup = b"<html><body><a href='/page-a'>A</a><a href='/page-b'>B</a></body></html>"
        found, summary = self._run_page(markup, [], max_pages=1)
        self.assertEqual(found, [])
        self.assertTrue(summary["page_limit_reached"])
        self.assertEqual(summary["scan_completeness"], "partial_page_limit")
        self.assertIn("No conclusion should be drawn", summary["scope_note"])

    def test_duplicate_variant_urls_are_counted_before_title_matching(self):
        markup = b"""<html><body><article class='game-card'>
          <h2>Randomized Pokemon Red</h2>
          <a href='/Pokemon_Randomized_Red_1.gbc'>Version 1</a>
          <a href='/Pokemon_Randomized_Red_1.gbc'>Version 1 mirror</a>
        </article></body></html>"""
        found, summary = self._run_page(markup, [{"title": "Pokemon Red", "platform": "GameBoy", "aliases": []}])
        self.assertEqual(found, [])
        self.assertEqual(summary["direct_file_links_seen"], 2)
        self.assertEqual(summary["unique_direct_file_urls"], 1)
        self.assertEqual(summary["duplicate_download_links"], 1)
        self.assertEqual(summary["variant_mismatch_links"], 1)
        self.assertEqual(summary["unmatched_direct_links"], 1)

    def test_social_link_is_not_marked_intermediate_from_page_context(self):
        markup = b"""<html><body><article class='game-card'>
          <h2>Game downloads and updates</h2>
          <a href='https://social.example/community'>Community</a>
        </article></body></html>"""
        found, summary = self._run_page(markup, [{"title": "Pokemon Red", "platform": "GameBoy", "aliases": []}])
        self.assertEqual(found, [])
        self.assertEqual(summary["external_intermediate_links_not_followed"], 0)
        self.assertEqual(summary["external_links_not_followed"], 1)

    def test_external_download_anchor_is_reported_with_anchor_and_context_separate(self):
        markup = b"""<html><body><article class='game-card'>
          <h2>Public-domain homebrew</h2>
          <a href='https://files.example/download/teaching-demo'>Download</a>
        </article></body></html>"""
        found, summary = self._run_page(markup, [{"title": "Demo Game", "platform": "GameBoyAdvance", "aliases": [], "distribution_type": "homebrew"}])
        self.assertEqual(found, [])
        self.assertEqual(summary["external_intermediate_links_not_followed"], 1)
        sample = summary["samples"]["external_intermediate_links"][0]
        self.assertEqual(sample["link_text"], "Download")
        self.assertIn("Public-domain homebrew", sample["listing_context"])


class LocalFolderImportTests(unittest.TestCase):
    @staticmethod
    def gba_fixture() -> bytes:
        data = bytearray(1024 * 1024)
        data[0x04:0xA0] = tool.GBA_LOGO
        data[0xA0:0xAC] = b"LOCAL GAME  "
        data[0xAC:0xB0] = b"LOCL"
        data[0xB0:0xB2] = b"01"
        data[0xB2] = 0x96
        data[0xBD] = (-sum(data[0xA0:0xBD]) - 0x19) & 0xFF
        return bytes(data)

    def test_local_import_copies_verified_file_without_modifying_source(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d); source = work / "provided"; source.mkdir()
            original = source / "My Local Homebrew.gba"
            original_bytes = self.gba_fixture(); original.write_bytes(original_bytes)
            library = work / "library"; staging = work / "staging"; reports = work / "reports"
            with patch("builtins.input", return_value=str(source)), \
                 patch.object(tool, "load_wishlist", return_value=[]), \
                 patch.object(tool, "STAGING_DIR", staging), \
                 patch.object(tool, "REPORT_DIR", reports):
                tool.import_local_folder({"library_dir": str(library), "max_download_mb": 4, "max_unpacked_mb": 8, "max_archive_ratio": 120})
            imported = list((library / "GameBoyAdvance").rglob("*.gba"))
            self.assertEqual(len(imported), 1)
            self.assertEqual(imported[0].read_bytes(), original_bytes)
            self.assertEqual(original.read_bytes(), original_bytes)
            manifest = json.loads((library / tool.MANIFEST_NAME).read_text(encoding="utf-8"))
            self.assertEqual(manifest["entries"][0]["source_authorization"], "local_user_supplied")
            self.assertEqual(manifest["entries"][0]["identity_status"], "local_filename_unconfirmed")

    def test_invalid_local_file_is_reported_but_never_moved_or_deleted(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d); source = work / "provided"; source.mkdir()
            original = source / "Not A ROM.gba"
            original_bytes = b"<!doctype html><html>not a rom</html>"; original.write_bytes(original_bytes)
            library = work / "library"
            with patch("builtins.input", return_value=str(source)), \
                 patch.object(tool, "load_wishlist", return_value=[]), \
                 patch.object(tool, "STAGING_DIR", work / "staging"), \
                 patch.object(tool, "REPORT_DIR", work / "reports"):
                tool.import_local_folder({"library_dir": str(library), "max_download_mb": 4, "max_unpacked_mb": 8, "max_archive_ratio": 120})
            self.assertTrue(original.exists())
            self.assertEqual(original.read_bytes(), original_bytes)
            self.assertFalse((library / "GameBoyAdvance" / original.name).exists())
            report = next((work / "reports").glob("local_import_*.json"))
            data = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(data["quarantined"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class PatchFormatTests(unittest.TestCase):
    @staticmethod
    def _ips(records, truncate=None):
        data = bytearray(b"PATCH")
        for offset, kind, payload in records:
            data.extend(offset.to_bytes(3, "big"))
            if kind == "data":
                data.extend(len(payload).to_bytes(2, "big"))
                data.extend(payload)
            elif kind == "rle":
                count, value = payload
                data.extend(b"\x00\x00")
                data.extend(count.to_bytes(2, "big"))
                data.append(value)
            else:
                raise AssertionError(kind)
        data.extend(b"EOF")
        if truncate is not None:
            data.extend(truncate.to_bytes(3, "big"))
        return bytes(data)

    @staticmethod
    def _bps(source, target, actions):
        body = bytearray(b"BPS1")
        body.extend(tool._encode_patch_vlv(len(source)))
        body.extend(tool._encode_patch_vlv(len(target)))
        body.extend(tool._encode_patch_vlv(0))
        for action, length, extra in actions:
            action_type = {"source_read": 0, "target_read": 1, "source_copy": 2, "target_copy": 3}[action]
            body.extend(tool._encode_patch_vlv(((length - 1) << 2) | action_type))
            if action == "target_read":
                body.extend(extra)
            elif action in {"source_copy", "target_copy"}:
                delta = int(extra)
                encoded = (abs(delta) << 1) | (1 if delta < 0 else 0)
                body.extend(tool._encode_patch_vlv(encoded))
        body.extend((zlib.crc32(source) & 0xFFFFFFFF).to_bytes(4, "little"))
        body.extend((zlib.crc32(target) & 0xFFFFFFFF).to_bytes(4, "little"))
        body.extend((zlib.crc32(body) & 0xFFFFFFFF).to_bytes(4, "little"))
        return bytes(body)

    @staticmethod
    def _ups(source, target):
        body = bytearray(b"UPS1")
        body.extend(tool._encode_patch_vlv(len(source)))
        body.extend(tool._encode_patch_vlv(len(target)))
        cursor = 0
        limit = len(target)
        index = 0
        while index < limit:
            src_byte = source[index] if index < len(source) else 0
            xor_byte = src_byte ^ target[index]
            if xor_byte == 0:
                index += 1
                continue
            start = index
            run = bytearray()
            while index < limit:
                src_byte = source[index] if index < len(source) else 0
                xor_byte = src_byte ^ target[index]
                if xor_byte == 0:
                    break
                run.append(xor_byte)
                index += 1
            body.extend(tool._encode_patch_vlv(start - cursor))
            body.extend(run)
            body.append(0)
            cursor = index + 1  # the zero terminator is one unchanged byte
            index += 1
        body.extend((zlib.crc32(source) & 0xFFFFFFFF).to_bytes(4, "little"))
        body.extend((zlib.crc32(target) & 0xFFFFFFFF).to_bytes(4, "little"))
        body.extend((zlib.crc32(body) & 0xFFFFFFFF).to_bytes(4, "little"))
        return bytes(body)

    def test_ips_normal_and_rle_records(self):
        source = bytearray(b"0123456789")
        patch = self._ips([(2, "data", b"AB"), (6, "rle", (3, 0x7F))])
        result = tool.apply_patch_bytes(bytes(source), patch, "ips", 1024)[0]
        self.assertEqual(result, b"01AB45\x7f\x7f\x7f9")

    def test_ips_truncation_extension(self):
        result = tool.apply_patch_bytes(b"abcdefgh", self._ips([], truncate=4), "ips", 1024)[0]
        self.assertEqual(result, b"abcd")

    def test_ips_missing_eof_rejected(self):
        with self.assertRaises(tool.PatchError):
            tool.apply_patch_bytes(b"abc", b"PATCH\x00\x00\x00\x00\x01X", "ips", 1024)

    def test_ips_output_limit_enforced(self):
        patch = self._ips([(100, "data", b"X")])
        with self.assertRaises(tool.PatchError):
            tool.apply_patch_bytes(b"abc", patch, "ips", 64)

    def test_bps_source_read_and_target_read(self):
        source = b"ABCD"
        target = b"ABCDxyz"
        patch = self._bps(source, target, [("source_read", 4, None), ("target_read", 3, b"xyz")])
        result, info = tool.apply_patch_bytes(source, patch, "bps", 1024)
        self.assertEqual(result, target)
        self.assertTrue(info["source_crc_verified"] and info["target_crc_verified"] and info["patch_crc_verified"])

    def test_bps_source_copy(self):
        source = b"0123456789"
        target = b"3456"
        patch = self._bps(source, target, [("source_copy", 4, 3)])
        self.assertEqual(tool.apply_patch_bytes(source, patch, "bps", 1024)[0], target)

    def test_bps_overlapping_target_copy(self):
        source = b""
        target = b"AAAAA"
        patch = self._bps(source, target, [("target_read", 1, b"A"), ("target_copy", 4, 0)])
        self.assertEqual(tool.apply_patch_bytes(source, patch, "bps", 1024)[0], target)

    def test_bps_wrong_source_rejected(self):
        source = b"ABCD"
        target = b"WXYZ"
        patch = self._bps(source, target, [("target_read", 4, target)])
        with self.assertRaises(tool.PatchError):
            tool.apply_patch_bytes(b"NOPE", patch, "bps", 1024)

    def test_bps_corrupt_patch_crc_rejected(self):
        source = b"ABCD"
        target = b"WXYZ"
        patch = bytearray(self._bps(source, target, [("target_read", 4, target)]))
        patch[9] ^= 1
        with self.assertRaises(tool.PatchError):
            tool.apply_patch_bytes(source, bytes(patch), "bps", 1024)

    def test_ups_forward_patch_and_target_expansion(self):
        source = b"abc"
        target = b"aXcYZ"
        patch = self._ups(source, target)
        result, info = tool.apply_patch_bytes(source, patch, "ups", 1024)
        self.assertEqual(result, target)
        self.assertTrue(info["source_crc_verified"] and info["target_crc_verified"] and info["patch_crc_verified"])

    def test_ups_wrong_source_rejected(self):
        source = b"abc"
        patch = self._ups(source, b"aXc")
        with self.assertRaises(tool.PatchError):
            tool.apply_patch_bytes(b"abd", patch, "ups", 1024)

    def test_ups_corrupt_patch_crc_rejected(self):
        source = b"abc"
        patch = bytearray(self._ups(source, b"aXc"))
        patch[7] ^= 1
        with self.assertRaises(tool.PatchError):
            tool.apply_patch_bytes(source, bytes(patch), "ups", 1024)

    def test_patch_extension_magic_mismatch_rejected(self):
        with self.assertRaises(tool.PatchError):
            tool.apply_patch_bytes(b"abc", b"BPS1" + bytes(20), "ups", 1024)



class PatchWorkflowTests(unittest.TestCase):
    def test_local_patch_imports_separate_patched_copy_and_preserves_inputs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            base = root / "Base Game.gba"
            patch_path = root / "Hack.bps"
            source = FormatTests()._gba_fixture()
            target = bytearray(source)
            target[0x200] ^= 0x33
            target = bytes(target)
            base.write_bytes(source)
            actions = [
                ("source_read", 0x200, None),
                ("target_read", 1, bytes([target[0x200]])),
                ("source_read", len(source) - 0x201, None),
            ]
            patch_bytes = PatchFormatTests._bps(source, target, actions)
            patch_path.write_bytes(patch_bytes)
            app_data = root / "appdata"
            reports = root / "reports"
            config = {"library_dir": str(root / "Library"), "max_patch_rom_mb": 4, "max_patch_size_mb": 4}
            with patch_module_paths(app_data / "staging", reports):
                with patch("builtins.input", side_effect=[str(base), str(patch_path), "My Test Hack"]):
                    tool.apply_local_patch(config)
            output = root / "Library" / "GameBoyAdvance" / "Patched" / "My Test Hack" / "My Test Hack [Patched].gba"
            self.assertTrue(output.is_file())
            self.assertEqual(output.read_bytes(), target)
            self.assertEqual(base.read_bytes(), source)
            self.assertEqual(patch_path.read_bytes(), patch_bytes)
            manifest = json.loads((root / "Library" / tool.MANIFEST_NAME).read_text(encoding="utf-8"))
            entry = next(x for x in manifest["entries"] if x["sha256"] == tool.sha256_file(output))
            self.assertEqual(entry["patch_format"], "BPS")
            self.assertEqual(entry["variant_type"], "rom_hack_or_translation_patched_locally")
            report_files = list(reports.glob("patch_apply_*.json"))
            self.assertEqual(len(report_files), 1)
            self.assertEqual(json.loads(report_files[0].read_text(encoding="utf-8"))["status"], "imported")


def patch_module_paths(staging: Path, reports: Path):
    """Temporarily redirect local-patch writes for an isolated workflow test."""
    from contextlib import ExitStack, contextmanager

    @contextmanager
    def _manager():
        with ExitStack() as stack:
            stack.enter_context(patch.object(tool, "STAGING_DIR", staging))
            stack.enter_context(patch.object(tool, "REPORT_DIR", reports))
            yield
    return _manager()



class PatchAdditionalTests(unittest.TestCase):
    def test_ups_multiple_difference_hunks(self):
        source = b"abcdefghij"
        target = b"aXcdeYghZJ"
        patch_bytes = PatchFormatTests._ups(source, target)
        result, info = tool.apply_patch_bytes(source, patch_bytes, "ups", 1024)
        self.assertEqual(result, target)
        self.assertGreaterEqual(info["difference_hunks"], 3)

    def test_bps_negative_source_relative_offset(self):
        source = b"0123456789"
        target = b"8765"
        patch_bytes = PatchFormatTests._bps(source, target, [("source_copy", 1, 8), ("source_copy", 1, -2), ("source_copy", 1, -2), ("source_copy", 1, -2)])
        result, _ = tool.apply_patch_bytes(source, patch_bytes, "bps", 1024)
        self.assertEqual(result, target)

    def test_ips_expected_base_hash_mismatch_cancels_workflow(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            base_path = root / "Base.gba"
            patch_path = root / "Hack.ips"
            original = FormatTests()._gba_fixture()
            base_path.write_bytes(original)
            ips = PatchFormatTests._ips([(0x200, "data", b"\x99")])
            patch_path.write_bytes(ips)
            config = {"library_dir": str(root / "Library")}
            with patch_module_paths(root / "staging", root / "reports"):
                with patch("builtins.input", side_effect=[str(base_path), str(patch_path), "0" * 64]):
                    tool.apply_local_patch(config)
            self.assertEqual(base_path.read_bytes(), original)
            self.assertFalse((root / "Library").exists())
            self.assertFalse((root / "reports").exists())
