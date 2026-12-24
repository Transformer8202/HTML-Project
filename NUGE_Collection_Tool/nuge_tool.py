#!/usr/bin/env python3
"""NUGE Collection Tool — a small, local-first ROM library utility.

Default catalog discovery records public metadata references only. Separate
legacy/authorized workflows may process eligible distributable content and
locally held images. The tool does not bypass access controls or treat a
filename/extension as proof of validity.
"""
from __future__ import annotations

import csv
import heapq
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import zipfile
import zlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any
import http.client

VERSION = "1.5.0"
APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data"
REPORT_DIR = APP_DIR / "reports"
STAGING_DIR = DATA_DIR / "staging"
CONFIG_PATH = APP_DIR / "config.json"
SOURCES_PATH = DATA_DIR / "sources.json"
WISHLIST_PATH = DATA_DIR / "wishlist.json"
DISCOVERIES_PATH = DATA_DIR / "discoveries.json"
DISTRIBUTION_SOURCES_PATH = DATA_DIR / "distribution_sources.json"
MANIFEST_NAME = "nuge-lite-manifest.json"
USER_AGENT = "NUGE-Collection-Tool/1.5.0 (+local library manager)"

ROM_PLATFORM: dict[str, str] = {
    ".gba": "GameBoyAdvance",
    ".gb": "GameBoy",
    ".gbc": "GameBoyColor",
    ".nes": "NES",
    ".fds": "FamicomDiskSystem",
    ".sfc": "SuperNintendo",
    ".smc": "SuperNintendo",
    ".n64": "Nintendo64",
    ".z64": "Nintendo64",
    ".v64": "Nintendo64",
    ".nds": "NintendoDS",
    ".dsi": "NintendoDS",
    ".3ds": "Nintendo3DS",
    ".cci": "Nintendo3DS",
    ".cxi": "Nintendo3DS",
    ".cia": "Nintendo3DS",
    ".iso": "DiscImage",
    ".gcm": "GameCube",
    ".wbfs": "Wii",
    ".rvz": "DiscImage",
    ".wia": "DiscImage",
    ".wud": "WiiU",
    ".wux": "WiiU",
    ".wua": "WiiU",
    ".rpx": "WiiU",
    ".nsp": "Switch",
    ".xci": "Switch",
    ".nro": "Switch",
    ".nso": "Switch",
    ".vb": "VirtualBoy",
    ".min": "PokemonMini",
}
ARCHIVE_EXTENSIONS = {".zip"}
DOWNLOAD_EXTENSIONS = set(ROM_PLATFORM) | ARCHIVE_EXTENSIONS
PATCH_EXTENSIONS = {".ips", ".bps", ".ups", ".xdelta", ".ppf"}
AUTO_DISTRIBUTABLE_TYPES = {"homebrew", "public_domain", "authorized_fan_game"}
MAX_PAGE_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_DOWNLOAD = 1024 * 1024 * 1024
DEFAULT_MAX_UNPACKED = 4 * 1024 * 1024 * 1024

# The 156-byte GBA boot logo. Offset 0x9C is allowed to vary in bits 2 and 7
# for the documented BIOS debug mode; all other logo bytes must match.
GBA_LOGO = bytes.fromhex(
    "24 FF AE 51 69 9A A2 21 3D 84 82 0A 84 E4 09 AD "
    "11 24 8B 98 C0 81 7F 21 A3 52 BE 19 93 09 CE 20 "
    "10 46 4A 4A F8 27 31 EC 58 C7 E8 33 82 E3 CE BF "
    "85 F4 DF 94 CE 4B 09 C1 94 56 8A C0 13 72 A7 FC "
    "9F 84 4D 73 A3 CA 9A 61 58 97 A3 27 FC 03 98 76 "
    "23 1D C7 61 03 04 AE 56 BF 38 84 00 40 A7 0E FD "
    "FF 52 FE 03 6F 95 30 F1 97 FB C0 85 60 D6 80 25 "
    "A9 63 BE 03 01 4E 38 E2 F9 A2 34 FF BB 3E 03 44 "
    "78 00 90 CB 88 11 3A 94 65 C0 7C 63 87 F0 3C AF "
    "D6 25 E4 8B 38 0A AC 72 21 D4 F8 07"
)
GB_LOGO = bytes.fromhex(
    "CE ED 66 66 CC 0D 00 0B 03 73 00 83 00 0C 00 0D "
    "00 08 11 1F 88 89 00 0E DC CC 6E E6 DD DD D9 99 "
    "BB BB 67 63 6E 0E EC CC DD DC 99 9F BB B9 33 3E"
)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


_REPORT_STAMP_LOCK = threading.Lock()
_LAST_REPORT_STAMP: datetime | None = None


def report_stamp() -> str:
    """Return a process-unique microsecond timestamp even on coarse Windows clocks."""
    global _LAST_REPORT_STAMP
    with _REPORT_STAMP_LOCK:
        current = datetime.now()
        if _LAST_REPORT_STAMP is not None and current <= _LAST_REPORT_STAMP:
            current = _LAST_REPORT_STAMP + timedelta(microseconds=1)
        _LAST_REPORT_STAMP = current
        return current.strftime("%Y%m%d_%H%M%S_%f")


def pretty_bytes(n: int) -> str:
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.2f} {unit}"
        value /= 1024
    return f"{n} B"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.casefold().replace("_", " ").replace("-", " ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def wishlist_entry_key(item: dict[str, Any]) -> str:
    """Return a stable identity that preserves same-title releases on different systems."""
    game_id = str(item.get("id", "")).strip().casefold()
    if game_id:
        return "id:" + game_id
    title = normalize_text(str(item.get("title", "")))
    platform = normalize_text(str(item.get("platform", "")))
    return f"title:{title}|platform:{platform}"


def wishlist_identity_keys(item: dict[str, Any]) -> set[str]:
    """Return both ID and title/platform identities for lossless old-to-new migration."""
    keys: set[str] = set()
    game_id = str(item.get("id", "")).strip().casefold()
    if game_id:
        keys.add("id:" + game_id)
    title = normalize_text(str(item.get("title", "")))
    platform = normalize_text(str(item.get("platform", "")))
    if title:
        keys.add(f"title:{title}|platform:{platform}")
    return keys


def safe_report_url(url: str) -> str:
    """Drop query strings and fragments from diagnostics to avoid leaking tokens."""
    parsed = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def safe_filename(name: str, fallback: str = "download") -> str:
    name = unicodedata.normalize("NFC", Path(name).name)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    name = re.sub(r"\s+", " ", name)
    if not name or name in {".", ".."}:
        name = fallback
    stem = Path(name).stem.rstrip(" .")
    if stem.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?:COM|LPT)[1-9]", stem.upper()):
        name = "_" + name
    return name[:180]


def platform_group(hint: str) -> str:
    value = normalize_text(hint)
    aliases = {
        "gba": "GameBoyAdvance", "game boy advance": "GameBoyAdvance", "gameboy advance": "GameBoyAdvance", "gameboyadvance": "GameBoyAdvance",
        "gb": "GameBoy", "game boy": "GameBoy", "gameboy": "GameBoy",
        "gbc": "GameBoyColor", "game boy color": "GameBoyColor", "gameboy color": "GameBoyColor", "gameboycolor": "GameBoyColor",
        "nes": "NES", "famicom": "NES", "nintendo entertainment system": "NES",
        "snes": "SuperNintendo", "super nintendo": "SuperNintendo", "super famicom": "SuperNintendo", "supernintendo": "SuperNintendo",
        "n64": "Nintendo64", "nintendo 64": "Nintendo64", "nintendo64": "Nintendo64",
        "nds": "NintendoDS", "nintendo ds": "NintendoDS", "nintendods": "NintendoDS", "ds": "NintendoDS",
        "3ds": "Nintendo3DS", "nintendo 3ds": "Nintendo3DS", "nintendo3ds": "Nintendo3DS",
        "gamecube": "GameCube", "game cube": "GameCube", "gc": "GameCube",
        "wii": "Wii", "wii u": "WiiU", "wiiu": "WiiU", "nintendoswitch": "NintendoSwitch", "switch": "NintendoSwitch", "nintendo switch": "NintendoSwitch",
        "virtual boy": "VirtualBoy", "virtualboy": "VirtualBoy", "fds": "FamicomDiskSystem", "famicom disk system": "FamicomDiskSystem", "pokemon mini": "PokemonMini", "pokemonmini": "PokemonMini",
        "playstation 4": "PlayStation4", "playstation4": "PlayStation4", "ps4": "PlayStation4",
    }
    return aliases.get(value, "")


