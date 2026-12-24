#!/usr/bin/env python3
"""Publisher-declared, user-reviewed distribution manifests for NUGE.

This module is deliberately separate from catalog discovery and its index.
It accepts only HTTPS JSON manifests whose entries explicitly declare
redistribution permission, a licence reference, a publisher/rightsholder,
and an expected SHA-256 + byte size. A human must review the rights and
explicitly authorize the manifest before it can be used.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

MANIFEST_SCHEMA_VERSION = 1
RIGHTS_CONFIRMATION = "I REVIEWED THE REDISTRIBUTION RIGHTS"
RIGHTS_CONFIRMATION_VERSION = 1
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_ENTRIES = 5000
MAX_CANDIDATES_PER_SOURCE = 1000
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class DistributionManifestError(ValueError):
    """A publisher manifest or rights declaration failed validation."""


def registry_path(core: Any) -> Path:
    return Path(core.DATA_DIR) / "distribution_sources.json"


def _valid_host(value: str) -> str:
    raw = str(value or "").strip().casefold().rstrip(".")
    if not raw or any(char in raw for char in "/\\@?#"):
        raise DistributionManifestError(f"Invalid hostname: {value!r}")
    try:
        address = ipaddress.ip_address(raw.strip("[]"))
    except ValueError:
        address = None
    if address is not None:
        if not address.is_global:
            raise DistributionManifestError("Private, reserved, or non-public asset hosts are not accepted.")
        return str(address)
    try:
        host = raw.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise DistributionManifestError("Hostname is not valid IDNA.") from exc
    if len(host) > 253 or "." not in host:
        raise DistributionManifestError("Enter a fully qualified hostname, not a URL or a local name.")
    labels = host.split(".")
    if any(not HOST_LABEL_RE.fullmatch(label) for label in labels):
        raise DistributionManifestError(f"Invalid hostname: {value!r}")
    return host


def _https_url(core: Any, value: str, label: str) -> tuple[str, str]:
    url = str(value or "").strip()
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError as exc:
        raise DistributionManifestError(f"{label} is malformed.") from exc
    if (
        parsed.scheme.casefold() != "https"
        or not host
        or parsed.username
        or parsed.password
        or parsed.fragment
        or port not in (None, 443)
        or core.has_sensitive_query(url)
    ):
        raise DistributionManifestError(
            f"{label} must be a public HTTPS URL without credentials, fragments, token queries, or nonstandard ports."
        )
    return url, _valid_host(host)


def normalize_asset_hosts(manifest_url: str, extra_hosts: str | list[str] | tuple[str, ...] | None) -> list[str]:
    _, manifest_host = _https_url(_CoreShim(), manifest_url, "Manifest URL")
    values: list[str] = []
    if isinstance(extra_hosts, str):
        values = [part.strip() for part in re.split(r"[,;\n]", extra_hosts) if part.strip()]
    elif isinstance(extra_hosts, (list, tuple)):
        values = [str(part).strip() for part in extra_hosts if str(part).strip()]
    hosts = {manifest_host}
    for value in values:
        hosts.add(_valid_host(value))
    return sorted(hosts)


class _CoreShim:
    """Small shim so host normalization can be reused without a core instance."""
    @staticmethod
    def has_sensitive_query(url: str) -> bool:
        query = urllib.parse.urlsplit(url).query
        sensitive = {"token", "access_token", "api_key", "apikey", "authorization",
                     "password", "passwd", "session", "signature", "sig", "auth"}
        return any(key.casefold() in sensitive
                   for key, _ in urllib.parse.parse_qsl(query, keep_blank_values=True))


def _load_sources(core: Any) -> list[dict[str, Any]]:
    raw = core.load_json(registry_path(core), {"schema_version": 1, "sources": []})
    if not isinstance(raw, dict) or raw.get("schema_version", 1) != 1 or not isinstance(raw.get("sources"), list):
        raise DistributionManifestError(
            "distribution_sources.json has an unsupported or malformed structure; it was not replaced."
        )
    return [row for row in raw["sources"] if isinstance(row, dict)]


def _save_sources(core: Any, sources: list[dict[str, Any]]) -> None:
    core.atomic_json(registry_path(core), {
        "schema_version": 1,
        "sources": sources,
        "updated_at": core.now_iso(),
    })


def _source_hosts(source: dict[str, Any]) -> set[str]:
    hosts: set[str] = set()
    manifest_url = str(source.get("manifest_url") or source.get("url") or "")
    try:
        parsed = urllib.parse.urlsplit(manifest_url)
        if parsed.scheme.casefold() == "https" and parsed.hostname:
            hosts.add(_valid_host(parsed.hostname))
    except (ValueError, DistributionManifestError):
        pass
    asset_hosts = source.get("asset_hosts", [])
    if isinstance(asset_hosts, list):
        for host in asset_hosts:
            try:
                hosts.add(_valid_host(str(host)))
            except DistributionManifestError:
                continue
    return hosts


def _https_fetcher(core: Any, hosts: set[str], timeout: int) -> Any:
    base = core.SafeFetcher

    class HTTPSOnlyFetcher(base):
        def _request(self, url: str, headers: dict[str, str], timeout_seconds: float | None = None):
            try:
                scheme = urllib.parse.urlsplit(url).scheme.casefold()
            except ValueError as exc:
                raise core.SafeNetworkError("Malformed HTTPS request URL.") from exc
            if scheme != "https":
                raise core.SafeNetworkError("Publisher-manifest downloads and redirects must remain HTTPS.")
            return super()._request(url, headers, timeout_seconds)

    return HTTPSOnlyFetcher(timeout=timeout, allowed_hosts=hosts)


def _parse_manifest_bytes(core: Any, raw: bytes) -> tuple[dict[str, Any], str]:
    if not raw or len(raw) > MAX_MANIFEST_BYTES:
        raise DistributionManifestError("Manifest is empty or exceeds the 2 MiB safety limit.")
    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise DistributionManifestError(
                    f"Publisher manifest contains a duplicate JSON key: {key!r}."
                )
            result[key] = value
        return result

    try:
        manifest = json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=reject_duplicate_keys,
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DistributionManifestError("Publisher manifest is not valid UTF-8 JSON.") from exc
    if not isinstance(manifest, dict):
        raise DistributionManifestError("Publisher manifest root must be a JSON object.")
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise DistributionManifestError(f"Unsupported manifest schema_version; expected {MANIFEST_SCHEMA_VERSION}.")
    publisher = str(manifest.get("publisher", "")).strip()
    entries = manifest.get("entries")
    if not publisher or len(publisher) > 200:
        raise DistributionManifestError("Manifest must identify a publisher (1–200 characters).")
    if not isinstance(entries, list) or len(entries) > MAX_MANIFEST_ENTRIES:
        raise DistributionManifestError(f"Manifest entries must be a list of at most {MAX_MANIFEST_ENTRIES} records.")
    return manifest, hashlib.sha256(raw).hexdigest()


def _fetch_manifest(core: Any, source: dict[str, Any], config: dict[str, Any]) -> tuple[dict[str, Any], str]:
    url, source_host = _https_url(core, str(source.get("manifest_url") or source.get("url") or ""), "Manifest URL")
    hosts = _source_hosts(source)
    if source_host not in hosts:
        raise DistributionManifestError("Manifest host is not in the saved allowlist.")
    fetcher = _https_fetcher(core, hosts, int(config.get("request_timeout_seconds", 20)))
    result = fetcher.fetch_bytes(url, MAX_MANIFEST_BYTES, accept_html=False)
    try:
        final = urllib.parse.urlsplit(result.final_url)
        final_host = _valid_host(final.hostname or "")
    except (ValueError, DistributionManifestError) as exc:
        raise DistributionManifestError("Manifest redirected to an invalid destination.") from exc
    if final.scheme.casefold() != "https" or not any(core._host_matches_root(final_host, item) for item in hosts):
        raise DistributionManifestError("Manifest redirect left the user-approved HTTPS host set.")
    content_type = str(result.headers.get("content-type", "")).split(";", 1)[0].casefold().strip()
    if content_type in {"text/html", "application/xhtml+xml", "application/xml", "text/xml"}:
        raise DistributionManifestError("Manifest URL returned a webpage/XML document, not JSON.")
    raw = result.data or b""
    if not raw.lstrip().startswith(b"{"):
        raise DistributionManifestError("Manifest response does not begin with a JSON object.")
    manifest, digest = _parse_manifest_bytes(core, raw)
    saved_publisher = str(source.get("publisher", "")).strip()
    if saved_publisher and core.normalize_text(saved_publisher) != core.normalize_text(str(manifest.get("publisher", ""))):
        raise DistributionManifestError("Publisher identity changed since this manifest was reviewed; re-add it after review.")
    reviewed_digest = str(source.get("reviewed_manifest_sha256", "")).casefold()
    if reviewed_digest and reviewed_digest != digest:
        raise DistributionManifestError(
            "Manifest contents changed after the rights review. Re-review the new manifest and remove/re-add this registration."
        )
    return manifest, digest


def _match_wishlist_game(core: Any, entry: dict[str, Any], wishlist: list[dict[str, Any]]) -> dict[str, Any] | None:
    title = core.normalize_text(str(entry.get("title", "")))
    if not title:
        return None
    matches = []
    for game in wishlist:
        names = [str(game.get("title", "")), *game.get("aliases", [])]
        if any(core.normalize_text(name) == title for name in names if name):
            matches.append(game)
    declared_platform = core.platform_group(str(entry.get("platform", "")))
    if declared_platform:
        matches = [
            game for game in matches
            if core.platform_group(str(game.get("platform", ""))) == declared_platform
        ]
    return matches[0] if len(matches) == 1 else None


def _positive_size(value: Any, maximum: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DistributionManifestError(
            f"{label} must be a JSON integer (not text or a rounded decimal)."
        )
    parsed = value
    if parsed <= 0 or parsed > maximum:
        raise DistributionManifestError(f"{label} is outside the configured size limit.")
    return parsed


def _validate_archive_member(core: Any, member: Any, title: str, platform: str) -> dict[str, Any]:
    if not isinstance(member, dict):
        raise DistributionManifestError("ZIP entries must declare one archive_member with filename, size_bytes, and sha256.")
    filename = str(member.get("filename", "")).strip()
    safe_name = core.safe_filename(filename)
    extension = Path(safe_name).suffix.casefold()
    if not filename or safe_name != filename or extension not in core.ROM_PLATFORM:
        raise DistributionManifestError("ZIP archive_member filename must be a safe supported ROM filename.")
    member_title = str(member.get("title") or title).strip()
    if core.normalize_text(member_title) != core.normalize_text(title):
        raise DistributionManifestError("ZIP archive_member title must match the manifest entry title.")
    member_platform = core.platform_group(str(member.get("platform") or platform))
    declared_platform = core.platform_group(platform)
    actual_platform = core.platform_group(core.ROM_PLATFORM.get(extension, ""))
    if not member_platform or not declared_platform or member_platform != declared_platform or actual_platform != declared_platform:
        raise DistributionManifestError("ZIP archive_member platform does not match its declared platform and file extension.")
    size = _positive_size(member.get("size_bytes"), 4 * 1024 * 1024 * 1024, "Archive-member size")
    digest = str(member.get("sha256", "")).strip().casefold()
    if not SHA256_RE.fullmatch(digest):
        raise DistributionManifestError("ZIP archive_member must include a valid SHA-256.")
    return {
        "filename": filename,
        "title": title,
        "platform": declared_platform,
        "size_bytes": size,
        "sha256": digest,
    }


def _entry_candidate(
    core: Any,
    source: dict[str, Any],
    manifest: dict[str, Any],
    manifest_digest: str,
    entry: Any,
    wishlist: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(entry, dict):
        return None, "Entry is not a JSON object."
    if entry.get("redistribution_allowed") is not True:
        return None, "Publisher entry does not explicitly declare redistribution_allowed: true."
    distribution_type = str(entry.get("distribution_type", "")).casefold().strip()
    if distribution_type not in core.AUTO_DISTRIBUTABLE_TYPES:
        return None, "Distribution type is not an approved homebrew/public-domain/authorized-fan-game category."
    rights_holder = str(entry.get("rights_holder", "")).strip()
    license_id = str(entry.get("license_id", "")).strip()
    try:
        license_url, _ = _https_url(core, str(entry.get("license_url", "")), "Licence URL")
    except DistributionManifestError as exc:
        return None, str(exc)
    if not rights_holder or len(rights_holder) > 200 or not license_id or len(license_id) > 120:
        return None, "Entry must identify its rights holder and licence ID."
    game = _match_wishlist_game(core, entry, wishlist)
    if game is None:
        return None, "Title/platform does not uniquely match a canonical wishlist entry."
    canonical_type = str(game.get("distribution_type", "unspecified")).casefold().strip()
    if canonical_type not in core.AUTO_DISTRIBUTABLE_TYPES or canonical_type != distribution_type:
        return None, "Canonical wishlist entry is not explicitly approved for this exact distribution type."
    platform = core.platform_group(str(entry.get("platform", "")))
    wishlist_platform = core.platform_group(str(game.get("platform", "")))
    if not platform or not wishlist_platform or platform != wishlist_platform:
        return None, "Manifest platform must exactly match the canonical wishlist platform."
    url, file_host = _https_url(core, str(entry.get("url", "")), "Game-file URL")
    allowed_hosts = _source_hosts(source)
    if not any(core._host_matches_root(file_host, allowed) for allowed in allowed_hosts):
        return None, "Game-file host is not covered by the saved manifest/asset-host allowlist."
    parsed = urllib.parse.urlsplit(url)
    extension = Path(urllib.parse.unquote(parsed.path)).suffix.casefold()
    if extension not in (set(core.ROM_PLATFORM) | set(core.ARCHIVE_EXTENSIONS)):
        return None, "Manifest file URL has an unsupported game/archive extension."
    filename = str(entry.get("filename", "")).strip()
    url_filename = Path(urllib.parse.unquote(parsed.path)).name
    if not filename or core.safe_filename(filename) != filename or filename.casefold() != url_filename.casefold():
        return None, "Manifest filename must exactly match the direct file URL basename."
    max_download = min(max(1, int(config.get("max_download_mb", 1024))), 4096) * 1024 * 1024
    size = _positive_size(entry.get("size_bytes"), max_download, "Download size")
    digest = str(entry.get("sha256", "")).strip().casefold()
    if not SHA256_RE.fullmatch(digest):
        return None, "Entry must include a valid SHA-256."
    archive_member = None
    if extension == ".zip":
        try:
            archive_member = _validate_archive_member(
                core, entry.get("archive_member"), str(game["title"]), platform,
            )
        except DistributionManifestError as exc:
            return None, str(exc)
    else:
        file_platform = core.platform_group(core.ROM_PLATFORM.get(extension, ""))
        if file_platform != platform:
            return None, "Game-file extension does not match the declared platform."
    entry_id = str(entry.get("id", "")).strip()[:120]
    identity = entry_id or f"{core.normalize_text(str(game['title']))}|{platform}|{digest}"
    candidate_id = hashlib.sha256(
        f"{source['id']}|{identity}|{url}|{digest}".encode("utf-8")
    ).hexdigest()[:20]
    candidate = {
        "id": candidate_id,
        "candidate_origin": "authorized_distribution_manifest",
        "source_id": str(source["id"]),
        "source_label": str(manifest.get("publisher", source.get("label", "Publisher"))),
        "source_url": str(source.get("manifest_url", source.get("url", ""))),
        "manifest_publisher": str(manifest.get("publisher", "")),
        "manifest_sha256": manifest_digest,
        "manifest_entry_id": entry_id,
        "game_id": str(game.get("id", "")),
        "wishlist_key": core.wishlist_entry_key(game),
        "game_title": str(game["title"]),
        "platform_hint": str(game.get("platform", "")),
        "distribution_type": distribution_type,
        "filename": filename,
        "extension": extension,
        "url": url,
        "confidence": 100,
        "evidence": "Exact canonical wishlist match plus user-reviewed publisher redistribution manifest, licence reference, declared size, and SHA-256.",
        "status": "discovered",
        "discovered_at": core.now_iso(),
        "redistribution_allowed": True,
        "rights_confirmation_version": RIGHTS_CONFIRMATION_VERSION,
        "rights_holder": rights_holder,
        "license_id": license_id,
        "license_url": license_url,
        "expected_size_bytes": size,
        "expected_sha256": digest,
    }
    if archive_member:
        candidate["archive_member"] = archive_member
    return candidate, ""


def load_sources(core: Any) -> list[dict[str, Any]]:
    return _load_sources(core)


def add_source(
    core: Any,
    manifest_url: str,
    label: str,
    asset_hosts: str | list[str] | tuple[str, ...] | None,
    confirmation: str,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if confirmation != RIGHTS_CONFIRMATION:
        raise DistributionManifestError(f"Rights review confirmation must exactly equal: {RIGHTS_CONFIRMATION}")
    url, manifest_host = _https_url(core, manifest_url, "Manifest URL")
    allowed_hosts = normalize_asset_hosts(url, asset_hosts)
    source_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    sources = _load_sources(core)
    if any(str(row.get("id")) == source_id or str(row.get("manifest_url", row.get("url", ""))).casefold() == url.casefold()
           for row in sources):
        raise DistributionManifestError("That publisher manifest is already registered.")
    source = {
        "id": source_id,
        "source_kind": "authorized_distribution_manifest",
        "manifest_url": url,
        "url": url,
        "label": str(label or "").strip()[:120] or manifest_host,
        "publisher": "",
        "asset_hosts": allowed_hosts,
        "authorized_by_user": True,
        "rights_review_confirmed": True,
        "rights_confirmation_version": RIGHTS_CONFIRMATION_VERSION,
        "rights_reviewed_at": core.now_iso(),
        "enabled": True,
    }
    manifest, _digest = _fetch_manifest(core, source, config or {})
    source["publisher"] = str(manifest["publisher"])
    source["reviewed_manifest_sha256"] = _digest
    sources.append(source)
    _save_sources(core, sources)
    return source


def scan_candidates(
    core: Any,
    wishlist: list[dict[str, Any]],
    config: dict[str, Any],
    sources: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = _load_sources(core) if sources is None else sources
    candidates: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for source in rows:
        if not source.get("enabled", True):
            continue
        if source.get("authorized_by_user") is not True or source.get("rights_review_confirmed") is not True:
            summaries.append({
                "source_id": str(source.get("id", "")),
                "source": source.get("label", source.get("manifest_url", "")),
                "status": "blocked",
                "reason": "User rights review is missing.",
            })
            continue
        try:
            manifest, manifest_digest = _fetch_manifest(core, source, config)
            fresh: list[dict[str, Any]] = []
            skipped: dict[str, int] = {}
            for entry in manifest.get("entries", []):
                candidate, reason = _entry_candidate(
                    core, source, manifest, manifest_digest, entry, wishlist, config,
                )
                if candidate:
                    fresh.append(candidate)
                else:
                    skipped[reason] = skipped.get(reason, 0) + 1
                if len(fresh) >= MAX_CANDIDATES_PER_SOURCE:
                    skipped["Per-source eligible-candidate limit reached."] = skipped.get(
                        "Per-source eligible-candidate limit reached.", 0
                    ) + 1
                    break
            candidates.extend(fresh)
            summaries.append({
                "source_id": str(source.get("id", "")),
                "source": str(source.get("label", source.get("manifest_url", ""))),
                "publisher": str(manifest.get("publisher", "")),
                "status": "candidates_found" if fresh else "no_eligible_entries",
                "entries_seen": len(manifest.get("entries", [])),
                "eligible_candidates": len(fresh),
                "skipped_reasons": skipped,
                "manifest_sha256": manifest_digest,
            })
        except Exception as exc:
            summaries.append({
                "source_id": str(source.get("id", "")),
                "source": str(source.get("label", source.get("manifest_url", ""))),
                "status": "scan_failed",
                "reason": f"{type(exc).__name__}: {exc}",
            })
    return candidates, summaries


def scan_and_update(
    core: Any,
    wishlist: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[int, list[dict[str, Any]]]:
    sources = _load_sources(core)
    if not sources:
        print("Authorized distribution manifests: none registered. Add a publisher manifest from menu option 13.")
        return 0, []
    fresh, summaries = scan_candidates(core, wishlist, config, sources)
    state = core.load_json(core.DISCOVERIES_PATH, {"candidates": []})
    old_candidates = state.get("candidates", []) if isinstance(state, dict) else []
    if not isinstance(old_candidates, list):
        raise DistributionManifestError("Discovery queue is malformed; it was not replaced.")
    fresh_by_id = {item["id"]: item for item in fresh}
    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    terminal_statuses = {"imported", "duplicate", "rejected", "quarantined"}
    summary_by_source = {str(row.get("source_id", "")): row for row in summaries}
    source_by_id = {str(row.get("id", "")): row for row in sources}
    for old in old_candidates:
        if not isinstance(old, dict):
            continue
        if old.get("candidate_origin") != "authorized_distribution_manifest":
            merged.append(old)
            continue
        old_id = str(old.get("id", ""))
        current = fresh_by_id.get(old_id)
        if current:
            if old.get("status") in terminal_statuses:
                current["status"] = old["status"]
                current["result"] = old.get("result", "")
                current["processed_at"] = old.get("processed_at", "")
            elif old.get("status") == "failed":
                current["status"] = "failed"
                current["result"] = old.get("result", "")
            merged.append(current)
            seen_ids.add(old_id)
        else:
            if old.get("status") in terminal_statuses:
                merged.append(old)
                continue
            source_id = str(old.get("source_id", ""))
            source_summary = summary_by_source.get(source_id, {})
            registered_source = source_by_id.get(source_id)
            if source_summary.get("status") == "scan_failed":
                old["status"] = "source_validation_failed"
                old["result"] = "The publisher manifest could not be revalidated. Download is blocked until a successful review/scan."
            elif registered_source is None or not registered_source.get("enabled", True) or source_summary.get("status") == "blocked":
                old["status"] = "source_disabled_or_removed"
                old["result"] = "Publisher source is disabled, removed, or no longer has a valid rights review."
            else:
                old["status"] = "source_withdrawn"
                old["result"] = "This entry is no longer present in the current, successfully fetched publisher manifest."
            merged.append(old)
    for candidate in fresh:
        if candidate["id"] not in seen_ids:
            merged.append(candidate)
    core.atomic_json(core.DISCOVERIES_PATH, {"candidates": merged, "updated_at": core.now_iso()})
    core.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = core.REPORT_DIR / f"authorized_distribution_{core.report_stamp()}.json"
    core.atomic_json(report_path, {
        "mode": "publisher_manifest_only",
        "candidate_count": len(fresh),
        "summaries": summaries,
        "generated_at": core.now_iso(),
        "catalog_index_modified": False,
    })
    total = len(fresh)
    print(f"Authorized distribution manifests: {total} eligible, explicitly licensed candidate(s).")
    for summary in summaries:
        print(
            f"  {summary.get('source')}: {summary.get('status')} | "
            f"{summary.get('eligible_candidates', 0)} eligible"
        )
        if summary.get("reason"):
            print("    " + str(summary["reason"]))
    print(f"Publisher-manifest report: {report_path}")
    print("Catalog index was not read or modified by this publisher-manifest scan.")
    return total, summaries


def refresh_queued_candidates(
    core: Any,
    candidates: list[dict[str, Any]],
    wishlist: list[dict[str, Any]],
    config: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not any(
        isinstance(item, dict) and item.get("candidate_origin") == "authorized_distribution_manifest"
        for item in candidates
    ):
        return candidates, []
    fresh, summaries = scan_candidates(core, wishlist, config)
    fresh_by_id = {item["id"]: item for item in fresh}
    terminal_statuses = {"imported", "duplicate", "rejected", "quarantined"}
    summary_by_source = {str(row.get("source_id", "")): row for row in summaries}
    source_by_id = {str(row.get("id", "")): row for row in _load_sources(core)}
    updated: list[dict[str, Any]] = []
    for old in candidates:
        if not isinstance(old, dict) or old.get("candidate_origin") != "authorized_distribution_manifest":
            updated.append(old)
            continue
        current = fresh_by_id.get(str(old.get("id", "")))
        if current is None:
            if old.get("status") in terminal_statuses:
                updated.append(old)
                continue
            source_id = str(old.get("source_id", ""))
            source_summary = summary_by_source.get(source_id, {})
            registered_source = source_by_id.get(source_id)
            if source_summary.get("status") == "scan_failed":
                old["status"] = "source_validation_failed"
                old["result"] = "Publisher manifest revalidation failed; download blocked rather than assuming the entry was withdrawn."
            elif registered_source is None or not registered_source.get("enabled", True) or source_summary.get("status") == "blocked":
                old["status"] = "source_disabled_or_removed"
                old["result"] = "Publisher source is disabled, removed, or no longer has a valid rights review."
            else:
                old["status"] = "source_withdrawn"
                old["result"] = "Not present in the current, successfully fetched publisher manifest; download blocked."
            updated.append(old)
            continue
        if old.get("status") in terminal_statuses:
            current["status"] = old["status"]
            current["result"] = old.get("result", "")
        elif old.get("status") == "failed":
            current["status"] = "failed"
            current["result"] = old.get("result", "")
        updated.append(current)
    return updated, summaries


def make_download_fetcher(core: Any, hosts: set[str], timeout: int) -> Any:
    return _https_fetcher(core, hosts, timeout)


def verify_download(core: Any, candidate: dict[str, Any], path: Path) -> str:
    if candidate.get("candidate_origin") != "authorized_distribution_manifest":
        return ""
    expected_size = candidate.get("expected_size_bytes")
    expected_digest = str(candidate.get("expected_sha256", "")).casefold()
    if isinstance(expected_size, bool) or not isinstance(expected_size, int) or expected_size <= 0:
        raise DistributionManifestError("Downloaded file has no valid publisher-declared byte size.")
    if not SHA256_RE.fullmatch(expected_digest):
        raise DistributionManifestError("Downloaded file has no valid publisher-declared SHA-256.")
    actual_size = path.stat().st_size
    actual_digest = core.sha256_file(path)
    if actual_size != expected_size:
        raise DistributionManifestError(
            f"Publisher size mismatch: received {actual_size} bytes; expected {expected_size}."
        )
    if actual_digest != expected_digest:
        raise DistributionManifestError("Publisher SHA-256 mismatch; the staged download was rejected.")
    return actual_digest


def verify_archive_members(core: Any, candidate: dict[str, Any], members: list[Any]) -> None:
    if candidate.get("candidate_origin") != "authorized_distribution_manifest":
        return
    expected = candidate.get("archive_member")
    if not isinstance(expected, dict) or len(members) != 1:
        raise DistributionManifestError(
            "Publisher-authorized ZIPs must contain exactly one declared ROM member; no members were imported."
        )
    member = members[0]
    if (
        Path(str(member.original_name).replace("\\", "/")).name.casefold()
        != str(expected.get("filename", "")).casefold()
    ):
        raise DistributionManifestError("ZIP member filename does not match the publisher manifest.")
    if member.path.stat().st_size != expected.get("size_bytes"):
        raise DistributionManifestError("Extracted ROM size does not match the publisher manifest.")
    if core.sha256_file(member.path) != expected.get("sha256"):
        raise DistributionManifestError("Extracted ROM SHA-256 does not match the publisher manifest.")


def manifest_import_metadata(candidate: dict[str, Any]) -> dict[str, Any]:
    if candidate.get("candidate_origin") != "authorized_distribution_manifest":
        return {}
    return {
        "distribution_authorization": "publisher_manifest_user_reviewed",
        "redistribution_allowed": True,
        "rights_holder": candidate.get("rights_holder", ""),
        "license_id": candidate.get("license_id", ""),
        "license_url": candidate.get("license_url", ""),
        "distribution_type": candidate.get("distribution_type", ""),
        "publisher": candidate.get("manifest_publisher", ""),
        "manifest_sha256": candidate.get("manifest_sha256", ""),
        "expected_sha256": candidate.get("expected_sha256", ""),
        "expected_size_bytes": candidate.get("expected_size_bytes", 0),
    }


def add_source_from_menu(core: Any, config: dict[str, Any]) -> None:
    url = input("Publisher JSON manifest URL (HTTPS): ").strip()
    if not url:
        print("No manifest URL entered.")
        return
    label = input("Short publisher/source label (optional): ").strip()
    hosts = input("Additional approved asset hostnames (comma-separated; optional): ").strip()
    print("\nOnly register a publisher manifest after reviewing the rights holder and licence for every listed file.")
    print("NUGE cannot independently determine whether a publisher's legal claim is genuine.")
    print(f'Type exactly "{RIGHTS_CONFIRMATION}" after completing that review.')
    confirmation = input("Rights review confirmation: ").strip()
    if confirmation != RIGHTS_CONFIRMATION:
        print("Manifest not saved; rights review was not confirmed.")
        return
    source = add_source(core, url, label, hosts, confirmation, config)
    print(f"Registered publisher manifest: {source['label']} ({source['publisher']})")
    print("Its entries will be considered only when they match a wishlist title explicitly marked as distributable.")


def manage_sources_from_menu(core: Any) -> None:
    sources = _load_sources(core)
    if not sources:
        print("No publisher manifests are registered.")
        return
    print("\nREVIEWED PUBLISHER MANIFESTS")
    for index, source in enumerate(sources, 1):
        status = "enabled" if source.get("enabled", True) else "disabled"
        print(
            f"  {index}. {source.get('label', source.get('manifest_url', 'Unknown'))} — "
            f"{status}; rights review confirmed {bool(source.get('rights_review_confirmed'))}"
        )
        print(f"     {source.get('manifest_url', '')}")
        print(f"     Asset hosts: {', '.join(source.get('asset_hosts', []))}")
    choice = input("Enter a manifest number to enable/disable/remove, or press Enter to return: ").strip()
    if not choice:
        return
    try:
        index = int(choice) - 1
        if not 0 <= index < len(sources):
            raise ValueError
    except ValueError:
        print("Invalid manifest number.")
        return
    selected = sources[index]
    action = input("[E]nable/[D]isable/[R]emove? ").strip().casefold()
    if action in {"e", "enable"}:
        selected["enabled"] = True
        _save_sources(core, sources)
        print("Publisher manifest enabled. It will be re-fetched and revalidated before download.")
    elif action in {"d", "disable"}:
        selected["enabled"] = False
        _save_sources(core, sources)
        print("Publisher manifest disabled. Existing files are untouched.")
    elif action in {"r", "remove"}:
        confirm = input("Remove this manifest registration? [y/N]: ").strip().casefold()
        if confirm == "y":
            removed = sources.pop(index)
            _save_sources(core, sources)
            print(f"Removed manifest registration: {removed.get('label', '')}. Existing library files are untouched.")
        else:
            print("No changes made.")
    else:
        print("Unknown action; no changes made.")
