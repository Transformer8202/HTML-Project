from __future__ import annotations

import hashlib
import json
import tempfile
import urllib.parse
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import nuge_tool as core
import nuge_distribution as distribution


def gba_fixture() -> bytes:
    data = bytearray(1024 * 1024)
    data[0x04:0xA0] = core.GBA_LOGO
    data[0xA0:0xAC] = b"FIXTURE GAME"
    data[0xAC:0xB0] = b"FGME"
    data[0xB0:0xB2] = b"01"
    data[0xB2] = 0x96
    data[0xBD] = (-sum(data[0xA0:0xBD]) - 0x19) & 0xFF
    return bytes(data)


def fixture_wishlist() -> list[dict]:
    return [{
        "id": "fixture-homebrew",
        "title": "Fixture Homebrew",
        "aliases": [],
        "platform": "GameBoyAdvance",
        "distribution_type": "homebrew",
    }]


def fixture_manifest(payload: bytes | None = None) -> dict:
    payload = payload if payload is not None else gba_fixture()
    return {
        "schema_version": 1,
        "publisher": "Fixture Publisher",
        "entries": [{
            "id": "fixture-homebrew-001",
            "title": "Fixture Homebrew",
            "platform": "GameBoyAdvance",
            "distribution_type": "homebrew",
            "redistribution_allowed": True,
            "rights_holder": "Fixture Publisher",
            "license_id": "CC0-1.0",
            "license_url": "https://license.example.test/cc0",
            "url": "https://downloads.example.test/Fixture%20Homebrew.gba",
            "filename": "Fixture Homebrew.gba",
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }],
    }