def atomic_write(path: Path, data: bytes) -> None:
    """Use a unique same-directory temp file so concurrent writers cannot collide."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent),
    )
    tmp = Path(temporary_name)
    try:
        stream = os.fdopen(fd, "wb")
        fd = -1  # ownership transferred to the file object
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            backup = path.with_suffix(path.suffix + ".bak")
            try:
                shutil.copy2(path, backup)
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        tmp.unlink(missing_ok=True)


class DataFileCorruptionError(RuntimeError):
    """Raised when persisted JSON cannot be read safely without risking data loss."""


def _preserve_corrupt_json(path: Path, cause: BaseException) -> DataFileCorruptionError:
    path = Path(path)
    preserved = ""
    if path.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        corrupt_path = path.with_name(f"{path.name}.corrupt.{stamp}")
        sequence = 1
        while corrupt_path.exists():
            corrupt_path = path.with_name(f"{path.name}.corrupt.{stamp}.{sequence}")
            sequence += 1
        try:
            shutil.copy2(path, corrupt_path)
            preserved = f" A byte-for-byte copy was preserved at: {corrupt_path}."
        except OSError as copy_error:
            preserved = f" The original file was left untouched, but its safety copy failed: {copy_error}."
    return DataFileCorruptionError(
        f"Refusing to load or overwrite '{path}' because its JSON data is unreadable "
        f"({type(cause).__name__}: {cause}). Do not delete the original or its .bak file; "
        f"inspect and recover them manually.{preserved}"
    )


_ATOMIC_JSON_LOCK = threading.RLock()


def atomic_json(path: Path, value: Any) -> None:
    path = Path(path)
    # Serialize in-process writers so backup rotation and primary validation
    # cannot race. The application-level instance lock also excludes another
    # NUGE process from writing this installation's shared state.
    with _ATOMIC_JSON_LOCK:
        # Never rotate an unreadable primary over the last known-good backup.
        if path.exists():
            try:
                current_text = path.read_text(encoding="utf-8-sig")
            except FileNotFoundError:
                current_text = None
            except (OSError, UnicodeError) as exc:
                raise _preserve_corrupt_json(path, exc) from exc
            if current_text is not None:
                try:
                    json.loads(current_text)
                except json.JSONDecodeError as exc:
                    raise _preserve_corrupt_json(path, exc) from exc
        payload = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
        atomic_write(path, payload)


def load_json(path: Path, default: Any) -> Any:
    path = Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        # A backup is evidence for manual recovery, not permission to silently
        # replace the live file with an older snapshot. Fail closed and preserve
        # the exact bytes before any caller can perform a later save.
        raise _preserve_corrupt_json(path, exc) from exc


def default_config() -> dict[str, Any]:
    return {
        "library_dir": r"E:\ROM_Downloader\NUGE V2 Pilot",
        "max_pages_per_source": 25,
        "max_crawl_depth": 2,
        "request_timeout_seconds": 20,
        "request_delay_ms": 350,
        "max_download_mb": 1024,
        "max_unpacked_mb": 4096,
        "max_archive_ratio": 120,
        "max_patch_size_mb": 64,
        "max_patch_rom_mb": 256,
        "auto_import_structurally_valid": True,
        "ai_model": "gpt-6.2-sol",
        "ai_reasoning_effort": "high",
        "ai_budget_usd_per_source": 0.50,
        "ai_input_usd_per_million": 2.00,
        "ai_output_usd_per_million": 10.00,
        "ai_max_output_tokens": 2000,
        "ai_request_timeout_seconds": 90,
        "ai_page_request_delay_ms": 750,
        "ai_page_text_chars": 16000,
    }


def ensure_layout() -> dict[str, Any]:
    for directory in (DATA_DIR, REPORT_DIR, STAGING_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    config = load_json(CONFIG_PATH, None)
    if not isinstance(config, dict):
        config = default_config()
        atomic_json(CONFIG_PATH, config)
    else:
        changed = False
        for key, value in default_config().items():
            if key not in config:
                config[key] = value
                changed = True
        if changed:
            atomic_json(CONFIG_PATH, config)
    if not WISHLIST_PATH.exists():
        imported = try_import_legacy_wishlist()
        if imported:
            atomic_json(WISHLIST_PATH, imported)
        else:
            atomic_json(WISHLIST_PATH, {"games": []})

    # Reconcile the legacy canonical list exactly once. Re-running this merge
    # at every startup made intentional removals impossible because deleted
    # titles were silently restored from the external canonical copy.
    migration_key = "legacy_wishlist_reconciliation_completed"
    if not config.get(migration_key):
        restored = reconcile_legacy_wishlist()
        if restored:
            print(f"Restored {restored} previously omitted wishlist entries from the canonical JSON.")
        config[migration_key] = True
        config["legacy_wishlist_reconciliation_completed_at"] = now_iso()
        atomic_json(CONFIG_PATH, config)

    if not SOURCES_PATH.exists():
        atomic_json(SOURCES_PATH, {"sources": []})
    if not DISCOVERIES_PATH.exists():
        atomic_json(DISCOVERIES_PATH, {"candidates": []})
    return config


def _walk_wishlist_json(obj: Any) -> list[dict[str, Any]]:
    """Read common wishlist shapes without collapsing same-title multi-platform releases."""
    found: list[dict[str, Any]] = []
    explicit_title_keys = ("title", "game_name", "display_name", "rom_name")
    alias_keys = ("aliases", "alternate_names", "alt_names")
    platform_keys = ("platform", "system", "console")
    list_contexts = {"", "games", "wishlist", "titles", "entries", "items", "pokemon", "zelda", "mario", "metroid", "kirby", "nintendo"}

    def walk(node: Any, parent_key: str = "") -> None:
        if isinstance(node, dict):
            title = next((node.get(k) for k in explicit_title_keys if isinstance(node.get(k), str) and node.get(k).strip()), None)
            platform_value = next((node.get(k) for k in platform_keys if node.get(k) is not None), "")
            platform = platform_value if isinstance(platform_value, str) else ""
            if title is None and isinstance(node.get("name"), str) and node.get("name").strip():
                if platform or parent_key in list_contexts:
                    title = node["name"]
            if title is None and isinstance(node.get("game"), str) and node.get("game").strip():
                title = node["game"]
            if title:
                aliases: list[str] = []
                for key in alias_keys:
                    value = node.get(key)
                    if isinstance(value, list):
                        aliases.extend(str(x).strip() for x in value if isinstance(x, str) and x.strip())
                entry: dict[str, Any] = {
                    "title": title.strip(),
                    "aliases": sorted(set(aliases)),
                    "platform": platform,
                }
                for key in ("id", "category", "notes", "franchise", "distribution_type"):
                    value = node.get(key)
                    if isinstance(value, (str, int, float)) and str(value).strip():
                        entry[key] = str(value).strip()
                found.append(entry)
            for key, value in node.items():
                # Do not recursively mistake alias strings or metadata names for games.
                if str(key).casefold() in alias_keys or str(key).casefold() in {"platforms", "metadata", "description", "notes"}:
                    continue
                walk(value, str(key).casefold())
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, str) and parent_key in list_contexts:
                    if 2 <= len(item.strip()) <= 120:
                        found.append({"title": item.strip(), "aliases": [], "platform": ""})
                else:
                    walk(item, parent_key)

    walk(obj)
    unique: dict[str, dict[str, Any]] = {}
    for item in found:
        key = wishlist_entry_key(item)
        if key and key not in unique:
            unique[key] = item
    return list(unique.values())


def _legacy_wishlist_candidates() -> list[Path]:
    # Prefer the user's canonical file next to the tool; bundled copies are only fallback.
    return [APP_DIR.parent / "NUGE_Game_Wishlist.json", APP_DIR.parent.parent / "NUGE_Game_Wishlist.json", APP_DIR / "NUGE_Game_Wishlist.json"]


def try_import_legacy_wishlist() -> dict[str, Any] | None:
    for candidate in _legacy_wishlist_candidates():
        if candidate.is_file():
            try:
                source_obj = json.loads(candidate.read_text(encoding="utf-8-sig"))
                games = _walk_wishlist_json(source_obj)
                if games:
                    print(f"Imported {len(games)} wishlist entries from {candidate}")
                    return {"games": games, "imported_from": str(candidate), "imported_at": now_iso(), "source_count": len(source_obj.get("games", [])) if isinstance(source_obj, dict) and isinstance(source_obj.get("games"), list) else len(games)}
            except Exception as exc:
                print(f"Could not import legacy wishlist ({candidate.name}): {exc}")
    return None


def reconcile_legacy_wishlist() -> int:
    """Non-destructively restore omitted entries from the canonical legacy JSON."""
    current = load_json(WISHLIST_PATH, {"games": []})
    if not isinstance(current, dict) or not isinstance(current.get("games"), list):
        return 0
    current_games = current["games"]
    known: set[str] = set()
    for item in current_games:
        if isinstance(item, dict) and item.get("title"):
            known.update(wishlist_identity_keys(item))
    restored = 0
    for candidate in _legacy_wishlist_candidates():
        if not candidate.is_file():
            continue
        try:
            source_obj = json.loads(candidate.read_text(encoding="utf-8-sig"))
            incoming = _walk_wishlist_json(source_obj)
        except Exception:
            continue
        if not incoming:
            continue
        for game in incoming:
            keys = wishlist_identity_keys(game)
            if not (keys & known):
                current_games.append(game)
                known.update(keys)
                restored += 1
        if restored:
            current["reconciled_from"] = str(candidate)
            current["reconciled_at"] = now_iso()
            current["canonical_source_count"] = len(source_obj.get("games", [])) if isinstance(source_obj, dict) and isinstance(source_obj.get("games"), list) else len(incoming)
            atomic_json(WISHLIST_PATH, current)
        break
    return restored


def load_wishlist() -> list[dict[str, Any]]:
    raw = load_json(WISHLIST_PATH, {"games": []})
    games = raw.get("games", []) if isinstance(raw, dict) else raw
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in games if isinstance(games, list) else []:
        if isinstance(item, str):
            item = {"title": item, "aliases": []}
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            continue
        title = item["title"].strip()
        if not title:
            continue
        entry = {
            "id": str(item.get("id", "")),
            "title": title,
            "aliases": [a for a in item.get("aliases", []) if isinstance(a, str)] if isinstance(item.get("aliases"), list) else [],
            "platform": str(item.get("platform", "")),
            "category": str(item.get("category", "")),
            "distribution_type": str(item.get("distribution_type", "unspecified")),
            "notes": str(item.get("notes", "")),
        }
        key = wishlist_entry_key(entry)
        if key not in seen:
            normalized.append(entry)
            seen.add(key)
    return normalized


def add_source(url: str, label: str, authorized: bool) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Enter a complete http:// or https:// URL.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing embedded usernames or passwords are not accepted.")
    if has_sensitive_query(url):
        raise ValueError("URLs containing authentication/token query parameters are not stored. Use a public direct link instead.")
    url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))
    data = load_json(SOURCES_PATH, {"sources": []})
    sources = data.get("sources", [])
    key = url.rstrip("/").casefold()
    if any(s.get("url", "").rstrip("/").casefold() == key for s in sources if isinstance(s, dict)):
        raise ValueError("That source URL is already saved.")
    source = {
        "id": hashlib.sha256(url.encode("utf-8")).hexdigest()[:12],
        "url": url,
        "label": label.strip() or parsed.hostname,
        "authorized_by_user": bool(authorized),
        "added_at": now_iso(),
        "enabled": True,
    }
    sources.append(source)
    atomic_json(SOURCES_PATH, {"sources": sources})
    return source


# ------------------------------ Safe HTTP ----------------------------------

class SafeNetworkError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def _declared_content_length(headers: dict[str, str], limit: int, label: str) -> int | None:
    raw_length = headers.get("content-length")
    if raw_length is None:
        return None
    try:
        expected = int(raw_length)
    except (TypeError, ValueError, OverflowError) as exc:
        raise SafeNetworkError("Server returned an invalid Content-Length header.") from exc
    if expected < 0:
        raise SafeNetworkError("Server returned a negative Content-Length header.")
    if expected > limit:
        raise SafeNetworkError(f"{label} exceeds the configured limit ({pretty_bytes(limit)}).")
    return expected


SENSITIVE_QUERY_KEYS = {"token", "access_token", "api_key", "apikey", "authorization", "password", "passwd", "session", "signature", "sig", "auth"}


def has_sensitive_query(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return any(key.casefold() in SENSITIVE_QUERY_KEYS for key, _ in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))


def _host_matches_root(host: str, root_host: str) -> bool:
    host = str(host or "").casefold().rstrip(".").strip("[]")
    root = str(root_host or "").casefold().rstrip(".").strip("[]")
    return bool(host and root and (host == root or host.endswith("." + root)))


def _is_public_unicast_address(address: Any) -> bool:
    """Reject special-purpose and multicast IPs even when ipaddress marks them global."""
    return bool(
        address.is_global
        and not address.is_multicast
        and not address.is_unspecified
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_private
        and not address.is_reserved
    )


def resolve_public_ips(host: str, port: int) -> list[str]:
    host = host.rstrip(".")
    # Block numeric encodings which some stacks interpret as alternate IPv4 forms.
    if re.fullmatch(r"[0-9.]+", host) or re.fullmatch(r"0[xX][0-9a-fA-F]+", host):
        try:
            literal = ipaddress.ip_address(host)
            if not _is_public_unicast_address(literal):
                raise SafeNetworkError("Private, reserved, or non-unicast IP addresses are blocked.")
            return [str(literal)]
        except ValueError:
            raise SafeNetworkError("Obfuscated or invalid numeric hostnames are blocked.")
    try:
        literal = ipaddress.ip_address(host)
        if isinstance(literal, ipaddress.IPv6Address) and literal.ipv4_mapped:
            literal = literal.ipv4_mapped
        if not _is_public_unicast_address(literal):
            raise SafeNetworkError("Private, reserved, or non-unicast IP addresses are blocked.")
        return [str(literal)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SafeNetworkError(f"DNS resolution failed for {host}: {exc}") from exc
    ips: list[str] = []
    for info in infos:
        raw_ip = info[4][0]
        ip = ipaddress.ip_address(raw_ip)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not _is_public_unicast_address(ip):
            raise SafeNetworkError(f"Host {host} resolves to a non-public or non-unicast address; request blocked.")
        if str(ip) not in ips:
            ips.append(str(ip))
    if not ips:
        raise SafeNetworkError(f"No usable public address found for {host}.")
    return ips


class PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, pinned_ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self.pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self.pinned_ip, self.port), self.timeout)


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, pinned_ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self.pinned_ip = pinned_ip

    def connect(self) -> None:
        raw = socket.create_connection((self.pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


@dataclass
class FetchResult:
    status: int
    final_url: str
    headers: dict[str, str]
    data: bytes | None = None
    path: str | None = None
    size: int = 0


class SafeFetcher:
    """Minimal HTTP(S) client that pins each DNS lookup to the socket address.

    Only public IPs and standard HTTP(S) ports are permitted. Redirects are
    followed manually so every hop is revalidated. No cookies or auth are used.
    """
    def __init__(
        self,
        timeout: int = 20,
        max_redirects: int = 8,
        allow_nonstandard_ports: bool = False,
        allowed_hosts: set[str] | None = None,
    ):
        self.timeout = max(5, min(int(timeout), 90))
        self.max_redirects = max(0, min(int(max_redirects), 12))
        self.allow_nonstandard_ports = bool(allow_nonstandard_ports)
        self.set_allowed_hosts(allowed_hosts)

    def set_allowed_hosts(self, allowed_hosts: set[str] | None) -> None:
        self.allowed_hosts = {
            str(host).casefold().rstrip(".").strip("[]")
            for host in (allowed_hosts or set()) if str(host).strip()
        }

    def _request(
        self,
        url: str,
        headers: dict[str, str],
        timeout: float | None = None,
    ) -> tuple[http.client.HTTPResponse, http.client.HTTPConnection]:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise SafeNetworkError("Only absolute HTTP(S) URLs are supported.")
        if parsed.username or parsed.password:
            raise SafeNetworkError("Embedded credentials are not accepted.")
        if has_sensitive_query(url):
            raise SafeNetworkError("URLs containing authentication/token query parameters are not supported; use a public direct link instead.")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if not self.allow_nonstandard_ports and (port not in {80, 443} or (parsed.scheme == "https" and port != 443) or (parsed.scheme == "http" and port != 80)):
            raise SafeNetworkError("Non-standard destination ports are blocked.")
        request_host = parsed.hostname or ""
        if self.allowed_hosts and not any(
            _host_matches_root(request_host, approved) for approved in self.allowed_hosts
        ):
            raise SafeNetworkError(
                "Destination host or redirect is not covered by a currently authorized source."
            )
        host = request_host.encode("idna").decode("ascii")
        ips = resolve_public_ips(host, port)
        ip = ips[0]
        conn: http.client.HTTPConnection
        request_timeout = self.timeout if timeout is None else max(0.1, min(self.timeout, float(timeout)))
        if parsed.scheme == "https":
            conn = PinnedHTTPSConnection(host, port, ip, request_timeout)
        else:
            conn = PinnedHTTPConnection(host, port, ip, request_timeout)
        path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        request_headers = {"User-Agent": USER_AGENT, "Accept": "*/*", "Connection": "close", **headers}
        # Host is explicitly set to the DNS name; TCP is pinned to the resolved IP.
        try:
            ip_obj = ipaddress.ip_address(host)
            host_header = f"[{host}]" if isinstance(ip_obj, ipaddress.IPv6Address) else host
        except ValueError:
            host_header = host
        request_headers["Host"] = host_header
        try:
            conn.request("GET", path, headers=request_headers)
            return conn.getresponse(), conn
        except Exception:
            # A timeout or failed handshake can happen before the caller gets
            # the connection object. Close it here before preserving the error.
            try:
                conn.close()
            except OSError:
                pass
            raise

    @staticmethod
    def _set_deadline_timeout(conn: http.client.HTTPConnection, deadline: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            try:
                conn.close()
            finally:
                raise SafeNetworkError("HTTP request exceeded its total time deadline.")
        if conn.sock is not None:
            conn.sock.settimeout(remaining)

    def fetch_bytes(self, url: str, limit: int = MAX_PAGE_BYTES, accept_html: bool = False) -> FetchResult:
        current = url
        visited: set[str] = set()
        deadline = time.monotonic() + self.timeout
        for hop in range(self.max_redirects + 1):
            if current in visited:
                raise SafeNetworkError("Redirect loop detected.")
            visited.add(current)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SafeNetworkError("HTTP request exceeded its total time deadline.")
            response, conn = self._request(current, {}, timeout=remaining)
            self._set_deadline_timeout(conn, deadline)
            headers = {k.casefold(): v for k, v in response.getheaders()}
            if response.status in {301, 302, 303, 307, 308}:
                location = headers.get("location")
                conn.close()
                if not location:
                    raise SafeNetworkError("Redirect response did not include a Location header.")
                if hop >= self.max_redirects:
                    raise SafeNetworkError("Redirect limit exceeded.")
                current = urllib.parse.urljoin(current, location)
                continue
            if response.status != 200:
                detail = response.reason or "HTTP error"
                conn.close()
                raise SafeNetworkError(
                    f"Server returned HTTP {response.status} ({detail}).",
                    status_code=response.status,
                    retry_after=headers.get("retry-after"),
                )
            content_type = headers.get("content-type", "").split(";", 1)[0].strip().casefold()
            if not accept_html and content_type in {"text/html", "application/xhtml+xml", "application/json", "application/xml", "text/xml"}:
                conn.close()
                raise SafeNetworkError(f"Server returned a webpage/data response ({content_type}), not a game file.")
            try:
                expected_length = _declared_content_length(headers, limit, "Response")
            except SafeNetworkError:
                conn.close()
                raise
            chunks: list[bytes] = []
            total = 0
            try:
                while True:
                    self._set_deadline_timeout(conn, deadline)
                    chunk = response.read1(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limit:
                        raise SafeNetworkError(f"Response exceeded the configured limit ({pretty_bytes(limit)}).")
                    chunks.append(chunk)
            except http.client.IncompleteRead as exc:
                raise SafeNetworkError(
                    "HTTP response ended before its framed body was complete."
                ) from exc
            except (TimeoutError, socket.timeout) as exc:
                raise SafeNetworkError("HTTP response exceeded its total time deadline.") from exc
            finally:
                conn.close()
            if expected_length is not None and total != expected_length:
                raise SafeNetworkError(
                    f"Incomplete response: expected {expected_length} bytes but received {total}."
                )
            body = b"".join(chunks)
            if not accept_html and looks_like_web_response(body[:2048]):
                raise SafeNetworkError("Downloaded content begins like HTML/XML/JSON; it is not accepted as a game file.")
            return FetchResult(response.status, current, headers, data=body, size=len(body))
        raise SafeNetworkError("Redirect limit exceeded.")

    def fetch_to_path(self, url: str, destination: Path, limit: int) -> FetchResult:
        current = url
        visited: set[str] = set()
        deadline = time.monotonic() + self.timeout
        for hop in range(self.max_redirects + 1):
            if current in visited:
                raise SafeNetworkError("Redirect loop detected.")
            visited.add(current)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SafeNetworkError("HTTP request exceeded its total time deadline.")
            response, conn = self._request(current, {}, timeout=remaining)
            self._set_deadline_timeout(conn, deadline)
            headers = {k.casefold(): v for k, v in response.getheaders()}
            if response.status in {301, 302, 303, 307, 308}:
                location = headers.get("location")
                conn.close()
                if not location:
                    raise SafeNetworkError("Redirect response did not include a Location header.")
                if hop >= self.max_redirects:
                    raise SafeNetworkError("Redirect limit exceeded.")
                current = urllib.parse.urljoin(current, location)
                continue
            if response.status != 200:
                detail = response.reason or "HTTP error"
                conn.close()
                raise SafeNetworkError(
                    f"Server returned HTTP {response.status} ({detail}).",
                    status_code=response.status,
                    retry_after=headers.get("retry-after"),
                )
            content_type = headers.get("content-type", "").split(";", 1)[0].strip().casefold()
            if content_type in {"text/html", "application/xhtml+xml", "application/json", "application/xml", "text/xml"}:
                conn.close()
                raise SafeNetworkError(f"Server returned a webpage/data response ({content_type}), not a game file.")
            try:
                expected_length = _declared_content_length(headers, limit, "File")
            except SafeNetworkError:
                conn.close()
                raise
            destination.parent.mkdir(parents=True, exist_ok=True)
            total = 0
            first = bytearray()
            try:
                with destination.open("wb") as out:
                    while True:
                        self._set_deadline_timeout(conn, deadline)
                        chunk = response.read1(256 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > limit:
                            raise SafeNetworkError(f"File exceeded configured maximum ({pretty_bytes(limit)}).")
                        if len(first) < 2048:
                            first.extend(chunk[:2048 - len(first)])
                        out.write(chunk)
                    if expected_length is not None and total != expected_length:
                        raise SafeNetworkError(
                            f"Incomplete download: expected {expected_length} bytes but received {total}."
                        )
                    out.flush()
                    os.fsync(out.fileno())
            except http.client.IncompleteRead as exc:
                destination.unlink(missing_ok=True)
                raise SafeNetworkError(
                    "HTTP download ended before its framed body was complete."
                ) from exc
            except (TimeoutError, socket.timeout) as exc:
                destination.unlink(missing_ok=True)
                raise SafeNetworkError("HTTP download exceeded its total time deadline.") from exc
            except Exception:
                try:
                    destination.unlink(missing_ok=True)
                finally:
                    conn.close()
                raise
            finally:
                conn.close()
            if looks_like_web_response(bytes(first)):
                destination.unlink(missing_ok=True)
                raise SafeNetworkError("Downloaded content begins like HTML/XML/JSON; it is not accepted as a game file.")
            return FetchResult(response.status, current, headers, path=str(destination), size=total)
        raise SafeNetworkError("Redirect limit exceeded.")


def looks_like_web_response(data: bytes) -> bool:
    sample = data.lstrip(b"\xef\xbb\xbf\x00\t\r\n ").lower()
    return sample.startswith((b"<!doctype html", b"<html", b"<?xml", b"{\"error", b"{\"message", b"[{", b"access denied", b"cloudflare"))


# --------------------------- Discovery / matching ---------------------------

class LinkParser(HTMLParser):
    CONTAINERS = {"article", "li", "section", "div", "td", "tr", "main"}
    MAX_CONTAINER_TEXT = 1600
    MAX_ANCHOR_TEXT = 2000

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[dict[str, Any]] = []
        self.current_anchor: dict[str, Any] | None = None
        self.links: list[dict[str, str]] = []
        self.page_title: list[str] = []
        self.in_title = False

    @staticmethod
    def _append_bounded(target: dict[str, Any], key: str, value: str, limit: int) -> None:
        current = target.get(key, "")
        remaining = limit - len(current)
        if remaining > 0:
            target[key] = current + value[:remaining]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: (v or "") for k, v in attrs}
        if tag in self.CONTAINERS:
            class_value = values.get("class", "")
            class_tokens = set(normalize_text(class_value).split())
            wrapper_tokens = {"grid", "list", "container", "wrapper", "layout", "row", "column", "columns"}
            card_tokens = {"card", "game", "item", "entry", "product", "result", "listing", "rom"}
            is_card = bool(class_tokens & card_tokens) and not bool(class_tokens & wrapper_tokens)
            self.stack.append({"tag": tag, "text": "", "is_card": is_card})
        if tag == "title":
            self.in_title = True
        if tag == "a":
            href = values.get("href", "") or values.get("data-href", "") or values.get("data-url", "")
            self.current_anchor = {"href": href, "title": values.get("title", ""), "text": "", "element": "a"}
        elif tag in {"button", "div", "span"} and (values.get("data-href") or values.get("data-url")):
            role = values.get("role", "").casefold()
            classes = values.get("class", "").casefold()
            if role in {"link", "button"} or "download" in classes:
                self.current_anchor = {"href": values.get("data-href", "") or values.get("data-url", ""), "title": values.get("title", ""), "text": values.get("aria-label", ""), "element": tag}
        if tag == "img":
            alt = values.get("alt", "").strip()
            if alt:
                for item in self.stack:
                    self._append_bounded(item, "text", alt + " ", self.MAX_CONTAINER_TEXT)
                if self.current_anchor is not None:
                    self._append_bounded(self.current_anchor, "text", alt + " ", self.MAX_ANCHOR_TEXT)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.page_title.append(data)
        for item in self.stack:
            self._append_bounded(item, "text", data + " ", self.MAX_CONTAINER_TEXT)
        if self.current_anchor is not None:
            self._append_bounded(self.current_anchor, "text", data + " ", self.MAX_ANCHOR_TEXT)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        closes_link = self.current_anchor is not None and self.current_anchor.get("element") == tag
        if closes_link:
            context = ""
            anchor_text = " ".join(self.current_anchor.get("text", "").split())
            anchor_norm = normalize_text(anchor_text)
            candidates = []
            for item in reversed(self.stack):
                candidate = " ".join(item["text"].split())
                if candidate and len(candidate) <= 1200 and normalize_text(candidate) != anchor_norm:
                    candidates.append((bool(item.get("is_card")), len(candidate), candidate))
            if candidates:
                card_candidates = [x for x in candidates if x[0]]
                if card_candidates:
                    context = min(card_candidates, key=lambda x: x[1])[2]
                else:
                    local_candidates = [x for x in candidates if len(x[2]) <= 800]
                    if local_candidates:
                        context = min(local_candidates, key=lambda x: x[1])[2]
            self.current_anchor["text"] = anchor_text
            self.current_anchor["context"] = context[:1200]
            self.links.append(self.current_anchor)
            self.current_anchor = None
        if tag in self.CONTAINERS:
            for index in range(len(self.stack) - 1, -1, -1):
                if self.stack[index]["tag"] == tag:
                    del self.stack[index:]
                    break


def _boundary_contains(haystack: str, needle: str) -> bool:
    if not needle:
        return False
    return f" {needle} " in f" {normalize_text(haystack)} "


VARIANT_MARKERS = {
    "randomizer", "randomized", "randomised", "randomiser", "romhack", "hack",
    "translation", "translated", "patched", "modded", "mod",
}

NON_GAME_SOFTWARE_MARKERS = (
    "visualboyadvance", "visual boy advance", "mgba", "retroarch", "melonds",
    "melon ds", "desmume", "no gba", "emulator", "emulation", "firmware",
    "bios", "installer", "setup", "runtime", "driver", "apk",
)


def diagnose_variant_mismatch(link_text: str, filename: str, context: str, wishlist: list[dict[str, Any]]) -> str | None:
    """Identify likely modified variants for diagnostics only; never creates a candidate."""
    combined = normalize_text(" ".join((filename, link_text, context)))
    tokens = combined.split()
    markers = sorted(set(tokens) & VARIANT_MARKERS)
    if not markers:
        return None
    stripped = " ".join(token for token in tokens if token not in VARIANT_MARKERS)
    possible: list[str] = []
    for game in wishlist:
        aliases = [game.get("title", ""), *game.get("aliases", [])]
        if any(_boundary_contains(stripped, normalize_text(alias)) for alias in aliases if alias):
            possible.append(str(game.get("title", "Untitled game")))
    if not possible:
        return None
    if len(possible) == 1:
        return (f"Likely modified variant of '{possible[0]}' (marker: {', '.join(markers)}). "
                "It is not treated as the original wishlist release.")
    return (f"Likely modified variants of multiple wishlist titles ({', '.join(possible[:5])}; "
            f"markers: {', '.join(markers)}). Exact identity is not established.")


def classify_non_game_software(filename: str, link_text: str) -> str | None:
    """Recognize common emulator/utility packages so they are not reported as game ROMs."""
    searchable = normalize_text(Path(filename).stem + " " + link_text)
    for marker in NON_GAME_SOFTWARE_MARKERS:
        if _boundary_contains(searchable, normalize_text(marker)):
            return marker
    return None


def match_game(link_text: str, filename: str, context: str, wishlist: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, int, str]:
    fields = [(filename, 100, "filename"), (link_text, 95, "link text"), (context, 85, "listing card")]
    matches: list[tuple[dict[str, Any], int, str, str]] = []
    for game in wishlist:
        aliases = [game["title"], *game.get("aliases", [])]
        best: tuple[int, str, str] | None = None
        for alias in aliases:
            normal_alias = normalize_text(alias)
            if not normal_alias:
                continue
            for field, score, source_name in fields:
                if _boundary_contains(field, normal_alias):
                    if best is None or score > best[0]:
                        best = (score, source_name, field)
        if best:
            matches.append((game, best[0], best[1], best[2]))
    if not matches:
        return None, 0, "No exact wishlist-title evidence in this listing."
    if len(matches) > 1:
        # Same display title can legitimately exist on multiple systems. A real file
        # extension is stronger platform evidence than title equality.
        ext_group = platform_group(ROM_PLATFORM.get(Path(urllib.parse.urlsplit(filename).path).suffix.casefold(), ""))
        text_group = detect_platform_hint(" ".join((link_text, context, filename)))
        preferred_group = ext_group or text_group
        if preferred_group:
            platform_matches = [m for m in matches if platform_group(str(m[0].get("platform", ""))) == preferred_group]
            if len(platform_matches) == 1:
                matches = platform_matches
    if len(matches) > 1:
        # Prefer the most specific title when one matched title is a strict prefix of another.
        ranked = sorted(
            matches,
            key=lambda item: max(len(normalize_text(a)) for a in [item[0]["title"], *item[0].get("aliases", [])]),
            reverse=True,
        )
        most_specific = ranked[0]
        most_specific_len = max(len(normalize_text(a)) for a in [most_specific[0]["title"], *most_specific[0].get("aliases", [])])
        second_len = max(len(normalize_text(a)) for a in [ranked[1][0]["title"], *ranked[1][0].get("aliases", [])])
        specific_norm = normalize_text(most_specific[0]["title"])
        second_norms = [normalize_text(a) for a in [ranked[1][0]["title"], *ranked[1][0].get("aliases", [])]]
        is_extension = any(specific_norm.startswith(x + " ") for x in second_norms if x)
        if is_extension and most_specific_len > second_len and most_specific[1] >= 95:
            matches = [most_specific]
        else:
            strong = [m for m in matches if m[1] >= 95]
            if len(strong) == 1:
                matches = strong
            else:
                titles = ", ".join(m[0]["title"] for m in matches[:5])
                return None, 0, f"Ambiguous listing contains multiple wishlist titles: {titles}"
    game, score, evidence, field = matches[0]
    normalized_field = normalize_text(field)
    normalized_title = normalize_text(game["title"])
    variant_tokens = {"randomizer", "randomized", "randomised", "hack", "romhack", "translation", "translated", "patched", "ii", "iii", "iv", "v", "2", "3", "4", "5"}
    actual_tokens = set(normalized_field.split())
    title_tokens = set(normalized_title.split())
    unrelated_variant = (actual_tokens & variant_tokens) - title_tokens
    if unrelated_variant and not any(t in normalized_title.split() for t in variant_tokens):
        return None, 0, f"Possible variant mismatch ({', '.join(sorted(unrelated_variant))}); exact game edition not established."
    return game, score, f"Exact title match in {evidence}."


def is_same_site_or_subdomain(url: str, root_host: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(url))
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
            return False
        return _host_matches_root(parsed.hostname or "", root_host)
    except (TypeError, ValueError):
        return False


CRAWL_CONTENT_TERMS = {
    "game", "games", "rom", "roms", "download", "downloads", "pokemon",
    "gba", "gbc", "nds", "n64", "snes", "nes", "wii", "3ds", "switch",
    "gameboy", "nintendo", "ps1", "ps2", "psp", "psvita",
}
CRAWL_INDEX_TERMS = {
    "category", "categories", "tag", "tags", "archive", "author", "genre",
    "genres", "platform", "platforms", "page", "pages", "blog", "news",
    "forum", "forums", "collection",
}
CRAWL_LOW_VALUE_TERMS = {
    "about", "contact", "privacy", "terms", "login", "register", "logout",
    "account", "cart", "checkout", "admin", "feed", "comments", "search", "faq",
}


def crawl_url_priority(url: str, link_label: str = "") -> int:
    """Prefer likely game/listing pages over generic site navigation and archives.

    Lower scores are visited first. This is only an ordering heuristic: it does
    not exclude pages or change the same-host/depth/page safety boundaries.
    """
    parsed = urllib.parse.urlsplit(url)
    path_text = normalize_text(urllib.parse.unquote(parsed.path))
    path_tokens = set(path_text.split())
    label_tokens = set(normalize_text(link_label).split())
    segments = [part for part in parsed.path.split("/") if part]
    priority = 100 - min(20, max(0, len(segments) - 1) * 4)
    if path_tokens & CRAWL_CONTENT_TERMS:
        priority -= 25
    if label_tokens & CRAWL_CONTENT_TERMS:
        priority -= 15
    if path_tokens & CRAWL_INDEX_TERMS:
        priority += 22
    if path_tokens & CRAWL_LOW_VALUE_TERMS:
        priority += 60
    if parsed.query:
        query_tokens = set(normalize_text(parsed.query).split())
        if query_tokens & {"page", "paged", "offset", "sort", "filter", "orderby", "year", "month"}:
            priority += 22
        else:
            priority += 5
    return priority


PLATFORM_TEXT_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("PlayStation4", ("playstation 4", "playstation4", "ps4")),
    ("GameBoyAdvance", ("game boy advance", "gameboy advance", "gba")),
    ("GameBoyColor", ("game boy color", "gameboy color", "gbc")),
    ("GameBoy", ("game boy", "gameboy", "gb")),
    ("NintendoDS", ("nintendo ds", "nintendo dsi", "nds", "dsi")),
    ("Nintendo3DS", ("nintendo 3ds", "3ds")),
    ("Nintendo64", ("nintendo 64", "n64")),
    ("SuperNintendo", ("super nintendo", "super famicom", "snes")),
    ("GameCube", ("gamecube", "game cube")),
    ("NintendoSwitch", ("nintendo switch", "switch")),
    ("WiiU", ("wii u", "wiiu")),
    ("Wii", ("nintendo wii", "wii")),
    ("NES", ("nintendo entertainment system", "nes", "famicom")),
]

def detect_platform_hint(text: str) -> str:
    normalized = " " + normalize_text(text) + " "
    for platform, terms in PLATFORM_TEXT_HINTS:
        for term in terms:
            if f" {normalize_text(term)} " in normalized:
                return platform
    return ""


def discover_source(source: dict[str, Any], wishlist: list[dict[str, Any]], config: dict[str, Any], fetcher: SafeFetcher) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not source.get("authorized_by_user"):
        return [], {"source": safe_report_url(str(source.get("url", ""))), "status": "blocked", "reason": "Source authorization was not confirmed."}
    root = str(source.get("url", "")).strip()
    try:
        root_parts = urllib.parse.urlsplit(root)
        root_host = root_parts.hostname or ""
    except ValueError as exc:
        return [], {"source": safe_report_url(root), "status": "failed",
                    "reason": f"Invalid source URL: {type(exc).__name__}: {exc}"}
    if (root_parts.scheme not in {"http", "https"} or not root_host or root_parts.username
            or root_parts.password or has_sensitive_query(root)):
        return [], {"source": safe_report_url(root), "status": "failed",
                    "reason": "Source URL must be an absolute HTTP(S) URL without embedded credentials."}
    if hasattr(fetcher, "set_allowed_hosts"):
        fetcher.set_allowed_hosts({root_host})
    max_pages = max(1, min(int(config.get("max_pages_per_source", 25)), 5000))
    max_depth = max(0, min(int(config.get("max_crawl_depth", 2)), 12))
    queue: list[tuple[int, int, str, int]] = [(-100, 0, root, 0)]
    queue_sequence = 1
    seen: set[str] = set()
    queued: set[str] = {root.split("#", 1)[0]}
    queue_url_limit = min(50000, max(1000, max_pages * 10))

    def queue_page(url: str, page_depth: int, link_label: str = "", priority: int | None = None) -> bool:
        nonlocal queue_sequence
        page_key = url.split("#", 1)[0]
        if page_key in seen or page_key in queued:
            return False
        if len(queue) >= queue_url_limit:
            stats["queued_url_limit_skipped"] += 1
            return False
        rank = crawl_url_priority(url, link_label) if priority is None else priority
        heapq.heappush(queue, (rank, queue_sequence, url, page_depth))
        queue_sequence += 1
        queued.add(page_key)
        return True

    def is_approved_sitemap_url(url: str) -> bool:
        parsed_url = urllib.parse.urlsplit(url)
        return (
            parsed_url.scheme in {"http", "https"}
            and bool(parsed_url.hostname)
            and parsed_url.hostname.casefold() == root_host.casefold()
            and not has_sensitive_query(url)
        )
    candidates: dict[str, dict[str, Any]] = {}
    # Track every supported direct URL before matching/classification. This makes
    # duplicate counts meaningful even when a link is rejected as a modified ROM,
    # software package, or an otherwise unmatched item.
    seen_download_urls: set[str] = set()
    seen_patch_urls: set[str] = set()
    stats: dict[str, Any] = {
        "pages_attempted": 0, "pages_scanned": 0, "pages_failed": 0,
        "non_html_pages_skipped": 0, "links_found": 0,
        "same_site_links_queued": 0, "same_site_links_skipped_depth": 0,
        "external_links_not_followed": 0, "external_intermediate_links_not_followed": 0,
        "direct_file_links_seen": 0, "unique_direct_file_urls": 0,
        "patch_file_links_seen": 0, "unique_patch_file_urls": 0,
        "supported_download_links": 0, "matched_direct_links": 0,
        "unmatched_direct_links": 0, "ambiguous_links": 0,
        "variant_mismatch_links": 0, "platform_mismatch_links": 0,
        "duplicate_download_links": 0, "duplicate_patch_links": 0,
        "empty_or_unsupported_hrefs": 0,
        "blocked_unclassified_downloads": 0, "authorized_patch_links_matched": 0,
        "non_game_software_links": 0,
        "page_limit": max_pages, "max_depth": max_depth,
        "robots_txt_checked": False, "sitemap_urls_discovered": 0,
        "sitemap_pages_queued": 0, "external_sitemaps_skipped": 0,
        "sitemap_fallback_used": False, "bootstrap_requests": 0,
        "sitemap_seed_limit_skipped": 0, "queued_url_limit": queue_url_limit,
        "queued_url_limit_skipped": 0,
    }
    errors: list[str] = []
    samples: dict[str, list[dict[str, str]]] = {
        "unmatched_direct_links": [], "external_intermediate_links": [],
        "non_html_pages": [], "platform_mismatches": [], "blocked_unclassified_downloads": [],
        "authorized_patch_links": [], "non_game_software_links": [], "variant_mismatch_links": [],
    }
    content_types: dict[str, int] = {}
    external_hosts: dict[str, int] = {}
    bootstrap_errors: list[str] = []
    prefetched_pages: dict[str, FetchResult] = {}

    # Seed the crawl from robots.txt sitemap declarations. Only sitemap URLs on
    # the configured root host/subdomains are accepted; external sitemap hosts
    # are reported but never traversed. If robots.txt has no usable sitemap,
    # probe the conventional /sitemap.xml location once.
    root_parts = urllib.parse.urlsplit(root)
    origin = urllib.parse.urlunsplit((root_parts.scheme, root_parts.netloc, "/", "", ""))
    robots_url = urllib.parse.urljoin(origin, "robots.txt")
    fallback_sitemap_url = urllib.parse.urljoin(origin, "sitemap.xml")
    sitemap_urls: list[str] = []
    if config.get("enable_sitemap_discovery", True):
        try:
            timeout_label = getattr(fetcher, "timeout", config.get("request_timeout_seconds", 20))
            print(
                f"  [bootstrap] Checking robots.txt (request timeout: up to {timeout_label}s)...",
                flush=True,
            )
            stats["bootstrap_requests"] += 1
            robots_result = fetcher.fetch_bytes(robots_url, min(MAX_PAGE_BYTES, 512 * 1024), accept_html=True)
            if not is_approved_sitemap_url(robots_result.final_url):
                raise SafeNetworkError("robots.txt redirected outside the exact configured source hostname.")
            stats["robots_txt_checked"] = True
            for line in (robots_result.data or b"").decode("utf-8", errors="replace").splitlines():
                if line.strip().casefold().startswith("sitemap:"):
                    sitemap_value = line.split(":", 1)[1].strip()
                    if not sitemap_value:
                        continue
                    sitemap_url = urllib.parse.urljoin(robots_result.final_url, sitemap_value)
                    if is_approved_sitemap_url(sitemap_url):
                        sitemap_key = sitemap_url.split("#", 1)[0]
                        if sitemap_key not in {item.split("#", 1)[0] for item in sitemap_urls}:
                            if len(sitemap_urls) < 100:
                                sitemap_urls.append(sitemap_url)
                                stats["sitemap_urls_discovered"] += 1
                            else:
                                stats["sitemap_seed_limit_skipped"] += 1
                    else:
                        stats["external_sitemaps_skipped"] += 1
            print(
                f"  [bootstrap] robots.txt listed {stats['sitemap_urls_discovered']} same-host sitemap(s); "
                f"{stats['external_sitemaps_skipped']} external sitemap(s) skipped.",
                flush=True,
            )
        except (SafeNetworkError, TimeoutError, OSError, http.client.HTTPException) as exc:
            # Bootstrap failures are source-local. A slow robots.txt must not
            # abort discovery for this source or prevent later sources running.
            detail = str(exc) if isinstance(exc, SafeNetworkError) else f"{type(exc).__name__}: {exc}"
            bootstrap_errors.append(f"{safe_report_url(robots_url)}: {detail}")
            print(f"  [bootstrap] robots.txt unavailable: {detail}", flush=True)

        if not sitemap_urls:
            sitemap_urls.append(fallback_sitemap_url)
            stats["sitemap_fallback_used"] = True

    def prefetch_sitemap(sitemap_url: str, seed_index: int, seed_total: int) -> bool:
        print(
            f"  [bootstrap] Sitemap {seed_index}/{seed_total}: requesting {safe_report_url(sitemap_url)}",
            flush=True,
        )
        try:
            if stats["bootstrap_requests"]:
                time.sleep(max(0.0, min(float(config.get("request_delay_ms", 350)) / 1000.0, 5.0)))
            stats["bootstrap_requests"] += 1
            sitemap_result = fetcher.fetch_bytes(sitemap_url, MAX_PAGE_BYTES, accept_html=True)
            if not is_approved_sitemap_url(sitemap_result.final_url):
                stats["external_sitemaps_skipped"] += 1
                message = "redirected outside the configured source host"
                bootstrap_errors.append(f"{safe_report_url(sitemap_url)}: sitemap {message}.")
                print(f"  [bootstrap] Sitemap {seed_index}/{seed_total} skipped: {message}.", flush=True)
                return False
            content_type = sitemap_result.headers.get("content-type", "").split(";", 1)[0].strip().casefold()
            sitemap_path = urllib.parse.urlsplit(sitemap_result.final_url).path.casefold()
            sample = (sitemap_result.data or b"").lstrip(b"\\xef\\xbb\\xbf\\x00\\t\\r\\n ")[:128].lower()
            is_xml_content = (
                "xml" in content_type
                or sitemap_path.endswith((".xml", ".rss", ".atom"))
                or sample.startswith((b"<?xml", b"<urlset", b"<sitemapindex", b"<feed", b"<rss"))
            )
            if not is_xml_content:
                message = "response was not an XML sitemap/feed"
                bootstrap_errors.append(f"{safe_report_url(sitemap_url)}: {message}.")
                print(f"  [bootstrap] Sitemap {seed_index}/{seed_total} skipped: {message}.", flush=True)
                return False
            page_key = sitemap_url.split("#", 1)[0]
            already_known = page_key in seen or page_key in queued
            added_to_queue = queue_page(sitemap_url, 0, "sitemap", priority=-10)
            if added_to_queue:
                prefetched_pages[page_key] = sitemap_result
                stats["sitemap_pages_queued"] += 1
            queue_status = "queued for crawl" if added_to_queue else (
                "already queued" if already_known else "not queued (queue safety limit reached)"
            )
            print(
                f"  [bootstrap] Sitemap {seed_index}/{seed_total}: {queue_status}.",
                flush=True,
            )
            # If the sitemap URL is already the queued homepage/seen page,
            # don't let the prefetched XML response replace that page's fetch.
            return True
        except (SafeNetworkError, TimeoutError, OSError, http.client.HTTPException) as exc:
            # A sitemap timeout is diagnostic information, not a fatal scan error.
            detail = str(exc) if isinstance(exc, SafeNetworkError) else f"{type(exc).__name__}: {exc}"
            bootstrap_errors.append(f"{safe_report_url(sitemap_url)}: {detail}")
            print(f"  [bootstrap] Sitemap {seed_index}/{seed_total} failed: {detail}", flush=True)
            return False

    if config.get("enable_sitemap_discovery", True):
        sitemap_loaded = False
        seed_total = len(sitemap_urls)
        for seed_index, sitemap_url in enumerate(sitemap_urls, start=1):
            sitemap_loaded = prefetch_sitemap(sitemap_url, seed_index, seed_total) or sitemap_loaded
        if not sitemap_loaded and fallback_sitemap_url not in sitemap_urls:
            stats["sitemap_fallback_used"] = True
            fallback_index = seed_total + 1
            prefetch_sitemap(fallback_sitemap_url, fallback_index, fallback_index)

    while queue and stats["pages_attempted"] < max_pages:
        _, _, page_url, depth = heapq.heappop(queue)
        page_key = page_url.split("#", 1)[0]
        queued.discard(page_key)
        if page_key in seen:
            continue
        seen.add(page_key)
        stats["pages_attempted"] += 1
        print(
            f"\r  [crawl] Page {stats['pages_attempted']}/{max_pages} | "
            f"parsed {stats['pages_scanned']} | failed {stats['pages_failed']} | "
            f"queued {len(queue)}",
            end="",
            flush=True,
        )
        if stats["pages_attempted"] == 1 and stats["bootstrap_requests"]:
            time.sleep(max(0.0, min(float(config.get("request_delay_ms", 350)) / 1000.0, 5.0)))
        elif stats["pages_scanned"]:
            time.sleep(max(0.0, min(float(config.get("request_delay_ms", 350)) / 1000.0, 5.0)))
        try:
            result = prefetched_pages.pop(page_key, None)
            if result is None:
                result = fetcher.fetch_bytes(page_url, MAX_PAGE_BYTES, accept_html=True)
            if not is_same_site_or_subdomain(result.final_url, root_host):
                raise SafeNetworkError("Page redirected outside the authorized source hostname.")
            ctype = result.headers.get("content-type", "").split(";", 1)[0].strip().casefold() or "(not supplied)"
            content_types[ctype] = content_types.get(ctype, 0) + 1
            body = result.data or b""
            body_sample = body.lstrip(b"\\xef\\xbb\\xbf\\x00\\t\\r\\n ")[:128].lower()
            is_xml = (
                "xml" in ctype
                or urllib.parse.urlsplit(result.final_url).path.casefold().endswith((".xml", ".rss", ".atom"))
                or body_sample.startswith((b"<?xml", b"<urlset", b"<sitemapindex", b"<feed", b"<rss"))
            )
            is_html = "html" in ctype or ctype == "(not supplied)" or ctype.startswith("text/")
            if not is_html and not is_xml:
                stats["non_html_pages_skipped"] += 1
                if len(samples["non_html_pages"]) < 10:
                    samples["non_html_pages"].append({"url": safe_report_url(page_url), "content_type": ctype})
                continue
            stats["pages_scanned"] += 1
            if is_xml:
                try:
                    xml_root = ET.fromstring(body)
                    locs: list[str] = []
                    for element in xml_root.iter():
                        tag_name = element.tag.rsplit("}", 1)[-1].casefold()
                        if tag_name == "loc" and element.text and element.text.strip():
                            locs.append(element.text.strip())
                        elif tag_name == "link":
                            href_value = (element.attrib.get("href") or element.attrib.get("url") or "").strip()
                            if href_value:
                                locs.append(href_value)
                            elif element.text and element.text.strip():
                                locs.append(element.text.strip())
                    for loc in locs:
                        absolute = urllib.parse.urljoin(result.final_url, loc)
                        if is_approved_sitemap_url(absolute) and depth < max_depth:
                            if queue_page(absolute, depth + 1, "sitemap", priority=-5):
                                stats["same_site_links_queued"] += 1
                        elif not is_approved_sitemap_url(absolute):
                            stats["external_links_not_followed"] += 1
                        else:
                            stats["same_site_links_skipped_depth"] += 1
                    continue
                except ET.ParseError as exc:
                    errors.append(f"{safe_report_url(page_url)}: XML parse failed: {exc}")
                    continue
            parser = LinkParser()
            parser.feed(body.decode("utf-8", errors="replace"))
            stats["links_found"] += len(parser.links)
            for link in parser.links:
                href = (link.get("href") or "").strip()
                if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
                    stats["empty_or_unsupported_hrefs"] += 1
                    continue
                absolute = urllib.parse.urljoin(result.final_url, href)
                if has_sensitive_query(absolute):
                    stats["empty_or_unsupported_hrefs"] += 1
                    continue
                parsed = urllib.parse.urlsplit(absolute)
                if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                    stats["empty_or_unsupported_hrefs"] += 1
                    continue
                ext = Path(urllib.parse.unquote(parsed.path)).suffix.casefold()
                if ext in DOWNLOAD_EXTENSIONS:
                    if not is_same_site_or_subdomain(absolute, root_host):
                        stats["external_links_not_followed"] += 1
                        stats["external_intermediate_links_not_followed"] += 1
                        external_host = (parsed.hostname or "(unknown)").casefold()
                        external_hosts[external_host] = external_hosts.get(external_host, 0) + 1
                        if len(samples["external_intermediate_links"]) < 12:
                            samples["external_intermediate_links"].append({
                                "page": safe_report_url(page_url),
                                "destination_host": parsed.hostname or "",
                                "link_text": (link.get("text", "") + " " + link.get("title", "")).strip()[:140],
                                "listing_context": (link.get("context", "") or "")[:240],
                                "reason": "Direct file host is not covered by the current source authorization; add it as a separate authorized source before processing it.",
                            })
                        continue
                    stats["direct_file_links_seen"] += 1
                    stats["supported_download_links"] += 1
                    # Canonicalize only URL components that are safe to normalize.
                    # Preserve the query string byte-for-byte because it may be a
                    # signed download URL; fragments never reach the server.
                    direct_key = urllib.parse.urlunsplit((
                        parsed.scheme.casefold(), parsed.netloc.casefold(),
                        parsed.path or "/", parsed.query, ""
                    ))
                    if direct_key in seen_download_urls:
                        stats["duplicate_download_links"] += 1
                        continue
                    seen_download_urls.add(direct_key)
                    stats["unique_direct_file_urls"] += 1
                    filename = Path(urllib.parse.unquote(parsed.path)).name
                    if not filename:
                        stats["unmatched_direct_links"] += 1
                        continue
                    label = (link.get("text", "") + " " + link.get("title", "")).strip()
                    software_marker = classify_non_game_software(filename, label)
                    if software_marker:
                        stats["non_game_software_links"] += 1
                        if len(samples["non_game_software_links"]) < 12:
                            samples["non_game_software_links"].append({
                                "page": safe_report_url(page_url), "filename": safe_filename(filename),
                                "link_text": (label or "(no link text)")[:120],
                                "classification": "software_or_emulator", "matched_marker": software_marker,
                                "reason": "This looks like an emulator, firmware, installer, or utility package rather than a game image.",
                            })
                        continue
                    game, score, evidence = match_game(label, filename, link.get("context", ""), wishlist)
                    if not game:
                        variant_reason = diagnose_variant_mismatch(label, filename, link.get("context", ""), wishlist)
                        if variant_reason:
                            evidence = variant_reason
                            stats["variant_mismatch_links"] += 1
                            if len(samples["variant_mismatch_links"]) < 12:
                                samples["variant_mismatch_links"].append({
                                    "page": safe_report_url(page_url), "filename": safe_filename(filename),
                                    "reason": variant_reason,
                                })
                        stats["unmatched_direct_links"] += 1
                        if "Ambiguous" in evidence:
                            stats["ambiguous_links"] += 1
                        if len(samples["unmatched_direct_links"]) < 12:
                            samples["unmatched_direct_links"].append({
                                "page": safe_report_url(page_url), "filename": safe_filename(filename),
                                "link_text": (label or "(no link text)")[:120], "reason": evidence[:220],
                            })
                        continue
                    distribution_type = str(game.get("distribution_type", "unspecified")).casefold().strip()
                    if distribution_type not in AUTO_DISTRIBUTABLE_TYPES:
                        stats["blocked_unclassified_downloads"] += 1
                        if len(samples["blocked_unclassified_downloads"]) < 12:
                            samples["blocked_unclassified_downloads"].append({
                                "title": game["title"], "filename": safe_filename(filename),
                                "distribution_type": distribution_type or "unspecified",
                                "reason": "Automatic web download is disabled unless the wishlist entry is explicitly classified as homebrew, public-domain, or an independently authorized fan game. Existing local files can still be imported from disk.",
                            })
                        continue
                    game_group = platform_group(str(game.get("platform", "")))
                    file_group = platform_group(ROM_PLATFORM.get(ext, ""))
                    if game_group and file_group and file_group not in {game_group, "DiscImage"}:
                        stats["platform_mismatch_links"] += 1
                        if len(samples["platform_mismatches"]) < 10:
                            samples["platform_mismatches"].append({"game": game["title"], "game_platform": game_group, "extension": ext, "file_platform": file_group, "filename": safe_filename(filename)})
                        continue
                    stats["matched_direct_links"] += 1
                    key = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
                    candidate = {
                        "id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
                        "url": key,
                        "source_id": source["id"],
                        "source_label": source.get("label", root_host),
                        "game_id": str(game.get("id", "")),
                        "wishlist_key": wishlist_entry_key(game),
                        "game_title": game["title"],
                        "platform_hint": game.get("platform", ""),
                        "distribution_type": distribution_type,
                        "filename": safe_filename(filename),
                        "extension": ext,
                        "confidence": score,
                        "evidence": evidence,
                        "status": "discovered",
                        "discovered_at": now_iso(),
                    }
                    previous = candidates.get(key)
                    if previous is None or score > previous["confidence"]:
                        candidates[key] = candidate
                elif ext in PATCH_EXTENSIONS:
                    stats["patch_file_links_seen"] += 1
                    patch_key = urllib.parse.urlunsplit((
                        parsed.scheme.casefold(), parsed.netloc.casefold(),
                        parsed.path or "/", parsed.query, ""
                    ))
                    if patch_key in seen_patch_urls:
                        stats["duplicate_patch_links"] += 1
                        continue
                    seen_patch_urls.add(patch_key)
                    stats["unique_patch_file_urls"] += 1
                    filename = Path(urllib.parse.unquote(parsed.path)).name
                    label = (link.get("text", "") + " " + link.get("title", "")).strip()
                    game, _, evidence = match_game(label, filename, link.get("context", ""), wishlist)
                    if game and str(game.get("distribution_type", "")).casefold() == "official_patch":
                        stats["authorized_patch_links_matched"] += 1
                        if len(samples["authorized_patch_links"]) < 12:
                            samples["authorized_patch_links"].append({"title": game["title"], "filename": safe_filename(filename), "page": safe_report_url(page_url), "evidence": evidence, "note": "Patch recognized for reporting; this build does not yet apply or install patches."})
                elif is_same_site_or_subdomain(absolute, root_host):
                    path_lower = parsed.path.casefold()
                    if any(x in path_lower for x in ("logout", "signin", "login", "search", "comment", "feed", "cart", "account")):
                        continue
                    if parsed.query and len(parsed.query) > 160:
                        continue
                    if depth < max_depth:
                        priority_label = " ".join((link.get("text", ""), link.get("title", "")))
                        if queue_page(absolute, depth + 1, priority_label):
                            stats["same_site_links_queued"] += 1
                    else:
                        stats["same_site_links_skipped_depth"] += 1
                else:
                    stats["external_links_not_followed"] += 1
                    external_host = (parsed.hostname or "(unknown)").casefold()
                    external_hosts[external_host] = external_hosts.get(external_host, 0) + 1
                    anchor_label = (link.get("text", "") + " " + link.get("title", "")).strip()
                    anchor_norm = normalize_text(anchor_label)
                    # Only the actual anchor label/title can identify an external
                    # download/intermediate link. Broad card context caused ordinary
                    # social links to be misreported as download hosts.
                    download_signal = (
                        any(term in anchor_norm.split() for term in ("download", "mirror", "file", "patch"))
                        or any(normalize_text(g["title"]) and _boundary_contains(anchor_label, normalize_text(g["title"])) for g in wishlist[:300])
                    )
                    if download_signal:
                        stats["external_intermediate_links_not_followed"] += 1
                        if len(samples["external_intermediate_links"]) < 12:
                            samples["external_intermediate_links"].append({
                                "page": safe_report_url(page_url), "destination_host": parsed.hostname or "",
                                "link_text": (anchor_label or "(no link text)")[:140],
                                "listing_context": (link.get("context", "") or "")[:240],
                                "reason": "External page was not followed. Only separately authorized, supported sources may be processed; access controls are never bypassed.",
                            })
        except SafeNetworkError as exc:
            stats["pages_failed"] += 1
            errors.append(f"{safe_report_url(page_url)}: {exc}")
        except (UnicodeError, ValueError, OSError, http.client.HTTPException, ET.ParseError) as exc:
            stats["pages_failed"] += 1
            errors.append(f"{safe_report_url(page_url)}: {type(exc).__name__}: {exc}")

    if stats["pages_attempted"]:
        print(flush=True)

    if candidates:
        status = "candidates_found"
        interpretation = "One or more direct file links matched wishlist entries."
    elif stats["pages_scanned"] == 0 and stats["pages_failed"]:
        status = "scan_failed"
        interpretation = "No listing page could be parsed successfully; inspect errors for the failure reason."
    elif stats["pages_scanned"] == 0 and stats["non_html_pages_skipped"]:
        status = "unsupported_content_type"
        interpretation = "Pages were fetched, but their content types were not supported as HTML or XML listing pages."
    elif stats["pages_scanned"] and stats["links_found"] == 0:
        status = "no_links_detected"
        interpretation = "Fetched pages contained no ordinary links. The site may be JavaScript-rendered, blank, or use an unsupported listing interface."
    elif stats["direct_file_links_seen"] == 0 and stats["patch_file_links_seen"] == 0:
        status = "no_direct_file_links"
        interpretation = "Pages contained links, but no direct supported game-file or patch-file URLs. Intermediate pages may require a dedicated, permitted adapter."
    elif stats["direct_file_links_seen"] > 0 and stats["non_game_software_links"] == stats["direct_file_links_seen"] and stats["patch_file_links_seen"] == 0:
        status = "no_game_downloads_detected"
        interpretation = "The supported file links detected appear to be emulator/software/utility packages, not game images."
    elif stats["variant_mismatch_links"] and stats["variant_mismatch_links"] == stats["unmatched_direct_links"] and stats["matched_direct_links"] == 0:
        status = "variant_mismatch_only"
        interpretation = "Direct files appear to be randomized, modified, translated, or patched variants of wishlist titles; they were not mistaken for the original releases."
    elif stats["blocked_unclassified_downloads"] and stats["matched_direct_links"] == 0:
        status = "content_scope_not_declared"
        interpretation = "Wishlist matches were found, but web downloads are disabled for entries not explicitly classified as homebrew, public-domain, or independently authorized fan games. Local files can still be imported."
    elif stats["matched_direct_links"] == 0:
        status = "no_wishlist_matches"
        interpretation = "Direct supported file links were found, but none matched a wishlist title with sufficient listing-specific evidence."
    else:
        status = "filtered_candidates"
        interpretation = "Potential links were found but filtered by platform or identity checks."

    limit_reached = bool(queue and stats["pages_attempted"] >= max_pages)
    queue_limited = stats["queued_url_limit_skipped"] > 0 or stats["sitemap_seed_limit_skipped"] > 0
    depth_limited = stats["same_site_links_skipped_depth"] > 0
    if limit_reached:
        scan_completeness = "partial_page_limit"
        scope_note = (f"Partial scan: {stats['pages_scanned']} pages were examined; "
                      f"{len(queue)} queued pages remained when the {max_pages}-page limit was reached. "
                      "No conclusion should be drawn about unscanned pages.")
    elif queue_limited:
        scan_completeness = "partial_queue_limit"
        scope_note = (f"Partial scan: the crawl queue or sitemap-seed safety limit was reached. "
                      f"{stats['queued_url_limit_skipped']} page URLs and "
                      f"{stats['sitemap_seed_limit_skipped']} sitemap seeds were skipped.")
    elif depth_limited:
        scan_completeness = "partial_depth_limit"
        scope_note = (f"Partial scan: {stats['pages_scanned']} pages were examined; "
                      "additional same-site links were beyond the configured crawl depth.")
    else:
        scan_completeness = "complete_within_configured_limits"
        scope_note = "The discovered crawl queue was exhausted within the configured page/depth limits."
    summary = {
        "source": safe_report_url(root), "status": status, "interpretation": interpretation,
        **stats, "candidates_found": len(candidates),
        "pages_remaining_in_queue": len(queue), "page_limit_reached": limit_reached,
        "depth_limit_reached": depth_limited, "queue_limit_reached": queue_limited,
        "scan_completeness": scan_completeness, "scope_note": scope_note,
        "external_hosts_seen": dict(sorted(external_hosts.items(), key=lambda item: (-item[1], item[0]))[:20]),
        "content_types": content_types, "samples": samples,
        "bootstrap_errors": bootstrap_errors[:20], "errors": errors[:20], "scanned_at": now_iso(),
    }
    return list(candidates.values()), summary


# ---------------------------- Format validation ----------------------------

@dataclass
class Validation:
    valid: bool
    platform: str
    level: str
    summary: str
    details: list[str]


def validate_rom(path: Path) -> Validation:
    ext = path.suffix.casefold()
    platform = ROM_PLATFORM.get(ext, "Unknown")
    size = path.stat().st_size
    if size <= 0:
        return Validation(False, platform, "invalid", "Empty file.", [])
    with path.open("rb") as stream:
        head = stream.read(min(size, 0x10000))
    if looks_like_web_response(head[:2048]):
        return Validation(False, platform, "invalid", "HTML/XML/JSON response, not a ROM.", [])

    if ext == ".gba":
        if size < 0xC0:
            return Validation(False, platform, "invalid", "GBA file is shorter than its 192-byte cartridge header.", [])
        if head[0xB2] != 0x96:
            return Validation(False, platform, "invalid", "GBA fixed header byte at 0xB2 is incorrect.", [])
        logo = bytearray(head[0x04:0xA0])
        expected = bytearray(GBA_LOGO)
        if len(logo) != 156:
            return Validation(False, platform, "invalid", "GBA Nintendo logo is incomplete.", [])
        # Debug-enabled cartridges may vary bits 2 and 7 at ROM offset 0x9C.
        logo_index = 0x9C - 0x04
        if (logo[logo_index] & ~0x84) != (expected[logo_index] & ~0x84):
            return Validation(False, platform, "invalid", "GBA Nintendo logo does not match the 156-byte BIOS logo.", [])
        logo[logo_index] &= ~0x84
        expected[logo_index] &= ~0x84
        if logo != expected:
            return Validation(False, platform, "invalid", "GBA Nintendo logo does not match the 156-byte BIOS logo.", [])
        calculated = (-sum(head[0xA0:0xBD]) - 0x19) & 0xFF
        header_ok = calculated == head[0xBD]
        title = head[0xA0:0xAC].decode("ascii", errors="replace").strip("\x00 ")
        code = head[0xAC:0xB0].decode("ascii", errors="replace")
        if not header_ok:
            return Validation(True, platform, "structural_review", "GBA structure/logo present; header complement checksum does not match.", [f"Header title: {title or 'unknown'}", f"Game code: {code}", f"Expected complement: 0x{calculated:02X}", f"Actual complement: 0x{head[0xBD]:02X}"])
        return Validation(True, platform, "structurally_valid", "GBA 192-byte header, full Nintendo logo, fixed byte, and complement checksum passed.", [f"Header title: {title or 'unknown'}", f"Game code: {code}", "No cryptographic reference match was performed."])

    if ext in {".gb", ".gbc"}:
        if size < 0x150:
            return Validation(False, platform, "invalid", "Game Boy file is shorter than its 0x150-byte header.", [])
        if head[0x104:0x134] != GB_LOGO:
            return Validation(False, platform, "invalid", "Game Boy Nintendo logo mismatch.", [])
        calc = 0
        for value in head[0x134:0x14D]:
            calc = (calc - value - 1) & 0xFF
        if calc != head[0x14D]:
            return Validation(True, platform, "structural_review", "Game Boy logo and header layout pass, but header checksum does not match.", [f"Expected header checksum: 0x{calc:02X}", f"Actual header checksum: 0x{head[0x14D]:02X}"])
        size_code = head[0x148]
        declared = {0: 32*1024, 1: 64*1024, 2: 128*1024, 3: 256*1024, 4: 512*1024, 5: 1024*1024, 6: 2*1024*1024, 7: 4*1024*1024, 8: 8*1024*1024, 0x52: 72*16*1024, 0x53: 80*16*1024, 0x54: 96*16*1024}
        expected_size = declared.get(size_code)
        if expected_size is not None and size < expected_size:
            return Validation(False, platform, "invalid", f"File is truncated: header declares {pretty_bytes(expected_size)}, file has {pretty_bytes(size)}.", [])
        global_sum = (sum(head[0:0x14E]) + sum(head[0x150:])) & 0xFFFF
        with path.open("rb") as stream:
            stream.seek(len(head))
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                global_sum = (global_sum + sum(chunk)) & 0xFFFF
        actual_global = int.from_bytes(head[0x14E:0x150], "big")
        details = ["Header complement checksum passed.", f"Global additive checksum: {'matches' if global_sum == actual_global else 'does not match'} (16-bit, non-cryptographic).", "No SHA-256 reference match was performed."]
        return Validation(True, platform, "structurally_valid", "Game Boy header/logo and declared-size lower bound passed.", details)

    if ext == ".nes":
        if size < 16 or head[:4] != b"NES\x1a":
            return Validation(False, platform, "invalid", "NES/iNES signature or header is invalid.", [])
        prg = head[4]
        chr_ = head[5]
        flags6 = head[6]
        trainer = 512 if flags6 & 0x04 else 0
        if head[7] & 0x0C == 0x08:  # NES 2.0 exponent/multiplier encoding
            prg_msb = head[9] & 0x0F
            chr_msb = (head[9] >> 4) & 0x0F
            if prg_msb == 0x0F or chr_msb == 0x0F:
                return Validation(True, platform, "signature_detected", "NES 2.0 exponent-size encoding detected; detailed sizing is not implemented.", [])
            prg_size = ((prg_msb << 8) | prg) * 16 * 1024
            chr_size = ((chr_msb << 8) | chr_) * 8 * 1024
        else:
            prg_size = prg * 16 * 1024
            chr_size = chr_ * 8 * 1024
        min_size = 16 + trainer + prg_size + chr_size
        if prg_size == 0 or size < min_size:
            return Validation(False, platform, "invalid", f"NES image is truncated or declares no PRG ROM (minimum {pretty_bytes(min_size)}).", [])
        return Validation(True, platform, "structurally_valid", "iNES/NES 2.0 header and declared PRG/CHR/trainer bounds passed.", ["NES has no universal whole-ROM checksum.", "No cryptographic reference match was performed."])

    if ext in {".z64", ".n64", ".v64"}:
        if size < 0x1010:
            return Validation(False, platform, "invalid", "N64 image is too short to contain the IPL3 bootcode and game code.", [])
        magic = head[:4]
        if magic not in {b"\x80\x37\x12\x40", b"\x37\x80\x40\x12", b"\x40\x12\x37\x80"}:
            return Validation(False, platform, "invalid", "N64 byte-order magic is invalid.", [])
        return Validation(
            True,
            platform,
            "signature_detected",
            "N64 byte-order signature detected, but file completeness and CIC-dependent checksums are not validated; held from automatic import.",
            [
                "The current N64 validator cannot distinguish a complete cartridge image from a truncated file that retains the byte-order signature.",
                "CIC-dependent CRC1/CRC2 checks were not recomputed.",
                "No cryptographic reference match was performed.",
                "The file remains outside the permanent library pending a stronger N64 validator.",
            ],
        )

    if ext in {".sfc", ".smc"}:
        offset_base = 512 if ext == ".smc" and size % 1024 == 512 else 0
        candidates = [(offset_base + x, label) for x, label in ((0x7FC0, "LoROM"), (0xFFC0, "HiROM"), (0x40FFC0, "ExHiROM"))]
        plausible: list[tuple[int, str]] = []
        for off, label in candidates:
            if off + 0x40 > size:
                continue
            with path.open("rb") as stream:
                stream.seek(off)
                h = stream.read(0x40)
            title = h[:21]
            map_mode = h[0x15]
            complement = int.from_bytes(h[0x1C:0x1E], "little")
            checksum = int.from_bytes(h[0x1E:0x20], "little")
            if all(c == 0x20 or 0x21 <= c <= 0x7E or c >= 0x80 for c in title) and (map_mode & 0x0F) in {0, 1, 2, 3, 5, 0xA} and (complement ^ checksum) == 0xFFFF:
                plausible.append((off, label))
        if not plausible:
            return Validation(True, platform, "signature_detected", "SNES image extension recognized, but no sufficiently plausible internal header was found.", ["ROM hacks/homebrew can intentionally use unusual headers."])
        off, label = plausible[0]
        return Validation(True, platform, "structurally_valid", f"Plausible SNES {label} internal header and checksum/complement pair found.", [f"Header offset: 0x{off:X}", "The checksum pair was checked, but the mirror-aware whole-ROM sum was not recomputed.", "No cryptographic reference match was performed."])

    if ext in {".nds", ".dsi"}:
        if size < 0x200:
            return Validation(False, platform, "invalid", "Nintendo DS file is shorter than the 512-byte header.", [])
        # Validate key identity fields and both executable sections. Full NDS
        # logo/header CRC and partition filesystem verification are not claimed.
        title_bytes = head[:12]
        title = title_bytes.decode("ascii", errors="replace").strip("\x00 ")
        game_code = head[0x0C:0x10]
        maker_code = head[0x10:0x12]
        if not any(0x21 <= value <= 0x7E for value in title_bytes):
            return Validation(False, platform, "invalid", "Nintendo DS header title is blank or not printable ASCII.", [])
        if not all(0x21 <= value <= 0x7E for value in game_code + maker_code):
            return Validation(False, platform, "invalid", "Nintendo DS game or maker code is blank or not printable ASCII.", [])
        if head[0x12] not in {0, 2, 3}:
            return Validation(False, platform, "invalid", "Nintendo DS unit code is not a recognized DS/DSi value.", [])
        used = int.from_bytes(head[0x80:0x84], "little")
        if used and (used < 0x200 or used > size):
            return Validation(False, platform, "invalid", "Nintendo DS declared used-size is outside the file bounds.", [])
        arm9_off = int.from_bytes(head[0x20:0x24], "little")
        arm9_size = int.from_bytes(head[0x2C:0x30], "little")
        arm7_off = int.from_bytes(head[0x30:0x34], "little")
        arm7_size = int.from_bytes(head[0x3C:0x40], "little")
        for name, off, length in (("ARM9", arm9_off, arm9_size), ("ARM7", arm7_off, arm7_size)):
            section_end = off + length
            if not off or not length or off < 0x200 or section_end > size or (used and section_end > used):
                return Validation(False, platform, "invalid", f"Nintendo DS {name} section is missing or outside declared file bounds.", [])
        if max(arm9_off, arm7_off) < min(arm9_off + arm9_size, arm7_off + arm7_size):
            return Validation(False, platform, "invalid", "Nintendo DS ARM9 and ARM7 executable sections overlap.", [])
        return Validation(True, platform, "structurally_valid", "Nintendo DS identity fields, declared-size and non-overlapping ARM section bounds passed.", [f"Header title: {title}", "Header/logo CRCs and ROM filesystem were not fully validated."])

    # Formats without a deep validator are kept out of the auto-import path.
    # These formats are only recognized when their actual container signature
    # is present. A matching extension by itself never earns signature_detected.
    signatures: dict[str, tuple[bytes, int]] = {
        ".wux": (b"WUX0", 0),
        ".nsp": (b"PFS0", 0),
        ".nro": (b"NRO0", 0x10),
        ".nso": (b"NSO0", 0),
        ".xci": (b"HEAD", 0x100),
        ".wbfs": (b"WBFS", 0),
        ".rvz": (b"RVZ\x01", 0),
        ".wia": (b"WIA\x01", 0),
        ".3ds": (b"NCSD", 0x100),
        ".cci": (b"NCSD", 0x100),
        ".cxi": (b"NCCH", 0x100),
    }
    if ext in signatures:
        sig, offset = signatures[ext]
        if head[offset:offset+len(sig)] == sig:
            return Validation(True, platform, "signature_detected", "Known container signature detected; internal filesystem/content integrity is not validated.", ["Held from automatic import pending stronger validation.", "A signature is not proof of a complete or playable image."])
        return Validation(False, platform, "invalid", "Expected container signature was not found.", [])
    if ext in {".fds"}:
        if head.startswith(b"FDS\x1a") or (size >= 65500 and size % 65500 == 0):
            return Validation(True, platform, "signature_detected", "FDS image layout recognized; disk-side integrity was not validated.", ["Held from automatic import pending stronger validation."])
        return Validation(False, platform, "invalid", "FDS header or disk-size layout is not recognized.", [])
    if ext in {".3ds", ".cci", ".cxi", ".cia", ".iso", ".gcm", ".wbfs", ".rvz", ".wia", ".wud", ".wua", ".rpx", ".xci", ".vb", ".min"}:
        return Validation(False, platform, "invalid", "This format does not yet have a reliable validator in the lightweight edition; it was not imported.", ["Use a validated local toolchain or a future NUGE format adapter."])
    return Validation(False, platform, "invalid", f"Unsupported game file extension: {ext or '(none)'}", [])


# ----------------------------- ZIP extraction ------------------------------

@dataclass
class ExtractedMember:
    path: Path
    original_name: str


def extract_zip_safely(archive_path: Path, staging: Path, config: dict[str, Any]) -> tuple[list[ExtractedMember], list[str]]:
    max_unpacked = int(config.get("max_unpacked_mb", 4096)) * 1024 * 1024
    max_ratio = max(10, int(config.get("max_archive_ratio", 120)))
    output: list[ExtractedMember] = []
    warnings: list[str] = []
    task_dir = staging / f"extract_{int(time.time())}_{os.getpid()}"
    task_dir.mkdir(parents=True, exist_ok=False)
    total = 0
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > 5000:
                raise ValueError("Archive contains too many entries (limit: 5000).")
            for info in infos:
                if info.is_dir():
                    continue
                normalized = info.filename.replace("\\", "/")
                posix = PurePosixPath(normalized)
                mode = (info.external_attr >> 16) & 0xFFFF
                if posix.is_absolute() or any(part in {"..", ""} for part in posix.parts) or re.match(r"^[A-Za-z]:", normalized):
                    warnings.append(f"Rejected unsafe archive path: {info.filename}")
                    continue
                if (mode & 0o170000) == 0o120000:
                    warnings.append(f"Rejected archive symlink: {info.filename}")
                    continue
                member_ext = Path(normalized).suffix.casefold()
                if member_ext not in ROM_PLATFORM:
                    continue
                if info.file_size < 1 or info.file_size > max_unpacked:
                    warnings.append(f"Rejected member outside size limits: {info.filename}")
                    continue
                if info.compress_size == 0 and info.file_size > 0:
                    warnings.append(f"Rejected zero-compressed-size member: {info.filename}")
                    continue
                if info.compress_size and info.file_size / info.compress_size > max_ratio:
                    warnings.append(f"Rejected high-ratio member: {info.filename}")
                    continue
                if total + info.file_size > max_unpacked:
                    warnings.append("Stopped extraction at the configured total uncompressed-size limit.")
                    break
                target = task_dir / safe_filename(Path(normalized).name, "member" + member_ext)
                if target.exists():
                    target = target.with_name(target.stem + "_" + hashlib.sha256(normalized.encode()).hexdigest()[:8] + target.suffix)
                actual = 0
                try:
                    with zf.open(info, "r") as src, target.open("xb") as dst:
                        while True:
                            chunk = src.read(128 * 1024)
                            if not chunk:
                                break
                            actual += len(chunk)
                            total += len(chunk)
                            if actual > info.file_size or total > max_unpacked:
                                raise ValueError("Archive exceeded declared or configured extraction limits.")
                            dst.write(chunk)
                        dst.flush()
                        os.fsync(dst.fileno())
                    if actual != info.file_size:
                        raise ValueError("Extracted size did not match the archive directory record.")
                    output.append(ExtractedMember(target, info.filename))
                except (zipfile.BadZipFile, EOFError, zlib.error, RuntimeError, OSError, ValueError) as exc:
                    target.unlink(missing_ok=True)
                    warnings.append(f"Rejected damaged member {info.filename}: {exc}")
        return output, warnings
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError, zlib.error) as exc:
        warnings.append(f"Archive rejected: {type(exc).__name__}: {exc}")
        return [], warnings
    finally:
        # Keep the extracted members alive until the caller imports them.
        if not output:
            shutil.rmtree(task_dir, ignore_errors=True)


# ------------------------------- Library -----------------------------------


def library_root(config: dict[str, Any]) -> Path:
    value = os.path.expandvars(str(config.get("library_dir", ""))).strip()
    if not value:
        raise ValueError("Set library_dir in config.json first.")
    return Path(value).expanduser()


def load_manifest(root: Path) -> dict[str, Any]:
    path = root / MANIFEST_NAME
    data = load_json(path, {"version": 1, "created_at": now_iso(), "entries": []})
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        data = {"version": 1, "created_at": now_iso(), "entries": []}
    return data


def save_manifest(root: Path, manifest: dict[str, Any]) -> None:
    manifest["updated_at"] = now_iso()
    atomic_json(root / MANIFEST_NAME, manifest)


def existing_hashes(root: Path, manifest: dict[str, Any]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    try:
        resolved_root = root.resolve()
    except OSError:
        resolved_root = root.absolute()
    for entry in manifest.get("entries", []):
        if not isinstance(entry, dict) or not entry.get("sha256") or not entry.get("relative_path"):
            continue
        try:
            relative = Path(str(entry["relative_path"]))
            if relative.is_absolute() or any(part in {"..", ""} for part in relative.parts):
                continue
            candidate = (root / relative).resolve(strict=True)
            if resolved_root not in candidate.parents or not candidate.is_file():
                continue
            if candidate.suffix.casefold() not in ROM_PLATFORM:
                continue
            actual_digest = sha256_file(candidate)
            if actual_digest.casefold() == str(entry["sha256"]).casefold():
                hashes[actual_digest] = str(candidate.relative_to(resolved_root))
        except (OSError, ValueError, RuntimeError):
            # Stale, missing, outside-root, or unhashable manifest paths do not
            # reserve a digest. The library walk below independently verifies
            # files that still exist.
            continue
    if root.exists():
        for path in root.rglob("*"):
            if not path.is_file() or path.name == MANIFEST_NAME or any(p.startswith(".") for p in path.relative_to(root).parts):
                continue
            if path.suffix.casefold() not in ROM_PLATFORM:
                continue
            try:
                digest = sha256_file(path)
                hashes.setdefault(digest, str(path.relative_to(root)))
            except OSError:
                continue
    return hashes


def unique_target(directory: Path, filename: str) -> Path:
    filename = safe_filename(filename)
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    for number in range(2, 10000):
        candidate = directory / f"{stem} ({number}){suffix}"
        if not candidate.exists():
            return candidate
    raise OSError("Could not find a non-conflicting filename.")


def import_validated_file(
    source_path: Path,
    game_title: str,
    validation: Validation,
    source_info: dict[str, Any],
    root: Path,
    manifest: dict[str, Any],
    hashes: dict[str, str],
    original_url: str = "",
    archive_member: str = "",
    subfolder: str = "",
    extra_entry: dict[str, Any] | None = None,
) -> tuple[str, str]:
    if not validation.valid or validation.level not in {"structurally_valid"}:
        return "quarantined", validation.summary
    digest = sha256_file(source_path)
    if digest in hashes:
        return "duplicate", f"Identical bytes already exist at {hashes[digest]}"
    platform_dir = root / validation.platform
    if subfolder:
        platform_dir = platform_dir / safe_filename(subfolder)
    # New imports use one deterministic folder per game. Existing files are
    # never moved; deduplication still keys on exact SHA-256 bytes.
    platform_dir = platform_dir / safe_filename(game_title, "Untitled Game")
    platform_dir.mkdir(parents=True, exist_ok=True)
    filename = safe_filename(source_path.name)
    target = unique_target(platform_dir, filename)
    temp_target = target.with_name(target.name + f".{os.getpid()}.importing")
    old_manifest_bytes = (root / MANIFEST_NAME).read_bytes() if (root / MANIFEST_NAME).exists() else None
    try:
        shutil.copyfile(source_path, temp_target)
        if sha256_file(temp_target) != digest:
            raise OSError("Staged copy hash mismatch.")
        os.replace(temp_target, target)
        entry = {
            "title": game_title,
            "platform": validation.platform,
            "filename": target.name,
            "relative_path": str(target.relative_to(root)),
            "size_bytes": target.stat().st_size,
            "sha256": digest,
            "format_status": validation.level,
            "format_summary": validation.summary,
            "format_details": validation.details,
            "identity_status": str(source_info.get("identity_status") or ("matched_to_source_listing_not_content_proven" if source_info.get("source_id") else "local_filename_unconfirmed")),
            "source_authorization": "user_declared_authorized" if source_info.get("source_id") else "local_user_supplied",
            "source_label": source_info.get("source_label", "Local import"),
            "source_url": safe_report_url(original_url) if original_url else "",
            "archive_member": archive_member,
            "imported_at": now_iso(),
        }
        if extra_entry:
            entry.update(extra_entry)
        manifest.setdefault("entries", []).append(entry)
        save_manifest(root, manifest)
        hashes[digest] = str(target.relative_to(root))
        return "imported", f"Imported to {target}"
    except Exception:
        try:
            temp_target.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            if old_manifest_bytes is None:
                (root / MANIFEST_NAME).unlink(missing_ok=True)
            else:
                atomic_write(root / MANIFEST_NAME, old_manifest_bytes)
        except OSError:
            pass
        raise




# --------------------------- Local ROM patching ----------------------------

PATCH_OUTPUT_SUBFOLDER = "Patched"
PATCH_SUPPORTED = {".ips", ".bps", ".ups"}


class PatchError(ValueError):
    """A malformed, incompatible, or unsafe patch operation."""


def _decode_patch_vlv(data: bytes, position: int, limit: int) -> tuple[int, int]:
    """Decode byuu's variable-length integer used by BPS and UPS."""
    value = 0
    shift = 1
    for _ in range(10):
        if position >= limit:
            raise PatchError("Patch ended inside a variable-length integer.")
        byte = data[position]
        position += 1
        addition = (byte & 0x7F) * shift
        value += addition
        if value > 0xFFFFFFFFFFFFFFFF:
            raise PatchError("Patch integer exceeds the supported 64-bit range.")
        if byte & 0x80:
            return value, position
        shift <<= 7
        value += shift
        if shift > 0x10000000000000000 or value > 0xFFFFFFFFFFFFFFFF:
            raise PatchError("Patch integer is unreasonably large.")
    raise PatchError("Patch integer is longer than the supported 64-bit encoding.")


