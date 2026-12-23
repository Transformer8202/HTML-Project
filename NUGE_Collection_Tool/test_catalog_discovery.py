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
                    "catalog_max_requests_per_source": 20,
                    "catalog_request_delay_ms": 0,
                    "catalog_request_timeout_seconds": 5,
                })

    def test_page_type_uses_selected_alias_not_last_wishlist_entry(self):
        pokemon_yellow = {
            "id": "pokemon-yellow", "title": "Pokemon Yellow",
            "aliases": [], "platform": "GameBoy",
        }
        unrelated_last_entry = {
            "id": "super-mario-world", "title": "Super Mario World",
            "aliases": [], "platform": "SuperNintendo",
        }
        page = ("Pokemon Yellow", "https://example.test/pokemon-yellow/")
        first_order = catalog.classify_catalog_page(
            core, [pokemon_yellow, unrelated_last_entry], *page,
        )
        reversed_order = catalog.classify_catalog_page(
            core, [unrelated_last_entry, pokemon_yellow], *page,
        )
        for result in (first_order, reversed_order):
            self.assertEqual(result["classification"], "exact")
            self.assertEqual(result["game"]["id"], "pokemon-yellow")
            self.assertEqual(result["page_type"], "game_listing")
            self.assertEqual(result["variant_markers"], [])
        self.assertEqual(first_order["page_type"], reversed_order["page_type"])

    def test_numeric_sequels_and_super_prefix_never_collapse_into_base_titles(self):
        base = [{"id": "paper-mario", "title": "Paper Mario", "aliases": [], "platform": "Nintendo64"}]
        cases = [
            ("Paper Mario 2", "https://example.test/paper-mario/"),
            ("Paper Mario", "https://example.test/paper-mario-2/"),
        ]
        for label, url in cases:
            result = catalog.classify_catalog_page(core, base, label, url)
            self.assertNotEqual(result["classification"], "exact", (label, url))

        metroid = [{"id": "metroid", "title": "Metroid", "aliases": [], "platform": "NES"}]
        sequel = catalog.classify_catalog_page(
            core, metroid, "Super Metroid", "https://example.test/super-metroid/",
        )
        self.assertNotEqual(sequel["classification"], "exact")

        black = [{"id": "black-2", "title": "Pokemon Black 2", "aliases": [], "platform": "NintendoDS"}]
        true_numbered_title = catalog.classify_catalog_page(
            core, black, "Pokemon Black 2", "https://example.test/pokemon-black-2/",
        )
        self.assertEqual(true_numbered_title["classification"], "exact")

        numeric_content_id = catalog.classify_catalog_page(
            core,
            [{"id": "emerald", "title": "Pokemon Emerald", "aliases": [], "platform": "GameBoyAdvance"}],
            "Pokemon Emerald",
            "https://example.test/pokemon-emerald-12345/",
        )
        self.assertEqual(numeric_content_id["classification"], "exact")

    def test_catalog_identity_is_independent_of_wishlist_order(self):
        games = [
            {"id": "paper-mario", "title": "Paper Mario", "aliases": [], "platform": "Nintendo64"},
            {"id": "super-paper-mario", "title": "Super Paper Mario", "aliases": [], "platform": "Wii"},
            {"id": "paper-mario-thousand-year-door", "title": "Paper Mario The Thousand Year Door", "aliases": [], "platform": "GameCube"},
        ]
        page = ("Super Paper Mario", "https://example.test/super-paper-mario/")
        forward = catalog.classify_catalog_page(core, games, *page)
        reverse = catalog.classify_catalog_page(core, list(reversed(games)), *page)
        self.assertEqual(forward["classification"], "exact")
        self.assertEqual(forward["game"]["id"], "super-paper-mario")
        self.assertEqual(reverse["classification"], forward["classification"])
        self.assertEqual(reverse["game"]["id"], forward["game"]["id"])
        self.assertEqual(reverse["page_type"], forward["page_type"])

    def test_robots_parser_obeys_disallow_and_more_specific_allow(self):
        result = core.FetchResult(
            status=200,
            final_url="https://example.test/robots.txt",
            headers={"content-type": "text/plain"},
            data=(
                b"User-agent: *" + bytes([10])
                + b"Disallow: /private" + bytes([10])
                + b"Allow: /private/public" + bytes([10])
                + b"Disallow: /tmp/*" + bytes([10])
                + b"Sitemap: https://example.test/sitemap.xml" + bytes([10])
            ),
        )
        policy = catalog._parse_robots(result)
        self.assertTrue(catalog._robots_disallows(policy, "https://example.test/private/item"))
        self.assertFalse(catalog._robots_disallows(policy, "https://example.test/private/public/item"))
        self.assertTrue(catalog._robots_disallows(policy, "https://example.test/tmp/cache"))
        self.assertEqual(policy["sitemaps"], ["https://example.test/sitemap.xml"])

    def test_cached_html_page_after_budget_is_still_processed_and_frontier_saved(self):
        root_url = "https://example.test/"
        uncached_url = "https://example.test/games/a-uncached/"
        cached_url = "https://example.test/games/z-cached/"
        now = __import__("time").time()
        with patch.object(core, "DATA_DIR", self.data), patch.object(core, "load_json", wraps=core.load_json):
            scanner = catalog.CatalogScanner(core, {
                "catalog_cache_ttl_hours": 24,
                "catalog_max_requests_per_source": 1,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })
        scanner.cache[root_url] = {
            "parser": "html_index_v2", "fetched_at": now,
            "payload": {"links": [
                {"href": "/games/a-uncached/", "text": "Games", "title": "", "context": ""},
                {"href": "/games/z-cached/", "text": "Games", "title": "", "context": ""},
            ]},
        }
        scanner.cache[cached_url] = {
            "parser": "html_index_v2", "fetched_at": now,
            "payload": {"links": [
                {"href": "/pokemon-red/", "text": "Pokemon Red", "title": "", "context": ""},
            ]},
        }

        class NoNetworkFetcher:
            def fetch_bytes(self, *args, **kwargs):
                raise AssertionError("No uncached page may be requested after the budget is spent.")

        scanner.fetcher = NoNetworkFetcher()
        summary = {
            "root_host": "example.test", "requests": 1, "cache_hits": 0,
            "successful_responses": 0, "cached_errors": 0, "rate_limited": False,
            "access_blocked_http_status": None, "request_budget_reached": False,
            "robots_disallowed_urls": 0, "_robots_policy": {},
            "catalog_record_ids": set(), "matches": 0, "ambiguous_records": 0,
            "ambiguous_record_samples": [], "errors": [],
            "_no_match_page_urls": set(), "_no_match_candidate_samples_by_url": {},
            "matched_wishlist_keys": set(),
        }
        source = dict(self.source)
        scanner._html_indexes(source, self.wishlist, root_url, summary)
        self.assertGreaterEqual(summary["cache_hits"], 2)
        self.assertEqual(summary["matches"], 1)
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["frontier_pending"], 1)
        self.assertIn(str(self.source["id"]), scanner.frontiers)

    def test_catalog_identity_separates_variants_related_titles_platforms_and_guides(self):
        wishlist = [
            {"id": "crystal", "title": "Pokemon Crystal", "aliases": [], "platform": "GameBoyColor", "distribution_type": "unspecified"},
            {"id": "unbound", "title": "Pokemon Unbound", "aliases": [], "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "fire-emblem", "title": "Fire Emblem", "aliases": [], "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "ocarina", "title": "The Legend of Zelda Ocarina of Time", "aliases": [], "platform": "Nintendo64", "distribution_type": "unspecified"},
        ]

        variant = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Crystal",
            "https://example.test/2026/06/pokemon-crystal-inheritance/",
        )
        self.assertEqual(variant["classification"], "variant")
        self.assertEqual(variant["page_type"], "rom_hack_or_fan_game")
        self.assertLess(variant["confidence"], 85)

        # A bare base-game URL under a hacks category is never an original match.
        base_game_hack = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Crystal",
            "https://example.test/hacks/pokemon-crystal/",
        )
        self.assertEqual(base_game_hack["classification"], "variant")

        # A page title that contradicts a shorter exact-looking slug is still a variant.
        conflicting_title = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Crystal Inheritance",
            "https://example.test/pokemon-crystal/",
        )
        self.assertEqual(conflicting_title["classification"], "variant")

        # Distinct named fan-game titles remain exact wishlist identities.
        exact_fan_game = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Unbound",
            "https://example.test/hacks/pokemon-unbound/",
        )
        self.assertEqual(exact_fan_game["classification"], "exact")
        self.assertEqual(exact_fan_game["page_type"], "rom_hack_or_fan_game")

        # The site's platform taxonomy, .html extension and trailing numeric
        # content IDs must not downgrade an exact title match to "related".
        radical_red = catalog.classify_catalog_page(
            core,
            [{
                "id": "radical-red",
                "title": "Pokemon Radical Red",
                "aliases": [],
                "platform": "GameBoyAdvance",
                "distribution_type": "unspecified",
            }],
            "Pokemon Radical Red",
            "https://romsfun.com/roms/game-boy-advance/pokemon-radical-red.html",
        )
        self.assertEqual(radical_red["classification"], "exact")
        self.assertEqual(radical_red["platform_status"], "match")
        self.assertEqual(radical_red["page_type"], "game_listing")
        self.assertNotIn("radical", radical_red["variant_markers"])

        # Descriptive prose that says a ROM hack uses "strategy" does not turn
        # the hack's own listing page into a guide/supporting reference.
        radical_red_hack_page = catalog.classify_catalog_page(
            core,
            [{
                "id": "radical-red",
                "title": "Pokemon Radical Red",
                "aliases": [],
                "platform": "GameBoyAdvance",
                "distribution_type": "unspecified",
            }],
            (
                "1 Pokemon Radical Red Pokemon Radical Red Hard GBA Base: Pokemon Fire Red "
                "The hardest widely-played ROM hack. Enemy AI uses held items, team "
                "switching, and actual strategy."
            ),
            "https://operationidroid.com/hacks/pokemon-radical-red",
        )
        self.assertEqual(radical_red_hack_page["classification"], "exact")
        self.assertEqual(radical_red_hack_page["page_type"], "rom_hack_or_fan_game")

        pokemon_yellow = catalog.classify_catalog_page(
            core,
            [{
                "id": "pokemon-yellow",
                "title": "Pokemon Yellow",
                "aliases": [],
                "platform": "GameBoy",
                "distribution_type": "unspecified",
            }],
            "Pokemon Yellow",
            "https://romsfun.com/roms/game-boy/pokemon-yellow.html",
        )
        self.assertEqual(pokemon_yellow["classification"], "exact")
        self.assertEqual(pokemon_yellow["page_type"], "game_listing")
        self.assertNotIn("yellow", pokemon_yellow["variant_markers"])

        super_mario_bros_3 = catalog.classify_catalog_page(
            core,
            [{
                "id": "super-mario-bros-3",
                "title": "Super Mario Bros 3",
                "aliases": [],
                "platform": "NES",
                "distribution_type": "unspecified",
            }],
            "Super Mario Bros. 3",
            "https://romsfun.com/roms/nes/super-mario-bros-3-2.html",
        )
        self.assertEqual(super_mario_bros_3["classification"], "exact")

        cuphead = catalog.classify_catalog_page(
            core,
            [{
                "id": "cuphead-switch",
                "title": "Cuphead",
                "aliases": [],
                "platform": "NintendoSwitch",
                "distribution_type": "unspecified",
            }],
            "Cuphead",
            "https://romsfun.com/roms/playstation-4/cuphead.html",
        )
        self.assertEqual(cuphead["classification"], "platform_mismatch")
        self.assertEqual(cuphead["candidate_platform"], "PlayStation4")

        related_title = catalog.classify_catalog_page(
            core, wishlist, "Fire Emblem Warriors Three Hopes",
            "https://example.test/roms/nintendo-switch/fire-emblem-warriors-three-hopes/",
        )
        self.assertNotEqual(related_title["classification"], "exact")
        self.assertIn(related_title["classification"], {"related", "platform_mismatch"})

        platform_mismatch = catalog.classify_catalog_page(
            core, wishlist, "The Legend of Zelda Ocarina of Time",
            "https://example.test/roms/nintendo-3ds/the-legend-of-zelda-ocarina-of-time/",
        )
        self.assertEqual(platform_mismatch["classification"], "platform_mismatch")
        self.assertEqual(platform_mismatch["candidate_platform"], "Nintendo3DS")

        guide = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Crystal Cheats",
            "https://example.test/pokemon-crystal-cheats/",
        )
        self.assertEqual(guide["classification"], "supporting")
        self.assertEqual(guide["page_type"], "cheats_or_guide")

    def test_audited_pokemon_inserted_hack_modifiers_are_variants_not_exact(self):
        wishlist = [
            {"id": "fire-red", "title": "Pokémon FireRed", "aliases": ["Pokemon Fire Red"],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "leaf-green", "title": "Pokémon LeafGreen", "aliases": ["Pokemon Leaf Green"],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "black-2", "title": "Pokémon Black 2", "aliases": ["Pokemon Black Version 2"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "white-2", "title": "Pokémon White 2", "aliases": ["Pokemon White Version 2"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "soul-silver", "title": "Pokémon SoulSilver", "aliases": ["Pokemon Soul Silver"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "yellow", "title": "Pokémon Yellow", "aliases": ["Pokemon Yellow Special Pikachu Edition"],
             "platform": "GameBoy", "distribution_type": "unspecified"},
            {"id": "ultra-sun", "title": "Pokémon Ultra Sun", "aliases": ["Pokemon Ultra Sun Version"],
             "platform": "Nintendo3DS", "distribution_type": "unspecified"},
            {"id": "ruby", "title": "Pokémon Ruby", "aliases": ["Pokemon Ruby Version"],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "sapphire", "title": "Pokémon Sapphire", "aliases": ["Pokemon Sapphire Version"],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "crystal", "title": "Pokémon Crystal", "aliases": ["Pokemon Crystal Version"],
             "platform": "GameBoyColor", "distribution_type": "unspecified"},
            {"id": "emerald", "title": "Pokémon Emerald", "aliases": ["Pokemon Emerald Version"],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "platinum", "title": "Pokémon Platinum", "aliases": ["Pokemon Platinum Version"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "super-mystery-dungeon", "title": "Pokémon Super Mystery Dungeon", "aliases": [],
             "platform": "Nintendo3DS", "distribution_type": "unspecified"},
        ]
        cases = [
            ("Pokemon Super Fire Red", "game-boy-advance", "fire-red"),
            ("Pokemon Personal Fire Red", "game-boy-advance", "fire-red"),
            ("Pokemon Master Fire Red", "game-boy-advance", "fire-red"),
            ("Pokemon Modern Fire Red", "game-boy-advance", "fire-red"),
            ("Pokemon Perfect Fire Red", "game-boy-advance", "fire-red"),
            ("Pokemon Blazing Fire Red", "game-boy-advance", "fire-red"),
            ("Pokemon Unova Fire Red", "game-boy-advance", "fire-red"),
            ("Pokemon Aurora Fire Red", "game-boy-advance", "fire-red"),
            ("Pokemon Perfect Leaf Green", "game-boy-advance", "leaf-green"),
            ("Pokemon Pitch Black 2", "nintendo-ds", "black-2"),
            ("Pokemon Primeval Black 2", "nintendo-ds", "black-2"),
            ("Pokemon Blaze Black 2", "nintendo-ds", "black-2"),
            ("Pokemon Hoenn White 2", "nintendo-ds", "white-2"),
            ("Pokemon Cloud White 2", "nintendo-ds", "white-2"),
            ("Pokemon Absolute Soul Silver", "nintendo-ds", "soul-silver"),
            ("Pokemon Volt Yellow", "game-boy", "yellow"),
            ("Pokemon Recharged Yellow", "game-boy", "yellow"),
            ("Pokemon Ultra Fire Sun", "nintendo-3ds", "ultra-sun"),
            ("Pokemon Pigment Ruby", "game-boy-advance", "ruby"),
            ("Pokemon Ancient Ruby", "game-boy-advance", "ruby"),
            ("Pokemon Ancient Sapphire", "game-boy-advance", "sapphire"),
            ("Pokemon Quarantine Crystal", "game-boy-color", "crystal"),
            ("Pokemon Theta Emerald EX", "game-boy-advance", "emerald"),
        ]
        for title, platform_path, expected_id in cases:
            with self.subTest(title=title):
                result = catalog.classify_catalog_page(
                    core, wishlist, title,
                    f"https://example.test/roms/{platform_path}/{title.lower().replace(' ', '-')}/",
                )
                self.assertEqual(result["classification"], "variant")
                self.assertEqual(result["underlying_classification"], "variant")
                self.assertEqual(result["game"]["id"], expected_id)
                self.assertEqual(result["page_type"], "rom_hack_or_fan_game")
                self.assertTrue(result["variant_markers"])

        # Light Platinum remains explicitly cross-platform: it is a modified
        # Pokémon Platinum reference on GBA, not an exact DS release.
        light_platinum = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Light Platinum",
            "https://example.test/roms/game-boy-advance/pokemon-light-platinum/",
        )
        self.assertEqual(light_platinum["classification"], "platform_mismatch")
        self.assertEqual(light_platinum["page_type"], "rom_hack_or_fan_game")
        self.assertIn("light", light_platinum["variant_markers"])
        self.assertEqual(light_platinum["game"]["id"], "platinum")

        # "Super" is not a global variant marker: this official game is still exact.
        official_super_mystery_dungeon = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Super Mystery Dungeon",
            "https://example.test/roms/nintendo-3ds/pokemon-super-mystery-dungeon/",
        )
        self.assertEqual(official_super_mystery_dungeon["classification"], "exact")
        self.assertEqual(official_super_mystery_dungeon["game"]["id"], "super-mystery-dungeon")

    def test_additional_report_audited_pokemon_variants_and_named_bases(self):
        wishlist = [
            {"id": "fire-red", "title": "Pokémon FireRed", "aliases": ["Pokemon Fire Red"],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "black-2", "title": "Pokémon Black 2", "aliases": ["Pokemon Black Version 2"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "white-2", "title": "Pokémon White 2", "aliases": ["Pokemon White Version 2"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "yellow", "title": "Pokémon Yellow", "aliases": ["Pokemon Yellow Special Pikachu Edition"],
             "platform": "GameBoy", "distribution_type": "unspecified"},
            {"id": "heart-gold", "title": "Pokémon HeartGold", "aliases": ["Pokemon Heart Gold"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "soul-silver", "title": "Pokémon SoulSilver", "aliases": ["Pokemon Soul Silver"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "crystal", "title": "Pokémon Crystal", "aliases": ["Pokemon Crystal Version"],
             "platform": "GameBoyColor", "distribution_type": "unspecified"},
            {"id": "emerald", "title": "Pokémon Emerald", "aliases": ["Pokemon Emerald Version"],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "platinum", "title": "Pokémon Platinum", "aliases": ["Pokemon Platinum Version"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "diamond", "title": "Pokémon Diamond", "aliases": ["Pokemon Diamond Version"],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "glazed", "title": "Pokémon Glazed", "aliases": [],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
        ]
        cases = [
            ("Pokemon Boundless Black 2", "nintendo-ds", "black-2"),
            ("Pokemon Infinite Black 2", "nintendo-ds", "black-2"),
            ("Pokemon Aether White 2", "nintendo-ds", "white-2"),
            ("Pokemon Volt White 2 Redux", "nintendo-ds", "white-2"),
            ("Pokemon Blaze Black 2 Redux", "nintendo-ds", "black-2"),
            ("Pokemon Volt Yellow Anime Version", "game-boy-advance", "fire-red"),
            ("Pokemon Origin Heart Gold", "nintendo-ds", "heart-gold"),
            ("Pokemon Shiny Gold", "game-boy-advance", "fire-red"),
            ("Pokemon Fools Gold", "game-boy-color", "crystal"),
            ("Pokemon Fool's Gold", "game-boy-color", "crystal"),
            ("Pokemon Sacred Gold", "nintendo-ds", "heart-gold"),
            ("Pokemon Storm Silver", "nintendo-ds", "soul-silver"),
            ("Pokemon Polished Crystal", "game-boy-color", "crystal"),
            ("Pokemon Another Emerald", "game-boy-advance", "emerald"),
            ("Pokemon Altered Emerald", "game-boy-advance", "emerald"),
            ("Pokemon Distorted Platinum", "nintendo-ds", "platinum"),
            ("Pokemon Bloody Platinum", "nintendo-ds", "platinum"),
            ("Pokemon Renegade Platinum", "nintendo-ds", "platinum"),
            ("Pokemon Prestigious Platinum", "nintendo-ds", "platinum"),
            ("Pokemon Dark Diamond", "nintendo-ds", "diamond"),
            ("Pokemon Super Glazed", "game-boy-advance", "glazed"),
        ]

        with patch.object(core, "DATA_DIR", self.data):
            scanner = catalog.CatalogScanner(core, {
                "catalog_cache_ttl_hours": 24,
                "catalog_max_requests_per_source": 20,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })

        for title, platform_path, expected_id in cases:
            url = (
                f"https://example.test/roms/{platform_path}/"
                f"{title.lower().replace(' ', '-')}/"
            )
            with self.subTest(title=title):
                full = catalog.classify_catalog_page(core, wishlist, title, url)
                candidates = scanner._candidate_wishlist_for_page(wishlist, title, url)
                narrowed = catalog.classify_catalog_page(core, candidates, title, url)
                self.assertEqual(full["classification"], "variant")
                self.assertEqual(full["underlying_classification"], "variant")
                self.assertEqual(full["game"]["id"], expected_id)
                self.assertEqual(full["page_type"], "rom_hack_or_fan_game")
                self.assertEqual(narrowed["classification"], full["classification"])
                self.assertEqual(narrowed["game"]["id"], expected_id)

        last_fire_red_cheats = catalog.classify_catalog_page(
            core, wishlist,
            "Pokemon The Last Fire Red Cheats",
            "https://example.test/pokemon-the-last-fire-red-cheats/",
        )
        self.assertEqual(last_fire_red_cheats["classification"], "supporting")
        self.assertEqual(last_fire_red_cheats["underlying_classification"], "variant")
        self.assertEqual(last_fire_red_cheats["page_type"], "cheats_or_guide")
        self.assertEqual(last_fire_red_cheats["game"]["id"], "fire-red")

        ambiguous_pair = catalog.classify_catalog_page(
            core,
            [
                {"id": "ruby", "title": "Pokemon Ruby", "aliases": [],
                 "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
                {"id": "sapphire", "title": "Pokemon Sapphire", "aliases": [],
                 "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            ],
            "Pokemon Ancient Ruby and Sapphire",
            "https://example.test/pokemon-ancient-ruby-and-sapphire/",
        )
        self.assertNotEqual(ambiguous_pair["classification"], "variant")
        self.assertNotEqual(ambiguous_pair["classification"], "exact")

        extra_title = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Volt White 2 Redux Remix",
            "https://example.test/pokemon-volt-white-2-redux-remix/",
        )
        self.assertNotEqual(extra_title["classification"], "variant")

    def test_single_token_titles_require_exact_or_explicit_variant_identity(self):
        wishlist = [{
            "id": "celeste-switch",
            "title": "Celeste",
            "aliases": [],
            "platform": "NintendoSwitch",
            "distribution_type": "unspecified",
        }]

        unrelated = catalog.classify_catalog_page(
            core,
            wishlist,
            "Marie Celeste 1984 Atlantis Software",
            "https://www.romspedia.com/roms/zx-spectrum/marie-celeste-1984-atlantis-software-a",
        )
        self.assertEqual(unrelated["classification"], "no_match")

        exact = catalog.classify_catalog_page(
            core, wishlist, "Celeste",
            "https://www.romspedia.com/roms/nintendo-switch/celeste/",
        )
        self.assertEqual(exact["classification"], "exact")

        explicit_variant = catalog.classify_catalog_page(
            core, wishlist, "Celeste Randomizer",
            "https://www.romspedia.com/hacks/celeste-randomizer/",
        )
        self.assertEqual(explicit_variant["classification"], "variant")

    def test_supporting_page_type_overrides_variant_and_platform_classification(self):
        wishlist = [
            {"id": "crystal", "title": "Pokemon Crystal", "aliases": [],
             "platform": "GameBoyColor", "distribution_type": "unspecified"},
            {"id": "emerald", "title": "Pokemon Emerald", "aliases": [],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
        ]

        guide_mismatch = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Crystal Cheats",
            "https://example.test/roms/game-boy-advance/pokemon-crystal/cheats",
        )
        self.assertEqual(guide_mismatch["page_type"], "cheats_or_guide")
        self.assertEqual(guide_mismatch["classification"], "supporting")
        self.assertEqual(guide_mismatch["underlying_classification"], "platform_mismatch")

        guide_variant = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Crystal Clear Cheats",
            "https://example.test/hacks/pokemon-crystal-clear/cheats",
        )
        self.assertEqual(guide_variant["classification"], "supporting")
        self.assertEqual(guide_variant["underlying_classification"], "variant")

        addon = catalog.classify_catalog_page(
            core, wishlist, "Pokemon Emerald",
            "https://example.test/add-on/game-boy-advance/pokemon-emerald-1234",
        )
        self.assertEqual(addon["page_type"], "add_on_or_dlc")
        self.assertEqual(addon["classification"], "supporting")
        self.assertEqual(addon["underlying_classification"], "exact")

    def test_catalog_title_normalization_handles_platform_prefixes_articles_and_release_suffixes(self):
        wishlist = [
            {"id": "platinum", "title": "Pokemon Platinum", "aliases": [],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "ocarina", "title": "The Legend of Zelda Ocarina of Time", "aliases": [],
             "platform": "Nintendo64", "distribution_type": "unspecified"},
            {"id": "twilight", "title": "The Legend of Zelda Twilight Princess", "aliases": [],
             "platform": "GameCube", "distribution_type": "unspecified"},
            {"id": "wind-waker", "title": "The Legend of Zelda The Wind Waker", "aliases": ["The Wind Waker"],
             "platform": "GameCube", "distribution_type": "unspecified"},
            {"id": "advance2", "title": "Super Mario Advance 2", "aliases": [],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "advance4", "title": "Super Mario Advance 4", "aliases": [],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "kid-icarus", "title": "Kid Icarus Uprising", "aliases": [],
             "platform": "Nintendo3DS", "distribution_type": "unspecified"},
        ]
        cases = [
            ("Pokemon Platinum ROM",
             "https://example.test/nintendo-ds-rom-pokemon-platinum-version/", "platinum"),
            ("Legend Of Zelda, The - Ocarina Of Time (V1.2)",
             "https://example.test/nintendo-64-rom-legend-of-zelda-the-ocarina-of-time-v12/", "ocarina"),
            ("Legend of Zelda, The: Twilight Princess",
             "https://example.test/gamecube-rom-legend-of-zelda-the-twilight-princess/", "twilight"),
            ("The Legend of Zelda: The Wind Waker",
             "https://example.test/roms/nintendo-gamecube/legend-of-zelda-the-the-wind-waker", "wind-waker"),
            ("Legend of Zelda, The: The Wind Waker",
             "https://example.test/roms/nintendo-gamecube/legend-of-zelda-the-the-wind-waker", "wind-waker"),
            ("Super Mario Advance 2: Super Mario World",
             "https://example.test/game-boy-advance/super-mario-advance-2-super-mario-world.html", "advance2"),
            ("Super Mario Advance 4: Super Mario Bros. 3",
             "https://example.test/game-boy-advance/super-mario-advance-4-super-mario-bros-3.html", "advance4"),
            ("Kid Icarus - Uprising (E) Kid Icarus - Uprising (E) ROM",
             "https://example.test/roms/nintendo-3ds/kid-icarus-uprising-e", "kid-icarus"),
        ]
        for title, url, expected_id in cases:
            with self.subTest(title=title):
                result = catalog.classify_catalog_page(core, wishlist, title, url)
                self.assertEqual(result["classification"], "exact")
                self.assertEqual(result["game"]["id"], expected_id)
                self.assertEqual(result["platform_status"], "match")

        hack = catalog.classify_catalog_page(
            core, wishlist, "Super Mario Advance 4: Super Mario Bros. 3 Menace",
            "https://example.test/game-boy-advance/super-mario-advance-4-super-mario-bros-3-menace/",
        )
        self.assertNotEqual(hack["classification"], "exact")

    def test_official_title_subtitles_and_catalog_sort_forms_are_exact(self):
        wishlist = [
            {"id": "pokemon-yellow", "title": "Pokemon Yellow", "aliases": [],
             "platform": "GameBoy", "distribution_type": "unspecified"},
            {"id": "pokemon-diamond", "title": "Pokemon Diamond", "aliases": [],
             "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "majora-3d", "title": "The Legend of Zelda Majora's Mask 3D", "aliases": [],
             "platform": "Nintendo3DS", "distribution_type": "unspecified"},
            {"id": "advance-3", "title": "Super Mario Advance 3", "aliases": [],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "dkc2", "title": "Donkey Kong Country 2", "aliases": [],
             "platform": "SNES", "distribution_type": "unspecified"},
            {"id": "dkc3", "title": "Donkey Kong Country 3", "aliases": [],
             "platform": "SNES", "distribution_type": "unspecified"},
            {"id": "ff6", "title": "Final Fantasy VI", "aliases": [],
             "platform": "SNES", "distribution_type": "unspecified"},
        ]
        cases = [
            (
                "Pokemon: Yellow Version - Special Pikachu Edition "
                "Pokemon: Yellow Version - Special Pikachu Edition",
                "https://example.test/game-boy/pokemon-yellow-version-special-pikachu-edition/",
                "pokemon-yellow",
            ),
            (
                "Pokemon Diamond Original",
                "https://example.test/nintendo-ds/pokemon-diamond-original/",
                "pokemon-diamond",
            ),
            (
                "Legend of Zelda - Majora's Mask 3D, The (v01) "
                "Legend of Zelda - Majora's Mask 3D, The (v01) ROM",
                "https://example.test/nintendo-3ds/legend-of-zelda-majoras-mask-3d-the-v01/",
                "majora-3d",
            ),
            (
                "Yoshi's Island: Super Mario Advance 3",
                "https://example.test/game-boy-advance/yoshis-island-super-mario-advance-3.html",
                "advance-3",
            ),
            (
                "Donkey Kong Country 2: Diddy's Kong Quest (USA)",
                "https://example.test/super-nintendo/donkey-kong-country-2-diddys-kong-quest-usa/",
                "dkc2",
            ),
            (
                "Donkey Kong Country 3: Dixie Kong's Double Trouble (USA)",
                "https://example.test/super-nintendo/donkey-kong-country-3-dixie-kongs-double-trouble-usa/",
                "dkc3",
            ),
            (
                "Final Fantasy VI-J",
                "https://example.test/super-nintendo/final-fantasy-vi-j/",
                "ff6",
            ),
        ]
        for title, url, expected_id in cases:
            with self.subTest(title=title):
                result = catalog.classify_catalog_page(core, wishlist, title, url)
                self.assertEqual(result["classification"], "exact")
                self.assertEqual(result["game"]["id"], expected_id)
                self.assertEqual(result["platform_status"], "match")

        # Extra modifications and split-disc pages are not silently promoted.
        for game, title, url in [
            (
                wishlist[1], "Pokemon Diamond Sun and Moon",
                "https://example.test/nintendo-ds/pokemon-diamond-sun-and-moon/",
            ),
            (
                {"id": "lost-age", "title": "Golden Sun The Lost Age", "aliases": [],
                 "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
                "Golden Sun: The Lost Age (Color Correction)",
                "https://example.test/game-boy-advance/golden-sun-the-lost-age-color-correction/",
            ),
            (
                {"id": "wind-waker-hd", "title": "The Legend of Zelda The Wind Waker HD", "aliases": [],
                 "platform": "WiiU", "distribution_type": "unspecified"},
                "The Legend of Zelda - The Wind Waker HD (Part 1)",
                "https://example.test/wii-u/the-legend-of-zelda-the-wind-waker-hd-part-1/",
            ),
        ]:
            with self.subTest(non_exact_title=title):
                result = catalog.classify_catalog_page(core, [game], title, url)
                self.assertNotEqual(result["classification"], "exact")

    def test_numeric_html_link_badges_cannot_create_franchise_false_matches(self):
        # The Zelda entry is intentionally the broader base title: an add-on
        # URL with numeric-only anchor text must not be attributed to it merely
        # because its slug contains the franchise title.
        self.wishlist = [
            {"id": "zelda-franchise", "title": "The Legend of Zelda", "aliases": [],
             "platform": "NES", "distribution_type": "unspecified"},
            {"id": "pokemon-red-gba", "title": "Pokemon Red", "aliases": [],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
        ]

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                path = core.urllib.parse.urlsplit(url).path
                if path.startswith("/wp-json/") or path in {"/robots.txt", "/sitemap.xml", "/feed/", "/rss.xml", "/feed.xml"}:
                    raise core.SafeNetworkError("unsupported")
                if path == "/":
                    body = (
                        '<a href="/add-on/legend-of-zelda-the-links-awakening-dx-20412/">1</a>'
                        '<a href="/pokemon-red/">12</a>'
                    ).encode()
                    return CatalogDiscoveryTests.result(url, "text/html", body)
                if path == "/pokemon-red/":
                    return CatalogDiscoveryTests.result(url, "text/html", b"<html></html>")
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 20,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual([item["game_title"] for item in index["entries"]], ["Pokemon Red"])
        self.assertEqual(index["entries"][0]["match_classification"], "exact")
        self.assertEqual(summaries[0]["ambiguous_records"], 1)

    def test_catalog_index_keeps_each_page_separate_and_migrates_legacy_aggregates(self):
        legacy = {
            "schema": 1,
            "entries": [{
                "id": "old-aggregate",
                "source_id": "fixture-source",
                "game_title": "Pokemon Red",
                "page_urls": [
                    "https://example.test/pokemon-red/",
                    "https://example.test/pokemon-red-usa/",
                ],
                "status": "catalog_only",
                "identity_status": "catalog_metadata_match_not_file_verification",
            }],
        }
        (self.data / "catalog_index.json").write_text(json.dumps(legacy), encoding="utf-8")

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/wp-json/wp/v2/posts":
                    items = [
                        {
                            "title": {"rendered": "Pokemon Red"},
                            "link": "https://example.test/pokemon-red/",
                            "slug": "pokemon-red",
                            "excerpt": {"rendered": "Original listing"},
                        },
                        {
                            "title": {"rendered": "Pokemon Blue"},
                            "link": "https://example.test/pokemon-blue/",
                            "slug": "pokemon-blue",
                            "excerpt": {"rendered": "Second listing"},
                        },
                    ]
                    return CatalogDiscoveryTests.result(url, "application/json", json.dumps(items).encode())
                raise core.SafeNetworkError("not available")

        self.run_scan(FakeFetcher)
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["schema"], 2)
        self.assertEqual(len(index["entries"]), 2)
        self.assertEqual({item["page_url"] for item in index["entries"]}, {
            "https://example.test/pokemon-red/",
            "https://example.test/pokemon-blue/",
        })
        self.assertTrue(all(len(item["page_urls"]) == 1 for item in index["entries"]))
        self.assertEqual(len(index["legacy_entries"]), 1)
        self.assertEqual(index["legacy_entries"][0]["status"], "legacy_unverified")
        self.assertIn("pokemon-red-usa", json.dumps(index["legacy_entries"]).casefold())

    def test_source_summary_reconciles_duplicate_page_after_later_adapter_reclassifies_it(self):
        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/wp-json/wp/v2/posts":
                    page = int(core.urllib.parse.parse_qs(parsed.query)["page"][0])
                    if page == 2:
                        raise core.SafeNetworkError("simulated page-two timeout")
                    items = [{
                        "title": {"rendered": "Pokemon Red"},
                        "link": "https://example.test/pokemon-red/",
                        "slug": "pokemon-red",
                        "excerpt": {"rendered": "Original catalog listing"},
                    }]
                    return CatalogDiscoveryTests.result(
                        url, "application/json", json.dumps(items).encode(),
                        {"x-wp-totalpages": "2"},
                    )
                if parsed.path == "/robots.txt":
                    return CatalogDiscoveryTests.result(url, "text/plain", b"")
                if parsed.path == "/sitemap.xml":
                    raise core.SafeNetworkError("no sitemap")
                if parsed.path == "/feed/":
                    feed = (
                        "<rss><channel><item>"
                        "<title>Pokemon Red Cheats</title>"
                        "<link>https://example.test/pokemon-red/</link>"
                        "<description>Guide page for the same canonical URL</description>"
                        "</item></channel></rss>"
                    ).encode()
                    return CatalogDiscoveryTests.result(url, "application/rss+xml", feed)
                if parsed.path == "/":
                    return CatalogDiscoveryTests.result(url, "text/html", b"<html><title>Home</title></html>")
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 20,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        report_path = next(self.reports.glob("catalog_discovery_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(len(index["entries"]), 1)
        self.assertEqual(index["entries"][0]["match_classification"], "supporting")
        self.assertEqual(summary["matches"], 0)
        self.assertEqual(summary["matched_wishlist_keys"], [])
        self.assertEqual(summary["supporting_references"], 1)
        self.assertEqual(report["wishlist_matched"], 0)
        self.assertEqual(report["catalog_matches_this_scan"], 0)
        self.assertEqual(report["catalog_unique_wishlist_entries_matched_this_scan"], 0)
        self.assertEqual(report["catalog_exact_page_references_this_scan"], 0)
        self.assertEqual(report["catalog_references_this_scan"], 1)
        self.assertEqual(report["wishlist_unmatched_count_this_scan"], 2)
        self.assertEqual(report["catalog_supporting_references_this_scan"], 1)

    def test_cached_sitemap_after_budget_is_processed_and_frontier_saved(self):
        root_url = "https://example.test/"
        sitemap_root = "https://example.test/sitemap-index.xml"
        uncached_map = "https://example.test/a-uncached.xml"
        cached_map = "https://example.test/z-cached.xml"
        now = __import__("time").time()
        with patch.object(core, "DATA_DIR", self.data), patch.object(core, "REPORT_DIR", self.reports):
            scanner = catalog.CatalogScanner(core, {
                "catalog_cache_ttl_hours": 24,
                "catalog_max_requests_per_source": 1,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })
        scanner.cache[sitemap_root] = {
            "parser": "sitemap_xml_v2", "fetched_at": now,
            "payload": {"kind": "sitemapindex", "urls": [uncached_map, cached_map]},
        }
        scanner.cache[cached_map] = {
            "parser": "sitemap_xml_v2", "fetched_at": now,
            "payload": {"kind": "urlset", "urls": ["https://example.test/pokemon-red/"]},
        }

        class NoNetworkFetcher:
            def fetch_bytes(self, *args, **kwargs):
                raise AssertionError("No uncached sitemap may be requested after the budget is spent.")

        scanner.fetcher = NoNetworkFetcher()
        summary = {
            "root_host": "example.test", "requests": 1, "cache_hits": 0,
            "successful_responses": 0, "cached_errors": 0, "rate_limited": False,
            "retry_after_seconds": None, "robots_disallowed_urls": 0,
            "_robots_policy": {"sitemaps": [sitemap_root], "groups": []},
            "errors": [], "request_budget_reached": False,
            "sitemap_files_examined": 0, "sitemap_page_urls_seen": 0,
            "external_urls_skipped": 0, "catalog_record_ids": set(),
            "matches": 0, "matched_wishlist_keys": set(),
            "variant_references": 0, "related_title_references": 0,
            "supporting_references": 0, "platform_mismatch_references": 0,
            "ambiguous_records": 0, "ambiguous_record_samples": [],
            "_no_match_page_urls": set(), "_no_match_candidate_samples_by_url": {},
        }
        matched = scanner._sitemaps(self.source, self.wishlist, root_url, summary)
        self.assertTrue(matched)
        self.assertEqual(summary["matches"], 1)
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["sitemap_frontier_pending"], 1)
        self.assertEqual(scanner.sitemap_frontiers[self.source["id"]], [uncached_map])

    def test_wordpress_pagination_resumes_after_budget_on_a_later_run(self):
        first_requests = []

        class FirstRunFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                first_requests.append(parsed.path + "?" + parsed.query)
                if parsed.path == "/robots.txt":
                    return CatalogDiscoveryTests.result(
                        url, "text/plain", b"User-agent: *\nAllow: /\n",
                    )
                query = core.urllib.parse.parse_qs(parsed.query)
                page = int(query["page"][0])
                if page != 1:
                    raise AssertionError(f"First scan unexpectedly requested page {page}")
                item = {
                    "title": {"rendered": "Pokemon Red"},
                    "link": "https://example.test/pokemon-red/",
                    "slug": "pokemon-red",
                    "excerpt": {"rendered": "First page"},
                }
                return CatalogDiscoveryTests.result(
                    url, "application/json", json.dumps([item]).encode(),
                    {"x-wp-totalpages": "3"},
                )

        _, first_summaries = self.run_scan(FirstRunFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 2,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        self.assertEqual(first_summaries[0]["wordpress_frontier_pending"], 2)
        self.assertTrue(first_summaries[0]["request_budget_reached"])
        self.assertEqual(len(first_requests), 2)

        second_requests = []

        class SecondRunFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                second_requests.append(parsed.path + "?" + parsed.query)
                if parsed.path == "/robots.txt":
                    return CatalogDiscoveryTests.result(
                        url, "text/plain", b"User-agent: *\nAllow: /\n",
                    )
                query = core.urllib.parse.parse_qs(parsed.query)
                page = int(query["page"][0])
                self_page = page
                if self_page != 2:
                    raise AssertionError(f"Resumed scan should start at page 2, got {self_page}")
                item = {
                    "title": {"rendered": "Pokemon Blue"},
                    "link": "https://example.test/pokemon-blue/",
                    "slug": "pokemon-blue",
                    "excerpt": {"rendered": "Second page"},
                }
                return CatalogDiscoveryTests.result(
                    url, "application/json", json.dumps([item]).encode(),
                    {"x-wp-totalpages": "2"},
                )

        _, second_summaries = self.run_scan(SecondRunFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 3,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        wp_pages = [
            core.urllib.parse.parse_qs(core.urllib.parse.urlsplit(item).query)["page"][0]
            for item in second_requests
            if core.urllib.parse.urlsplit(item).path == "/wp-json/wp/v2/posts"
        ]
        self.assertEqual(wp_pages, ["2"])
        self.assertEqual(second_summaries[0]["wordpress_frontier_pending"], None)
        self.assertFalse(second_summaries[0]["wordpress_pages_truncated"])

    def test_missing_robots_txt_does_not_mark_successful_scan_partial(self):
        class NoRobotsFileFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/robots.txt":
                    raise core.SafeNetworkError(
                        "Server returned HTTP 404 (Not Found).", status_code=404,
                    )
                if parsed.path == "/wp-json/wp/v2/posts":
                    item = {
                        "title": {"rendered": "Pokemon Red"},
                        "link": "https://example.test/pokemon-red/",
                        "slug": "pokemon-red",
                        "excerpt": {"rendered": "Catalog record"},
                    }
                    return CatalogDiscoveryTests.result(
                        url, "application/json", json.dumps([item]).encode(),
                        {"x-wp-totalpages": "1"},
                    )
                raise AssertionError(f"Unexpected URL: {url}")

        _, summaries = self.run_scan(NoRobotsFileFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 8,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        self.assertEqual(summary["robots_status"], "not_published_http_404")
        self.assertEqual(summary["status"], "catalog_matches_found")
        self.assertFalse(summary["errors"])
        self.assertEqual(summary["matches"], 1)

    def test_all_failed_requests_are_reported_as_scan_failed_not_no_matches(self):
        class OfflineFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, *args, **kwargs):
                raise core.SafeNetworkError("Temporary DNS resolution failure")

        _, summaries = self.run_scan(OfflineFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 12,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        self.assertEqual(
            summary["status"], "scan_failed",
            f"status={summary['status']} reason={summary.get('reason')} errors={summary.get('errors')} "
            f"wordpress={summary.get('wordpress_status')} blocked={summary.get('access_blocked_http_status')} "
            f"rate_limited={summary.get('rate_limited')}",
        )
        self.assertEqual(summary["successful_responses"], 0)
        self.assertTrue(summary["errors"])
        self.assertIn("DNS resolution failure", summary["diagnosis"])

    def test_ambiguous_catalog_page_samples_are_recorded(self):
        with patch.object(core, "DATA_DIR", self.data), patch.object(core, "REPORT_DIR", self.reports):
            scanner = catalog.CatalogScanner(core, {
                "catalog_cache_ttl_hours": 24,
                "catalog_max_requests_per_source": 10,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })
        games = [
            {"id": "zelda-gb", "title": "Link's Awakening", "aliases": [], "platform": "GameBoy"},
            {"id": "zelda-gbc", "title": "Link's Awakening", "aliases": [], "platform": "GameBoyColor"},
        ]
        summary = {
            "root_host": "example.test", "catalog_record_ids": set(),
            "matches": 0, "matched_wishlist_keys": set(),
            "variant_references": 0, "related_title_references": 0,
            "supporting_references": 0, "platform_mismatch_references": 0,
            "ambiguous_records": 0, "ambiguous_record_samples": [],
            "_no_match_page_urls": set(), "_no_match_candidate_samples_by_url": {},
        }
        matched = scanner._match_record(
            self.source, games, "Link's Awakening",
            "https://example.test/link-s-awakening/", "catalog entry", "fixture", summary,
        )
        self.assertFalse(matched)
        self.assertEqual(summary["ambiguous_records"], 1)
        self.assertEqual(len(summary["ambiguous_record_samples"]), 1)
        self.assertEqual(summary["ambiguous_record_samples"][0]["adapter"], "fixture")

    def test_wordpress_pagination_runs_until_the_reported_final_page(self):
        requests = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requests.append(url)
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/robots.txt":
                    return CatalogDiscoveryTests.result(
                        url, "text/plain", b"User-agent: *\nAllow: /\n",
                    )
                if parsed.path != "/wp-json/wp/v2/posts":
                    raise core.SafeNetworkError("fixture miss")
                page = int(core.urllib.parse.parse_qs(parsed.query)["page"][0])
                title = "Pokemon Red" if page == 1 else "Pokemon Blue" if page == 2 else f"Unrelated Post {page}"
                item = {
                    "title": {"rendered": title},
                    "link": f"https://example.test/post-{page}/",
                    "slug": f"post-{page}",
                    "excerpt": {"rendered": "Catalog record"},
                }
                return CatalogDiscoveryTests.result(
                    url, "application/json", json.dumps([item]).encode(),
                    {"x-wp-totalpages": "9"},
                )

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_wp_pages": 1,
            "catalog_max_requests_per_source": 20,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        pages_requested = [
            int(core.urllib.parse.parse_qs(core.urllib.parse.urlsplit(url).query)["page"][0])
            for url in requests
            if core.urllib.parse.urlsplit(url).path == "/wp-json/wp/v2/posts"
        ]
        self.assertEqual(pages_requested, list(range(1, 10)))
        self.assertEqual(summary["requests"], 10)
        self.assertEqual(summary["wordpress_records_examined"], 9)
        self.assertEqual(summary["matches"], 2)
        self.assertFalse(summary["wordpress_pages_truncated"])
        self.assertFalse(summary["request_budget_reached"])

    def test_wordpress_pagination_stops_only_when_shared_request_budget_is_spent(self):
        requested_pages = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/robots.txt":
                    return CatalogDiscoveryTests.result(
                        url, "text/plain", b"User-agent: *\nAllow: /\n",
                    )
                if parsed.path != "/wp-json/wp/v2/posts":
                    raise core.SafeNetworkError("fixture miss")
                page = int(core.urllib.parse.parse_qs(parsed.query)["page"][0])
                requested_pages.append(page)
                title = "Pokemon Red" if page == 1 else f"Unrelated Post {page}"
                item = {
                    "title": {"rendered": title},
                    "link": f"https://example.test/post-{page}/",
                    "slug": f"post-{page}",
                    "excerpt": {"rendered": "Catalog record"},
                }
                return CatalogDiscoveryTests.result(
                    url, "application/json", json.dumps([item]).encode(),
                    {"x-wp-totalpages": "9"},
                )

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 4,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        self.assertEqual(requested_pages, [1, 2, 3])
        self.assertEqual(summary["requests"], 4)
        self.assertTrue(summary["wordpress_pages_truncated"])
        self.assertTrue(summary["request_budget_reached"])

    def test_wordpress_rest_indexes_posts_without_following_game_files(self):
        requests = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requests.append(url)
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/robots.txt":
                    return CatalogDiscoveryTests.result(
                        url, "text/plain", b"User-agent: *\nAllow: /\n",
                    )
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
                    return CatalogDiscoveryTests.result(
                        url, "application/json", json.dumps(items).encode(), headers,
                    )
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher)
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        titles = {item["game_title"] for item in index["entries"]}
        self.assertEqual(titles, {"Pokemon Red", "Pokemon Blue"})
        self.assertEqual(summaries[0]["wordpress_records_examined"], 3)
        self.assertEqual(summaries[0]["matches"], 2)
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(url.endswith("/") for item in index["entries"] for url in item["page_urls"]))
        self.assertTrue(all(item["status"] == "catalog_only" for item in index["entries"]))

    def test_sitemap_indexes_are_followed_until_the_shared_request_budget(self):
        requested = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/wp-json/wp/v2/posts":
                    raise core.SafeNetworkError("WordPress unavailable")
                if path == "/robots.txt":
                    return CatalogDiscoveryTests.result(
                        url, "text/plain",
                        b"Sitemap: https://example.test/sitemap-index.xml\n",
                    )
                if path == "/sitemap-index.xml":
                    children = "".join(
                        f"<sitemap><loc>https://example.test/sitemap-{i}.xml</loc></sitemap>"
                        for i in range(1, 11)
                    )
                    return CatalogDiscoveryTests.result(
                        url, "application/xml",
                        f"<sitemapindex>{children}</sitemapindex>".encode(),
                    )
                if path.startswith("/sitemap-") and path != "/sitemap-index.xml" and path.endswith(".xml"):
                    number = int(path.removeprefix("/sitemap-").removesuffix(".xml"))
                    body = (
                        "<urlset><url><loc>"
                        f"https://example.test/unlisted-page-{number}/"
                        "</loc></url></urlset>"
                    ).encode()
                    return CatalogDiscoveryTests.result(url, "application/xml", body)
                if path in {"/feed/", "/rss.xml", "/feed.xml"}:
                    raise core.SafeNetworkError("no feed")
                if path == "/":
                    return CatalogDiscoveryTests.result(url, "text/html", b"<html></html>")
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 30,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        self.assertEqual(summary["sitemap_files_examined"], 11)
        self.assertEqual(summary["sitemap_page_urls_seen"], 10)
        self.assertTrue(all(f"https://example.test/sitemap-{i}.xml" in requested for i in range(1, 11)))
        self.assertLessEqual(summary["requests"], 30)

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

    def test_new_parser_versions_refresh_old_cached_index_payloads(self):
        stale_url = "https://example.test/"
        stale_cache = {
            "schema": 1,
            "entries": {
                stale_url: {
                    "parser": "html_index_v1",
                    "fetched_at": 9999999999,
                    "payload": {"page_title": "old cached root", "links": []},
                }
            },
        }
        (self.data / "catalog_cache.json").write_text(
            json.dumps(stale_cache), encoding="utf-8",
        )
        requested = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path == "/wp-json/wp/v2/posts":
                    raise core.SafeNetworkError("WordPress unavailable")
                if path == "/robots.txt":
                    return CatalogDiscoveryTests.result(url, "text/plain", b"")
                if path == "/sitemap.xml" or path in {"/feed/", "/rss.xml", "/feed.xml"}:
                    raise core.SafeNetworkError("adapter unavailable")
                if path == "/":
                    body = b'<a href="/pokemon-red/">Pokemon Red</a>'
                    return CatalogDiscoveryTests.result(url, "text/html", body)
                raise core.SafeNetworkError("fixture miss")

        self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 24,
            "catalog_max_requests_per_source": 20,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertIn(stale_url, requested)
        self.assertEqual([item["game_title"] for item in index["entries"]], ["Pokemon Red"])
        cache = json.loads((self.data / "catalog_cache.json").read_text(encoding="utf-8"))
        self.assertEqual(cache["entries"][stale_url]["parser"], "html_index_v2")

    def test_metadata_cache_writes_are_batched_and_final_flush_persists_all_entries(self):
        with patch.object(core, "DATA_DIR", self.data):
            scanner = catalog.CatalogScanner(core, {
                "catalog_cache_ttl_hours": 0,
                "catalog_max_requests_per_source": 30,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })

        class FakeFetcher:
            def fetch_bytes(self, url, limit, accept_html=False):
                return CatalogDiscoveryTests.result(url, "application/json", b"{}")

        scanner.fetcher = FakeFetcher()
        summary = {"requests": 0, "cache_hits": 0, "errors": []}
        original_atomic_json = core.atomic_json
        cache_writes = []

        def counting_atomic_json(path, value):
            if Path(path) == self.data / "catalog_cache.json":
                cache_writes.append(path)
            return original_atomic_json(path, value)

        with patch.object(core, "atomic_json", side_effect=counting_atomic_json):
            for index in range(25):
                url = f"https://example.test/page-{index}/"
                payload, outcome = scanner._fetch_parsed(
                    url, "fixture_v1", lambda result: {"url": result.final_url},
                    summary, "example.test",
                )
                self.assertEqual(outcome, "network")
                self.assertEqual(payload["url"], url)

            # 25 network responses are persisted in two periodic cache writes.
            self.assertEqual(len(cache_writes), 2)
            self.assertEqual(scanner.cache_updates_since_checkpoint, 5)

            # The same explicit flush used at source/final boundaries saves
            # the trailing entries even when fewer than 10 were accumulated.
            scanner._save_cache()

        cache = json.loads((self.data / "catalog_cache.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cache["entries"]), 25)
        self.assertEqual(len(cache_writes), 3)
        self.assertEqual(scanner.cache_updates_since_checkpoint, 0)

    def test_malformed_cache_timestamp_is_stale_and_cache_trimming_is_resilient(self):
        with patch.object(core, "DATA_DIR", self.data):
            scanner = catalog.CatalogScanner(core, {
                "catalog_cache_ttl_hours": 24,
                "catalog_max_requests_per_source": 10,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })
        url = "https://example.test/fresh/"
        scanner.cache[url] = {
            "parser": "html_index_v2",
            "fetched_at": "not-a-timestamp",
            "payload": {"page_title": "stale", "links": []},
        }
        calls = []
        class FakeFetcher:
            def fetch_bytes(self, request_url, limit, accept_html=False):
                calls.append(request_url)
                return CatalogDiscoveryTests.result(request_url, "text/html", b"<html><title>fresh</title></html>")
        scanner.fetcher = FakeFetcher()
        summary = {"requests": 0, "cache_hits": 0, "errors": []}
        payload, outcome = scanner._fetch_parsed(
            url, "html_index_v2",
            lambda result: catalog._parse_html_index(result, core),
            summary, "example.test",
        )
        self.assertEqual(outcome, "network")
        self.assertEqual(payload["page_title"], "fresh")
        self.assertEqual(calls, [url])
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["cache_hits"], 0)

        scanner.cache = {
            f"https://example.test/item-{i}/": {
                "parser": "fixture",
                "fetched_at": ("broken" if i == 0 else i),
                "payload": {},
            }
            for i in range(4001)
        }
        scanner.cache_state["entries"] = scanner.cache
        scanner._save_cache()
        self.assertEqual(len(scanner.cache), 4000)
        persisted = json.loads((self.data / "catalog_cache.json").read_text(encoding="utf-8"))
        self.assertEqual(len(persisted["entries"]), 4000)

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

    def test_http_403_stops_fallback_adapters_and_is_reported_as_access_blocked(self):
        attempted = []

        class ForbiddenFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                attempted.append(url)
                raise core.SafeNetworkError("Server returned HTTP 403 (Forbidden).")

        _, summaries = self.run_scan(ForbiddenFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 60,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        self.assertEqual(len(attempted), 1)
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["status"], "access_blocked")
        self.assertEqual(summary["access_blocked_http_status"], 403)
        self.assertIn("HTTP 403", summary["errors"][0])
        self.assertIn("access restriction", summary["diagnosis"].casefold())

        report_path = next(self.reports.glob("catalog_discovery_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["summaries"][0]["status"], "access_blocked")
        self.assertEqual(report["summaries"][0]["requests"], 1)

    def test_http_403_from_robots_stops_feed_and_html_fallbacks(self):
        attempted_paths = []

        class RobotsForbiddenFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                path = core.urllib.parse.urlsplit(url).path
                attempted_paths.append(path)
                if path == "/robots.txt":
                    raise core.SafeNetworkError(
                        "Server returned HTTP 403 (Forbidden).", status_code=403,
                    )
                raise AssertionError(f"Unexpected request after access denial: {path}")
                raise AssertionError(f"Unexpected request after access denial: {path}")

        _, summaries = self.run_scan(RobotsForbiddenFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 60,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        self.assertEqual(attempted_paths, ["/robots.txt"])
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["status"], "access_blocked")
        self.assertEqual(summary["access_blocked_http_status"], 403)
        self.assertIn("HTTP 403", summary["errors"][0])

    def test_http_429_stops_source_and_persists_retry_after(self):
        attempted = []

        class RateLimitedFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                attempted.append(core.urllib.parse.urlsplit(url).path)
                raise core.SafeNetworkError(
                    "Server returned HTTP 429 (Too Many Requests).",
                    status_code=429,
                    retry_after="120",
                )

        _, summaries = self.run_scan(RateLimitedFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 60,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        self.assertEqual(attempted, ["/robots.txt"])
        self.assertEqual(summaries[0]["status"], "scan_failed")
        self.assertTrue(summaries[0]["rate_limited"])
        self.assertEqual(summaries[0]["retry_after_seconds"], 120)
        self.assertEqual(summaries[0]["requests"], 1)

        class MustNotRetryFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, *args, **kwargs):
                raise AssertionError("Persisted Retry-After must suppress a repeat request.")

        _, second = self.run_scan(MustNotRetryFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 60,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        self.assertEqual(second[0]["requests"], 0)
        self.assertGreater(second[0]["cached_errors"], 0)
        self.assertTrue(second[0]["rate_limited"])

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

    def test_scan_prunes_persisted_single_word_related_false_positive(self):
        celeste = {
            "id": "celeste-switch",
            "title": "Celeste",
            "aliases": [],
            "platform": "NintendoSwitch",
            "distribution_type": "unspecified",
        }
        self.wishlist = [celeste]
        stale_id = "stale-marie-celeste-reference"
        old_record = {
            "id": stale_id,
            "source_id": self.source["id"],
            "source_label": self.source["label"],
            "wishlist_key": core.wishlist_entry_key(celeste),
            "game_title": "Celeste",
            "platform_hint": "NintendoSwitch",
            "page_url": "https://www.romspedia.com/roms/zx-spectrum/marie-celeste-1984-atlantis-software-a",
            "page_title": "Marie Celeste 1984 Atlantis Software",
            "page_type": "game_listing",
            "match_classification": "related",
            "underlying_classification": "related",
            "status": "related_reference_only",
        }
        (self.data / "catalog_index.json").write_text(
            json.dumps({"schema": 2, "entries": [old_record], "legacy_entries": []}),
            encoding="utf-8",
        )

        class UnavailableFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                raise core.SafeNetworkError("offline regression fixture")

        self.run_scan(UnavailableFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 1,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        report_path = next(self.reports.glob("catalog_discovery_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(len(index["entries"]), 1)
        self.assertEqual(index["entries"][0]["match_classification"], "no_match")
        self.assertEqual(index["entries"][0]["status"], "historical_unconfirmed")
        self.assertEqual(report["catalog_stale_single_word_related_records_pruned_this_scan"], 1)

    def test_report_separates_current_scan_matches_from_saved_index_coverage(self):
        red_key = core.wishlist_entry_key(self.wishlist[0])
        historical_record = {
            "id": "historical-pokemon-red",
            "source_id": self.source["id"],
            "source_label": self.source["label"],
            "game_id": self.wishlist[0]["id"],
            "wishlist_key": red_key,
            "game_title": self.wishlist[0]["title"],
            "page_url": "https://example.test/pokemon-red/",
            "page_title": "Pokemon Red",
            "match_classification": "exact",
            "status": "catalog_only",
        }
        (self.data / "catalog_index.json").write_text(
            json.dumps({"schema": 2, "entries": [historical_record], "legacy_entries": []}),
            encoding="utf-8",
        )

        class UnavailableFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                raise core.SafeNetworkError("fixture unavailable")

        self.run_scan(UnavailableFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 1,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        report_path = next(self.reports.glob("catalog_discovery_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(report["wishlist_matched"], 0)
        self.assertEqual(report["catalog_unique_wishlist_entries_in_saved_index"], 0)
        self.assertEqual(report["wishlist_matched_keys_in_saved_index"], [])
        self.assertEqual(report["wishlist_unmatched_count_in_saved_index"], 2)
        self.assertIn("reprocessed", report["saved_index_coverage_note"])
        preserved_index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual(len(preserved_index["entries"]), 1)
        self.assertEqual(preserved_index["entries"][0]["verification_state"], "historical_unconfirmed")

    def test_report_separates_unique_wishlist_entries_from_exact_page_references(self):
        self.wishlist = self.wishlist[:1]

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/wp-json/wp/v2/posts":
                    posts = [
                        {
                            "title": {"rendered": "Pokemon Red"},
                            "link": "https://example.test/pokemon-red/",
                            "slug": "pokemon-red",
                        },
                        {
                            "title": {"rendered": "Pokemon Red (USA)"},
                            "link": "https://example.test/pokemon-red-usa/",
                            "slug": "pokemon-red-usa",
                        },
                    ]
                    return CatalogDiscoveryTests.result(
                        url, "application/json", json.dumps(posts).encode(),
                    )
                raise core.SafeNetworkError("fixture endpoint unavailable")

        self.run_scan(FakeFetcher)
        report_path = next(self.reports.glob("catalog_discovery_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        expected_key = core.wishlist_entry_key(self.wishlist[0])

        self.assertEqual(report["wishlist_total"], 1)
        self.assertEqual(report["wishlist_matched"], 1)
        self.assertEqual(report["wishlist_matched_keys_this_scan"], [expected_key])
        self.assertEqual(report["catalog_matches_this_scan"], 1)
        self.assertEqual(report["catalog_unique_wishlist_entries_matched_this_scan"], 1)
        self.assertEqual(report["catalog_exact_page_references_this_scan"], 2)
        self.assertEqual(report["catalog_references_this_scan"], 2)

    def test_report_counts_no_match_pages_and_keeps_bounded_near_match_samples(self):
        self.wishlist = self.wishlist[:1]

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/wp-json/wp/v2/posts":
                    post = [{
                        "title": {"rendered": "Pokemon LeafGreen"},
                        "link": "https://example.test/pokemon-leafgreen/",
                        "slug": "pokemon-leafgreen",
                    }]
                    return CatalogDiscoveryTests.result(
                        url, "application/json", json.dumps(post).encode(),
                        {"x-wp-totalpages": "1"},
                    )
                if parsed.path in {"/robots.txt", "/sitemap.xml", "/feed/", "/rss.xml", "/feed.xml", "/"}:
                    raise core.SafeNetworkError("fixture endpoint unavailable")
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 20,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        summary = summaries[0]
        report_path = next(self.reports.glob("catalog_discovery_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(summary["no_match_pages_examined"], 1)
        self.assertEqual(len(summary["no_match_candidate_samples"]), 1)
        sample = summary["no_match_candidate_samples"][0]
        self.assertEqual(sample["page_title"], "Pokemon LeafGreen")
        self.assertEqual(sample["page_url"], "https://example.test/pokemon-leafgreen/")
        self.assertEqual(sample["candidate_wishlist_title"], "Pokemon Red")
        self.assertIn("pokemon", sample["matched_title_tokens"])
        self.assertEqual(report["catalog_no_match_page_urls_examined_this_scan"], 1)
        self.assertNotIn(".zip", json.dumps(report).casefold())

    def test_no_match_audit_normalizes_wishlist_aliases_only_once(self):
        wishlist = [{
            "id": "pokemon-red",
            "title": "Pokemon Red",
            "aliases": ["Pokémon Red"],
            "platform": "GameBoyAdvance",
            "distribution_type": "unspecified",
        }]
        wishlist.extend({
            "id": f"catalog-entry-{index}",
            "title": f"Unique Catalog Entry {index}",
            "aliases": [f"Alternate Archive Entry {index}"],
            "platform": "Unknown",
            "distribution_type": "unspecified",
        } for index in range(245))

        with patch.object(core, "DATA_DIR", self.data):
            scanner = catalog.CatalogScanner(core, {})
        summary = {
            "_no_match_page_urls": set(),
            "_no_match_candidate_samples_by_url": {},
        }

        original_normalizer = catalog._normalized_tokens
        with patch.object(
            catalog, "_normalized_tokens", wraps=original_normalizer,
        ) as normalized:
            scanner._note_no_match_page(
                summary, wishlist, "Pokemon LeafGreen",
                "https://example.test/pokemon-leafgreen/", "fixture",
            )
            first_page_calls = normalized.call_count
            expected_alias_normalizations = sum(
                1 + len(game.get("aliases", [])) for game in wishlist
            )
            self.assertEqual(first_page_calls, expected_alias_normalizations + 1)

            scanner._note_no_match_page(
                summary, wishlist, "Pokemon Emerald",
                "https://example.test/pokemon-emerald/", "fixture",
            )
            self.assertEqual(normalized.call_count, first_page_calls + 1)

        self.assertEqual(len(summary["_no_match_page_urls"]), 2)
        self.assertEqual(len(summary["_no_match_candidate_samples_by_url"]), 2)
        self.assertTrue(all(
            item["candidate_wishlist_title"] == "Pokemon Red"
            for item in summary["_no_match_candidate_samples_by_url"].values()
        ))

    def test_candidate_prefilter_preserves_full_classifier_results(self):
        wishlist = [
            {"id": "crystal", "title": "Pokemon Crystal", "aliases": ["Pokémon Crystal"],
             "platform": "GameBoyColor", "distribution_type": "unspecified"},
            {"id": "unbound", "title": "Pokemon Unbound", "aliases": [],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "fire-emblem", "title": "Fire Emblem", "aliases": [],
             "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "zelda", "title": "The Legend of Zelda Ocarina of Time", "aliases": [],
             "platform": "Nintendo64", "distribution_type": "unspecified"},
            {"id": "the-only", "title": "The", "aliases": [],
             "platform": "Unknown", "distribution_type": "unspecified"},
        ]
        with patch.object(core, "DATA_DIR", self.data):
            scanner = catalog.CatalogScanner(core, {})
        cases = [
            ("Pokemon Crystal Inheritance",
             "https://example.test/roms/game-boy-color/pokemon-crystal-inheritance/",
             "GameBoyColor"),
            ("Pokémon Crystal",
             "https://example.test/roms/game-boy-color/pokemon-crystal/",
             "GameBoyColor"),
            ("Fire Emblem Warriors Three Hopes",
             "https://example.test/roms/nintendo-switch/fire-emblem-warriors-three-hopes/",
             "NintendoSwitch"),
            ("The Legend of Zelda Ocarina of Time",
             "https://example.test/roms/nintendo-3ds/the-legend-of-zelda-ocarina-of-time/",
             "Nintendo3DS"),
            ("Mario Kart 8 Deluxe",
             "https://example.test/roms/nintendo-switch/mario-kart-8-deluxe/",
             "NintendoSwitch"),
            ("The",
             "https://example.test/catalog/the/",
             ""),
        ]
        for title, url, context in cases:
            with self.subTest(title=title, url=url):
                candidates = scanner._candidate_wishlist_for_page(wishlist, title, url)
                full = catalog.classify_catalog_page(core, wishlist, title, url, context)
                filtered = catalog.classify_catalog_page(core, candidates, title, url, context)
                self.assertEqual(filtered.get("classification"), full.get("classification"))
                self.assertEqual(
                    core.wishlist_entry_key(filtered["game"]) if filtered.get("game") else None,
                    core.wishlist_entry_key(full["game"]) if full.get("game") else None,
                )
                self.assertEqual(filtered.get("candidate_platform"), full.get("candidate_platform"))

        # The common-word-only alias is deliberately retained as an always-check
        # fallback instead of being silently discarded by the prefilter.
        self.assertIn(wishlist[-1], scanner._candidate_wishlist_for_page(
            wishlist, "The", "https://example.test/catalog/the/",
        ))

    def test_index_writes_are_batched_without_losing_page_records(self):
        self.wishlist = self.wishlist[:1]

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                if core.urllib.parse.urlsplit(url).path == "/wp-json/wp/v2/posts":
                    posts = [{
                        "title": {"rendered": "Pokemon Red"},
                        "link": f"https://example.test/pokemon-red/release-{index}/",
                        "slug": f"pokemon-red-release-{index}",
                    } for index in range(60)]
                    return CatalogDiscoveryTests.result(
                        url, "application/json", json.dumps(posts).encode(),
                    )
                raise core.SafeNetworkError("not required by this fixture")

        original_atomic_json = core.atomic_json
        index_writes = []

        def counting_atomic_json(path, value):
            if Path(path) == self.data / "catalog_index.json":
                index_writes.append(path)
            return original_atomic_json(path, value)

        with patch.object(core, "atomic_json", side_effect=counting_atomic_json):
            _, summaries = self.run_scan(FakeFetcher, {
                "catalog_cache_ttl_hours": 0,
                "catalog_max_requests_per_source": 20,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })

        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual(len(index["entries"]), 60)
        self.assertEqual(summaries[0]["matches"], 1)
        # One periodic checkpoint at 50 records, one source checkpoint, and
        # the final scan checkpoint. This used to write once per matched page.
        self.assertLessEqual(len(index_writes), 3)

    def test_html_discovery_follows_alphabet_catalog_indexes(self):
        self.wishlist = [
            {
                "id": "pokemon-super-mystery-dungeon-3ds",
                "title": "Pokemon Super Mystery Dungeon",
                "aliases": [],
                "platform": "Nintendo3DS",
                "distribution_type": "unspecified",
            },
            {
                "id": "pokemon-gates-to-infinity-3ds",
                "title": "Pokemon Mystery Dungeon Gates to Infinity",
                "aliases": [],
                "platform": "Nintendo3DS",
                "distribution_type": "unspecified",
            },
            {
                "id": "pokemon-yellow-gb",
                "title": "Pokemon Yellow",
                "aliases": ["Pokemon Yellow Special Pikachu Edition"],
                "platform": "GameBoy",
                "distribution_type": "unspecified",
            },
        ]
        self.source["url"] = "https://example.test/games/browse"
        self.sources_path.write_text(json.dumps({"sources": [self.source]}), encoding="utf-8")
        requested = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                parsed = core.urllib.parse.urlsplit(url)
                if parsed.path == "/wp-json/wp/v2/posts":
                    raise core.SafeNetworkError("not wordpress")
                if parsed.path in {"/robots.txt", "/sitemap.xml", "/feed/", "/rss.xml", "/feed.xml"}:
                    raise core.SafeNetworkError("not available")
                if parsed.path == "/games/browse":
                    return CatalogDiscoveryTests.result(
                        url, "text/html", b'<a href="/letter/p">P</a>',
                    )
                if parsed.path == "/letter/p":
                    body = (
                        b'<a href="/pokemon-super-mystery-dungeon/">Pokemon Super Mystery Dungeon (3DS)</a>'
                        b'<a href="/pokemon-mystery-dungeon-gates-to-infinity/">Pokemon Mystery Dungeon: Gates to Infinity (3DS)</a>'
                        b'<a href="/pokemon-yellow-version-special-pikachu-edition/">Pokemon Yellow Version: Special Pikachu Edition (GB)</a>'
                    )
                    return CatalogDiscoveryTests.result(url, "text/html", body)
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 20,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertIn("https://example.test/letter/p", requested)
        self.assertEqual(
            {item["game_id"] for item in index["entries"] if item["match_classification"] == "exact"},
            {item["id"] for item in self.wishlist},
        )
        self.assertEqual(summaries[0]["matches"], 3)

    def test_html_index_parser_collects_all_links_in_the_bounded_response(self):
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
        self.assertEqual(len(payload["links"]), 1800)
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
            "catalog_max_requests_per_source": 30,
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


    def test_html_discovery_recurses_into_nested_catalog_indexes(self):
        requested = []

        class FakeFetcher:
            def __init__(self, *args, **kwargs):
                pass

            def fetch_bytes(self, url, limit, accept_html=False):
                requested.append(url)
                path = core.urllib.parse.urlsplit(url).path
                if path.startswith("/wp-json/") or path in {"/sitemap.xml", "/feed/", "/rss.xml", "/feed.xml"}:
                    raise core.SafeNetworkError("unsupported")
                if path == "/robots.txt":
                    return CatalogDiscoveryTests.result(url, "text/plain", b"")
                if path == "/":
                    body = b'<a href="/games/">Games</a>'
                    return CatalogDiscoveryTests.result(url, "text/html", body)
                if path == "/games/":
                    body = (
                        b'<a href="/games/level-1/">Next catalog</a>'
                        b'<a href="/pokemon-red/">Pokemon Red</a>'
                    )
                    return CatalogDiscoveryTests.result(url, "text/html", body)
                if path.startswith("/games/level-"):
                    level = int(path.rsplit("-", 1)[1].strip("/"))
                    if level < 9:
                        body = f'<a href="/games/level-{level + 1}/">Next catalog</a>'.encode()
                    else:
                        body = b'<a href="/pokemon-blue/">Pokemon Blue</a>'
                    return CatalogDiscoveryTests.result(url, "text/html", body)
                raise core.SafeNetworkError("fixture miss")

        _, summaries = self.run_scan(FakeFetcher, {
            "catalog_cache_ttl_hours": 0,
            "catalog_max_requests_per_source": 30,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        index = json.loads((self.data / "catalog_index.json").read_text(encoding="utf-8"))
        self.assertEqual({item["game_title"] for item in index["entries"]}, {"Pokemon Red", "Pokemon Blue"})
        self.assertIn("https://example.test/games/", requested)
        self.assertIn("https://example.test/games/level-9/", requested)
        self.assertNotIn("https://example.test/pokemon-red/", requested)
        self.assertNotIn("https://example.test/pokemon-blue/", requested)
        self.assertEqual(summaries[0]["html_index_pages_examined"], 11)
        self.assertLessEqual(summaries[0]["requests"], 30)

    def test_catalog_discovery_uses_one_shared_request_budget_not_page_caps(self):
        scanner = catalog.CatalogScanner(core, {
            "catalog_cache_ttl_hours": 24,
            "catalog_request_delay_ms": 0,
            "catalog_request_timeout_seconds": 5,
        })
        self.assertEqual(scanner.max_requests, 60)
        self.assertFalse(hasattr(scanner, "max_wp_pages"))
        self.assertFalse(hasattr(scanner, "max_index_pages"))
        self.assertFalse(hasattr(scanner, "max_sitemaps"))

    def test_catalog_identity_normalizes_ampersands_and_optional_and_conservatively(self):
        wishlist = [
            {"id": "mario-partners", "title": "Mario and Luigi Partners in Time",
             "aliases": [], "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "mario-bowsers", "title": "Mario and Luigi Bowsers Inside Story",
             "aliases": [], "platform": "NintendoDS", "distribution_type": "unspecified"},
            {"id": "kirby-mirror", "title": "Kirby and the Amazing Mirror",
             "aliases": [], "platform": "GameBoyAdvance", "distribution_type": "unspecified"},
            {"id": "pokemon-firered", "title": "Pokémon FireRed",
             "aliases": ["Pokemon Fire Red"], "platform": "GameBoyAdvance",
             "distribution_type": "unspecified"},
        ]
        cases = [
            (
                "Mario & Luigi Partners in Time",
                "https://example.test/nintendo-ds/mario-luigi-partners-in-time-usa/",
                "mario-partners",
                "exact",
            ),
            (
                "Mario and Luigi Bowsers Inside Story",
                "https://example.test/nintendo-ds/mario-luigi-bowsers-inside-story-eur/",
                "mario-bowsers",
                "exact",
            ),
            (
                "Kirby and the Amazing Mirror",
                "https://example.test/game-boy-advance/kirby-the-amazing-mirror/",
                "kirby-mirror",
                "exact",
            ),
            (
                "Kirby & the Amazing Mirror",
                "https://example.test/game-boy-advance/kirby-the-amazing-mirror/",
                "kirby-mirror",
                "exact",
            ),
            (
                "Pokemon Fire Red",
                "https://example.test/game-boy-advance/pokemon-firered-usa/",
                "pokemon-firered",
                "exact",
            ),
            (
                "Pokemon FireRed",
                "https://example.test/game-boy-advance/pokemon-fire-red-usa/",
                "pokemon-firered",
                "exact",
            ),
            (
                "Pokemon Fire Red Perfect",
                "https://example.test/game-boy-advance/pokemon-fire-red-perfect/",
                "pokemon-firered",
                "variant",
            ),
        ]

        with patch.object(core, "DATA_DIR", self.data):
            scanner = catalog.CatalogScanner(core, {
                "catalog_cache_ttl_hours": 24,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })
        for title, url, expected_id, expected_classification in cases:
            with self.subTest(title=title, url=url):
                full = catalog.classify_catalog_page(core, wishlist, title, url)
                candidates = scanner._candidate_wishlist_for_page(wishlist, title, url)
                narrowed = catalog.classify_catalog_page(core, candidates, title, url)
                self.assertEqual(full["classification"], expected_classification)
                self.assertEqual(full["game"]["id"], expected_id)
                self.assertEqual(narrowed["classification"], full["classification"])
                self.assertEqual(narrowed["game"]["id"], full["game"]["id"])

        wrong_platform = catalog.classify_catalog_page(
            core,
            wishlist,
            "Kirby and the Amazing Mirror",
            "https://example.test/nintendo-ds/kirby-the-amazing-mirror/",
        )
        self.assertEqual(wrong_platform["classification"], "platform_mismatch")

    def test_candidate_prefilter_reuses_wishlist_order_without_full_rescan(self):
        class GuardedWishlist(list):
            block_iteration = False

            def __iter__(self):
                if self.block_iteration:
                    raise AssertionError("candidate lookup must not rescan the full wishlist")
                return super().__iter__()

        wishlist = GuardedWishlist(self.wishlist)
        with patch.object(core, "DATA_DIR", self.data):
            scanner = catalog.CatalogScanner(core, {
                "catalog_cache_ttl_hours": 24,
                "catalog_max_requests_per_source": 20,
                "catalog_request_delay_ms": 0,
                "catalog_request_timeout_seconds": 5,
            })

        scanner._prepare_no_match_candidate_index(wishlist)
        wishlist.block_iteration = True
        candidates = scanner._candidate_wishlist_for_page(
            wishlist,
            "Pokemon Red",
            "https://example.test/roms/pokemon-red/",
        )
        self.assertEqual([item["id"] for item in candidates], ["pokemon-red-gba"])

