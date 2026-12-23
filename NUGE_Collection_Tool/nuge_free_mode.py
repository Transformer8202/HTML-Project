#!/usr/bin/env python3
"""Free-mode defaults and hardened ZIP handling for the NUGE terminal tool.

This module is installed by nuge_free_runner.py. It deliberately routes normal
discovery through the existing standard-library scanner and never reads or
uses OPENAI_API_KEY.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import tempfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import Any

FREE_DEFAULTS = {
    "free_discovery_engine": "catalog_first",
    "catalog_cache_ttl_hours": 72,
    "catalog_failure_cache_ttl_minutes": 60,
    "catalog_max_requests_per_source": 60,
    "catalog_max_leads_per_source": 500,
    "catalog_request_delay_ms": 250,
    "catalog_request_timeout_seconds": 10,
}
MAX_ZIP_ENTRIES = 5000
MAX_ROM_MEMBERS = 1000
MAX_UNPACKED_MB = 32 * 1024


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        parsed = default
    return max(minimum, min(parsed, maximum))


def scan_catalog_sources(core: Any, config: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Load the free catalog-first engine lazily to keep the core module standalone."""
    from nuge_catalog_discovery import scan_catalog_sources as run_catalog_scan
    return run_catalog_scan(core, config)


def run_free_scan(core: Any, config: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Run catalog-first discovery by default; never import/call the paid AI agent."""
    changed = False
    # Upgrade only known old defaults once. Any non-default user setting remains
    # untouched, and settings can be changed normally after the marker is saved.
    cache_migration_key = "catalog_cache_ttl_migration_version"
    cache_migration_version = _bounded_int(config.get(cache_migration_key), 0, 0, 1)
    if cache_migration_version < 1:
        previous_ttl = config.get("catalog_cache_ttl_hours")
        if previous_ttl is None or _bounded_int(previous_ttl, 24, 0, 720) == 24:
            config["catalog_cache_ttl_hours"] = 72
        config[cache_migration_key] = 1
        changed = True

    # v1.4.4 persisted the old 30-request default into config.json. Migrate
    # that legacy default to 60 once, but preserve custom budgets and allow the
    # user to set 30 again after the migration marker is written.
    migration_key = "catalog_request_budget_migration_version"
    migration_version = _bounded_int(config.get(migration_key), 0, 0, 1)
    if migration_version < 1:
        previous_budget = config.get("catalog_max_requests_per_source")
        if previous_budget is None or _bounded_int(previous_budget, 30, 1, 150) == 30:
            config["catalog_max_requests_per_source"] = 60
        config[migration_key] = 1
        changed = True

    for key, default in FREE_DEFAULTS.items():
        if key not in config:
            config[key] = default
            changed = True
    if changed:
        try:
            core.atomic_json(core.CONFIG_PATH, config)
        except (OSError, TypeError, ValueError) as exc:
            print(f"Could not save the new free-scan defaults ({type(exc).__name__}); using them for this run.")

    free_config = dict(config)
    engine = str(free_config.get("free_discovery_engine", "catalog_first")).strip().casefold()
    if engine == "legacy_static":
        free_config["max_pages_per_source"] = _bounded_int(
            config.get("free_max_pages_per_source"), 500, 1, 5000
        )
        free_config["max_crawl_depth"] = _bounded_int(
            config.get("free_max_crawl_depth"), 8, 0, 12
        )
        print("\nFREE DISCOVERY MODE — legacy static crawler.")
        print(
            f"Legacy crawl limits: {free_config['max_pages_per_source']} pages/source, "
            f"maximum depth {free_config['max_crawl_depth']}."
        )
        print("This compatibility mode crawls more broadly and may be slow.")
        return core.scan_sources_static(free_config)

    free_config["free_discovery_engine"] = "catalog_first"
    print("\nFREE CATALOG DISCOVERY — no API key, subscription, or paid AI request is used.")
    print(
        "Catalog-first adapters: public WordPress indexes, robots/sitemaps, RSS/Atom, "
        "and a small number of relevant HTML index pages."
    )
    print(
        "Successful metadata is cached for 72 hours to support scans spaced across multiple days; "
        "failed endpoints are cached for 60 minutes by default (with longer negative caching "
        "for not-found endpoints). "
        "Each source is checkpointed, and the scanner does not recursively crawl the "
        "site's entire link graph."
    )
    print(
        "Each page is classified separately: exact title, variant, related edition, "
        "platform mismatch, or supporting guide. Catalog identity is not file verification."
    )
    print(
        "Catalog results are page references only. No commercial game-file URLs are "
        "collected or downloaded; use local-folder import for files you already possess."
    )
    return scan_catalog_sources(core, free_config)


def extract_zip_safely(
    archive_path: Path,
    staging: Path,
    config: dict[str, Any],
) -> tuple[list[Any], list[str]]:
    """Extract supported ROM members without trusting archive paths or metadata.

    Members are flattened into a unique temporary directory. Every member is
    streamed, size-checked, and read to EOF so zipfile can verify its CRC.
    This function does not validate ROM contents; the caller must do that.
    """
    import nuge_tool as core

    max_unpacked_mb = _bounded_int(
        config.get("max_unpacked_mb"), 4096, 1, MAX_UNPACKED_MB
    )
    max_unpacked = max_unpacked_mb * 1024 * 1024
    max_ratio = _bounded_int(config.get("max_archive_ratio"), 120, 10, 1000)

    output: list[Any] = []
    warnings: list[str] = []
    staging = Path(staging)
    staging.mkdir(parents=True, exist_ok=True)

    try:
        task_dir = Path(tempfile.mkdtemp(prefix="extract_", dir=str(staging)))
    except OSError as exc:
        return [], [f"Could not create a unique extraction folder: {type(exc).__name__}: {exc}"]

    total_unpacked = 0
    supported_members = 0

    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise ValueError(
                    f"Archive contains too many entries ({len(infos)}; limit {MAX_ZIP_ENTRIES})."
                )

            for info in infos:
                if info.is_dir():
                    continue

                raw_name = str(info.filename)
                normalized = raw_name.replace("\\", "/")
                parts = normalized.split("/")
                drive_path = bool(re.match(r"^[A-Za-z]:", normalized))
                unsafe_path = (
                    not normalized
                    or "\x00" in normalized
                    or normalized.startswith("/")
                    or drive_path
                    or any(part in {"", ".", ".."} for part in parts)
                )
                if unsafe_path:
                    warnings.append(f"Rejected unsafe archive path: {raw_name!r}")
                    continue

                mode = (info.external_attr >> 16) & 0xFFFF
                file_kind = stat.S_IFMT(mode)
                if file_kind not in (0, stat.S_IFREG):
                    warnings.append(f"Rejected non-regular archive member: {raw_name}")
                    continue

                if info.flag_bits & 0x1:
                    warnings.append(f"Rejected encrypted archive member: {raw_name}")
                    continue

                member_ext = Path(normalized).suffix.casefold()
                if member_ext not in core.ROM_PLATFORM:
                    continue

                supported_members += 1
                if supported_members > MAX_ROM_MEMBERS:
                    warnings.append(
                        f"Stopped after the supported-member limit ({MAX_ROM_MEMBERS})."
                    )
                    break

                file_size = info.file_size
                compressed_size = info.compress_size
                if not isinstance(file_size, int) or file_size <= 0 or file_size > max_unpacked:
                    warnings.append(f"Rejected member outside size limits: {raw_name}")
                    continue
                if not isinstance(compressed_size, int) or compressed_size <= 0:
                    warnings.append(f"Rejected invalid compressed size: {raw_name}")
                    continue
                if file_size / compressed_size > max_ratio:
                    warnings.append(f"Rejected high-compression-ratio member: {raw_name}")
                    continue
                if total_unpacked + file_size > max_unpacked:
                    warnings.append(
                        f"Skipped {raw_name}: total extracted size would exceed "
                        f"{core.pretty_bytes(max_unpacked)}."
                    )
                    continue

                basename = PurePosixPath(normalized).name
                safe_name = core.safe_filename(basename, "member" + member_ext)
                target = task_dir / safe_name
                if target.exists():
                    suffix = hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()[:8]
                    target = target.with_name(f"{target.stem}_{suffix}{target.suffix}")
                collision = 1
                original_target = target
                while target.exists():
                    target = original_target.with_name(
                        f"{original_target.stem}_{collision}{original_target.suffix}"
                    )
                    collision += 1

                actual_size = 0
                try:
                    with archive.open(info, "r") as source, target.open("xb") as destination:
                        while True:
                            chunk = source.read(128 * 1024)
                            if not chunk:
                                break
                            actual_size += len(chunk)
                            if actual_size > file_size:
                                raise ValueError("Member expanded beyond its declared size.")
                            if total_unpacked + actual_size > max_unpacked:
                                raise ValueError("Archive exceeded the total extraction limit.")
                            destination.write(chunk)
                        destination.flush()
                        os.fsync(destination.fileno())

                    if actual_size != file_size:
                        raise ValueError(
                            f"Extracted {actual_size} bytes but the archive declared {file_size}."
                        )
                    # Reading to EOF above causes zipfile to verify the member CRC.
                    total_unpacked += actual_size
                    output.append(core.ExtractedMember(target, raw_name))
                except (
                    zipfile.BadZipFile,
                    EOFError,
                    zlib.error,
                    RuntimeError,
                    NotImplementedError,
                    OSError,
                    ValueError,
                ) as exc:
                    target.unlink(missing_ok=True)
                    warnings.append(
                        f"Rejected damaged or unsupported member {raw_name}: "
                        f"{type(exc).__name__}: {exc}"
                    )

    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        EOFError,
        zlib.error,
        RuntimeError,
        NotImplementedError,
        OSError,
        ValueError,
    ) as exc:
        warnings.append(f"Archive rejected: {type(exc).__name__}: {exc}")
        for member in output:
            try:
                member.path.unlink(missing_ok=True)
            except OSError:
                pass
        output.clear()
    finally:
        if not output:
            shutil.rmtree(task_dir, ignore_errors=True)

    return output, warnings


def install(core: Any) -> None:
    """Install free-mode entry points exactly once into the existing core module."""
    if getattr(core, "_nuge_free_mode_installed", False):
        return
    core.scan_sources = lambda config: run_free_scan(core, config)
    core.extract_zip_safely = extract_zip_safely
    core.VERSION = "1.4.17"
    core.USER_AGENT = "NUGE-Collection-Tool/1.4.17 (+local library manager)"
    core._nuge_free_mode_installed = True