def _encode_patch_vlv(value: int) -> bytes:
    """Small encoder used only by deterministic local test fixtures."""
    if value < 0:
        raise ValueError("VLV cannot encode negative values.")
    output = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value == 0:
            output.append(byte | 0x80)
            return bytes(output)
        output.append(byte)
        value -= 1


def apply_ips_patch(source: bytes, patch: bytes, max_output_bytes: int) -> bytes:
    """Apply IPS records, including RLE and the 3-byte truncation extension."""
    if not patch.startswith(b"PATCH"):
        raise PatchError("IPS signature is missing (expected PATCH).")
    if len(patch) < 8:
        raise PatchError("IPS patch is too short.")
    output = bytearray(source)
    position = 5
    saw_eof = False
    record_count = 0
    while position + 3 <= len(patch):
        if patch[position:position + 3] == b"EOF":
            position += 3
            saw_eof = True
            break
        offset = int.from_bytes(patch[position:position + 3], "big")
        position += 3
        if position + 2 > len(patch):
            raise PatchError("IPS record is missing its 16-bit length.")
        length = int.from_bytes(patch[position:position + 2], "big")
        position += 2
        if length == 0:
            if position + 3 > len(patch):
                raise PatchError("IPS RLE record is truncated.")
            run_length = int.from_bytes(patch[position:position + 2], "big")
            value = patch[position + 2]
            position += 3
            if run_length == 0:
                raise PatchError("IPS RLE record has a zero-length run.")
            payload = bytes([value]) * run_length
        else:
            if position + length > len(patch):
                raise PatchError("IPS data record is truncated.")
            payload = patch[position:position + length]
            position += length
        end = offset + len(payload)
        if end > max_output_bytes or end > 0x1000000:
            raise PatchError("IPS record exceeds the configured output limit or IPS 24-bit address range.")
        if end > len(output):
            output.extend(b"\x00" * (end - len(output)))
        output[offset:end] = payload
        record_count += 1
        if record_count > 1_000_000:
            raise PatchError("IPS patch contains too many records.")
    if not saw_eof:
        raise PatchError("IPS EOF marker is missing.")
    # The optional IPS truncation extension is exactly three bytes after EOF.
    remaining = len(patch) - position
    if remaining == 3:
        new_size = int.from_bytes(patch[position:position + 3], "big")
        if new_size > max_output_bytes:
            raise PatchError("IPS truncation extension exceeds the configured output limit.")
        if new_size < len(output):
            del output[new_size:]
        elif new_size > len(output):
            output.extend(b"\x00" * (new_size - len(output)))
    elif remaining != 0:
        raise PatchError("IPS patch has unexpected bytes after EOF.")
    if not output:
        raise PatchError("IPS patch produced an empty output.")
    return bytes(output)