class DistributionManifestTests(unittest.TestCase):
    def setUp(self):
        self.payload = gba_fixture()
        self.manifest = fixture_manifest(self.payload)
        self.manifest_bytes = json.dumps(self.manifest, sort_keys=True).encode("utf-8")
        self.url = "https://publisher.example.test/nuge-distribution.json"
        self.wishlist = fixture_wishlist()

    def source(self) -> dict:
        return {
            "id": hashlib.sha256(self.url.encode("utf-8")).hexdigest()[:16],
            "source_kind": "authorized_distribution_manifest",
            "manifest_url": self.url,
            "url": self.url,
            "label": "Fixture Publisher",
            "publisher": "Fixture Publisher",
            "asset_hosts": ["publisher.example.test", "downloads.example.test"],
            "authorized_by_user": True,
            "rights_review_confirmed": True,
            "rights_confirmation_version": 1,
            "reviewed_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "enabled": True,
        }

    def fake_fetcher(self, manifest_bytes: bytes | None = None):
        body = self.manifest_bytes if manifest_bytes is None else manifest_bytes

        class FakeFetcher:
            def __init__(self, timeout=20, allowed_hosts=None, **_kwargs):
                self.timeout = timeout
                self.allowed_hosts = set(allowed_hosts or [])

            def fetch_bytes(self, url, limit, accept_html=False):
                if len(body) > limit:
                    raise AssertionError("Fixture manifest unexpectedly exceeds its limit.")
                return core.FetchResult(
                    status=200,
                    final_url=url,
                    headers={"content-type": "application/json"},
                    data=body,
                )

        return FakeFetcher

    def test_add_source_requires_exact_human_rights_review_before_network_or_write(self):
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            data_dir.mkdir()
            with patch.object(core, "DATA_DIR", data_dir), \
                 patch.object(core, "SafeFetcher", self.fake_fetcher()) as fetcher:
                with self.assertRaises(distribution.DistributionManifestError):
                    distribution.add_source(
                        core, self.url, "Fixture", "downloads.example.test",
                        "yes", {},
                    )
            self.assertFalse((data_dir / "distribution_sources.json").exists())

    def test_add_source_pins_manifest_hash_and_saves_only_separate_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            data_dir.mkdir()
            index_path = data_dir / "catalog_index.json"
            index_bytes = b'{"schema_version":2,"entries":[{"sentinel":true}]}'
            index_path.write_bytes(index_bytes)
            with patch.object(core, "DATA_DIR", data_dir), \
                 patch.object(core, "SafeFetcher", self.fake_fetcher()):
                source = distribution.add_source(
                    core, self.url, "Fixture", "downloads.example.test",
                    distribution.RIGHTS_CONFIRMATION, {},
                )
            saved = json.loads((data_dir / "distribution_sources.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved["sources"]), 1)
            self.assertEqual(saved["sources"][0]["reviewed_manifest_sha256"], hashlib.sha256(self.manifest_bytes).hexdigest())
            self.assertEqual(source["publisher"], "Fixture Publisher")
            self.assertEqual(index_path.read_bytes(), index_bytes)

    def test_manifest_change_after_review_blocks_new_or_modified_entries(self):
        changed = fixture_manifest(self.payload)
        changed["entries"][0]["license_id"] = "CHANGED-LICENSE"
        changed_bytes = json.dumps(changed, sort_keys=True).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            data_dir.mkdir()
            registry = data_dir / "distribution_sources.json"
            registry.write_text(
                json.dumps({"schema_version": 1, "sources": [self.source()]}),
                encoding="utf-8",
            )
            with patch.object(core, "DATA_DIR", data_dir), \
                 patch.object(core, "SafeFetcher", self.fake_fetcher(changed_bytes)):
                candidates, summaries = distribution.scan_candidates(core, self.wishlist, {})
            self.assertEqual(candidates, [])
            self.assertEqual(summaries[0]["status"], "scan_failed")
            self.assertIn("changed after the rights review", summaries[0]["reason"])

    def test_only_exact_canonical_homebrew_matches_are_eligible(self):
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            data_dir.mkdir()
            with patch.object(core, "DATA_DIR", data_dir), \
                 patch.object(core, "SafeFetcher", self.fake_fetcher()):
                candidates, summaries = distribution.scan_candidates(
                    core, self.wishlist, {}, [self.source()],
                )
            self.assertEqual(len(candidates), 1)
            candidate = candidates[0]
            self.assertEqual(candidate["game_title"], "Fixture Homebrew")
            self.assertEqual(candidate["expected_size_bytes"], len(self.payload))
            self.assertEqual(candidate["expected_sha256"], hashlib.sha256(self.payload).hexdigest())
            self.assertEqual(candidate["candidate_origin"], "authorized_distribution_manifest")
            self.assertEqual(summaries[0]["eligible_candidates"], 1)

            commercial_wishlist = [dict(self.wishlist[0], distribution_type="unspecified")]
            with patch.object(core, "SafeFetcher", self.fake_fetcher()):
                blocked, summary = distribution.scan_candidates(
                    core, commercial_wishlist, {}, [self.source()],
                )
            self.assertEqual(blocked, [])
            self.assertIn("Canonical wishlist entry is not explicitly approved", next(iter(summary[0]["skipped_reasons"])))

    def test_entry_without_explicit_redistribution_or_licence_is_skipped(self):
        invalid = fixture_manifest(self.payload)
        invalid["entries"][0]["redistribution_allowed"] = False
        invalid["entries"][0]["license_url"] = ""
        raw = json.dumps(invalid).encode("utf-8")
        source = self.source()
        source["reviewed_manifest_sha256"] = hashlib.sha256(raw).hexdigest()
        with patch.object(core, "SafeFetcher", self.fake_fetcher(raw)):
            candidates, summaries = distribution.scan_candidates(core, self.wishlist, {}, [source])
        self.assertEqual(candidates, [])
        self.assertTrue(any("redistribution_allowed: true" in reason for reason in summaries[0]["skipped_reasons"]))

    def test_asset_host_must_be_explicitly_approved(self):
        source = self.source()
        source["asset_hosts"] = ["publisher.example.test"]
        with patch.object(core, "SafeFetcher", self.fake_fetcher()):
            candidates, summaries = distribution.scan_candidates(core, self.wishlist, {}, [source])
        self.assertEqual(candidates, [])
        self.assertTrue(any("asset-host allowlist" in reason for reason in summaries[0]["skipped_reasons"]))

    def test_manifest_url_requires_https_and_rejects_token_queries(self):
        for url in (
            "http://publisher.example.test/manifest.json",
            "https://publisher.example.test/manifest.json?access_token=secret",
            "https://user:password@publisher.example.test/manifest.json",
        ):
            with self.subTest(url=url):
                with self.assertRaises(distribution.DistributionManifestError):
                    distribution._https_url(core, url, "Manifest URL")

    def test_zip_manifest_requires_one_expected_rom_member_and_its_hash(self):
        archive = b"fake zip bytes"
        manifest = fixture_manifest(archive)
        item = manifest["entries"][0]
        item["url"] = "https://downloads.example.test/Fixture%20Homebrew.zip"
        item["filename"] = "Fixture Homebrew.zip"
        item["sha256"] = hashlib.sha256(archive).hexdigest()
        item["archive_member"] = {
            "filename": "Fixture Homebrew.gba",
            "title": "Fixture Homebrew",
            "platform": "GameBoyAdvance",
            "size_bytes": len(self.payload),
            "sha256": hashlib.sha256(self.payload).hexdigest(),
        }
        raw = json.dumps(manifest).encode("utf-8")
        source = self.source()
        source["reviewed_manifest_sha256"] = hashlib.sha256(raw).hexdigest()
        with patch.object(core, "SafeFetcher", self.fake_fetcher(raw)):
            candidates, _summaries = distribution.scan_candidates(core, self.wishlist, {}, [source])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["archive_member"]["filename"], "Fixture Homebrew.gba")

        item.pop("archive_member")
        raw_bad = json.dumps(manifest).encode("utf-8")
        source["reviewed_manifest_sha256"] = hashlib.sha256(raw_bad).hexdigest()
        with patch.object(core, "SafeFetcher", self.fake_fetcher(raw_bad)):
            blocked, _summaries = distribution.scan_candidates(core, self.wishlist, {}, [source])
        self.assertEqual(blocked, [])

    def test_download_verification_checks_exact_size_and_sha256(self):
        candidate = {
            "candidate_origin": "authorized_distribution_manifest",
            "expected_size_bytes": len(self.payload),
            "expected_sha256": hashlib.sha256(self.payload).hexdigest(),
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payload.gba"
            path.write_bytes(self.payload)
            self.assertEqual(
                distribution.verify_download(core, candidate, path),
                hashlib.sha256(self.payload).hexdigest(),
            )
            path.write_bytes(self.payload + b"extra")
            with self.assertRaises(distribution.DistributionManifestError):
                distribution.verify_download(core, candidate, path)

    def test_zip_member_verification_requires_exactly_one_member_and_hash(self):
        candidate = {
            "candidate_origin": "authorized_distribution_manifest",
            "archive_member": {
                "filename": "Fixture Homebrew.gba",
                "size_bytes": len(self.payload),
                "sha256": hashlib.sha256(self.payload).hexdigest(),
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Fixture Homebrew.gba"
            path.write_bytes(self.payload)
            member = core.ExtractedMember(path, "folder/Fixture Homebrew.gba")
            distribution.verify_archive_members(core, candidate, [member])
            with self.assertRaises(distribution.DistributionManifestError):
                distribution.verify_archive_members(core, candidate, [member, member])
            path.write_bytes(self.payload + b"changed")
            with self.assertRaises(distribution.DistributionManifestError):
                distribution.verify_archive_members(core, candidate, [member])

    def test_scan_and_update_does_not_modify_catalog_index(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "data"
            reports_dir = root / "reports"
            data_dir.mkdir()
            reports_dir.mkdir()
            index = data_dir / "catalog_index.json"
            original = b'{"schema_version":2,"preserve":"this exact byte sequence"}\n'
            index.write_bytes(original)
            (data_dir / "distribution_sources.json").write_text(
                json.dumps({"schema_version": 1, "sources": [self.source()]}),
                encoding="utf-8",
            )
            discoveries = data_dir / "discoveries.json"
            with patch.object(core, "DATA_DIR", data_dir), \
                 patch.object(core, "REPORT_DIR", reports_dir), \
                 patch.object(core, "DISCOVERIES_PATH", discoveries), \
                 patch.object(core, "SafeFetcher", self.fake_fetcher()):
                count, _summaries = distribution.scan_and_update(core, self.wishlist, {})
            self.assertEqual(count, 1)
            self.assertEqual(index.read_bytes(), original)
            saved = json.loads(discoveries.read_text(encoding="utf-8"))
            self.assertEqual(saved["candidates"][0]["candidate_origin"], "authorized_distribution_manifest")
            self.assertTrue(list(reports_dir.glob("authorized_distribution_*.json")))


class ManifestDownloadIntegrationTests(unittest.TestCase):
    def test_manifest_download_is_verified_deduplicated_and_organized_losslessly(self):
        payload = gba_fixture()
        digest = hashlib.sha256(payload).hexdigest()
        wishlist = [
            {
                "id": "fixture-homebrew",
                "title": "Fixture Homebrew",
                "aliases": [],
                "platform": "GameBoyAdvance",
                "distribution_type": "homebrew",
            },
            {
                "id": "second-name-same-content",
                "title": "Second Legal Name",
                "aliases": [],
                "platform": "GameBoyAdvance",
                "distribution_type": "homebrew",
            },
        ]
        manifest_url = "https://publisher.example.test/manifest.json"
        source_id = hashlib.sha256(manifest_url.encode("utf-8")).hexdigest()[:16]
        source = {
            "id": source_id,
            "source_kind": "authorized_distribution_manifest",
            "manifest_url": manifest_url,
            "url": manifest_url,
            "label": "Fixture Publisher",
            "publisher": "Fixture Publisher",
            "asset_hosts": ["publisher.example.test", "downloads.example.test"],
            "authorized_by_user": True,
            "rights_review_confirmed": True,
            "rights_confirmation_version": 1,
            "reviewed_manifest_sha256": "a" * 64,
            "enabled": True,
        }
        candidates = []
        for game, filename in zip(wishlist, ("Fixture Homebrew.gba", "Second Legal Name.gba")):
            candidates.append({
                "id": "candidate-" + game["id"],
                "candidate_origin": "authorized_distribution_manifest",
                "source_id": source_id,
                "source_label": "Fixture Publisher",
                "game_id": game["id"],
                "wishlist_key": core.wishlist_entry_key(game),
                "game_title": game["title"],
                "platform_hint": "GameBoyAdvance",
                "distribution_type": "homebrew",
                "filename": filename,
                "extension": ".gba",
                "url": "https://downloads.example.test/" + urllib.parse.quote(filename),
                "confidence": 100,
                "status": "discovered",
                "redistribution_allowed": True,
                "rights_confirmation_version": 1,
                "rights_holder": "Fixture Publisher",
                "license_id": "CC0-1.0",
                "license_url": "https://license.example.test/cc0",
                "manifest_sha256": "a" * 64,
                "expected_size_bytes": len(payload),
                "expected_sha256": digest,
            })

        class FakeFetcher:
            def __init__(self, timeout=20, allowed_hosts=None, **_kwargs):
                self.allowed_hosts = set(allowed_hosts or [])
            def fetch_to_path(self, url, destination, limit):
                if len(payload) > limit:
                    raise AssertionError("Fixture unexpectedly exceeds the configured limit.")
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(payload)
                return core.FetchResult(
                    status=200, final_url=url,
                    headers={"content-type": "application/octet-stream"},
                    path=str(destination), size=len(payload),
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "data"
            data_dir.mkdir()
            reports = root / "reports"
            stage = data_dir / "staging"
            registry = data_dir / "distribution_sources.json"
            registry.write_text(json.dumps({"schema_version": 1, "sources": [source]}), encoding="utf-8")
            sources_path = data_dir / "sources.json"
            sources_path.write_text(json.dumps({"sources": []}), encoding="utf-8")
            discoveries_path = data_dir / "discoveries.json"
            discoveries_path.write_text(json.dumps({"candidates": candidates}), encoding="utf-8")
            with patch.object(core, "DATA_DIR", data_dir), \
                 patch.object(core, "SOURCES_PATH", sources_path), \
                 patch.object(core, "DISCOVERIES_PATH", discoveries_path), \
                 patch.object(core, "REPORT_DIR", reports), \
                 patch.object(core, "STAGING_DIR", stage), \
                 patch.object(core, "SafeFetcher", FakeFetcher), \
                 patch.object(core, "load_wishlist", return_value=wishlist), \
                 patch.object(distribution, "refresh_queued_candidates", return_value=(candidates, [])), \
                 patch("builtins.input", return_value="y"):
                core.process_downloads({
                    "library_dir": str(root / "Library"),
                    "max_download_mb": 4,
                    "max_unpacked_mb": 4,
                    "max_archive_ratio": 120,
                    "auto_import_structurally_valid": True,
                    "request_delay_ms": 0,
                })

            library = root / "Library"
            first = library / "GameBoyAdvance" / "Fixture Homebrew" / "Fixture Homebrew.gba"
            self.assertTrue(first.is_file())
            self.assertEqual(first.read_bytes(), payload)
            self.assertFalse((library / "GameBoyAdvance" / "Second Legal Name" / "Second Legal Name.gba").exists())
            saved = json.loads(discoveries_path.read_text(encoding="utf-8"))
            statuses = {item["id"]: item["status"] for item in saved["candidates"]}
            self.assertEqual(statuses["candidate-fixture-homebrew"], "imported")
            self.assertEqual(statuses["candidate-second-name-same-content"], "duplicate")
            manifest_data = json.loads((library / core.MANIFEST_NAME).read_text(encoding="utf-8"))
            self.assertEqual(len(manifest_data["entries"]), 1)
            self.assertEqual(manifest_data["entries"][0]["license_id"], "CC0-1.0")
            self.assertEqual(manifest_data["entries"][0]["sha256"], digest)
            self.assertEqual(list(stage.iterdir()), [])


    def test_manifest_duplicate_json_keys_are_rejected(self):
        raw = (
            b'{"schema_version":1,"publisher":"First","publisher":"Second","entries":[]}'
        )
        with self.assertRaisesRegex(
            distribution.DistributionManifestError, "duplicate JSON key"
        ):
            distribution._parse_manifest_bytes(core, raw)

    def test_manifest_sizes_must_be_exact_json_integers(self):
        self.assertEqual(distribution._positive_size(123, 1000, "Fixture"), 123)
        for value in (True, False, 12.9, "123", None, 0, -1, 1001):
            with self.subTest(value=value):
                with self.assertRaises(distribution.DistributionManifestError):
                    distribution._positive_size(value, 1000, "Fixture")

    def test_manifest_network_failure_does_not_masquerade_as_withdrawal(self):
        manifest_url = "https://publisher.example.test/nuge-distribution.json"
        wishlist = fixture_wishlist()
        old = {
            "id": "old-candidate",
            "candidate_origin": "authorized_distribution_manifest",
            "source_id": "source-a",
            "status": "discovered",
        }
        source = {
            "id": "source-a",
            "source_kind": "authorized_distribution_manifest",
            "manifest_url": manifest_url,
            "url": manifest_url,
            "enabled": True,
        }
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            data_dir.mkdir()
            (data_dir / "distribution_sources.json").write_text(
                json.dumps({"schema_version": 1, "sources": [source]}),
                encoding="utf-8",
            )
            with patch.object(core, "DATA_DIR", data_dir), patch.object(
                distribution, "scan_candidates",
                return_value=([], [{
                    "source_id": "source-a",
                    "status": "scan_failed",
                    "reason": "network unavailable",
                }]),
            ):
                updated, summaries = distribution.refresh_queued_candidates(
                    core, [old], wishlist, {},
                )
        self.assertEqual(updated[0]["status"], "source_validation_failed")
        self.assertIn("download blocked", updated[0]["result"])
        self.assertEqual(summaries[0]["status"], "scan_failed")

    def test_completed_candidate_history_survives_manifest_withdrawal(self):
        manifest_url = "https://publisher.example.test/nuge-distribution.json"
        manifest_bytes = json.dumps(fixture_manifest(gba_fixture()), sort_keys=True).encode("utf-8")
        wishlist = fixture_wishlist()
        old = {
            "id": "old-candidate",
            "candidate_origin": "authorized_distribution_manifest",
            "source_id": "source-a",
            "status": "imported",
            "result": "Already imported to library.",
            "processed_at": "2026-12-23T12:00:00Z",
        }
        source = {
            "id": "source-a",
            "source_kind": "authorized_distribution_manifest",
            "manifest_url": manifest_url,
            "url": manifest_url,
            "publisher": "Fixture Publisher",
            "asset_hosts": ["downloads.example.test"],
            "authorized_by_user": True,
            "rights_review_confirmed": True,
            "rights_confirmation_version": 1,
            "reviewed_manifest_sha256": hashlib.sha256(self.manifest_bytes).hexdigest(),
            "enabled": True,
        }
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            data_dir.mkdir()
            registry = data_dir / "distribution_sources.json"
            registry.write_text(
                json.dumps({"schema_version": 1, "sources": [source]}),
                encoding="utf-8",
            )
            with patch.object(core, "DATA_DIR", data_dir), patch.object(
                distribution, "scan_candidates",
                return_value=([], [{
                    "source_id": "source-a",
                    "status": "no_eligible_entries",
                }]),
            ):
                updated, _summaries = distribution.refresh_queued_candidates(
                    core, [old], wishlist, {},
                )
        self.assertEqual(updated[0]["status"], "imported")
        self.assertEqual(updated[0]["result"], "Already imported to library.")


if __name__ == "__main__":
    unittest.main()
