from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import ai_discovery
import nuge_tool as core


class FakeFetcher:
    def __init__(self, pages: dict[str, bytes]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    def fetch_bytes(self, url: str, limit: int, accept_html: bool = False) -> core.FetchResult:
        self.calls.append(url)
        if url not in self.pages:
            raise core.SafeNetworkError("fixture page not found")
        body = self.pages[url]
        if len(body) > limit:
            raise core.SafeNetworkError("fixture exceeds test limit")
        return core.FetchResult(
            status=200,
            final_url=url,
            headers={"content-type": "text/html; charset=utf-8"},
            data=body,
            size=len(body),
        )


class AIDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = {
            "id": "fixture-source",
            "label": "Fixture source",
            "url": "https://example.test/",
            "enabled": True,
            "authorized_by_user": True,
        }

    def make_agent(self, html: bytes, wishlist: list[dict] | None = None):
        fetcher = FakeFetcher({"https://example.test/": html})
        agent = ai_discovery.SourceAgent(
            core=core,
            source=self.source,
            wishlist=wishlist or [],
            allowed_roots={"example.test"},
            fetcher=fetcher,
            config={"ai_page_request_delay_ms": 0, "ai_page_text_chars": 16000},
            checkpoint_path=self.root / "report.json",
        )
        return agent, fetcher

    def test_page_parser_returns_more_than_25_or_100_links(self) -> None:
        markup = "<html><head><title>Catalog</title></head><body>" + "".join(
            f'<a href="/catalog/page-{i}">Catalog page {i}</a>' for i in range(350)
        ) + "</body></html>"
        agent, fetcher = self.make_agent(markup.encode("utf-8"))
        result = agent.inspect_page("https://example.test/", "test that page links are not truncated")
        self.assertTrue(result["ok"])
        self.assertEqual(result["link_count"], 350)
        self.assertEqual(len(result["links"]), 350)
        self.assertEqual(len(fetcher.calls), 1)

    def test_inspected_page_is_not_fetched_twice(self) -> None:
        agent, fetcher = self.make_agent(b"<html><body>Catalog</body></html>")
        first = agent.inspect_page("https://example.test/", "first visit")
        second = agent.inspect_page("https://example.test/", "repeat visit")
        self.assertEqual(first["status"], "inspected")
        self.assertEqual(second["status"], "already_inspected")
        self.assertEqual(len(fetcher.calls), 1)

    def test_unapproved_external_host_is_not_fetched(self) -> None:
        agent, fetcher = self.make_agent(b"<html><body>Catalog</body></html>")
        result = agent.inspect_page("https://external.test/page", "external host fixture")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "host_not_approved")
        self.assertEqual(fetcher.calls, [])

    def test_candidate_requires_explicitly_eligible_wishlist_entry_and_page_evidence(self) -> None:
        markup = (
            b"<html><head><title>Example Homebrew</title></head><body>"
            b"<h1>Example Homebrew</h1>"
            b'<a href="/files/example.gba">Download Example Homebrew</a>'
            b"</body></html>"
        )
        wishlist = [{
            "id": "example-homebrew-gba",
            "title": "Example Homebrew",
            "aliases": [],
            "platform": "GameBoyAdvance",
            "distribution_type": "homebrew",
        }]
        agent, _ = self.make_agent(markup, wishlist)
        page = agent.inspect_page("https://example.test/", "fixture")
        self.assertTrue(page["ok"])
        result = agent.record_wishlist_candidate(
            page_url="https://example.test/",
            file_url="https://example.test/files/example.gba",
            game_title="Example Homebrew",
            platform="GameBoyAdvance",
            confidence=95,
            evidence="The page title and download label identify the homebrew game.",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(len(agent.candidates), 1)

    def test_unspecified_commercial_like_entry_cannot_become_candidate(self) -> None:
        markup = (
            b"<html><body><h1>Commercial Example</h1>"
            b'<a href="/files/example.gba">Download Commercial Example</a></body></html>'
        )
        wishlist = [{
            "id": "commercial-example",
            "title": "Commercial Example",
            "aliases": [],
            "platform": "GameBoyAdvance",
            "distribution_type": "unspecified",
        }]
        agent, _ = self.make_agent(markup, wishlist)
        agent.inspect_page("https://example.test/", "fixture")
        result = agent.record_wishlist_candidate(
            page_url="https://example.test/",
            file_url="https://example.test/files/example.gba",
            game_title="Commercial Example",
            platform="GameBoyAdvance",
            confidence=99,
            evidence="The title appears in the listing.",
        )
        self.assertFalse(result["ok"])
        self.assertIn("not explicitly classified", result["reason"])
        self.assertEqual(len(agent.candidates), 0)

    def test_new_homebrew_lead_requires_rights_evidence_and_is_report_only(self) -> None:
        markup = (
            b"<html><head><title>Free Homebrew Project</title></head><body>"
            b"<h1>Free Homebrew Project</h1>"
            b"<p>This is a homebrew game released into the public domain.</p>"
            b"</body></html>"
        )
        agent, _ = self.make_agent(markup)
        agent.inspect_page("https://example.test/", "lead fixture")
        result = agent.record_homebrew_lead(
            page_url="https://example.test/",
            title="Free Homebrew Project",
            platform="GameBoyAdvance",
            evidence="The page explicitly calls this a homebrew game released into the public domain.",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "manual_rights_review")
        self.assertEqual(len(agent.candidates), 0)
        self.assertEqual(len(agent.homebrew_leads), 1)

    def test_homebrew_lead_without_rights_evidence_is_rejected(self) -> None:
        markup = b"<html><body><h1>Unknown Game</h1><p>Download this file.</p></body></html>"
        agent, _ = self.make_agent(markup)
        agent.inspect_page("https://example.test/", "negative fixture")
        result = agent.record_homebrew_lead(
            page_url="https://example.test/",
            title="Unknown Game",
            platform="",
            evidence="A game is listed here.",
        )
        self.assertFalse(result["ok"])
        self.assertEqual(len(agent.homebrew_leads), 0)

    def test_redirect_host_policy_is_enforced_before_request(self) -> None:
        class ParentFetcher:
            def __init__(self, timeout: int = 20) -> None:
                self.requested: list[str] = []

            def _request(self, url: str, headers: dict[str, str]):
                self.requested.append(url)
                return "response"

        original = core.SafeFetcher
        core.SafeFetcher = ParentFetcher
        try:
            fetcher = ai_discovery._approved_host_fetcher(core, {"example.test"}, 20)
            with self.assertRaises(core.SafeNetworkError):
                fetcher._request("https://not-approved.test/redirect-target", {})
            self.assertEqual(fetcher.requested, [])
            self.assertEqual(fetcher._request("https://example.test/page", {}), "response")
            self.assertEqual(fetcher.requested, ["https://example.test/page"])
        finally:
            core.SafeFetcher = original

    def test_function_tools_use_strict_complete_schemas(self) -> None:
        for tool in ai_discovery.agent_tools():
            self.assertTrue(tool["strict"])
            params = tool["parameters"]
            self.assertFalse(params["additionalProperties"])
            self.assertEqual(set(params["required"]), set(params["properties"]))

    def test_model_cost_estimate_uses_configured_rates(self) -> None:
        response = {"usage": {"input_tokens": 1000, "output_tokens": 200}}
        in_tokens, out_tokens, cost = ai_discovery._usage_cost(
            response,
            {"ai_input_usd_per_million": 2.0, "ai_output_usd_per_million": 10.0},
        )
        self.assertEqual((in_tokens, out_tokens), (1000, 200))
        self.assertAlmostEqual(cost, 0.004)


if __name__ == "__main__":
    unittest.main()