def apply_bps_patch(source: bytes, patch: bytes, max_output_bytes: int) -> tuple[bytes, dict[str, Any]]:
    """Apply BPS1 with source, target, and patch CRC32 validation."""
    if len(patch) < 16 or patch[:4] != b"BPS1":
        raise PatchError("BPS signature is missing or the patch is too short.")
    footer = len(patch) - 12
    expected_patch_crc = int.from_bytes(patch[-4:], "little")
    actual_patch_crc = zlib.crc32(patch[:-4]) & 0xFFFFFFFF
    if actual_patch_crc != expected_patch_crc:
        raise PatchError("BPS patch CRC32 mismatch; the patch may be damaged.")
    expected_source_crc = int.from_bytes(patch[footer:footer + 4], "little")
    expected_target_crc = int.from_bytes(patch[footer + 4:footer + 8], "little")
    actual_source_crc = zlib.crc32(source) & 0xFFFFFFFF
    if actual_source_crc != expected_source_crc:
        raise PatchError(
            f"Wrong base ROM: source CRC32 mismatch (expected {expected_source_crc:08X}, got {actual_source_crc:08X})."
        )
    position = 4
    source_size, position = _decode_patch_vlv(patch, position, footer)
    target_size, position = _decode_patch_vlv(patch, position, footer)
    metadata_size, position = _decode_patch_vlv(patch, position, footer)
    if source_size != len(source):
        raise PatchError(f"Wrong base ROM size: patch expects {source_size} bytes, supplied file has {len(source)}.")
    if target_size <= 0 or target_size > max_output_bytes:
        raise PatchError(f"BPS target size is outside the configured limit ({pretty_bytes(max_output_bytes)}).")
    if metadata_size > 1024 * 1024 or position + metadata_size > footer:
        raise PatchError("BPS metadata is truncated or exceeds the 1 MiB limit.")
    position += metadata_size
    output = bytearray()
    source_relative = 0
    target_relative = 0
    actions = 0

    def ensure_output_room(length: int) -> None:
        if length <= 0 or len(output) + length > target_size:
            raise PatchError("BPS action exceeds the declared target size.")

    while position < footer:
        action_value, position = _decode_patch_vlv(patch, position, footer)
        action = action_value & 3
        length = (action_value >> 2) + 1
        ensure_output_room(length)
        actions += 1
        if actions > 10_000_000:
            raise PatchError("BPS contains too many actions.")
        if action == 0:  # SourceRead: source at the current output offset.
            end = len(output) + length
            if end > len(source):
                raise PatchError("BPS SourceRead references beyond the base ROM.")
            output.extend(source[len(output):end])
        elif action == 1:  # TargetRead: literal bytes stored in the patch.
            if position + length > footer:
                raise PatchError("BPS TargetRead literal is truncated.")
            output.extend(patch[position:position + length])
            position += length
        elif action == 2:  # SourceCopy: signed relative source offset.
            relative, position = _decode_patch_vlv(patch, position, footer)
            delta = -(relative >> 1) if relative & 1 else (relative >> 1)
            source_relative += delta
            if source_relative < 0 or source_relative + length > len(source):
                raise PatchError("BPS SourceCopy references outside the base ROM.")
            output.extend(source[source_relative:source_relative + length])
            source_relative += length
        else:  # TargetCopy: references already-produced output; overlap is allowed.
            relative, position = _decode_patch_vlv(patch, position, footer)
            delta = -(relative >> 1) if relative & 1 else (relative >> 1)
            target_relative += delta
            if target_relative < 0 or target_relative >= len(output):
                raise PatchError("BPS TargetCopy references data not yet written.")
            for _ in range(length):
                if target_relative >= len(output):
                    raise PatchError("BPS TargetCopy references data not yet written.")
                output.append(output[target_relative])
                target_relative += 1
    if position != footer or len(output) != target_size:
        raise PatchError("BPS action stream did not end exactly at the declared target size.")
    actual_target_crc = zlib.crc32(output) & 0xFFFFFFFF
    if actual_target_crc != expected_target_crc:
        raise PatchError("BPS output CRC32 mismatch; patch application was rejected.")
    return bytes(output), {
        "source_crc32": f"{actual_source_crc:08X}",
        "target_crc32": f"{actual_target_crc:08X}",
        "patch_crc32": f"{actual_patch_crc:08X}",
        "patch_crc_verified": True,
        "source_crc_verified": True,
        "target_crc_verified": True,
        "actions": actions,
    }


