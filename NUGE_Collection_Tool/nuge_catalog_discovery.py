#!/usr/bin/env python3
"""Catalog-first, metadata-only discovery for NUGE's free mode.

The default scanner looks for catalog metadata through public WordPress REST
indexes, robots/sitemaps, RSS/Atom feeds, and a small number of relevant HTML
index pages. It does not crawl every internal link and never collects or
downloads commercial game-file URLs.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

CACHE_SCHEMA = 1
INDEX_SCHEMA = 1
CATALOG_PATH_TERMS = {
    "game", "games", "rom", "roms", "catalog", "library", "nintendo",
    "pokemon", "playstation", "xbox", "gba", "gbc", "nds", "3ds",
    "snes", "nes", "n64", "wii", "switch", "psp",
}
LOW_VALUE_PATH_TERMS = {
    "about", "contact", "privacy", "terms", "login", "register", "logout",
    "account", "cart", "checkout", "admin", "feed", "comments", "search",
    "tag", "tags", "author", "archive", "archives", "page", "pages",
}
MAX_FEED_ITEMS = 1000
MAX_SITEMAP_URLS = 30000
MAX_HTML_LINKS = 1500


def _origin(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))


def _same_host_url(url: str, root_host: str, core: Any) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        return (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.hostname.casefold().rstrip(".") == root_host.casefold().rstrip(".")
            and not core.has_sensitive_query(url)
            and not parsed.username
            and not parsed.password
        )
    except (TypeError, ValueError):
        return False


def _is_direct_file_url(url: str, core: Any) -> bool:
    try:
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
        suffix = Path(path).suffix.casefold()
        return suffix in core.DOWNLOAD_EXTENSIONS or suffix in core.PATCH_EXTENSIONS
    except (TypeError, ValueError):
        return True


def _canonical_page_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((
        parsed.scheme.casefold(),
        parsed.netloc.casefold(),
        parsed.path or "/",
        parsed.query,
        "",
    ))


def _plain_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<[^>]*>", " ", value)
    text = html.unescape(text)
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split())[:1200]


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].casefold()


def _xml_text(element: ET.Element, names: set[str]) -> str:
    for child in element:
        if _local_name(child.tag) in names:
            value = " ".join("".join(child.itertext()).split())
            if value:
                return value
    return ""


def _parse_robots(result: Any) -> dict[str, Any]:
    body = (result.data or b"").decode("utf-8", errors="replace")
    values = []
    for line in body.splitlines():
        if line.strip().casefold().startswith("sitemap:"):
            value = line.split(":", 1)[1].strip()
            if value:
                values.append(value)
    return {"sitemaps": values[:100]}


def _parse_sitemap(result: Any, core: Any) -> dict[str, Any]:
    root = ET.fromstring(result.data or b"")
    kind = _local_name(root.tag)
    urls = []
    for element in root:
        if _local_name(element.tag) not in {"url", "sitemap"}:
            continue
        loc = _xml_text(element, {"loc"})
        if loc and not _is_direct_file_url(loc, core):
            urls.append(loc)
    return {"kind": kind, "urls": urls[:MAX_SITEMAP_URLS]}


def _parse_wordpress(result: Any, core: Any) -> dict[str, Any]:
    payload = json.loads((result.data or b"").decode("utf-8"))
    if not isinstance(payload, list):
        raise ValueError("WordPress REST response was not a list.")
    items = []
    for item in payload[:100]:
        if not isinstance(item, dict):
            continue
        title_obj = item.get("title", {})
        excerpt_obj = item.get("excerpt", {})
        title = _plain_text(title_obj.get("rendered", "") if isinstance(title_obj, dict) else title_obj)
        excerpt = _plain_text(excerpt_obj.get("rendered", "") if isinstance(excerpt_obj, dict) else excerpt_obj)
        link = str(item.get("link", "")).strip()
        slug = str(item.get("slug", "")).strip()
        if title and link and not _is_direct_file_url(link, core):
            items.append({"title": title[:240], "excerpt": excerpt[:500], "link": link, "slug": slug[:240]})
    try:
        total_pages = max(1, min(int(result.headers.get("x-wp-totalpages", "1")), 10000))
    except (TypeError, ValueError):
        total_pages = 1
    return {"items": items, "total_pages": total_pages}


def _parse_feed(result: Any, core: Any) -> dict[str, Any]:
    root = ET.fromstring(result.data or b"")
    items = []
    for element in root.iter():
        if _local_name(element.tag) not in {"item", "entry"}:
            continue
        title = _xml_text(element, {"title"})
        description = _plain_text(_xml_text(element, {"description", "summary", "content"}))
        link = ""
        for child in element:
            if _local_name(child.tag) == "link":
                link = (child.attrib.get("href") or (child.text or "")).strip()
                if link:
                    break
        if title and link and not _is_direct_file_url(link, core):
            items.append({"title": title[:240], "description": description[:500], "link": link})
        if len(items) >= MAX_FEED_ITEMS:
            break
    return {"items": items}


class CatalogHTMLParser(HTMLParser):
    """Lean bounded anchor parser for catalog pages; avoids per-link ancestor scans."""

    def __init__(self, core: Any) -> None:
        super().__init__(convert_charrefs=True)
        self.core = core
        self.links: list[dict[str, str]] = []
        self.page_title: list[str] = []
        self.in_title = False
        self.current_anchor: dict[str, str] | None = None

    @staticmethod
    def _append(target: dict[str, str], key: str, value: str, limit: int = 500) -> None:
        remaining = limit - len(target.get(key, ""))
        if remaining > 0:
            target[key] = target.get(key, "") + value[:remaining]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: (value or "") for key, value in attrs}
        if tag == "title":
            self.in_title = True
        if tag == "a" and self.current_anchor is None and len(self.links) < MAX_HTML_LINKS:
            href = (values.get("href") or values.get("data-href") or values.get("data-url") or "").strip()
            if href and not _is_direct_file_url(href, self.core):
                self.current_anchor = {
                    "href": href[:2000],
                    "text": "",
                    "title": values.get("title", "")[:300],
                }
        if tag == "img" and self.current_anchor is not None:
            alt = values.get("alt", "").strip()
            if alt:
                self._append(self.current_anchor, "text", alt + " ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self.in_title and len(self.page_title) < 64:
            self.page_title.append(data[:240])
        if self.current_anchor is not None:
            self._append(self.current_anchor, "text", data + " ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if tag == "a" and self.current_anchor is not None:
            self.current_anchor["text"] = " ".join(self.current_anchor["text"].split())
            self.links.append(self.current_anchor)
            self.current_anchor = None


def _parse_html_index(result: Any, core: Any) -> dict[str, Any]:
    parser = CatalogHTMLParser(core)
    parser.feed((result.data or b"").decode("utf-8", errors="replace"))
    return {
        "page_title": " ".join(parser.page_title).strip()[:240],
        "links": parser.links,
    }


class CatalogScanner:
    """Small adapter-driven indexer with durable metadata cache and checkpoints."""

    def __init__(self, core: Any, config: dict[str, Any]) -> None:
        self.core = core
        self.config = config
        self.cache_path = Path(core.DATA_DIR) / "catalog_cache.json"
        self.index_path = Path(core.DATA_DIR) / "catalog_index.json"
        self.cache_state = core.load_json(self.cache_path, {"schema": CACHE_SCHEMA, "entries": {}})
        if not isinstance(self.cache_state, dict) or not isinstance(self.cache_state.get("entries"), dict):
            self.cache_state = {"schema": CACHE_SCHEMA, "entries": {}}
        self.cache = self.cache_state["entries"]
        self.index_state = core.load_json(self.index_path, {"schema": INDEX_SCHEMA, "entries": []})
        if not isinstance(self.index_state, dict) or not isinstance(self.index_state.get("entries"), list):
            self.index_state = {"schema": INDEX_SCHEMA, "entries": []}
        self.index_entries: dict[str, dict[str, Any]] = {
            str(item.get("id")): item
            for item in self.index_state["entries"]
            if isinstance(item, dict) and item.get("id")
        }
        self.cache_ttl_seconds = self._setting("catalog_cache_ttl_hours", 24, 0, 720) * 3600
        self.max_wp_pages = self._setting("catalog_max_wp_pages", 5, 1, 20)
        self.max_sitemaps = self._setting("catalog_max_sitemap_files", 8, 1, 30)
        self.max_index_pages = self._setting("catalog_max_index_pages", 8, 0, 30)
        self.max_requests = self._setting("catalog_max_requests_per_source", 30, 1, 100)
        self.max_leads = self._setting("catalog_max_leads_per_source", 500, 1, 2000)
        self.delay_seconds = self._setting("catalog_request_delay_ms", 250, 0, 5000) / 1000
        self.timeout = self._setting("catalog_request_timeout_seconds", 10, 5, 45)
        self.fetcher = None

    def _make_fetcher(self, root_host: str) -> Any:
        parent = self.core.SafeFetcher
        core = self.core
        if hasattr(parent, "_request"):
            class ExactHostFetcher(parent):
                def _request(self, url: str, headers: dict[str, str]) -> Any:
                    if not _same_host_url(url, root_host, core):
                        raise core.SafeNetworkError(
                            "Request or redirect outside the exact configured source hostname was blocked."
                        )
                    return super()._request(url, headers)
            return ExactHostFetcher(self.timeout)
        # Test doubles can implement fetch_bytes only; final URLs are still validated.
        return parent(self.timeout)

    def _setting(self, name: str, default: int, minimum: int, maximum: int) -> int:
        try:
            value = int(self.config.get(name, default))
        except (TypeError, ValueError, OverflowError):
            value = default
        return max(minimum, min(value, maximum))

    def _save_cache(self) -> None:
        # Keep cache bounded. Only extracted metadata is stored; page HTML is never retained.
        if len(self.cache) > 4000:
            ordered = sorted(
                self.cache.items(),
                key=lambda pair: float(pair[1].get("fetched_at", 0)) if isinstance(pair[1], dict) else 0,
                reverse=True,
            )
            self.cache = dict(ordered[:4000])
            self.cache_state["entries"] = self.cache
        self.core.atomic_json(self.cache_path, {
            "schema": CACHE_SCHEMA,
            "updated_at": self.core.now_iso(),
            "entries": self.cache,
        })

    def _save_index(self) -> None:
        self.core.atomic_json(self.index_path, {
            "schema": INDEX_SCHEMA,
            "updated_at": self.core.now_iso(),
            "entries": list(self.index_entries.values()),
        })

    def _fetch_parsed(
        self,
        url: str,
        parser_name: str,
        parser: Callable[[Any], dict[str, Any]],
        summary: dict[str, Any],
        root_host: str,
    ) -> tuple[dict[str, Any] | None, str]:
        cache_entry = self.cache.get(url)
        now = time.time()
        if (
            self.cache_ttl_seconds > 0
            and isinstance(cache_entry, dict)
            and cache_entry.get("parser") == parser_name
            and now - float(cache_entry.get("fetched_at", 0)) <= self.cache_ttl_seconds
            and isinstance(cache_entry.get("payload"), dict)
        ):
            summary["cache_hits"] += 1
            return cache_entry["payload"], "cache"

        if summary["requests"] >= self.max_requests:
            summary["request_budget_reached"] = True
            return None, "budget"
        if summary["requests"] and self.delay_seconds:
            time.sleep(self.delay_seconds)
        summary["requests"] += 1
        try:
            result = self.fetcher.fetch_bytes(url, self.core.MAX_PAGE_BYTES, accept_html=True)
            if not _same_host_url(result.final_url, root_host, self.core):
                raise ValueError("The server redirected outside the exact configured source host.")
            payload = parser(result)
            if not isinstance(payload, dict):
                raise ValueError("Catalog adapter returned an invalid payload.")
            self.cache[url] = {
                "parser": parser_name,
                "fetched_at": now,
                "payload": payload,
            }
            self._save_cache()
            return payload, "network"
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            if len(summary["errors"]) < 12:
                summary["errors"].append(f"{self.core.safe_report_url(url)}: {detail}")
            return None, "error"

    def _match_record(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        title: str,
        page_url: str,
        context: str,
        adapter: str,
        summary: dict[str, Any],
    ) -> bool:
        if summary["matches"] >= self.max_leads:
            summary["lead_limit_reached"] = True
            return False
        if not title or not _same_host_url(page_url, summary["root_host"], self.core):
            return False
        page_url = _canonical_page_url(page_url)
        game, score, evidence = self.core.match_game(title, page_url, context, wishlist)
        if not game or score < 85:
            if "Ambiguous" in evidence:
                summary["ambiguous_records"] += 1
            return False
        key = self.core.wishlist_entry_key(game)
        record_id = hashlib.sha256(f"{source.get('id', '')}\0{key}".encode("utf-8")).hexdigest()[:20]
        existing = self.index_entries.get(record_id)
        now_iso = self.core.now_iso()
        record = dict(existing) if isinstance(existing, dict) else {
            "id": record_id,
            "source_id": source.get("id", ""),
            "source_label": source.get("label", summary["root_host"]),
            "game_id": str(game.get("id", "")),
            "wishlist_key": key,
            "game_title": game.get("title", ""),
            "platform_hint": game.get("platform", ""),
            "distribution_type": str(game.get("distribution_type", "unspecified")).casefold().strip(),
            "first_seen": now_iso,
            "page_urls": [],
            "adapters": [],
            "evidence": [],
            "status": "catalog_only",
        }
        if page_url not in record["page_urls"]:
            record["page_urls"].append(page_url)
        if adapter not in record["adapters"]:
            record["adapters"].append(adapter)
        item_evidence = f"{adapter}: {evidence}"
        if item_evidence not in record["evidence"]:
            record["evidence"].append(item_evidence)
        record["confidence"] = max(int(record.get("confidence", 0)), int(score))
        record["identity_status"] = "catalog_metadata_match_not_file_verification"
        record["last_seen"] = now_iso
        record["status"] = "catalog_only"
        self.index_entries[record_id] = record
        if key not in summary["matched_wishlist_keys"]:
            summary["matches"] += 1
        summary["matched_wishlist_keys"].add(key)
        self._save_index()
        return True

    def _wordpress(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        origin: str,
        summary: dict[str, Any],
    ) -> bool:
        endpoint = urllib.parse.urljoin(origin, "wp-json/wp/v2/posts")
        any_success = False
        for page in range(1, self.max_wp_pages + 1):
            query = urllib.parse.urlencode({
                "per_page": "100",
                "page": str(page),
                "_fields": "link,slug,title,excerpt",
            })
            url = endpoint + "?" + query
            payload, outcome = self._fetch_parsed(url, "wordpress_posts_v1", lambda result: _parse_wordpress(result, self.core), summary, summary["root_host"])
            if payload is None:
                if page == 1:
                    summary["wordpress_status"] = "unavailable"
                else:
                    # A later-page failure means the REST index may be incomplete;
                    # try sitemap/feed/HTML adapters rather than treating it as done.
                    summary["wordpress_pages_truncated"] = True
                break
            any_success = True
            summary["wordpress_status"] = "available"
            summary["wordpress_records_examined"] += len(payload.get("items", []))
            for item in payload.get("items", []):
                link = urllib.parse.urljoin(origin, str(item.get("link", "")))
                self._match_record(
                    source, wishlist, str(item.get("title", "")), link,
                    str(item.get("excerpt", "")), "wordpress_rest", summary,
                )
            total_pages = max(1, int(payload.get("total_pages", 1)))
            if page >= min(total_pages, self.max_wp_pages):
                if total_pages > self.max_wp_pages:
                    summary["wordpress_pages_truncated"] = True
                break
        return any_success

    def _sitemaps(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        origin: str,
        summary: dict[str, Any],
    ) -> bool:
        robots_url = urllib.parse.urljoin(origin, "robots.txt")
        robots, _ = self._fetch_parsed(robots_url, "robots_sitemaps_v1", _parse_robots, summary, summary["root_host"])
        sitemap_urls = []
        if robots:
            for raw in robots.get("sitemaps", []):
                absolute = urllib.parse.urljoin(robots_url, str(raw))
                if _same_host_url(absolute, summary["root_host"], self.core) and absolute not in sitemap_urls:
                    sitemap_urls.append(absolute)
        if not sitemap_urls:
            sitemap_urls.append(urllib.parse.urljoin(origin, "sitemap.xml"))

        page_urls: list[str] = []
        visited_maps: set[str] = set()
        map_queue = list(sitemap_urls[:self.max_sitemaps])
        while map_queue and len(visited_maps) < self.max_sitemaps:
            sitemap_url = map_queue.pop(0)
            sitemap_url = _canonical_page_url(sitemap_url)
            if sitemap_url in visited_maps:
                continue
            visited_maps.add(sitemap_url)
            payload, _ = self._fetch_parsed(sitemap_url, "sitemap_xml_v1", lambda result: _parse_sitemap(result, self.core), summary, summary["root_host"])
            if not payload:
                continue
            summary["sitemap_files_examined"] += 1
            urls = payload.get("urls", [])
            if payload.get("kind") == "sitemapindex":
                child_maps = []
                for raw in urls:
                    absolute = urllib.parse.urljoin(sitemap_url, str(raw))
                    if not _same_host_url(absolute, summary["root_host"], self.core):
                        summary["external_urls_skipped"] += 1
                        continue
                    child_maps.append(absolute)
                child_maps.sort(key=lambda item: (
                    0 if set(self.core.normalize_text(urllib.parse.urlsplit(item).path).split()) & {"post", "game", "rom", "product"} else 1,
                    item,
                ))
                for child in child_maps:
                    if child not in visited_maps and child not in map_queue:
                        map_queue.append(child)
            else:
                for raw in urls:
                    absolute = urllib.parse.urljoin(sitemap_url, str(raw))
                    if _same_host_url(absolute, summary["root_host"], self.core):
                        page_urls.append(_canonical_page_url(absolute))
                    else:
                        summary["external_urls_skipped"] += 1
            if summary["requests"] >= self.max_requests:
                summary["request_budget_reached"] = True
                break
        summary["sitemap_page_urls_seen"] += len(page_urls)
        matched = False
        for page_url in page_urls:
            path = urllib.parse.unquote(urllib.parse.urlsplit(page_url).path)
            suffix = Path(path).suffix.casefold()
            if suffix in self.core.DOWNLOAD_EXTENSIONS or suffix in self.core.PATCH_EXTENSIONS:
                continue
            game, score, evidence = self.core.match_game("", path, "", wishlist)
            if game and score >= 85:
                matched = self._match_record(
                    source, wishlist, path, page_url,
                    "URL slug extracted from a same-host sitemap.", "sitemap_slug", summary,
                ) or matched
            if summary["matches"] >= self.max_leads or summary["requests"] >= self.max_requests:
                break
        return matched

    def _feed(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        origin: str,
        summary: dict[str, Any],
    ) -> bool:
        matched = False
        for suffix in ("feed/", "rss.xml", "feed.xml"):
            url = urllib.parse.urljoin(origin, suffix)
            payload, _ = self._fetch_parsed(url, "rss_atom_v1", lambda result: _parse_feed(result, self.core), summary, summary["root_host"])
            if payload is None:
                continue
            summary["feed_status"] = "available"
            summary["feed_records_examined"] += len(payload.get("items", []))
            for item in payload.get("items", []):
                page_url = urllib.parse.urljoin(url, str(item.get("link", "")))
                matched = self._match_record(
                    source, wishlist, str(item.get("title", "")), page_url,
                    str(item.get("description", "")), "rss_atom", summary,
                ) or matched
            if payload.get("items"):
                break
            if summary["requests"] >= self.max_requests:
                summary["request_budget_reached"] = True
                break
        return matched

    def _html_indexes(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        root: str,
        summary: dict[str, Any],
    ) -> bool:
        root_payload, _ = self._fetch_parsed(root, "html_index_v1", lambda result: _parse_html_index(result, self.core), summary, summary["root_host"])
        if not root_payload:
            return False
        summary["html_index_pages_examined"] += 1
        candidates = []
        for link in root_payload.get("links", []):
            absolute = urllib.parse.urljoin(root, str(link.get("href", "")))
            if not _same_host_url(absolute, summary["root_host"], self.core):
                summary["external_urls_skipped"] += 1
                continue
            path = urllib.parse.urlsplit(absolute).path
            suffix = Path(urllib.parse.unquote(path)).suffix.casefold()
            if suffix in self.core.DOWNLOAD_EXTENSIONS or suffix in self.core.PATCH_EXTENSIONS:
                # The catalog index intentionally never stores direct game-file URLs.
                continue
            label = " ".join((str(link.get("text", "")), str(link.get("title", ""))))
            context = str(link.get("context", ""))
            game, score, evidence = self.core.match_game(label, path, context, wishlist)
            if game and score >= 85:
                self._match_record(source, wishlist, label or path, absolute, context, "html_listing", summary)
                continue
            path_tokens = set(self.core.normalize_text(urllib.parse.unquote(path)).split())
            label_tokens = set(self.core.normalize_text(label).split())
            if path_tokens & LOW_VALUE_PATH_TERMS:
                continue
            if path_tokens & CATALOG_PATH_TERMS or label_tokens & CATALOG_PATH_TERMS:
                priority = self._index_priority(absolute, label)
                candidates.append((priority, absolute))
        # Only fetch a small number of likely catalog/category indexes.
        unique = {}
        for priority, url in candidates:
            unique[url] = min(priority, unique.get(url, priority))
        pages = sorted(((priority, url) for url, priority in unique.items()), key=lambda item: (item[0], item[1]))
        matched = summary["matches"] > 0
        fetched = 0
        for _, page_url in pages:
            if fetched >= self.max_index_pages or summary["requests"] >= self.max_requests:
                break
            payload, _ = self._fetch_parsed(page_url, "html_index_v1", lambda result: _parse_html_index(result, self.core), summary, summary["root_host"])
            if not payload:
                continue
            fetched += 1
            summary["html_index_pages_examined"] += 1
            for link in payload.get("links", []):
                absolute = urllib.parse.urljoin(page_url, str(link.get("href", "")))
                if not _same_host_url(absolute, summary["root_host"], self.core):
                    summary["external_urls_skipped"] += 1
                    continue
                path = urllib.parse.urlsplit(absolute).path
                suffix = Path(urllib.parse.unquote(path)).suffix.casefold()
                if suffix in self.core.DOWNLOAD_EXTENSIONS or suffix in self.core.PATCH_EXTENSIONS:
                    continue
                label = " ".join((str(link.get("text", "")), str(link.get("title", ""))))
                context = str(link.get("context", ""))
                game, score, evidence = self.core.match_game(label, path, context, wishlist)
                if game and score >= 85:
                    matched = self._match_record(
                        source, wishlist, label or path, absolute, context,
                        "html_listing", summary,
                    ) or matched
            if summary["matches"] >= self.max_leads:
                summary["lead_limit_reached"] = True
                break
        return matched

    def _index_priority(self, url: str, label: str) -> int:
        parsed = urllib.parse.urlsplit(url)
        tokens = set(self.core.normalize_text(urllib.parse.unquote(parsed.path)).split())
        label_tokens = set(self.core.normalize_text(label).split())
        priority = 100 - min(24, max(0, len([p for p in parsed.path.split("/") if p]) - 1) * 4)
        priority -= 18 * len(tokens & (CATALOG_PATH_TERMS - {"nintendo", "pokemon"}))
        priority -= 10 * len(label_tokens & {"games", "roms", "catalog", "library"})
        priority += 25 * len(tokens & LOW_VALUE_PATH_TERMS)
        return priority

    def scan(self) -> tuple[int, list[dict[str, Any]]]:
        wishlist = self.core.load_wishlist()
        if not wishlist:
            print("Your wishlist is empty. Add titles to data/wishlist.json first.")
            return 0, []
        raw = self.core.load_json(self.core.SOURCES_PATH, {"sources": []})
        sources = [
            source for source in raw.get("sources", [])
            if isinstance(source, dict) and source.get("enabled", True)
        ]
        if not sources:
            print("No sources saved. Use menu option 1 to add a source.")
            return 0, []

        summaries = []
        scan_keys: set[str] = set()
        run_leads = []
        started = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        report_path = Path(self.core.REPORT_DIR) / f"catalog_discovery_{started}.json"
        for source in sources:
            source_url = str(source.get("url", "")).strip()
            parsed = urllib.parse.urlsplit(source_url)
            root_host = parsed.hostname or ""
            summary = {
                "source": self.core.safe_report_url(source_url),
                "source_label": source.get("label", root_host or "unknown source"),
                "status": "blocked",
                "reason": "",
                "root_host": root_host,
                "requests": 0,
                "cache_hits": 0,
                "wordpress_status": "not_checked",
                "wordpress_records_examined": 0,
                "wordpress_pages_truncated": False,
                "sitemap_files_examined": 0,
                "sitemap_page_urls_seen": 0,
                "feed_status": "not_checked",
                "feed_records_examined": 0,
                "html_index_pages_examined": 0,
                "external_urls_skipped": 0,
                "ambiguous_records": 0,
                "matches": 0,
                "matched_wishlist_keys": set(),
                "errors": [],
                "request_budget_reached": False,
                "lead_limit_reached": False,
                "adapters_used": [],
            }
            if not source.get("authorized_by_user"):
                summary["reason"] = "Source authorization was not confirmed."
                summary["matched_wishlist_keys"] = []
                summaries.append(summary)
                continue
            if parsed.scheme not in {"http", "https"} or not root_host:
                summary["reason"] = "Source URL must be an absolute HTTP(S) URL."
                summary["matched_wishlist_keys"] = []
                summaries.append(summary)
                continue

            root_host = root_host.casefold().rstrip(".")
            summary["root_host"] = root_host
            origin = _origin(source_url)
            self.fetcher = self._make_fetcher(root_host)
            try:
                wp_ok = self._wordpress(source, wishlist, origin, summary)
                if wp_ok:
                    summary["adapters_used"].append("wordpress_rest")
                # A complete WordPress post index with exact matches is already a
                # high-value catalog. Avoid spending requests rediscovering the
                # same entries through feeds, sitemaps, and HTML navigation.
                need_fallback_indexes = (
                    not wp_ok
                    or not summary["matches"]
                    or summary["wordpress_pages_truncated"]
                )
                if need_fallback_indexes:
                    sitemap_ok = self._sitemaps(source, wishlist, origin, summary)
                    if sitemap_ok or summary["sitemap_files_examined"]:
                        summary["adapters_used"].append("robots_sitemap")
                    feed_ok = self._feed(source, wishlist, origin, summary)
                    if feed_ok or summary["feed_status"] == "available":
                        summary["adapters_used"].append("rss_atom")
                    html_ok = self._html_indexes(source, wishlist, source_url, summary)
                    if html_ok or summary["html_index_pages_examined"]:
                        summary["adapters_used"].append("html_indexes")
                summary["status"] = "catalog_matches_found" if summary["matches"] else "no_catalog_matches"
                summary["diagnosis"] = (
                    "Exact wishlist-title metadata was found in public catalog indexes. "
                    "These are catalog page references, not verified files."
                    if summary["matches"] else
                    "No exact wishlist-title metadata was found through the supported public catalog indexes. "
                    "The site may require JavaScript, an unsupported custom API, or manual inspection."
                )
                if summary["request_budget_reached"]:
                    summary["diagnosis"] += " The per-source request budget was reached."
            except Exception as exc:
                summary["status"] = "partial_scan"
                summary["reason"] = f"{type(exc).__name__}: {exc}"
            keys = summary["matched_wishlist_keys"]
            scan_keys.update(keys)
            for item in self.index_entries.values():
                if item.get("source_id") == source.get("id") and item.get("wishlist_key") in keys:
                    run_leads.append(item)
            summary["matched_wishlist_keys"] = sorted(keys)
            del summary["root_host"]
            print(
                f"  {summary['source_label']}: {summary['status']} | "
                f"{summary['matches']} title matches | {summary['requests']} requests | "
                f"{summary['cache_hits']} cache hits",
                flush=True,
            )
            self._save_cache()
            self._save_index()
            summaries.append(summary)
            # Checkpoint the report after each completed source.
            self.core.atomic_json(report_path, {
                "mode": "catalog_metadata_only",
                "summaries": summaries,
                "catalog_matches_this_scan": len({item.get("id") for item in run_leads}),
                "wishlist_total": len(wishlist),
                "wishlist_matched": len(scan_keys),
                "wishlist_unmatched_this_scan": [
                    item.get("title", "Untitled")
                    for item in wishlist
                    if self.core.wishlist_entry_key(item) not in scan_keys
                ],
                "generated_at": self.core.now_iso(),
                "note": "Catalog page metadata only. No direct game-file URLs were collected or downloaded.",
            })

        self._save_cache()
        self._save_index()
        unmatched = [
            item.get("title", "Untitled")
            for item in wishlist
            if self.core.wishlist_entry_key(item) not in scan_keys
        ]
        print(
            f"\nCatalog discovery complete: {len(scan_keys)}/{len(wishlist)} wishlist titles "
            f"matched in this scan. {len(run_leads)} catalog references reported."
        )
        print(f"Saved catalog index: {self.index_path}")
        print(f"Catalog report: {report_path}")
        print("This scan does not fetch game files. Use local-folder import for files you already possess.")
        return 0, summaries


def scan_catalog_sources(core: Any, config: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Entry point used by the free launcher."""
    return CatalogScanner(core, config).scan()