def apply_ups_patch(source: bytes, patch: bytes, max_output_bytes: int) -> tuple[bytes, dict[str, Any]]:
    """Apply a forward UPS1 patch with all three CRC32 checks."""
    if len(patch) < 16 or patch[:4] != b"UPS1":
        raise PatchError("UPS signature is missing or the patch is too short.")
    footer = len(patch) - 12
    expected_patch_crc = int.from_bytes(patch[-4:], "little")
    actual_patch_crc = zlib.crc32(patch[:-4]) & 0xFFFFFFFF
    if actual_patch_crc != expected_patch_crc:
        raise PatchError("UPS patch CRC32 mismatch; the patch may be damaged.")
    expected_source_crc = int.from_bytes(patch[footer:footer + 4], "little")
    expected_target_crc = int.from_bytes(patch[footer + 4:footer + 8], "little")
    actual_source_crc = zlib.crc32(source) & 0xFFFFFFFF
    if actual_source_crc != expected_source_crc:
        raise PatchError(
            f"Wrong base ROM: source CRC32 mismatch (expected {expected_source_crc:08X}, got {actual_source_crc:08X})."
        )
    position = 4
    source_size, position = _decode_patch_vlv(patch, position, footer)
    target_size, position = _decode_patch_vlv(patch, position, footer)
    if source_size != len(source):
        raise PatchError(f"Wrong base ROM size: patch expects {source_size} bytes, supplied file has {len(source)}.")
    if target_size <= 0 or target_size > max_output_bytes:
        raise PatchError(f"UPS target size is outside the configured limit ({pretty_bytes(max_output_bytes)}).")
    output = bytearray(target_size)
    output[:min(len(source), target_size)] = source[:min(len(source), target_size)]
    cursor = 0
    hunk_count = 0
    maximum_position = max(source_size, target_size)
    while position < footer:
        skip, position = _decode_patch_vlv(patch, position, footer)
        cursor += skip
        if cursor > maximum_position:
            raise PatchError("UPS hunk starts beyond the source/target bounds.")
        hunk_count += 1
        if hunk_count > 10_000_000:
            raise PatchError("UPS contains too many difference hunks.")
        saw_terminator = False
        while position < footer:
            value = patch[position]
            position += 1
            if value == 0:
                saw_terminator = True
                cursor += 1  # The terminator represents the next unchanged byte.
                break
            if cursor < target_size:
                output[cursor] ^= value
            cursor += 1
            if cursor > maximum_position + 1:
                raise PatchError("UPS difference hunk exceeds source/target bounds.")
        if not saw_terminator:
            raise PatchError("UPS difference hunk is missing its zero terminator.")
    if position != footer:
        raise PatchError("UPS patch body did not end at its checksum footer.")
    actual_target_crc = zlib.crc32(output) & 0xFFFFFFFF
    if actual_target_crc != expected_target_crc:
        raise PatchError("UPS output CRC32 mismatch; patch application was rejected.")
    return bytes(output), {
        "source_crc32": f"{actual_source_crc:08X}",
        "target_crc32": f"{actual_target_crc:08X}",
        "patch_crc32": f"{actual_patch_crc:08X}",
        "patch_crc_verified": True,
        "source_crc_verified": True,
        "target_crc_verified": True,
        "difference_hunks": hunk_count,
    }


def apply_patch_bytes(source: bytes, patch: bytes, patch_format: str, max_output_bytes: int) -> tuple[bytes, dict[str, Any]]:
    patch_format = patch_format.casefold().lstrip(".")
    if patch_format == "ips":
        return apply_ips_patch(source, patch, max_output_bytes), {
            "source_crc_verified": False,
            "target_crc_verified": False,
            "patch_crc_verified": False,
            "note": "IPS has no built-in source, target, or patch checksum.",
        }
    if patch_format == "bps":
        if patch[:4] != b"BPS1":
            raise PatchError("File extension says BPS, but the BPS1 signature is missing.")
        return apply_bps_patch(source, patch, max_output_bytes)
    if patch_format == "ups":
        if patch[:4] != b"UPS1":
            raise PatchError("File extension says UPS, but the UPS1 signature is missing.")
        return apply_ups_patch(source, patch, max_output_bytes)
    raise PatchError("Supported patch formats are IPS, BPS, and UPS. xdelta/PPF are not implemented.")


def apply_local_patch(config: dict[str, Any]) -> None:
    """Apply one local IPS/BPS/UPS patch and import a validated patched copy."""
    base_raw = input("Base game file path: ").strip().strip('"')
    patch_raw = input("Patch file path (.ips/.bps/.ups): ").strip().strip('"')
    if not base_raw or not patch_raw:
        print("Both a base game and a patch file are required. Nothing was changed.")
        return
    base_path = Path(os.path.expandvars(base_raw)).expanduser()
    patch_path = Path(os.path.expandvars(patch_raw)).expanduser()
    try:
        if not base_path.is_file() or not patch_path.is_file():
            raise PatchError("Base game or patch file does not exist.")
        patch_format = patch_path.suffix.casefold().lstrip(".")
        if "." + patch_format not in PATCH_SUPPORTED:
            raise PatchError("This build supports local IPS, BPS, and UPS patches only.")
        max_rom = int(config.get("max_patch_rom_mb", 256)) * 1024 * 1024
        max_patch = int(config.get("max_patch_size_mb", 64)) * 1024 * 1024
        if base_path.stat().st_size <= 0 or base_path.stat().st_size > max_rom:
            raise PatchError(f"Base ROM must be between 1 byte and {pretty_bytes(max_rom)}.")
        if patch_path.stat().st_size <= 0 or patch_path.stat().st_size > max_patch:
            raise PatchError(f"Patch must be between 1 byte and {pretty_bytes(max_patch)}.")
        base_validation = validate_rom(base_path)
        if not base_validation.valid or base_validation.level != "structurally_valid":
            raise PatchError(f"Base ROM did not pass structural validation: {base_validation.summary}")
        base_bytes = base_path.read_bytes()
        patch_bytes = patch_path.read_bytes()
        base_hash = hashlib.sha256(base_bytes).hexdigest()
        ips_base_confirmation = "crc32_verified_by_patch"
        if patch_format == "ips":
            print("IPS has no built-in base-ROM checksum. A wrong revision can produce a broken game.")
            expected = input("Expected base SHA-256 from patch instructions (optional): ").strip().casefold()
            if expected:
                if not re.fullmatch(r"[0-9a-f]{64}", expected) or expected != base_hash:
                    raise PatchError("The base ROM SHA-256 does not match the supplied expected hash.")
                ips_base_confirmation = "sha256_matched_patch_author_reference"
            else:
                confirmation = input("Confirm the base ROM revision matches the patch creator's instructions? Type YES: ").strip()
                if confirmation != "YES":
                    print("Patch cancelled. The original base ROM was not changed.")
                    return
                ips_base_confirmation = "user_confirmed_patch_instructions_no_hash"
        output_bytes, checksum_info = apply_patch_bytes(base_bytes, patch_bytes, patch_format, max_rom)
        title_default = patch_path.stem
        patched_title = input(f"Patched game title [{title_default}]: ").strip() or title_default
        output_name = safe_filename(f"{patched_title} [Patched]{base_path.suffix.casefold()}")
        STAGING_DIR.mkdir(parents=True, exist_ok=True)
        stage_dir = STAGING_DIR / f"patch_{os.getpid()}_{int(time.time() * 1000)}"
        stage_dir.mkdir(parents=True, exist_ok=False)
        stage_path = stage_dir / output_name
        try:
            with stage_path.open("xb") as stream:
                stream.write(output_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            output_validation = validate_rom(stage_path)
            if not output_validation.valid or output_validation.level != "structurally_valid":
                raise PatchError(f"Patched output failed ROM validation: {output_validation.summary}")
            root = library_root(config)
            root.mkdir(parents=True, exist_ok=True)
            manifest = load_manifest(root)
            hashes = existing_hashes(root, manifest)
            patch_hash = hashlib.sha256(patch_bytes).hexdigest()
            out_hash = hashlib.sha256(output_bytes).hexdigest()
            extra = {
                "variant_type": "rom_hack_or_translation_patched_locally",
                "patch_format": patch_format.upper(),
                "patch_filename": patch_path.name,
                "patch_sha256": patch_hash,
                "base_filename": base_path.name,
                "base_sha256": base_hash,
                "patched_output_sha256": out_hash,
                "patch_checksums": checksum_info,
                "ips_base_revision_confirmation": ips_base_confirmation if patch_format == "ips" else "not_applicable",
                "patched_from_local_user_supplied_base": True,
            }
            local_info = {
                "source_label": "Local patch applied to user-supplied base ROM",
                "identity_status": "derived_from_user_supplied_base_and_patch_not_independently_identified",
            }
            status, message = import_validated_file(
                stage_path,
                patched_title,
                output_validation,
                local_info,
                root,
                manifest,
                hashes,
                subfolder=PATCH_OUTPUT_SUBFOLDER,
                extra_entry=extra,
            )
            stamp = report_stamp()
            report_path = REPORT_DIR / f"patch_apply_{stamp}.json"
            report = {
                "status": status,
                "message": message,
                "base_file": str(base_path),
                "base_sha256": base_hash,
                "patch_file": str(patch_path),
                "patch_format": patch_format.upper(),
                "patch_sha256": patch_hash,
                "output_sha256": out_hash,
                "output_title": patched_title,
                "output_platform": output_validation.platform,
                "validation": {"level": output_validation.level, "summary": output_validation.summary, "details": output_validation.details},
                "patch_checksums": checksum_info,
                "ips_base_revision_confirmation": ips_base_confirmation if patch_format == "ips" else "not_applicable",
                "generated_at": now_iso(),
            }
            atomic_json(report_path, report)
            print(f"\nPatch result: {status.upper()} — {message}")
            print(f"Base SHA-256:  {base_hash}")
            print(f"Patch SHA-256: {patch_hash}")
            print(f"Output SHA-256: {out_hash}")
            print(f"Patch report: {report_path}")
            print("The supplied base ROM and patch file were not modified.")
        finally:
            stage_path.unlink(missing_ok=True)
            try:
                stage_dir.rmdir()
            except OSError:
                pass
    except (OSError, PatchError, zipfile.BadZipFile) as exc:
        print(f"Patch not applied: {type(exc).__name__}: {exc}")
        print("The original base ROM and patch file were not modified.")



# ------------------------------- Workflows ---------------------------------


def scan_sources_static(config: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    wishlist = load_wishlist()
    if not wishlist:
        print("Your wishlist is empty. Add titles to data/wishlist.json first.")
        return 0, []
    raw = load_json(SOURCES_PATH, {"sources": []})
    sources = [s for s in raw.get("sources", []) if isinstance(s, dict) and s.get("enabled", True)]
    if not sources:
        print("No sources saved. Use menu option 1 to add a source.")
        return 0, []
    fetcher = SafeFetcher(config.get("request_timeout_seconds", 20))
    all_new: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    old = load_json(DISCOVERIES_PATH, {"candidates": []})
    prior = {c.get("url"): c for c in old.get("candidates", []) if isinstance(c, dict)}
    for source in sources:
        print(f"\nScanning: {source.get('label', source.get('url'))}")
        found, summary = discover_source(source, wishlist, config, fetcher)
        summaries.append(summary)
        if summary.get("status") in {"failed", "blocked"}:
            print(f"  {summary.get('status', 'failed').replace('_', ' ').title()}: {summary.get('reason', summary.get('interpretation', 'see report'))}")
        else:
            print(f"  Status: {summary.get('status')} | Pages: {summary.get('pages_scanned', 0)} | Links: {summary.get('links_found', 0)} | Direct files: {summary.get('direct_file_links_seen', 0)} | Matched: {len(found)}")
            print(f"  Diagnosis: {summary.get('interpretation', '')}")
            if summary.get("external_intermediate_links_not_followed"):
                print(f"  External download/intermediate links not followed: {summary['external_intermediate_links_not_followed']}")
            if (
                summary.get("page_limit_reached")
                or summary.get("depth_limit_reached")
                or summary.get("queue_limit_reached")
            ):
                print("  Note: a crawl safety limit was reached; this scan is partial. Inspect the report for queued URLs, sitemap seeds, and depth skips.")
            for warning in summary.get("bootstrap_errors", [])[:2]:
                print(f"  Sitemap/bootstrap warning: {warning}")
        for candidate in found:
            previous = prior.get(candidate["url"])
            if previous and previous.get("status") in {"imported", "duplicate", "rejected", "quarantined"}:
                candidate["status"] = previous["status"]
                candidate["result"] = previous.get("result", "")
            prior[candidate["url"]] = candidate
            all_new.append(candidate)
    candidates = list(prior.values())
    atomic_json(DISCOVERIES_PATH, {"candidates": candidates, "updated_at": now_iso()})
    matched_keys: set[str] = set()
    for candidate in all_new:
        matched_keys.update(wishlist_identity_keys({"id": candidate.get("game_id", ""), "title": candidate.get("game_title", ""), "platform": candidate.get("platform_hint", "")}))
    wishlist_unmatched = [g["title"] + (f" [{g.get('platform')}]" if g.get("platform") else "") for g in wishlist if not (wishlist_identity_keys(g) & matched_keys)]
    report_path = REPORT_DIR / f"discovery_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    atomic_json(report_path, {
        "summaries": summaries,
        "candidate_count": len(all_new),
        "wishlist_total": len(wishlist),
        "wishlist_matched": len(wishlist) - len(wishlist_unmatched),
        "wishlist_unmatched_this_scan": wishlist_unmatched,
        "wishlist_identity_note": "Wishlist entries are keyed by stable ID, or normalized title plus platform; same-title multi-platform releases remain distinct.",
        "generated_at": now_iso(),
    })
    pending = [c for c in candidates if c.get("status") in {"discovered", "failed"}
               and c.get("confidence", 0) >= 85
               and c.get("distribution_type") in AUTO_DISTRIBUTABLE_TYPES]
    print(f"\nWishlist coverage this scan: {len(wishlist) - len(wishlist_unmatched)}/{len(wishlist)} titles")
    print(f"Total saved candidates: {len(candidates)} | High-confidence pending: {len(pending)}")
    print(f"Discovery report (includes unmatched wishlist titles): {report_path}")
    return len(pending), summaries


def scan_sources(config: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Use the deterministic free scanner by default; never invoke a paid API implicitly."""
    return scan_sources_static(config)


def _candidate_file_type(candidate: dict[str, Any]) -> str:
    try:
        parsed = urllib.parse.urlsplit(str(candidate.get("url", "")))
        return Path(urllib.parse.unquote(parsed.path)).suffix.casefold()
    except (TypeError, ValueError):
        return ""


def _download_candidate_block_reason(
    candidate: dict[str, Any],
    authorized_source_ids: set[str],
    approved_hosts: set[str],
    wishlist_by_key: dict[str, dict[str, Any]],
) -> str:
    """Recheck a mutable discovery record against current authority before downloading."""
    if not isinstance(candidate, dict):
        return "Discovery record is not an object."
    if str(candidate.get("source_id", "")) not in authorized_source_ids:
        return "The listing source is no longer enabled and authorized."
    try:
        url = str(candidate.get("url", "")).strip()
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme not in {"http", "https"} or not host or parsed.username
                or parsed.password or parsed.fragment or has_sensitive_query(url)):
            return "The saved file URL is malformed or contains credentials/sensitive query data."
    except (TypeError, ValueError):
        return "The saved file URL is malformed."
    if not approved_hosts or not any(_host_matches_root(host, root) for root in approved_hosts):
        return "The file host is not covered by a current enabled/authorized source."
    ext = Path(urllib.parse.unquote(parsed.path)).suffix.casefold()
    if ext not in DOWNLOAD_EXTENSIONS:
        return "The URL does not end in a supported direct game-file/archive extension."
    stored_ext = str(candidate.get("extension", ext)).casefold()
    if stored_ext != ext:
        return "The saved extension does not match the URL extension."
    filename = safe_filename(Path(urllib.parse.unquote(parsed.path)).name)
    if not filename or str(candidate.get("filename", "")).casefold() != filename.casefold():
        return "The saved filename does not match the direct file URL."
    try:
        confidence = int(candidate.get("confidence", 0))
    except (TypeError, ValueError, OverflowError):
        return "The candidate confidence score is invalid."
    if isinstance(candidate.get("confidence"), bool) or not 85 <= confidence <= 100:
        return "The candidate does not meet the high-confidence threshold."
    game = wishlist_by_key.get(str(candidate.get("wishlist_key", "")))
    if not isinstance(game, dict):
        return "The candidate no longer maps to a current wishlist entry."
    if normalize_text(str(candidate.get("game_title", ""))) != normalize_text(str(game.get("title", ""))):
        return "The candidate title does not match the canonical wishlist entry."
    canonical_id = str(game.get("id", "")).strip()
    if canonical_id and str(candidate.get("game_id", "")).strip() != canonical_id:
        return "The candidate game ID does not match the canonical wishlist entry."
    canonical_distribution_type = str(game.get("distribution_type", "unspecified")).casefold().strip()
    if canonical_distribution_type not in AUTO_DISTRIBUTABLE_TYPES:
        return "Automatic downloads are disabled for this canonical wishlist entry."
    if candidate.get("candidate_origin") == "authorized_distribution_manifest":
        if candidate.get("redistribution_allowed") is not True:
            return "Publisher manifest does not explicitly permit redistribution."
        if candidate.get("rights_confirmation_version") != 1:
            return "The publisher-manifest rights review is missing or outdated."
        if str(candidate.get("distribution_type", "")).casefold().strip() != canonical_distribution_type:
            return "Publisher manifest distribution type does not match the canonical wishlist permission."
        if not str(candidate.get("rights_holder", "")).strip() or not str(candidate.get("license_id", "")).strip():
            return "Publisher manifest lacks a rights holder or licence ID."
        try:
            license_url = urllib.parse.urlsplit(str(candidate.get("license_url", "")))
            expected_size = candidate.get("expected_size_bytes")
            expected_sha256 = str(candidate.get("expected_sha256", "")).casefold()
            manifest_sha256 = str(candidate.get("manifest_sha256", "")).casefold()
        except (TypeError, ValueError):
            return "Publisher manifest integrity metadata is malformed."
        if (license_url.scheme.casefold() != "https" or not license_url.hostname
                or has_sensitive_query(str(candidate.get("license_url", "")))):
            return "Publisher manifest licence URL must be a public HTTPS reference."
        if (isinstance(expected_size, bool) or not isinstance(expected_size, int)
                or expected_size <= 0 or expected_size > 4 * 1024 * 1024 * 1024):
            return "Publisher manifest expected size is invalid."
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            return "Publisher manifest expected SHA-256 is invalid."
        if not re.fullmatch(r"[0-9a-f]{64}", manifest_sha256):
            return "Publisher manifest content SHA-256 is invalid."
        if urllib.parse.urlsplit(url).scheme.casefold() != "https":
            return "Publisher-authorized file URLs must use HTTPS."
    game_platform = platform_group(str(game.get("platform", "")))
    file_platform = platform_group(ROM_PLATFORM.get(ext, ""))
    if game_platform and file_platform and file_platform not in {game_platform, "DiscImage"}:
        return "The file extension does not match the canonical wishlist platform."
    return ""


def _eligible_download_candidates(
    candidates: list[Any],
    source_rows: list[Any],
    wishlist: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int, set[str]]:
    """Apply the exact download-time eligibility checks for both menu and processor."""
    authorized_source_ids: set[str] = set()
    approved_hosts: set[str] = set()
    for source in source_rows if isinstance(source_rows, list) else []:
        if not isinstance(source, dict) or not source.get("authorized_by_user") or not source.get("enabled", True):
            continue
        source_id = str(source.get("id", "")).strip()
        try:
            source_parsed = urllib.parse.urlsplit(str(source.get("url", "")).strip())
            source_host = source_parsed.hostname or ""
        except ValueError:
            continue
        if (source_id and source_parsed.scheme in {"http", "https"} and source_host
                and not source_parsed.username and not source_parsed.password
                and not has_sensitive_query(str(source.get("url", "")))):
            if (source.get("source_kind") == "authorized_distribution_manifest"
                    and (source.get("rights_review_confirmed") is not True
                         or source.get("rights_confirmation_version") != 1)):
                continue
            authorized_source_ids.add(source_id)
            approved_hosts.add(source_host.casefold().rstrip("."))
            asset_hosts = source.get("asset_hosts", [])
            if isinstance(asset_hosts, list):
                for asset_host in asset_hosts:
                    candidate_host = str(asset_host).casefold().rstrip(".").strip()
                    if candidate_host and len(candidate_host) <= 253 and not any(
                        char in candidate_host for char in "/\\@?#"
                    ):
                        approved_hosts.add(candidate_host)

    wishlist_by_key = {wishlist_entry_key(game): game for game in wishlist}
    pending: list[dict[str, Any]] = []
    held = 0
    for candidate in candidates:
        if not isinstance(candidate, dict) or candidate.get("status") not in {"discovered", "failed"}:
            continue
        try:
            score = int(candidate.get("confidence", 0))
        except (TypeError, ValueError, OverflowError):
            held += 1
            continue
        if score < 85:
            continue
        reason = _download_candidate_block_reason(
            candidate, authorized_source_ids, approved_hosts, wishlist_by_key,
        )
        if reason:
            held += 1
            continue
        pending.append(candidate)
    return pending, held, approved_hosts


def _latest_catalog_report_summary() -> dict[str, Any] | None:
    """Read the newest catalog checkpoint without confusing it with download candidates."""
    report_paths = sorted(REPORT_DIR.glob("catalog_discovery_*.json"))
    if not report_paths:
        return None
    report = load_json(report_paths[-1], None)
    if not isinstance(report, dict) or report.get("mode") != "catalog_metadata_only":
        return None

    try:
        total = int(report.get("wishlist_total"))
        matched = int(report.get("catalog_matches_this_scan", report.get("wishlist_matched")))
    except (TypeError, ValueError, OverflowError):
        return None
    if isinstance(report.get("wishlist_total"), bool) or isinstance(
        report.get("catalog_matches_this_scan", report.get("wishlist_matched")), bool
    ):
        return None
    if total <= 0 or matched < 0 or matched > total:
        return None

    references = report.get("catalog_references_this_scan")
    try:
        references = int(references) if references is not None else None
    except (TypeError, ValueError, OverflowError):
        references = None
    if references is not None and references < 0:
        references = None

    return {
        "wishlist_total": total,
        "wishlist_matched": matched,
        "catalog_references": references,
        "scan_status": str(report.get("scan_status", "checkpoint")),
    }


def _archive_candidate_status(
    imported_count: int,
    duplicate_count: int,
    quarantined_count: int,
    member_count: int,
) -> str:
    """Summarize extracted archive members without calling duplicates quarantined."""
    if imported_count > 0:
        return "imported"
    if member_count > 0 and duplicate_count == member_count:
        return "duplicate"
    return "quarantined"


def process_downloads(config: dict[str, Any]) -> None:
    root = library_root(config)
    root.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(root)
    hashes = existing_hashes(root, manifest)
    state = load_json(DISCOVERIES_PATH, {"candidates": []})
    candidates = state.get("candidates", []) if isinstance(state, dict) else []
    if not isinstance(candidates, list):
        candidates = []
    source_state = load_json(SOURCES_PATH, {"sources": []})
    source_rows = source_state.get("sources", []) if isinstance(source_state, dict) else []
    wishlist = load_wishlist()
    from nuge_distribution import load_sources as load_distribution_sources, refresh_queued_candidates
    distribution_sources = load_distribution_sources(sys.modules[__name__])
    candidates, refreshed_summaries = refresh_queued_candidates(
        sys.modules[__name__], candidates, wishlist, config,
    )
    if any(
        isinstance(item, dict) and item.get("candidate_origin") == "authorized_distribution_manifest"
        for item in candidates
    ):
        state["candidates"] = candidates
        state["updated_at"] = now_iso()
        atomic_json(DISCOVERIES_PATH, state)
    all_source_rows = list(source_rows if isinstance(source_rows, list) else []) + distribution_sources
    pending, held, approved_hosts = _eligible_download_candidates(candidates, all_source_rows, wishlist)
    if refreshed_summaries:
        print("Revalidated queued publisher-manifest entries against the current HTTPS manifest.")
    if not pending:
        print("No eligible direct-file downloads are queued.")
        if held:
            print(f"Held {held} saved candidate(s) because current source authorization, wishlist identity, platform, or URL checks did not pass.")
        if str(config.get("free_discovery_engine", "catalog_first")).strip().casefold() == "catalog_first":
            try:
                catalog_summary = _latest_catalog_report_summary()
            except Exception:
                catalog_summary = None
            if catalog_summary:
                detail = (
                    f"Latest catalog scan: {catalog_summary['wishlist_matched']:,}/"
                    f"{catalog_summary['wishlist_total']:,} exact-title matches"
                )
                if catalog_summary["catalog_references"] is not None:
                    detail += f"; {catalog_summary['catalog_references']:,} page references"
                status = catalog_summary["scan_status"]
                if status == "in_progress":
                    detail += " (last checkpoint; scan may have been interrupted)"
                elif status == "completed_with_source_warnings":
                    detail += " (completed with source limitations)"
                elif status == "complete":
                    detail += " (complete)"
                else:
                    detail += " (completion status not recorded)"
                print(detail + ".")
            print("The free catalog scanner stores public page references only. It does not collect game-file URLs or add catalog pages to the direct-file download queue.")
        print("To add game files already on your device, choose menu option 9: Import local files from a folder.")
        return
    if held:
        print(f"Held {held} saved candidate(s) pending current authorization/identity checks.")
    print(f"Eligible candidates: {len(pending)}")
    print("Only direct file links are processed. Interstitial pages, login gates and CAPTCHA pages are not bypassed.")
    confirm = input("Process this batch? [y/N]: ").strip().casefold()
    if confirm != "y":
        print("Batch cancelled; nothing downloaded.")
        return
    fetcher = SafeFetcher(config.get("request_timeout_seconds", 20), allowed_hosts=approved_hosts)
    try:
        max_download_mb = int(config.get("max_download_mb", 1024))
    except (TypeError, ValueError, OverflowError):
        max_download_mb = 1024
    max_download = max(1, min(max_download_mb, 4096)) * 1024 * 1024
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    batch_rows: list[dict[str, Any]] = []
    for number, candidate in enumerate(pending, 1):
        if number > 1:
            time.sleep(max(0.0, min(float(config.get("request_delay_ms", 350)) / 1000.0, 5.0)))
        label = f"{candidate.get('game_title')} ({candidate.get('filename')})"
        print(f"[{number}/{len(pending)}] {label}")
        ext = _candidate_file_type(candidate)
        temp_path: Path | None = None
        download_dir: Path | None = None
        extraction_dirs: set[Path] = set()
        candidate["status"] = "downloading"
        try:
            if ext not in DOWNLOAD_EXTENSIONS:
                raise SafeNetworkError("Unsupported file extension; skipped.")
            download_dir = Path(tempfile.mkdtemp(prefix="download_", dir=str(STAGING_DIR)))
            temp_path = download_dir / ("payload.part" + ext)
            candidate_fetcher = fetcher
            if candidate.get("candidate_origin") == "authorized_distribution_manifest":
                from nuge_distribution import make_download_fetcher
                candidate_fetcher = make_download_fetcher(
                    sys.modules[__name__], approved_hosts, int(config.get("request_timeout_seconds", 20)),
                )
            result = candidate_fetcher.fetch_to_path(candidate["url"], temp_path, max_download)
            candidate["final_url"] = safe_report_url(result.final_url)
            if candidate.get("candidate_origin") == "authorized_distribution_manifest":
                from nuge_distribution import verify_download
                candidate["download_sha256"] = verify_download(sys.modules[__name__], candidate, temp_path)
            if ext in ARCHIVE_EXTENSIONS:
                members, warnings = extract_zip_safely(temp_path, STAGING_DIR, config)
                extraction_dirs.update(member.path.parent for member in members)
                if candidate.get("candidate_origin") == "authorized_distribution_manifest":
                    from nuge_distribution import verify_archive_members
                    try:
                        verify_archive_members(sys.modules[__name__], candidate, members)
                    except Exception as exc:
                        raise SafeNetworkError(f"Publisher ZIP-member verification failed: {exc}") from exc
                if warnings:
                    for warning in warnings[:5]:
                        print("  Archive: " + warning)
                imported_count = 0
                duplicate_count = 0
                quarantined_count = 0
                wishlist = load_wishlist()
                if not members:
                    reason = "Archive contained no supported game files or could not be extracted safely. " + " ".join(warnings[:3])
                    archive_validation = Validation(True, "Archive", "archive_unresolved", reason.strip(), warnings[:5])
                    quarantine_file(temp_path, candidate["game_title"], archive_validation, candidate, root, result.final_url)
                for member in members:
                    validation = validate_rom(member.path)
                    member_match, _, member_evidence = match_game("", Path(member.original_name).name, "", wishlist)
                    if member_match and str(member_match.get("distribution_type", "unspecified")).casefold() not in AUTO_DISTRIBUTABLE_TYPES:
                        validation = Validation(True, validation.platform, "content_scope_blocked", "Archive member matches a wishlist entry that is not approved for automatic web distribution.", [member_evidence, "The extracted member was kept out of the permanent library."])
                    elif len(members) > 1 and not member_match:
                        validation = Validation(True, validation.platform, "identity_unconfirmed", "Multi-game archive member could not be matched to a distinct wishlist title.", [member_evidence])
                    elif len(members) == 1 and member_match and normalize_text(member_match["title"]) != normalize_text(candidate["game_title"]):
                        validation = Validation(True, validation.platform, "identity_conflict", f"Archive listing says '{candidate['game_title']}', but member filename matches '{member_match['title']}'.", [member_evidence])
                    elif validation.level == "structurally_valid" and validation.valid and config.get("auto_import_structurally_valid", True):
                        resolved_title = member_match["title"] if member_match else candidate["game_title"]
                        from nuge_distribution import manifest_import_metadata
                        status, message = import_validated_file(
                            member.path, resolved_title, validation, candidate, root, manifest, hashes,
                            result.final_url, member.original_name,
                            extra_entry=manifest_import_metadata(candidate),
                        )
                        print(f"  {status.upper()}: {member.path.name} — {message}")
                        imported_count += status == "imported"
                        duplicate_count += status == "duplicate"
                        quarantined_count += status == "quarantined"
                        continue
                    quarantine_file(member.path, candidate["game_title"], validation, candidate, root, result.final_url)
                    quarantined_count += 1
                    print(f"  QUARANTINED: {member.path.name} — {validation.summary}")
                candidate["status"] = _archive_candidate_status(
                    imported_count, duplicate_count, quarantined_count, len(members),
                )
                candidate["result"] = (
                    f"{imported_count} member(s) imported; {duplicate_count} duplicate(s); "
                    f"{quarantined_count} quarantined."
                    if members else
                    "Archive preserved in quarantine because no supported game files were extracted."
                )
                # Extraction folders are cleaned in the per-candidate finally
                # block, so failures cannot leave staging debris and parallel
                # NUGE instances cannot delete each other's work directories.
            else:
                validation = validate_rom(temp_path)
                if validation.valid and validation.level == "structurally_valid" and config.get("auto_import_structurally_valid", True):
                    filename_match, _, filename_evidence = match_game("", candidate["filename"], "", load_wishlist())
                    if filename_match and normalize_text(filename_match["title"]) != normalize_text(candidate["game_title"]):
                        validation = Validation(True, validation.platform, "identity_conflict", f"Listing says '{candidate['game_title']}', but downloaded filename matches '{filename_match['title']}'.", [filename_evidence])
                        quarantine_file(temp_path, candidate["game_title"], validation, candidate, root, result.final_url)
                        candidate["status"] = "quarantined"
                        candidate["result"] = validation.summary
                        print(f"  QUARANTINED: {validation.summary}")
                    else:
                        named = temp_path.with_name(safe_filename(candidate["filename"]))
                        os.replace(temp_path, named)
                        resolved_title = filename_match["title"] if filename_match else candidate["game_title"]
                        from nuge_distribution import manifest_import_metadata
                        status, message = import_validated_file(
                            named, resolved_title, validation, candidate, root, manifest, hashes,
                            result.final_url, extra_entry=manifest_import_metadata(candidate),
                        )
                        named.unlink(missing_ok=True)
                        candidate["status"] = status
                        candidate["result"] = message
                        print(f"  {status.upper()}: {message}")
                else:
                    quarantine_file(temp_path, candidate["game_title"], validation, candidate, root, result.final_url)
                    candidate["status"] = "quarantined" if validation.valid else "rejected"
                    candidate["result"] = validation.summary
                    print(f"  {candidate['status'].upper()}: {validation.summary}")
            candidate["processed_at"] = now_iso()
        except Exception as exc:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            candidate["status"] = "failed"
            candidate["result"] = f"{type(exc).__name__}: {exc}"
            candidate["processed_at"] = now_iso()
            print(f"  FAILED: {exc}")
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            for extraction_dir in extraction_dirs:
                shutil.rmtree(extraction_dir, ignore_errors=True)
            if download_dir is not None:
                shutil.rmtree(download_dir, ignore_errors=True)
        batch_row = {k: candidate.get(k, "") for k in ("game_title", "filename", "extension", "platform_hint", "source_label", "confidence", "evidence", "status", "result")}
        batch_row["url"] = safe_report_url(str(candidate.get("url", "")))
        batch_rows.append(batch_row)
        atomic_json(DISCOVERIES_PATH, {"candidates": candidates, "updated_at": now_iso()})
    write_batch_report(batch_rows)
    print(f"\nFinished. Permanent library: {root}")


def quarantine_file(path: Path, title: str, validation: Validation, candidate: dict[str, Any], root: Path, original_url: str = "") -> None:
    quarantine = root / "_Quarantine"
    quarantine.mkdir(parents=True, exist_ok=True)
    if path.exists():
        name = safe_filename(path.name)
        target = unique_target(quarantine, name)
        # Preserve the suspect file for inspection; never make it appear in a console folder.
        os.replace(path, target)
    else:
        target = None
    log = load_json(quarantine / "quarantine-manifest.json", {"items": []})
    log.setdefault("items", []).append({
        "title": title,
        "filename": target.name if target else path.name,
        "path": str(target) if target else "",
        "sha256": sha256_file(target) if target and target.is_file() else "",
        "validation_level": validation.level,
        "validation_summary": validation.summary,
        "details": validation.details,
        "source": candidate.get("source_label", ""),
        "url": safe_report_url(original_url) if original_url else "",
        "created_at": now_iso(),
    })
    atomic_json(quarantine / "quarantine-manifest.json", log)


def _csv_safe_value(value: Any) -> Any:
    """Neutralize spreadsheet formulas in untrusted text while preserving numbers."""
    if not isinstance(value, str):
        return value
    probe = value.lstrip(" \\t\\r\\n\\v\\f\\x00\\ufeff")
    if probe[:1] in {"=", "+", "-", "@"}:
        return "'" + value
    return value


def _csv_safe_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: _csv_safe_value(value) for key, value in row.items()}


def write_batch_report(rows: list[dict[str, Any]]) -> None:
    stamp = report_stamp()
    csv_path = REPORT_DIR / f"batch_{stamp}.csv"
    txt_path = REPORT_DIR / f"batch_{stamp}.txt"
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0].keys()) if rows else ["status", "result"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(_csv_safe_row(row) for row in rows)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get("status", "unknown")] = counts.get(row.get("status", "unknown"), 0) + 1
    with txt_path.open("w", encoding="utf-8") as stream:
        stream.write("NUGE COLLECTION TOOL — BATCH REPORT\n")
        stream.write("=" * 44 + "\n")
        stream.write(f"Generated: {now_iso()}\n\n")
        stream.write(f"Candidates processed: {len(rows)}\n")
        for status, count in sorted(counts.items()):
            stream.write(f"{status}: {count}\n")
        stream.write("\nDETAILS\n-------\n")
        for row in rows:
            stream.write(f"\n{row.get('game_title')} — {row.get('filename')}\n")
            stream.write(f"  Status: {row.get('status')}\n")
            stream.write(f"  Result: {row.get('result')}\n")
            stream.write(f"  Source: {row.get('source_label')}\n")
    print(f"Reports: {csv_path.name} and {txt_path.name}")


def import_local_folder(config: dict[str, Any]) -> None:
    """Safely validate and organize user-supplied local ROMs/ZIPs without network access."""
    raw_path = input("Folder containing your own game files: ").strip().strip('"')
    if not raw_path:
        print("No folder entered.")
        return
    source_root = Path(os.path.expandvars(raw_path)).expanduser()
    try:
        source_root = source_root.resolve(strict=True)
    except OSError as exc:
        print(f"Folder could not be opened: {exc}")
        return
    if not source_root.is_dir():
        print("The selected path is not a folder.")
        return
    target_root = library_root(config).resolve()
    if source_root == target_root or target_root in source_root.parents:
        print("Choose a source folder outside the managed library to avoid re-importing the library into itself.")
        return

    files: list[Path] = []
    for path in source_root.rglob("*"):
        if not path.is_file():
            continue
        try:
            resolved = path.resolve(strict=True)
            if target_root == resolved or target_root in resolved.parents:
                continue
            relative_parts = path.relative_to(source_root).parts
            if any(part.startswith(".") or part.casefold() in {"_quarantine", "quarantine", "staging", "node_modules", "__pycache__"} for part in relative_parts):
                continue
            if path.suffix.casefold() in set(ROM_PLATFORM) | ARCHIVE_EXTENSIONS:
                files.append(path)
        except OSError:
            continue
    files.sort(key=lambda x: str(x).casefold())
    if not files:
        print("No supported local game-file extensions were found in that folder.")
        return

    root = library_root(config)
    root.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(root)
    hashes = existing_hashes(root, manifest)
    wishlist = load_wishlist()
    local_info = {"source_label": "Local user-supplied files", "source_id": "", "identity_status": "local_import_identity_not_content_proven"}
    rows: list[dict[str, Any]] = []
    imported = duplicate = quarantined = rejected = 0
    max_file = int(config.get("max_download_mb", 1024)) * 1024 * 1024
    for number, path in enumerate(files, 1):
        print(f"[{number}/{len(files)}] {path.name}")
        try:
            if path.stat().st_size > max_file and path.suffix.casefold() != ".zip":
                raise ValueError(f"File exceeds configured limit ({pretty_bytes(max_file)}).")
            if path.suffix.casefold() == ".zip":
                members, warnings = extract_zip_safely(path, STAGING_DIR, config)
                if warnings:
                    for warning in warnings[:3]:
                        print("  Archive: " + warning)
                if not members:
                    quarantined += 1
                    rows.append({"file": str(path), "title": path.stem, "platform": "", "status": "quarantined", "reason": "No supported, safely extracted game members. " + " ".join(warnings[:2])})
                    continue
                for member in members:
                    validation = validate_rom(member.path)
                    game, _, evidence = match_game("", Path(member.original_name).name, "", wishlist)
                    title = game["title"] if game else Path(member.original_name).stem
                    if validation.valid and validation.level == "structurally_valid":
                        local_info["identity_status"] = "local_filename_match_not_content_proven" if game else "local_filename_unconfirmed"
                        status, message = import_validated_file(member.path, title, validation, local_info, root, manifest, hashes, archive_member=member.original_name)
                    else:
                        status, message = "quarantined", validation.summary
                        quarantine_file(member.path, title, validation, {"game_title": title, "source_label": "Local user-supplied files"}, root)
                    imported += status == "imported"
                    duplicate += status == "duplicate"
                    quarantined += status == "quarantined"
                    rows.append({"file": str(path), "member": member.original_name, "title": title, "platform": validation.platform, "status": status, "reason": message or evidence})
                    print(f"  {status.upper()}: {member.original_name} — {message}")
                    member.path.unlink(missing_ok=True)
                for maybe_dir in STAGING_DIR.glob("extract_*"):
                    try:
                        maybe_dir.rmdir()
                    except OSError:
                        pass
                continue

            validation = validate_rom(path)
            game, _, evidence = match_game("", path.name, "", wishlist)
            title = game["title"] if game else path.stem
            if validation.valid and validation.level == "structurally_valid":
                local_info["identity_status"] = "local_filename_match_not_content_proven" if game else "local_filename_unconfirmed"
                status, message = import_validated_file(path, title, validation, local_info, root, manifest, hashes)
            else:
                status, message = "quarantined", validation.summary
                # Leave the original user-supplied file exactly where it is. The report
                # records the rejection; only generated extraction members are moved.
            imported += status == "imported"
            duplicate += status == "duplicate"
            quarantined += status == "quarantined"
            if status == "quarantined":
                rejected += 1
            rows.append({"file": str(path), "title": title, "platform": validation.platform, "status": status, "reason": message or evidence})
            print(f"  {status.upper()}: {message or evidence}")
        except Exception as exc:
            rows.append({"file": str(path), "status": "error", "reason": f"{type(exc).__name__}: {exc}"})
            print(f"  ERROR: {type(exc).__name__}: {exc}")

    stamp = report_stamp()
    report = {"source_folder": str(source_root), "library_folder": str(root), "files_examined": len(files), "imported": imported, "duplicates": duplicate, "quarantined": quarantined, "rejected": rejected, "items": rows, "generated_at": now_iso()}
    report_path = REPORT_DIR / f"local_import_{stamp}.json"
    atomic_json(report_path, report)
    print(f"\nLocal import complete: {imported} imported | {duplicate} duplicates | {quarantined} quarantined")
    print(f"Report: {report_path}")
    print("Source files were not moved, renamed, or deleted.")


def audit_library(config: dict[str, Any]) -> None:
    root = library_root(config)
    if not root.exists():
        print(f"Library folder does not exist: {root}")
        return
    rows: list[dict[str, Any]] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.name == MANIFEST_NAME or "_Quarantine" in path.parts or ".nuge" in path.name:
            continue
        if path.suffix.casefold() not in ROM_PLATFORM:
            continue
        try:
            result = validate_rom(path)
            rows.append({"relative_path": str(path.relative_to(root)), "size": path.stat().st_size, "sha256": sha256_file(path), "platform": result.platform, "valid": result.valid, "level": result.level, "summary": result.summary})
        except Exception as exc:
            rows.append({"relative_path": str(path.relative_to(root)), "size": path.stat().st_size, "sha256": "", "platform": ROM_PLATFORM.get(path.suffix.casefold(), "Unknown"), "valid": False, "level": "error", "summary": str(exc)})
    stamp = report_stamp()
    csv_path = REPORT_DIR / f"library_audit_{stamp}.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        fields = ["relative_path", "size", "sha256", "platform", "valid", "level", "summary"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["level"]] = counts.get(row["level"], 0) + 1
    print(f"Scanned {len(rows)} ROM-like files under {root}")
    for key, value in sorted(counts.items()):
        print(f"  {key}: {value}")
    print(f"Read-only report: {csv_path}")
    print("No files were moved, renamed, overwritten, or deleted.")



def manage_sources() -> None:
    data = load_json(SOURCES_PATH, {"sources": []})
    sources = data.get("sources", [])
    if not sources:
        print("No sources saved yet.")
        return
    print("\nSAVED SOURCES")
    for i, source in enumerate(sources, 1):
        status = "enabled" if source.get("enabled", True) else "disabled"
        auth = "authorized by user" if source.get("authorized_by_user") else "not authorized"
        print(f"  {i}. {source.get('label', source.get('url'))} — {status}, {auth}")
        print(f"     {source.get('url')}")
    choice = input("Enter a source number to remove, or press Enter to return: ").strip()
    if not choice:
        return
    try:
        index = int(choice) - 1
        if not 0 <= index < len(sources):
            raise ValueError
    except ValueError:
        print("Invalid source number.")
        return
    removed = sources.pop(index)
    atomic_json(SOURCES_PATH, {"sources": sources})
    print(f"Removed source: {removed.get('label', removed.get('url'))}")


def import_wishlist_file() -> None:
    raw_path = input("Path to NUGE_Game_Wishlist.json (or another JSON wishlist): ").strip().strip('"')
    if not raw_path:
        print("No path entered.")
        return
    path = Path(os.path.expandvars(raw_path)).expanduser()
    try:
        source = json.loads(path.read_text(encoding="utf-8-sig"))
        incoming = _walk_wishlist_json(source)
    except Exception as exc:
        print(f"Could not import wishlist: {exc}")
        return
    if not incoming:
        print("No game entries were recognized in that JSON file. The existing wishlist was not changed.")
        return
    current = load_json(WISHLIST_PATH, {"games": []})
    games = current.setdefault("games", [])
    known: set[str] = set()
    for item in games:
        if isinstance(item, dict) and item.get("title"):
            known.update(wishlist_identity_keys(item))
    added = 0
    for game in incoming:
        keys = wishlist_identity_keys(game)
        if keys and not (keys & known):
            games.append(game)
            known.update(keys)
            added += 1
    current["last_imported_from"] = str(path)
    current["last_imported_at"] = now_iso()
    current["canonical_source_count"] = len(source.get("games", [])) if isinstance(source, dict) and isinstance(source.get("games"), list) else len(incoming)
    atomic_json(WISHLIST_PATH, current)
    print(f"Imported {added} new wishlist entries; {len(incoming) - added} already existed. Wishlist total: {len(load_wishlist())}.")


def remove_wishlist_title() -> None:
    data = load_json(WISHLIST_PATH, {"games": []})
    if not isinstance(data, dict) or not isinstance(data.get("games"), list):
        print("The saved wishlist has an unexpected structure; nothing was changed.")
        return
    games = data["games"]
    if not games:
        print("The wishlist is empty.")
        return

    print("\\nWISHLIST — REMOVE AN ENTRY")
    for index, game in enumerate(games, 1):
        if isinstance(game, dict):
            title = str(game.get("title", "Untitled"))
            platform = str(game.get("platform", "")).strip()
        else:
            title = str(game)
            platform = ""
        suffix = f" [{platform}]" if platform else ""
        print(f"  {index}. {title}{suffix}")

    choice = input("Entry number to remove, or Enter to cancel: ").strip()
    if not choice:
        print("No changes made.")
        return
    try:
        index = int(choice) - 1
        if not 0 <= index < len(games):
            raise ValueError
    except ValueError:
        print("Invalid wishlist entry number.")
        return

    removed = games[index]
    title = str(removed.get("title", "Untitled")) if isinstance(removed, dict) else str(removed)
    confirm = input(f"Remove '{title}' from the saved wishlist? [y/N]: ").strip().casefold()
    if confirm != "y":
        print("No changes made.")
        return

    games.pop(index)
    atomic_json(WISHLIST_PATH, data)
    print(f"Removed '{title}'. The original canonical wishlist file was not modified.")


def add_wishlist_title() -> None:
    title = input("Game title: ").strip()
    if not title:
        print("No title entered.")
        return
    aliases_raw = input("Aliases (separate with semicolons, optional): ").strip()
    aliases = [x.strip() for x in aliases_raw.split(";") if x.strip()]
    platform = input("Console/platform (optional, e.g. GameBoyAdvance): ").strip()
    print("Web distribution type: homebrew / public_domain / authorized_fan_game / official_patch / unspecified")
    distribution_type = input("Distribution type [unspecified]: ").strip().casefold() or "unspecified"
    if distribution_type not in AUTO_DISTRIBUTABLE_TYPES | {"official_patch", "unspecified"}:
        print("Unknown distribution type; using unspecified (local-file-only).")
        distribution_type = "unspecified"
    data = load_json(WISHLIST_PATH, {"games": []})
    games = data.setdefault("games", [])
    proposed = {"title": title, "aliases": aliases, "platform": platform, "distribution_type": distribution_type}
    if any(wishlist_identity_keys(g) & wishlist_identity_keys(proposed) for g in games if isinstance(g, dict)):
        print("That title/platform combination is already in the wishlist.")
        return
    games.append(proposed)
    atomic_json(WISHLIST_PATH, data)
    print("Added to wishlist.")


def menu(config: dict[str, Any]) -> None:
    while True:
        root_display = str(config.get("library_dir", "(not configured)"))
        wishlist_display = "unavailable"
        eligible_downloads = 0
        catalog_summary = None
        catalog_summary_unavailable = False
        try:
            root_display = str(library_root(config))
            candidates_state = load_json(DISCOVERIES_PATH, {"candidates": []})
            candidates = (
                candidates_state.get("candidates", [])
                if isinstance(candidates_state, dict) else []
            )
            if not isinstance(candidates, list):
                candidates = []
            source_state = load_json(SOURCES_PATH, {"sources": []})
            source_rows = source_state.get("sources", []) if isinstance(source_state, dict) else []
            from nuge_distribution import load_sources as load_distribution_sources
            distribution_sources = load_distribution_sources(sys.modules[__name__])
            wishlist = load_wishlist()
            pending_candidates, _held, _approved_hosts = _eligible_download_candidates(
                candidates, list(source_rows if isinstance(source_rows, list) else []) + distribution_sources,
                wishlist,
            )
            eligible_downloads = len(pending_candidates)
            wishlist_display = str(len(wishlist))
            try:
                catalog_summary = _latest_catalog_report_summary()
            except Exception:
                catalog_summary_unavailable = True
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            print(
                f"Status summary unavailable: {type(exc).__name__}: {exc}. "
                "You can still select Exit or try an unaffected menu action."
            )
        print("\n" + "=" * 58)
        print(" NUGE COLLECTION TOOL")
        print("=" * 58)
        print(f"Wishlist: {wishlist_display} games | Eligible direct-file downloads: {eligible_downloads}")
        if catalog_summary:
            coverage = (
                f"{catalog_summary['wishlist_matched']:,}/"
                f"{catalog_summary['wishlist_total']:,} exact-title matches"
            )
            if catalog_summary["catalog_references"] is not None:
                coverage += f" | {catalog_summary['catalog_references']:,} page references"
            status = catalog_summary["scan_status"]
            status_label = {
                "complete": "complete",
                "completed_with_source_warnings": "completed with source limitations",
                "in_progress": "checkpoint; scan may have been interrupted",
            }.get(status, "completion status not recorded")
            print(f"Latest catalog discovery: {coverage} ({status_label}).")
        elif catalog_summary_unavailable:
            print("Latest catalog discovery summary is unavailable; the saved report was not trusted.")
        elif str(config.get("free_discovery_engine", "catalog_first")).strip().casefold() == "catalog_first":
            print("Catalog discovery: no saved catalog report yet; select option 2 to scan page references.")
        print(f"Library: {root_display}")
        print("\n  1. Add an authorized source")
        print("  2. Discover wishlist matches")
        print("  3. Download, validate and organize batch")
        print("  4. Import a wishlist JSON")
        print("  5. Add a wishlist title")
        print("  6. Manage saved sources")
        print("  7. Read-only audit of library")
        print("  8. Open reports folder")
        print("  9. Import local files from a folder")
        print(" 10. Apply a local IPS/BPS/UPS patch")
        print(" 11. Remove a wishlist title")
        print(" 12. Exit")
        print(" 13. Add an authorized publisher distribution manifest")
        print(" 14. Manage publisher distribution manifests")
        choice = input("\nSelect: ").strip()
        try:
            if choice == "1":
                url = input("Source page URL: ").strip()
                label = input("Short name (optional): ").strip()
                print("\nOnly add sources authorized to distribute homebrew, public-domain games, or official patch files.")
                print("Commercial wishlist entries default to local-file-only; source approval alone does not unlock their web downloads.")
                confirm = input("Confirm this source is authorized for the permitted content types above? [y/N]: ").strip().casefold() == "y"
                if not confirm:
                    print("Source not saved.")
                    continue
                try:
                    source = add_source(url, label, confirm)
                    print(f"Saved: {source['label']}")
                except Exception as exc:
                    print(f"Could not save source: {exc}")
            elif choice == "2":
                scan_sources(config)
            elif choice == "3":
                process_downloads(config)
            elif choice == "4":
                import_wishlist_file()
            elif choice == "5":
                add_wishlist_title()
            elif choice == "6":
                manage_sources()
            elif choice == "7":
                audit_library(config)
            elif choice == "8":
                REPORT_DIR.mkdir(parents=True, exist_ok=True)
                try:
                    if os.name == "nt":
                        os.startfile(str(REPORT_DIR))  # type: ignore[attr-defined]
                    elif sys.platform == "darwin":
                        os.system(f'open "{REPORT_DIR}"')
                    else:
                        os.system(f'xdg-open "{REPORT_DIR}" >/dev/null 2>&1')
                except Exception:
                    print(f"Reports are located at: {REPORT_DIR}")
            elif choice == "9":
                import_local_folder(config)
            elif choice == "10":
                apply_local_patch(config)
            elif choice == "11":
                remove_wishlist_title()
            elif choice == "12":
                print("Goodbye.")
                return
            elif choice == "13":
                from nuge_distribution import add_source_from_menu
                add_source_from_menu(sys.modules[__name__], config)
            elif choice == "14":
                from nuge_distribution import manage_sources_from_menu
                manage_sources_from_menu(sys.modules[__name__])
            else:
                print("Choose a number from 1 to 14.")

        except KeyboardInterrupt:
            raise
        except Exception as exc:
            print(f"Action failed: {type(exc).__name__}: {exc}")
            print("The menu is still available; no automatic recovery or data reset was attempted.")


class SingleInstanceLock:
    """Prevent two NUGE processes from writing the same local state concurrently."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._stream = None
        self._backend = ""

    def acquire(self) -> bool:
        if self._stream is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0, os.SEEK_END)
                if stream.tell() == 0:
                    stream.write(bytes([0]))
                    stream.flush()
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    stream.close()
                    return False
                self._backend = "windows"
            else:
                import fcntl

                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except (BlockingIOError, OSError):
                    stream.close()
                    return False
                self._backend = "posix"
            self._stream = stream
            return True
        except Exception:
            stream.close()
            raise

    def release(self) -> None:
        stream = self._stream
        if stream is None:
            return
        try:
            stream.seek(0)
            if self._backend == "windows":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            elif self._backend == "posix":
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()
            self._stream = None
            self._backend = ""

    def __enter__(self) -> "SingleInstanceLock":
        if not self.acquire():
            raise RuntimeError("Another NUGE Collection Tool instance is already running.")
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.release()


def main() -> int:
    instance_lock = SingleInstanceLock(APP_DIR / ".nuge_instance.lock")
    try:
        if not instance_lock.acquire():
            print("NUGE Collection Tool is already running for this installation.")
            print("Close the other window before starting another instance.")
            return 2

        # Apply the free-mode scanner and hardened ZIP extraction regardless
        # of whether the user launched the .bat wrapper or this script directly.
        from nuge_free_mode import install as install_free_mode
        install_free_mode(sys.modules[__name__])
        config = ensure_layout()
        print(f"NUGE Collection Tool v{VERSION} — lightweight edition")
        print(f"Working folder: {APP_DIR}")
        print(f"Wishlist loaded: {len(load_wishlist())} games")
        print("Files are staged and validated before import; existing files are never overwritten.")
        menu(config)
        return 0
    except KeyboardInterrupt:
        print("\\nStopped. Temporary files are kept separate from the permanent library.")
        return 130
    except Exception as exc:
        print(f"\\nFatal error: {type(exc).__name__}: {exc}")
        return 1
    finally:
        instance_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
