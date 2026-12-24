#!/usr/bin/env python3
"""Catalog-first, metadata-only discovery for NUGE's free mode.

The default scanner looks for catalog metadata through public WordPress REST
indexes, robots/sitemaps, RSS/Atom feeds, and priority-ranked same-host HTML
catalog indexes. It expands through relevant category pages under a per-source
request budget and never collects or downloads commercial game-file URLs.
"""
from __future__ import annotations

import hashlib
import heapq
import html
from collections import deque
import json
import math
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

CACHE_SCHEMA = 1
INDEX_SCHEMA = 2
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
ALPHABET_INDEX_PATH = re.compile(r"^/(?:letter|letters)/[a-z0-9]/?$", re.IGNORECASE)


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




# Catalog identity classification is deliberately separate from download matching.
# Textual similarity is not proof that a page represents the exact requested edition.
HACK_PATH_MARKERS = {"hack", "hacks", "romhack", "romhacks"}

VARIANT_MARKERS = {
    "hack", "hacks", "romhack", "romhacks", "kaizo", "redux",
    "randomizer", "randomized", "randomised", "randomiser",
    "inheritance", "awakening", "seaglass", "legacy", "blaze", "volt",
    "renegade", "perfect", "distorted", "bloody", "omega", "azure",
    "imperium", "mini", "johto", "crest", "theta", "saiph", "fuligin",
    "yellow", "ruby", "rogue", "glazed", "gaia", "unbound", "radical",
    "poketale", "reloaded", "reignited", "regrown", "extended", "extreme",
    "silly", "essence", "multiverse", "celebrations", "clear", "fools",
    "gold", "spaceworld", "bit",
}
SAFE_PREFIX_TOKENS = {
    "download", "get", "play", "nintendo", "game", "games", "rom", "roms",
    "version", "the", "usa", "us", "europe", "eur", "eu", "japan", "jpn",
    "world", "region", "gba", "gbc", "gb", "nds", "ds", "dsi", "3ds", "n64",
    "snes", "nes", "wii", "wiiu", "switch", "gameboy", "advance", "color",
    "cube", "entertainment", "system", "famicom", "sfc",
    "boy", "gamecube", "playstation", "add", "on",
}
SAFE_SUFFIX_TOKENS = {
    "download", "game", "games", "rom", "roms", "version", "ver", "usa",
    "us", "europe", "eur", "eu", "japan", "jpn", "world", "region",
    "rev", "revision", "cheat", "cheats", "code", "codes", "guide",
    "guides", "walkthrough", "walkthroughs", "tips", "gba", "gbc", "gb",
    "nds", "dsi", "3ds", "n64", "snes", "nes", "wii", "wiiu", "switch",
    "gameboy", "advance", "color", "cube", "nintendo",
    "html", "htm", "php", "asp", "aspx", "shtml", "amp", "xml", "original",
}
SUPPORTING_PAGE_TERMS = {
    "cheat", "cheats", "code", "codes", "guide", "guides",
    "walkthrough", "walkthroughs", "tips",
}
ADDON_PAGE_TERMS = {"addon", "addons", "dlc", "expansion", "expansions"}
REMAKE_TERMS = {"remake", "remastered", "remaster", "hd"}
NO_MATCH_IGNORED_TOKENS = frozenset(
    SAFE_PREFIX_TOKENS | SAFE_SUFFIX_TOKENS | SUPPORTING_PAGE_TERMS
    | ADDON_PAGE_TERMS | REMAKE_TERMS
    | {"the", "of", "and", "a", "an", "to", "in", "on", "at", "for", "with", "by"}
)
OFFICIAL_SUBTITLE_SUFFIXES = {
    "super mario advance 2": {("super", "mario", "world")},
    "super mario advance 4": {("super", "mario", "bros", "3")},
    "pokemon yellow": {("special", "pikachu", "edition")},
    "donkey kong country 2": {
        ("diddys", "kong", "quest"),
        ("diddy", "s", "kong", "quest"),
    },
    "donkey kong country 3": {
        ("dixie", "kongs", "double", "trouble"),
        ("dixie", "kong", "s", "double", "trouble"),
    },
    "final fantasy vi": {("j",)},
}
OFFICIAL_SUBTITLE_PREFIXES = {
    # Catalogs vary between punctuation-stripped "yoshis" and the
    # tokenized possessive form "yoshi s".
    "super mario advance 3": {
        ("yoshis", "island"),
        ("yoshi", "s", "island"),
    },
}


POKEMON_HACK_INSERTIONS = {
    # Explicit, title-bound evidence from catalog audits. These modifiers are
    # recognized only when inserted into the named base-title token sequence;
    # they are not global variant words and cannot match unrelated Pokémon games.
    ("pokemon", "fire", "red"): frozenset({
        "super", "personal", "master", "modern", "perfect",
        "blazing", "unova", "aurora",
    }),
    ("pokemon", "leaf", "green"): frozenset({"perfect"}),
    ("pokemon", "black", "2"): frozenset({
        "pitch", "primeval", "blaze", "boundless", "infinite",
    }),
    ("pokemon", "white", "2"): frozenset({"hoenn", "cloud", "aether", "volt"}),
    ("pokemon", "heart", "gold"): frozenset({"origin"}),
    ("pokemon", "soul", "silver"): frozenset({"absolute"}),
    ("pokemon", "yellow"): frozenset({"volt", "recharged"}),
    ("pokemon", "white"): frozenset({"cloud", "aether", "volt"}),
    ("pokemon", "ultra", "sun"): frozenset({"fire"}),
    ("pokemon", "ruby"): frozenset({"pigment", "ancient"}),
    ("pokemon", "sapphire"): frozenset({"ancient"}),
    ("pokemon", "crystal"): frozenset({"quarantine", "polished"}),
    ("pokemon", "emerald"): frozenset({"theta", "another", "altered"}),
    ("pokemon", "platinum"): frozenset({
        "light", "distorted", "bloody", "renegade", "perfect", "prestigious",
    }),
    ("pokemon", "diamond"): frozenset({"dark"}),
    ("pokemon", "glazed"): frozenset({"super"}),
}

# Multiword insertions are separate from single-token modifiers so they stay
# explicit and title-bound (for example, "The Last Fire Red").
POKEMON_HACK_INSERTION_PHRASES = {
    ("pokemon", "fire", "red"): frozenset({("the", "last")}),
}

# Some named hacks do not contain their base game's title. These mappings are
# based on an explicit hack-of relationship and are checked only against the
# entire distinctive title phrase, never by a generic franchise substring.
POKEMON_HACK_NAMED_TITLE_BASES = {
    ("pokemon", "volt", "yellow", "anime", "version"): frozenset({
        ("pokemon", "fire", "red"),
    }),
    ("pokemon", "shiny", "gold"): frozenset({
        ("pokemon", "fire", "red"),
    }),
    ("pokemon", "fools", "gold"): frozenset({
        ("pokemon", "crystal"),
    }),
    ("pokemon", "fool", "s", "gold"): frozenset({
        ("pokemon", "crystal"),
    }),
    ("pokemon", "sacred", "gold"): frozenset({
        ("pokemon", "heart", "gold"),
    }),
    ("pokemon", "storm", "silver"): frozenset({
        ("pokemon", "soul", "silver"),
    }),
}

# Only these audited variant names may retain a non-release suffix after the
# base title. All other extra title words remain disqualifying.
POKEMON_HACK_INSERTION_SUFFIXES = {
    (("pokemon", "white", "2"), ("volt",)): frozenset({("redux",)}),
    (("pokemon", "black", "2"), ("blaze",)): frozenset({("redux",)}),
}

POKEMON_HACK_COMPOUND_TITLE_TOKENS = {
    "firered": ("fire", "red"),
    "leafgreen": ("leaf", "green"),
    "heartgold": ("heart", "gold"),
    "soulsilver": ("soul", "silver"),
}
def _normalized_tokens(core: Any, value: str) -> list[str]:
    decoded = urllib.parse.unquote(str(value or "")).replace("&", " and ")
    tokens = core.normalize_text(decoded).split()

    # Catalog templates sometimes concatenate a title with its title attribute.
    # Collapse only a repeated title, allowing a short region/format suffix.
    if len(tokens) >= 4:
        suffix_tokens = SAFE_SUFFIX_TOKENS | {"e", "u"}
        for suffix_length in range(min(5, len(tokens) - 4) + 1):
            suffix = tokens[-suffix_length:] if suffix_length else []
            if any(
                token not in suffix_tokens
                and not (token.startswith("v") and token[1:].isdigit())
                and not token.isdigit()
                for token in suffix
            ):
                continue
            body = tokens[:-suffix_length] if suffix_length else tokens
            if len(body) >= 4 and len(body) % 2 == 0:
                midpoint = len(body) // 2
                if body[:midpoint] == body[midpoint:]:
                    tokens = body[:midpoint] + suffix
                    break

    # Normalize the official long Pokémon Yellow title, where "Version" is
    # inserted between the base title and its subtitle.
    yellow_source = ["pokemon", "yellow", "version", "special", "pikachu", "edition"]
    yellow_target = ["pokemon", "yellow", "special", "pikachu", "edition"]
    for index in range(len(tokens) - len(yellow_source) + 1):
        if tokens[index:index + len(yellow_source)] == yellow_source:
            tokens = tokens[:index] + yellow_target + tokens[index + len(yellow_source):]
            break

    # Some catalog title-sort forms put the article at the very end, e.g.
    # "Legend of Zelda - Majora's Mask 3D, The (v01)". Move only that trailing
    # article ahead of the Zelda title, leaving region/version suffixes intact.
    if len(tokens) >= 5 and tokens[:3] == ["legend", "of", "zelda"]:
        title_end = len(tokens)
        while title_end > 3:
            last = tokens[title_end - 1]
            if (
                last in SAFE_SUFFIX_TOKENS
                or (last.startswith("v") and last[1:].isdigit())
                or last.isdigit()
            ):
                title_end -= 1
            else:
                break
        if title_end > 3 and tokens[title_end - 1] == "the":
            tokens = ["the"] + tokens[:title_end - 1] + tokens[title_end:]

    # Normalize catalog library-sort title forms such as "Legend of Zelda, The".
    # Do not rotate a canonical title that already starts with "The" and has
    # another "The" as the subtitle opener (e.g. "The Wind Waker").
    for index in range(max(0, len(tokens) - 3)):
        if (
            tokens[index:index + 4] == ["legend", "of", "zelda", "the"]
            and (index == 0 or tokens[index - 1] != "the")
        ):
            tokens = (
                tokens[:index]
                + ["the", "legend", "of", "zelda"]
                + tokens[index + 4:]
            )
            break
    return tokens


def _identity_suffix_tokens(tokens: list[str], *, is_url: bool) -> list[str]:
    """Remove known non-identity release/region suffixes after a matched title."""
    result = []
    skip_version_number = False
    for token in tokens:
        if token in SAFE_SUFFIX_TOKENS or token in {"e", "u"}:
            continue
        if token.startswith("v") and token[1:].isdigit():
            skip_version_number = True
            continue
        if skip_version_number and token.isdigit():
            skip_version_number = False
            continue
        skip_version_number = False
        # Numeric suffixes can be sequel identifiers (e.g. Paper Mario 2),
        # not harmless release IDs. Exact visible title evidence can still
        # establish identity when a URL carries an opaque numeric suffix.
        result.append(token)
    return result


def _http_access_denial_status(detail: str) -> int | None:
    """Return explicit HTTP authentication/authorization denial codes."""
    match = re.search(r"\bHTTP\s+(401|403)\b", str(detail), flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def _http_rate_limit_status(detail: str) -> int | None:
    """Return an explicit HTTP rate-limit status without guessing from page text."""
    match = re.search(r"\bHTTP\s+429\b", str(detail), flags=re.IGNORECASE)
    return 429 if match else None


def _source_stop_requested(summary: dict[str, Any]) -> bool:
    """Stop probing after an access denial or rate limit for this source."""
    return bool(
        summary.get("access_blocked_http_status")
        or summary.get("rate_limited_http_status")
        or summary.get("robots_fetch_failed")
    )

def _reliable_catalog_label(value: str) -> str:
    """Reject numeric pagination/rating badges as game titles."""
    label = " ".join(str(value or "").split())[:600]
    return label if any(character.isalpha() for character in label) else ""


def _phrase_positions(tokens: list[str], phrase: list[str]) -> list[int]:
    if not phrase or len(phrase) > len(tokens):
        return []
    return [
        start for start in range(len(tokens) - len(phrase) + 1)
        if tokens[start:start + len(phrase)] == phrase
    ]


def _strip_safe_console_prefix_phrases(tokens: list[str]) -> list[str]:
    """Remove platform-label phrases without making standalone 'Super' ignorable."""
    result: list[str] = []
    index = 0
    while index < len(tokens):
        phrase = tuple(tokens[index:index + 2])
        if phrase in {("super", "nintendo"), ("super", "famicom")}:
            index += 2
            continue
        result.append(tokens[index])
        index += 1
    return result


def _identity_alias_token_variants(tokens: list[str]) -> list[list[str]]:
    """Allow a standalone conjunction to be omitted in catalog titles/slugs."""
    variants = [tokens]
    if len(tokens) >= 3:
        for index, token in enumerate(tokens):
            if token == "and" and 0 < index < len(tokens) - 1:
                candidate = tokens[:index] + tokens[index + 1:]
                if len(candidate) >= 2 and candidate not in variants:
                    variants.append(candidate)
    return variants


def _pokemon_hack_alias_token_forms(alias_tokens: list[str]) -> list[list[str]]:
    """Return only explicit Pokémon naming forms for an existing base alias."""
    forms = [list(alias_tokens)]
    without_version = [token for token in alias_tokens if token != "version"]
    if without_version and without_version not in forms:
        forms.append(without_version)

    for form in list(forms):
        for index, token in enumerate(form):
            compound = POKEMON_HACK_COMPOUND_TITLE_TOKENS.get(token)
            if not compound:
                continue
            expanded = form[:index] + list(compound) + form[index + 1:]
            if expanded not in forms:
                forms.append(expanded)
    return forms


def _pokemon_named_variant_identity(
    core: Any,
    value: str,
    alias: str,
    *,
    is_url: bool,
) -> dict[str, Any] | None:
    """Map a complete, audited hack title to its documented base-game alias."""
    tokens = _normalized_tokens(core, value)
    if is_url:
        tokens = [token for token in tokens if token not in HACK_PATH_MARKERS]
    alias_forms = _pokemon_hack_alias_token_forms(_normalized_tokens(core, alias))

    for hack_title, base_aliases in POKEMON_HACK_NAMED_TITLE_BASES.items():
        matching_base = next(
            (base for base in alias_forms if tuple(base) in base_aliases),
            None,
        )
        if matching_base is None:
            continue
        for start in _phrase_positions(tokens, list(hack_title)):
            before = tokens[:start]
            after = tokens[start + len(hack_title):]
            if is_url:
                before = [
                    token for token in before
                    if token not in SAFE_PREFIX_TOKENS and not token.isdigit()
                ]
            else:
                before = [
                    token for token in before
                    if token not in SAFE_PREFIX_TOKENS
                ]
            if before or _identity_suffix_tokens(after, is_url=is_url):
                continue
            marker = " ".join(hack_title[1:])
            return {
                "relation": "variant",
                "markers": [marker],
                "extras": [marker],
                "alias_length": len(matching_base),
                "attached_variant": True,
            }
    return None


def _pokemon_variant_suffix_allowed(
    alias_tokens: list[str],
    modifier_tokens: tuple[str, ...],
    raw_after: list[str],
    *,
    is_url: bool,
) -> bool:
    """Allow no extra title words except a small set of audited suffix forms."""
    if not raw_after:
        return True

    cleaned_after = _identity_suffix_tokens(raw_after, is_url=is_url)
    if not cleaned_after:
        # A naked number after a shorter base title may be a sequel number, not
        # a harmless catalog ID. Do not erase that distinction for hack matching.
        if not any(token.isdigit() for token in raw_after) or any(
            token.isdigit() for token in alias_tokens
        ):
            return True
        return False

    if (
        tuple(alias_tokens) == ("pokemon", "emerald")
        and modifier_tokens == ("theta",)
        and raw_after == ["ex"]
    ):
        return True

    allowed_suffixes = POKEMON_HACK_INSERTION_SUFFIXES.get(
        (tuple(alias_tokens), modifier_tokens), frozenset(),
    )
    for suffix in allowed_suffixes:
        if tuple(raw_after[:len(suffix)]) != suffix:
            continue
        remainder = raw_after[len(suffix):]
        if all(
            token in SAFE_SUFFIX_TOKENS
            or token in {"e", "u"}
            or (token.startswith("v") and token[1:].isdigit())
            or (is_url and token.isdigit())
            for token in remainder
        ):
            return True
    return False


def _pokemon_inserted_variant_identity(
    core: Any,
    value: str,
    alias: str,
    *,
    is_url: bool,
) -> dict[str, Any] | None:
    """Recognize only audited Pokémon hack modifiers inserted into a base title."""
    tokens = _normalized_tokens(core, value)
    if is_url:
        # A hack-category path is metadata, not part of the game-title phrase.
        tokens = [token for token in tokens if token not in HACK_PATH_MARKERS]
    alias_tokens = _normalized_tokens(core, alias)

    for base_alias_tokens in _pokemon_hack_alias_token_forms(alias_tokens):
        allowed_modifiers = POKEMON_HACK_INSERTIONS.get(tuple(base_alias_tokens))
        if not allowed_modifiers:
            continue
        modifier_options = [(modifier,) for modifier in sorted(allowed_modifiers)]
        modifier_options.extend(sorted(
            POKEMON_HACK_INSERTION_PHRASES.get(tuple(base_alias_tokens), ())
        ))

        for index in range(1, len(tokens)):
            for modifier_tokens in modifier_options:
                end = index + len(modifier_tokens)
                if tuple(tokens[index:end]) != modifier_tokens:
                    continue
                reduced = tokens[:index] + tokens[end:]
                for start in _phrase_positions(reduced, base_alias_tokens):
                    before = reduced[:start]
                    raw_after = reduced[start + len(base_alias_tokens):]
                    if is_url:
                        before = [
                            token for token in before
                            if token not in SAFE_PREFIX_TOKENS and not token.isdigit()
                        ]
                    else:
                        before = [
                            token for token in before
                            if token not in SAFE_PREFIX_TOKENS
                        ]
                    if before or not _pokemon_variant_suffix_allowed(
                        base_alias_tokens, modifier_tokens, raw_after, is_url=is_url,
                    ):
                        continue
                    marker = " ".join(modifier_tokens)
                    return {
                        "relation": "variant",
                        "markers": [marker],
                        "extras": [marker],
                        "alias_length": len(base_alias_tokens),
                        "attached_variant": True,
                    }
    return None

def _field_identity(
    core: Any,
    value: str,
    alias: str,
    *,
    is_url: bool,
    has_hack_path: bool,
) -> dict[str, Any] | None:
    tokens = _normalized_tokens(core, value)
    if is_url:
        # Category path segments describe the page section, not the game title.
        tokens = [token for token in tokens if token not in HACK_PATH_MARKERS]
    alias_tokens = _normalized_tokens(core, alias)
    assessments = []
    for matched_alias_tokens in _identity_alias_token_variants(alias_tokens):
        positions = _phrase_positions(tokens, matched_alias_tokens)
        for start in positions:
            before = _strip_safe_console_prefix_phrases(tokens[:start])
            after = tokens[start + len(matched_alias_tokens):]
            # Some templates repeat the full title on either side of the match
            # (visible text + title attribute). Remove exact adjacent copies before
            # treating surrounding text as a variant suffix or prefix.
            while matched_alias_tokens and before[-len(matched_alias_tokens):] == matched_alias_tokens:
                before = before[:-len(matched_alias_tokens)]
            while matched_alias_tokens and after[:len(matched_alias_tokens)] == matched_alias_tokens:
                after = after[len(matched_alias_tokens):]
            if is_url:
                before = [
                    token for token in before
                    if token not in SAFE_PREFIX_TOKENS and not token.isdigit()
                ]
            else:
                before = [token for token in before if token not in SAFE_PREFIX_TOKENS]
                # Strip a lone leading list/rank badge, not arbitrary numeric
                # title words or numbers embedded beside the matched phrase.
                if len(before) == 1 and before[0].isdigit():
                    before = []
            official_suffixes = OFFICIAL_SUBTITLE_SUFFIXES.get(" ".join(alias_tokens), set())
            official_suffix_matched = any(
                tuple(after[:len(suffix)]) == suffix
                and all(
                    token in SAFE_SUFFIX_TOKENS
                    or (is_url and token.isdigit())
                    for token in after[len(suffix):]
                )
                for suffix in official_suffixes
            )
            official_prefixes = OFFICIAL_SUBTITLE_PREFIXES.get(" ".join(alias_tokens), set())
            official_prefix_matched = any(
                tuple(before[-len(prefix):]) == prefix
                and all(
                    token in SAFE_PREFIX_TOKENS
                    or (is_url and token.isdigit())
                    for token in before[:-len(prefix)]
                )
                for prefix in official_prefixes
            )
            before = [] if official_prefix_matched else before
            after = [] if official_suffix_matched else _identity_suffix_tokens(after, is_url=is_url)
            extras = set(before + after)
            markers = sorted(extras & VARIANT_MARKERS)
            # A /hacks/ category path alone is not enough to turn an
            # otherwise exact named wishlist title into a variant. The outer
            # classifier checks whether the wishlist entry itself names a
            # distinct fan game or only a base game under that category.
            attached_variant = bool(
                (set(before[-2:]) | set(after[:3])) & VARIANT_MARKERS
            )
            relation = "exact" if not extras else (
                "variant" if attached_variant else "related"
            )
            identity_conflict = bool(
                "super" in before[-2:]
                or any(token.isdigit() for token in after[:1])
            )
            assessments.append({
                "relation": relation,
                "markers": markers,
                "extras": sorted(extras),
                "alias_length": len(matched_alias_tokens),
                "attached_variant": attached_variant,
                "identity_conflict": identity_conflict,
            })
    if not assessments:
        return None
    assessments.sort(
        key=lambda item: (
            item["alias_length"],
            item["attached_variant"],
            {"exact": 3, "variant": 2, "related": 1}[item["relation"]],
        ),
        reverse=True,
    )
    best = assessments[0]
    if (
        len(alias_tokens) == 1
        and best["relation"] == "related"
        and "super" not in best.get("extras", [])
    ):
        # Single-word game names are especially collision-prone inside unrelated
        # titles (e.g. the ZX Spectrum title "Marie Celeste" vs. "Celeste").
        # "Super" is a known identity-bearing prefix, so "Super Metroid" must
        # remain a distinct related title rather than an exact "Metroid" match.
        return None
    return best


def _classify_page_type(
    core: Any, page_url: str, label: str, variant_markers: list[str],
) -> str:
    path_tokens = set(_normalized_tokens(core, urllib.parse.urlsplit(page_url).path))
    label_tokens = set(_normalized_tokens(core, label))
    combined = path_tokens | label_tokens
    if combined & SUPPORTING_PAGE_TERMS:
        return "cheats_or_guide"
    if combined & ADDON_PAGE_TERMS or {"add", "on"} <= combined:
        return "add_on_or_dlc"
    path_segments = {
        token
        for segment in urllib.parse.urlsplit(page_url).path.split("/")
        for token in _normalized_tokens(core, segment)
    }
    if path_segments & {"hack", "hacks", "romhack", "romhacks"} or variant_markers:
        return "rom_hack_or_fan_game"
    if combined & REMAKE_TERMS:
        return "remake_or_remaster"
    return "game_listing"


def classify_catalog_page(
    core: Any,
    wishlist: list[dict[str, Any]],
    label: str,
    page_url: str,
    context: str = "",
) -> dict[str, Any]:
    """Classify one page without conflating original releases, variants, or platforms."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(page_url).path)
    path_tokens = set(_normalized_tokens(core, path))
    label_tokens = set(_normalized_tokens(core, label))
    hack_segments = {
        token
        for segment in urllib.parse.urlsplit(page_url).path.split("/")
        for token in _normalized_tokens(core, segment)
    }
    has_hack_path = bool(hack_segments & HACK_PATH_MARKERS)
    global_markers = sorted((path_tokens | label_tokens) & VARIANT_MARKERS)
    candidate_platform = (
        core.detect_platform_hint(path)
        or core.detect_platform_hint(label)
        or core.detect_platform_hint(context)
    )
    matches = []

    for game in wishlist:
        aliases = [str(game.get("title", "")), *[str(x) for x in game.get("aliases", [])]]
        field_results = []
        for alias in [x for x in aliases if x.strip()]:
            slug_result = _field_identity(
                core, path, alias, is_url=True, has_hack_path=has_hack_path,
            )
            if slug_result:
                field_results.append(("url_slug", slug_result, alias))
            slug_named_pokemon_variant = _pokemon_named_variant_identity(
                core, path, alias, is_url=True,
            )
            if slug_named_pokemon_variant:
                field_results.append(("url_slug", slug_named_pokemon_variant, alias))
            slug_pokemon_variant = _pokemon_inserted_variant_identity(
                core, path, alias, is_url=True,
            )
            if slug_pokemon_variant:
                field_results.append(("url_slug", slug_pokemon_variant, alias))
            label_result = _field_identity(
                core, label, alias, is_url=False, has_hack_path=has_hack_path,
            )
            if label_result:
                field_results.append(("page_title_or_link_text", label_result, alias))
            label_named_pokemon_variant = _pokemon_named_variant_identity(
                core, label, alias, is_url=False,
            )
            if label_named_pokemon_variant:
                field_results.append(("page_title_or_link_text", label_named_pokemon_variant, alias))
            label_pokemon_variant = _pokemon_inserted_variant_identity(
                core, label, alias, is_url=False,
            )
            if label_pokemon_variant:
                field_results.append(("page_title_or_link_text", label_pokemon_variant, alias))
        if not field_results:
            continue

        # Compare URL and visible-title evidence together. A full page-title
        # identity can beat a shorter franchise substring in the URL, while
        # contradictory variant evidence for the same alias still takes priority.
        chosen_fields = list(field_results)
        chosen_fields.sort(
            key=lambda item: (
                item[1]["alias_length"],
                item[1]["attached_variant"],
                # Prefer visible title evidence only when it is a complete
                # identity or contains a strong sequel/prefix conflict.
                # Descriptive link text must not override an exact slug.
                item[0] == "page_title_or_link_text" and (
                    item[1]["relation"] != "related"
                    or item[1].get("identity_conflict", False)
                ),
                2 if item[1]["relation"] == "exact" else 1,
                item[0] == "url_slug",
            ),
            reverse=True,
        )
        field_name, assessment, alias = chosen_fields[0]
        relation = assessment["relation"]
        markers = set(assessment["markers"])
        alias_tokens = set(_normalized_tokens(core, alias))
        extras_global_markers = set(global_markers) - alias_tokens - HACK_PATH_MARKERS
        if relation == "exact" and assessment.get("attached_variant") and extras_global_markers:
            # Only a variant marker next to the matched title is strong edition
            # evidence. Distant description text must not override an exact URL.
            relation = "variant"
            markers.update(extras_global_markers)
        elif relation == "exact" and has_hack_path:
            # A bare base-game title under a hacks category is not the original
            # release. Distinct named fan-game titles remain exact when their
            # identifying name is part of the wishlist entry.
            named_fan_game = bool(alias_tokens & (VARIANT_MARKERS - HACK_PATH_MARKERS))
            declared_fan_game = (
                str(game.get("distribution_type", "")).casefold().strip()
                == "authorized_fan_game"
            )
            if not (named_fan_game or declared_fan_game):
                relation = "variant"
                markers.update(HACK_PATH_MARKERS)

        expected_platform = core.platform_group(str(game.get("platform", "")))
        actual_platform = core.platform_group(candidate_platform)
        platform_status = (
            "mismatch" if expected_platform and actual_platform and expected_platform != actual_platform
            else "match" if expected_platform and actual_platform
            else "unspecified"
        )
        matches.append({
            "game": game,
            "relation": relation,
            "field": field_name,
            "alias": alias,
            "markers": sorted(markers),
            "platform": candidate_platform,
            "platform_status": platform_status,
            "expected_platform": expected_platform,
            "actual_platform": actual_platform,
        })

    if not matches:
        return {"classification": "no_match"}

    exact_candidates = [item for item in matches if item["relation"] == "exact"]
    candidate_pool = exact_candidates or matches
    if candidate_platform:
        platform_candidates = [
            item for item in candidate_pool
            if item["expected_platform"] == core.platform_group(candidate_platform)
        ]
        if platform_candidates:
            candidate_pool = platform_candidates

    by_key: dict[str, dict[str, Any]] = {}
    for item in candidate_pool:
        key = core.wishlist_entry_key(item["game"])
        previous = by_key.get(key)
        rank = (
            item["relation"] == "exact",
            len(_normalized_tokens(core, item["alias"])),
            item["platform_status"] == "match",
        )
        old_rank = (
            previous["relation"] == "exact",
            len(_normalized_tokens(core, previous["alias"])),
            previous["platform_status"] == "match",
        ) if previous else None
        if previous is None or rank > old_rank:
            by_key[key] = item
    unique = list(by_key.values())

    if len(unique) > 1:
        ranked = sorted(
            unique,
            key=lambda item: len(_normalized_tokens(core, item["game"].get("title", ""))),
            reverse=True,
        )
        first_len = len(_normalized_tokens(core, ranked[0]["game"].get("title", "")))
        second_len = len(_normalized_tokens(core, ranked[1]["game"].get("title", "")))
        first_title = " ".join(_normalized_tokens(core, ranked[0]["game"].get("title", "")))
        second_title = " ".join(_normalized_tokens(core, ranked[1]["game"].get("title", "")))
        if first_len > second_len and first_title.startswith(second_title + " "):
            unique = [ranked[0]]
        else:
            return {
                "classification": "ambiguous",
                "candidates": [item["game"].get("title", "") for item in unique[:5]],
            }

    chosen = unique[0]
    # Words that are part of the selected wishlist title (e.g. "Yellow" in
    # Pokemon Yellow or "Radical" in Pokemon Radical Red) are not variant
    # markers. Keeping them here caused exact pages to be mislabeled as hacks.
    chosen_alias_tokens = set(_normalized_tokens(core, chosen["alias"]))
    extra_variant_markers = sorted(
        (set(global_markers) | set(chosen["markers"])) - chosen_alias_tokens
    )
    page_type = _classify_page_type(core, page_url, label, extra_variant_markers)
    identity_relation = (
        "platform_mismatch"
        if chosen["platform_status"] == "mismatch"
        else chosen["relation"]
    )
    # Guides, cheats and add-ons are supporting references, not game listings,
    # regardless of whether the underlying title is exact, modified or mismatched.
    relation = (
        "supporting"
        if page_type in {"cheats_or_guide", "add_on_or_dlc"}
        else identity_relation
    )

    confidence = {
        "exact": 96 if chosen["field"] == "page_title_or_link_text" else 92,
        "supporting": 82,
        "variant": 70,
        "related": 55,
        "platform_mismatch": 45,
    }[relation]
    evidence = {
        "exact": "Exact wishlist title in page title/link text or URL slug.",
        "supporting": "Exact wishlist title on a cheats/guide or add-on page; supporting reference only.",
        "variant": "Page title/URL indicates a modified variant or fan-game relationship, not the original release.",
        "related": "Wishlist title appears inside a longer, different game/edition title; not an exact match.",
        "platform_mismatch": "Title text matches, but the page's explicit platform differs from the wishlist platform.",
    }[relation]
    return {
        "classification": relation,
        "underlying_classification": identity_relation,
        "game": chosen["game"],
        "page_type": page_type,
        "candidate_platform": candidate_platform,
        "platform_status": chosen["platform_status"],
        "expected_platform": chosen["expected_platform"],
        "actual_platform": chosen["actual_platform"],
        "variant_markers": extra_variant_markers,
        "confidence": confidence,
        "evidence": evidence,
    }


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
    """Extract sitemap directives and rules that apply to generic user agents."""
    body = (result.data or b"").decode("utf-8", errors="replace")
    sitemaps: list[str] = []
    groups: list[dict[str, Any]] = []
    agents: list[str] = []
    rules: list[dict[str, str]] = []

    def finish_group() -> None:
        nonlocal agents, rules
        if agents:
            groups.append({"agents": agents, "rules": rules})
        agents = []
        rules = []

    for raw_line in body.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        directive, raw_value = line.split(":", 1)
        name = directive.strip().casefold()
        value = raw_value.strip()
        if name == "sitemap":
            if value:
                sitemaps.append(value)
        elif name == "user-agent":
            if rules:
                finish_group()
            if value:
                agents.append(value.casefold())
        elif name in {"allow", "disallow"} and agents:
            # An empty Disallow means no path is disallowed by that rule.
            if value:
                rules.append({"directive": name, "path": value})

    finish_group()
    wildcard_rules = [
        rule
        for group in groups
        if "*" in group.get("agents", [])
        for rule in group.get("rules", [])
    ]
    return {"sitemaps": sitemaps, "rules": wildcard_rules, "groups": groups}


def _robots_rules_for_user_agent(
    robots_payload: dict[str, Any] | None,
    user_agent: str,
) -> list[dict[str, str]]:
    """Select the most-specific robots user-agent groups, else wildcard rules."""
    if not isinstance(robots_payload, dict):
        return []
    groups = robots_payload.get("groups", [])
    if not isinstance(groups, list):
        groups = []

    folded_agent = str(user_agent or "").split("/", 1)[0].casefold()
    matching_specific: list[tuple[int, dict[str, Any]]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        agents = group.get("agents", [])
        if not isinstance(agents, list):
            continue
        matching_lengths = [
            len(name)
            for name in (str(agent).casefold() for agent in agents)
            if name != "*" and name and folded_agent.startswith(name)
        ]
        if matching_lengths:
            matching_specific.append((max(matching_lengths), group))

    if matching_specific:
        # Multiple groups for the same most-specific product token are merged;
        # shorter, less-specific product tokens and wildcard groups do not leak
        # additional restrictions into this agent's policy.
        longest = max(length for length, _group in matching_specific)
        return [
            rule
            for length, group in matching_specific
            if length == longest
            for rule in group.get("rules", [])
            if isinstance(rule, dict)
        ]
    return [
        rule for rule in robots_payload.get("rules", [])
        if isinstance(rule, dict)
    ]


def _robots_url_allowed(url: str, rules: list[dict[str, str]]) -> bool:
    """Apply longest matching robots rule; Allow wins equally specific ties."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except (TypeError, ValueError):
        return False
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query

    best_specificity = -1
    best_allow = True
    for rule in rules:
        directive = str(rule.get("directive", "")).casefold()
        pattern = str(rule.get("path", ""))
        if directive not in {"allow", "disallow"} or not pattern:
            continue
        anchored = pattern.endswith("$")
        body = pattern[:-1] if anchored else pattern
        expression = "^" + re.escape(body).replace(r"\*", ".*")
        if anchored:
            expression += "$"
        if re.search(expression, target) is None:
            continue
        specificity = len(body.replace("*", ""))
        allowed = directive == "allow"
        if specificity > best_specificity or (
            specificity == best_specificity and allowed and not best_allow
        ):
            best_specificity = specificity
            best_allow = allowed
    return best_allow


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
    return {"kind": kind, "urls": urls}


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
        total_pages = max(1, int(result.headers.get("x-wp-totalpages", "1")))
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
    return {"items": items}


class CatalogHTMLParser(HTMLParser):
    """Lean anchor parser; each fetched HTML response is byte-bounded by the fetcher."""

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
        if tag == "a" and self.current_anchor is None:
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


def _cache_fetched_at(entry: Any) -> float:
    """Return a safe timestamp; malformed and future-dated entries are stale."""
    if not isinstance(entry, dict):
        return 0.0
    try:
        value = float(entry.get("fetched_at", 0))
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return value if math.isfinite(value) and value >= 0 else 0.0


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
        try:
            raw_schema = int(self.index_state.get("schema", 1) or 1)
        except (TypeError, ValueError, OverflowError):
            # Unknown legacy schemas are preserved as unverified v1-style history.
            raw_schema = 1
        self.legacy_entries: list[dict[str, Any]] = [
            dict(item) for item in self.index_state.get("legacy_entries", [])
            if isinstance(item, dict)
        ]
        if raw_schema < INDEX_SCHEMA:
            # Preserve v1 merged records as explicitly unverified history. New
            # page-level records are rebuilt independently without deleting URLs.
            for item in self.index_state["entries"]:
                if not isinstance(item, dict):
                    continue
                legacy = dict(item)
                legacy["legacy_original_status"] = legacy.get("status", "catalog_only")
                legacy["status"] = "legacy_unverified"
                legacy["identity_status"] = "legacy_aggregate_requires_page_level_revalidation"
                legacy["legacy_note"] = (
                    "Migrated from the pre-v1.4.1 aggregate catalog index. "
                    "Its multiple page URLs were not individually classified."
                )
                self.legacy_entries.append(legacy)
        self.index_entries: dict[str, dict[str, Any]] = {
            str(item.get("id")): item
            for item in self.index_state["entries"]
            if isinstance(item, dict) and item.get("id") and raw_schema >= INDEX_SCHEMA
        }
        self.cache_ttl_seconds = self._setting("catalog_cache_ttl_hours", 24, 0, 720) * 3600
        # Adapters run to index exhaustion; only the shared request budget is a
        # traversal bound. Cached pages can still be inspected after it is hit.
        self.max_requests = self._setting("catalog_max_requests_per_source", 60, 1, 150)
        self.max_leads = self._setting("catalog_max_leads_per_source", 500, 1, 2000)
        self.delay_seconds = self._setting("catalog_request_delay_ms", 250, 0, 5000) / 1000
        self.timeout = self._setting("catalog_request_timeout_seconds", 10, 5, 45)
        self.fetcher = None
        # Index updates are persisted periodically and at every source boundary.
        # This avoids rewriting a potentially large JSON index for every matched page.
        self.index_checkpoint_interval = 50
        self.index_updates_since_checkpoint = 0
        self.cache_checkpoint_interval = 10
        self.cache_updates_since_checkpoint = 0

    def _make_fetcher(self, root_host: str) -> Any:
        parent = self.core.SafeFetcher
        core = self.core
        if hasattr(parent, "_request"):
            class ExactHostFetcher(parent):
                def _request(
                    self,
                    url: str,
                    headers: dict[str, str],
                    timeout: float | None = None,
                ) -> Any:
                    if not _same_host_url(url, root_host, core):
                        raise core.SafeNetworkError(
                            "Request or redirect outside the exact configured source hostname was blocked."
                        )
                    return super()._request(url, headers, timeout=timeout)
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
                key=lambda pair: _cache_fetched_at(pair[1]),
                reverse=True,
            )
            self.cache = dict(ordered[:4000])
            self.cache_state["entries"] = self.cache
        self.core.atomic_json(self.cache_path, {
            "schema": CACHE_SCHEMA,
            "updated_at": self.core.now_iso(),
            "entries": self.cache,
        })
        self.cache_updates_since_checkpoint = 0

    def _save_index(self) -> None:
        self.core.atomic_json(self.index_path, {
            "schema": INDEX_SCHEMA,
            "updated_at": self.core.now_iso(),
            "entries": list(self.index_entries.values()),
            "legacy_entries": self.legacy_entries,
        })
        self.index_updates_since_checkpoint = 0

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
            and isinstance(cache_entry.get("payload"), dict)
            and 0 < _cache_fetched_at(cache_entry) <= now + 300
            and now - _cache_fetched_at(cache_entry) <= self.cache_ttl_seconds
        ):
            summary["cache_hits"] += 1
            summary["successful_fetches"] = summary.get("successful_fetches", 0) + 1
            if url != summary.get("_robots_url"):
                summary["catalog_successful_fetches"] = summary.get("catalog_successful_fetches", 0) + 1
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
            self.cache_updates_since_checkpoint += 1
            if self.cache_updates_since_checkpoint >= self.cache_checkpoint_interval:
                self._save_cache()
            summary["successful_fetches"] = summary.get("successful_fetches", 0) + 1
            if url != summary.get("_robots_url"):
                summary["catalog_successful_fetches"] = summary.get("catalog_successful_fetches", 0) + 1
            return payload, "network"
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            status_code = getattr(exc, "status_code", None)
            if status_code is None:
                status_match = re.search(r"\bHTTP\s+(\d{3})\b", detail, flags=re.IGNORECASE)
                status_code = int(status_match.group(1)) if status_match else None
            expected_missing = status_code in {404, 410}
            if expected_missing:
                summary["http_not_found_responses"] = summary.get("http_not_found_responses", 0) + 1
            else:
                summary["request_errors"] = summary.get("request_errors", 0) + 1
            denied_status = status_code or _http_access_denial_status(detail)
            if denied_status in {401, 403}:
                summary["access_blocked_http_status"] = int(denied_status)
            rate_limited_status = status_code if status_code == 429 else _http_rate_limit_status(detail)
            if rate_limited_status == 429:
                summary["rate_limited_http_status"] = 429
                retry_after = getattr(exc, "retry_after", None)
                if retry_after:
                    summary["retry_after"] = str(retry_after)[:120]
            if not expected_missing and len(summary["errors"]) < 12:
                summary["errors"].append(f"{self.core.safe_report_url(url)}: {detail}")
            return None, "error"

    def _prepare_no_match_candidate_index(
        self,
        wishlist: list[dict[str, Any]],
    ) -> None:
        """Normalize wishlist aliases once and index them by meaningful token."""
        if getattr(self, "_no_match_index_wishlist", None) is wishlist:
            return

        alias_records: list[tuple[dict[str, Any], frozenset[str]]] = []
        token_to_alias_indices: dict[str, list[int]] = {}
        named_hack_title_game_ids: dict[tuple[str, ...], set[int]] = {}
        fallback_games: list[dict[str, Any]] = []
        for game in wishlist:
            aliases = [str(game.get("title", ""))]
            raw_aliases = game.get("aliases", [])
            if isinstance(raw_aliases, list):
                aliases.extend(str(alias) for alias in raw_aliases)
            has_unindexed_alias = False
            for alias in aliases:
                if not alias.strip():
                    continue
                normalized_alias = _normalized_tokens(self.core, alias)
                alias_tokens = frozenset(
                    set(normalized_alias) - NO_MATCH_IGNORED_TOKENS
                )
                if not alias_tokens:
                    has_unindexed_alias = True
                    continue
                alias_index = len(alias_records)
                alias_records.append((game, alias_tokens))
                for token in alias_tokens:
                    token_to_alias_indices.setdefault(token, []).append(alias_index)
                for base_form in _pokemon_hack_alias_token_forms(normalized_alias):
                    for hack_title, base_aliases in POKEMON_HACK_NAMED_TITLE_BASES.items():
                        if tuple(base_form) in base_aliases:
                            named_hack_title_game_ids.setdefault(hack_title, set()).add(id(game))
            if has_unindexed_alias:
                fallback_games.append(game)

        self._no_match_index_wishlist = wishlist
        self._no_match_alias_records = alias_records
        self._no_match_token_index = token_to_alias_indices
        self._no_match_named_hack_title_game_ids = named_hack_title_game_ids
        # Preserve original wishlist order without rescanning all entries for
        # every page. This keeps the inverted prefilter's cost proportional to
        # the small candidate set rather than the full wishlist size.
        self._no_match_game_by_id = {id(game): game for game in wishlist}
        self._no_match_game_order = {
            id(game): index for index, game in enumerate(wishlist)
        }
        # Rare aliases made only of ignored/common words cannot be safely
        # prefiltered, so retain their games as conservative always-check cases.
        self._no_match_fallback_games = fallback_games

    def _candidate_wishlist_for_page(
        self,
        wishlist: list[dict[str, Any]],
        title: str,
        page_url: str,
    ) -> list[dict[str, Any]]:
        """Conservatively prefilter titles; the full classifier still decides identity."""
        self._prepare_no_match_candidate_index(wishlist)
        path = urllib.parse.urlsplit(page_url).path
        title_tokens = _normalized_tokens(self.core, title or "")
        path_tokens = _normalized_tokens(self.core, path)
        page_tokens = (
            set(title_tokens) | set(path_tokens)
        ) - NO_MATCH_IGNORED_TOKENS - {"pokemon"}

        candidate_game_ids = {id(game) for game in self._no_match_fallback_games}
        for hack_title, game_ids in self._no_match_named_hack_title_game_ids.items():
            if (
                _phrase_positions(title_tokens, list(hack_title))
                or _phrase_positions(path_tokens, list(hack_title))
            ):
                candidate_game_ids.update(game_ids)
        candidate_alias_indices: set[int] = set()
        for token in page_tokens:
            candidate_alias_indices.update(self._no_match_token_index.get(token, ()))
        candidate_game_ids.update(
            id(self._no_match_alias_records[index][0])
            for index in candidate_alias_indices
        )
        ordered_ids = sorted(
            candidate_game_ids,
            key=self._no_match_game_order.__getitem__,
        )
        return [self._no_match_game_by_id[game_id] for game_id in ordered_ids]

    def _note_no_match_page(
        self,
        summary: dict[str, Any],
        wishlist: list[dict[str, Any]],
        title: str,
        page_url: str,
        adapter: str,
    ) -> None:
        """Track unique unmatched pages using the precomputed wishlist token index."""
        summary["_no_match_page_urls"].add(page_url)
        path = urllib.parse.urlsplit(page_url).path
        page_tokens = set(_normalized_tokens(self.core, f"{title or ''} {path}"))
        page_tokens -= NO_MATCH_IGNORED_TOKENS
        if not page_tokens:
            return

        self._prepare_no_match_candidate_index(wishlist)
        candidate_indices: set[int] = set()
        for token in page_tokens:
            candidate_indices.update(self._no_match_token_index.get(token, ()))

        # Sorting restores the original wishlist/alias iteration order. This
        # keeps tie-breaking and the report's selected candidate unchanged.
        best: dict[str, Any] | None = None
        for alias_index in sorted(candidate_indices):
            game, alias_tokens = self._no_match_alias_records[alias_index]
            overlap = sorted(alias_tokens & page_tokens)
            coverage = len(overlap) / len(alias_tokens)
            precision = len(overlap) / len(page_tokens)
            score = 0.7 * coverage + 0.3 * precision
            if score < 0.20:
                continue
            candidate = {
                "candidate_wishlist_title": str(game.get("title", ""))[:160],
                "candidate_wishlist_key": self.core.wishlist_entry_key(game),
                "matched_title_tokens": overlap[:12],
                "wishlist_title_token_count": len(alias_tokens),
                "token_overlap_score": round(score, 3),
                "page_title": str(title or "")[:200],
                "page_url": self.core.safe_report_url(page_url),
                "adapter": adapter,
                "candidate_platform": (
                    self.core.detect_platform_hint(page_url)
                    or self.core.detect_platform_hint(str(title or ""))
                ),
            }
            rank = (score, len(overlap), len(alias_tokens))
            old_rank = (
                best["token_overlap_score"],
                len(best["matched_title_tokens"]),
                best["wishlist_title_token_count"],
            ) if best else None
            if best is None or rank > old_rank:
                best = candidate

        if best is None:
            return
        samples = summary["_no_match_candidate_samples_by_url"]
        previous = samples.get(page_url)
        if previous is not None:
            old_rank = (
                previous["token_overlap_score"],
                len(previous["matched_title_tokens"]),
            )
            new_rank = (best["token_overlap_score"], len(best["matched_title_tokens"]))
            if new_rank <= old_rank:
                return
        samples[page_url] = best
        if len(samples) > 20:
            worst_url = min(
                samples,
                key=lambda url: (
                    samples[url]["token_overlap_score"],
                    len(samples[url]["matched_title_tokens"]),
                ),
            )
            del samples[worst_url]

    def _finalize_no_match_audit(self, summary: dict[str, Any]) -> None:
        """Convert private collection state into a bounded JSON-safe report."""
        page_urls = summary.pop("_no_match_page_urls", set())
        samples = summary.pop("_no_match_candidate_samples_by_url", {})
        summary["no_match_pages_examined"] = len(page_urls)
        summary["no_match_candidate_samples"] = sorted(
            samples.values(),
            key=lambda item: (
                item.get("token_overlap_score", 0),
                len(item.get("matched_title_tokens", [])),
            ),
            reverse=True,
        )[:20]
        summary["ambiguous_samples"] = summary.pop("_ambiguous_samples", [])[:20]

    def _match_record(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        title: str,
        page_url: str,
        context: str,
        adapter: str,
        summary: dict[str, Any],
        *,
        require_exact_identity: bool = False,
    ) -> bool:
        if len(summary["catalog_record_ids"]) >= self.max_leads * 3:
            summary["lead_limit_reached"] = True
            return False
        if not page_url or not _same_host_url(page_url, summary["root_host"], self.core):
            return False
        page_url = _canonical_page_url(page_url)
        candidate_wishlist = self._candidate_wishlist_for_page(
            wishlist, title, page_url,
        )
        if not candidate_wishlist:
            self._note_no_match_page(summary, wishlist, title, page_url, adapter)
            return False
        classification = classify_catalog_page(
            self.core, candidate_wishlist, title, page_url, context,
        )
        category = classification.get("classification", "no_match")
        if category == "no_match":
            self._note_no_match_page(summary, wishlist, title, page_url, adapter)
            return False
        if category == "ambiguous":
            summary["ambiguous_records"] += 1
            samples = summary.setdefault("_ambiguous_samples", [])
            if len(samples) < 20:
                samples.append({
                    "page_title": str(title or "")[:200],
                    "page_url": self.core.safe_report_url(page_url),
                    "candidate_wishlist_titles": [
                        str(value)[:160] for value in classification.get("candidates", [])[:5]
                    ],
                    "candidate_wishlist_entries": [
                        {
                            "title": str(item.get("title", ""))[:160],
                            "platform": str(item.get("platform", ""))[:80],
                        }
                        for item in candidate_wishlist[:5]
                    ],
                    "candidate_platform": str(classification.get("candidate_platform", ""))[:80],
                    "adapter": adapter,
                })
            return False
        if (
            require_exact_identity
            and classification.get("underlying_classification", category) != "exact"
        ):
            # When a link label is only a number/badge, do not attach a page to
            # a broad franchise substring. Exact URL identity is still accepted.
            summary["ambiguous_records"] += 1
            return False
        game = classification.get("game")
        if not isinstance(game, dict):
            return False

        key = self.core.wishlist_entry_key(game)
        record_id = hashlib.sha256(
            f"{source.get('id', '')}\0{key}\0{page_url}".encode("utf-8")
        ).hexdigest()[:20]
        existing = self.index_entries.get(record_id)
        now_iso = self.core.now_iso()
        status_by_category = {
            "exact": "catalog_only",
            "supporting": "supporting_reference_only",
            "variant": "variant_reference_only",
            "related": "related_reference_only",
            "platform_mismatch": "platform_mismatch_only",
        }
        identity_by_category = {
            "exact": "catalog_title_match_not_file_verification",
            "supporting": "supporting_reference_not_a_game_listing",
            "variant": "possible_modified_variant_of_wishlist_title",
            "related": "related_title_reference_not_an_exact_match",
            "platform_mismatch": "platform_mismatch_reference_not_an_exact_match",
        }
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
        }
        record.update({
            "page_url": page_url,
            "page_urls": [page_url],
            "page_title": str(title or "")[:240],
            "page_type": classification.get("page_type", "unknown"),
            "match_classification": category,
            "underlying_classification": classification.get("underlying_classification", category),
            "match_relationship": {
                "exact": "exact_wishlist_title",
                "supporting": "supporting_reference",
                "variant": "modified_variant_of_wishlist_title",
                "related": "related_title_reference",
                "platform_mismatch": "platform_mismatch_reference",
            }[category],
            "candidate_platform": classification.get("candidate_platform", ""),
            "platform_status": classification.get("platform_status", "unspecified"),
            "variant_markers": classification.get("variant_markers", []),
            "confidence": int(classification.get("confidence", 0)),
            "confidence_basis": "catalog_text_identity_only_not_file_verification",
            "evidence": [f"{adapter}: {classification.get('evidence', '')}"],
            "adapters": [adapter],
            "identity_status": identity_by_category[category],
            "status": status_by_category[category],
            "last_seen": now_iso,
            "historical": False,
            "historical_reason": "",
            "historical_since": "",
            "last_confirmed_scan": str(summary.get("scan_id", "")),
        })
        record.pop("pending_scan_id", None)
        if isinstance(existing, dict):
            record["adapters"] = sorted(set(existing.get("adapters", [])) | {adapter})
            previous_evidence = list(existing.get("evidence", []))
            item_evidence = f"{adapter}: {classification.get('evidence', '')}"
            record["evidence"] = sorted(set(previous_evidence) | {item_evidence})
        self.index_entries[record_id] = record
        self.index_updates_since_checkpoint += 1
        if self.index_updates_since_checkpoint >= self.index_checkpoint_interval:
            self._save_index()

        if record_id not in summary["catalog_record_ids"]:
            summary["catalog_record_ids"].add(record_id)
            if category == "exact":
                if key not in summary["matched_wishlist_keys"]:
                    summary["matches"] += 1
                summary["matched_wishlist_keys"].add(key)
            elif category == "variant":
                summary["variant_references"] += 1
            elif category == "related":
                summary["related_title_references"] += 1
            elif category == "supporting":
                summary["supporting_references"] += 1
            elif category == "platform_mismatch":
                summary["platform_mismatch_references"] += 1
        return True

    def _wordpress(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        origin: str,
        summary: dict[str, Any],
    ) -> bool:
        endpoint = urllib.parse.urljoin(origin, "wp-json/wp/v2/posts")
        if not _robots_url_allowed(endpoint, summary.get("_robots_rules", [])):
            summary["robots_disallowed_urls"] += 1
            summary["wordpress_status"] = "robots_disallowed"
            return False
        any_success = False
        page = 1
        while True:
            query = urllib.parse.urlencode({
                "per_page": "100",
                "page": str(page),
                "_fields": "link,slug,title,excerpt",
            })
            url = endpoint + "?" + query
            payload, outcome = self._fetch_parsed(
                url, "wordpress_posts_v2",
                lambda result: _parse_wordpress(result, self.core),
                summary, summary["root_host"],
            )
            if payload is None:
                if outcome == "budget":
                    summary["request_budget_reached"] = True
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
                if not _robots_url_allowed(link, summary.get("_robots_rules", [])):
                    summary["robots_disallowed_urls"] += 1
                    continue
                self._match_record(
                    source, wishlist, str(item.get("title", "")), link,
                    str(item.get("excerpt", "")), "wordpress_rest", summary,
                )
            total_pages = max(1, int(payload.get("total_pages", 1)))
            if page >= total_pages:
                break
            page += 1
        return any_success

    def _sitemaps(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        origin: str,
        summary: dict[str, Any],
    ) -> bool:
        robots_url = urllib.parse.urljoin(origin, "robots.txt")
        if summary.get("_robots_checked"):
            robots = summary.get("_robots_payload")
        else:
            robots, _ = self._fetch_parsed(
                robots_url, "robots_sitemaps_v2", _parse_robots,
                summary, summary["root_host"],
            )
            summary["_robots_checked"] = True
            summary["_robots_payload"] = robots
            if robots is None and not _source_stop_requested(summary):
                summary["robots_fetch_failed"] = bool(summary["request_errors"])
        if _source_stop_requested(summary):
            return False
        robots_rules = _robots_rules_for_user_agent(
            robots, str(getattr(self.core, "USER_AGENT", "")),
        )
        summary["_robots_rules"] = robots_rules
        sitemap_urls = []
        if robots:
            for raw in robots.get("sitemaps", []):
                absolute = urllib.parse.urljoin(robots_url, str(raw))
                if not _same_host_url(absolute, summary["root_host"], self.core):
                    summary["external_urls_skipped"] += 1
                    continue
                if not _robots_url_allowed(absolute, robots_rules):
                    summary["robots_disallowed_urls"] += 1
                    continue
                if absolute not in sitemap_urls:
                    sitemap_urls.append(absolute)
        if not sitemap_urls:
            fallback_sitemap = urllib.parse.urljoin(origin, "sitemap.xml")
            if _robots_url_allowed(fallback_sitemap, robots_rules):
                sitemap_urls.append(fallback_sitemap)
            else:
                summary["robots_disallowed_urls"] += 1

        page_urls: list[str] = []
        seen_page_urls: set[str] = set()
        visited_maps: set[str] = set()
        map_queue = deque(dict.fromkeys(
            _canonical_page_url(url) for url in sitemap_urls
        ))
        queued_maps = set(map_queue)
        while map_queue:
            sitemap_url = map_queue.popleft()
            queued_maps.discard(sitemap_url)
            if sitemap_url in visited_maps:
                continue
            visited_maps.add(sitemap_url)
            payload, outcome = self._fetch_parsed(
                sitemap_url, "sitemap_xml_v2",
                lambda result: _parse_sitemap(result, self.core),
                summary, summary["root_host"],
            )
            if not payload:
                if outcome == "budget":
                    summary["request_budget_reached"] = True
                    # Continue through the queue: _fetch_parsed() checks
                    # unexpired cache entries before the shared request budget,
                    # so later cached pages can be inspected without new calls.
                    continue
                if _source_stop_requested(summary):
                    break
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
                    if not _robots_url_allowed(absolute, robots_rules):
                        summary["robots_disallowed_urls"] += 1
                        continue
                    child_maps.append(_canonical_page_url(absolute))
                child_maps.sort(key=lambda item: (
                    0 if set(self.core.normalize_text(urllib.parse.urlsplit(item).path).split()) & {"post", "game", "rom", "product"} else 1,
                    item,
                ))
                for child in child_maps:
                    if child not in visited_maps and child not in queued_maps:
                        queued_maps.add(child)
                        map_queue.append(child)
            else:
                for raw in urls:
                    absolute = urllib.parse.urljoin(sitemap_url, str(raw))
                    if _same_host_url(absolute, summary["root_host"], self.core):
                        if not _robots_url_allowed(absolute, robots_rules):
                            summary["robots_disallowed_urls"] += 1
                            continue
                        canonical = _canonical_page_url(absolute)
                        if canonical not in seen_page_urls:
                            seen_page_urls.add(canonical)
                            page_urls.append(canonical)
                    else:
                        summary["external_urls_skipped"] += 1
        summary["sitemap_page_urls_seen"] += len(page_urls)
        matched = False
        for page_url in page_urls:
            if len(summary["catalog_record_ids"]) >= self.max_leads * 3:
                summary["lead_limit_reached"] = True
                break
            path = urllib.parse.unquote(urllib.parse.urlsplit(page_url).path)
            suffix = Path(path).suffix.casefold()
            if suffix in self.core.DOWNLOAD_EXTENSIONS or suffix in self.core.PATCH_EXTENSIONS:
                continue
            matched = self._match_record(
                source, wishlist, path, page_url,
                "URL slug extracted from a same-host sitemap.", "sitemap_slug", summary,
            ) or matched
            if summary["matches"] >= self.max_leads:
                summary["lead_limit_reached"] = True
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
            if not _robots_url_allowed(url, summary.get("_robots_rules", [])):
                summary["robots_disallowed_urls"] += 1
                continue
            payload, _ = self._fetch_parsed(url, "rss_atom_v2", lambda result: _parse_feed(result, self.core), summary, summary["root_host"])
            if _source_stop_requested(summary):
                break
            if payload is None:
                continue
            summary["feed_status"] = "available"
            summary["feed_records_examined"] += len(payload.get("items", []))
            for item in payload.get("items", []):
                page_url = urllib.parse.urljoin(url, str(item.get("link", "")))
                if not _robots_url_allowed(page_url, summary.get("_robots_rules", [])):
                    summary["robots_disallowed_urls"] += 1
                    continue
                matched = self._match_record(
                    source, wishlist, str(item.get("title", "")), page_url,
                    str(item.get("description", "")), "rss_atom", summary,
                ) or matched
            if payload.get("items"):
                break
        return matched

    def _html_indexes(
        self,
        source: dict[str, Any],
        wishlist: list[dict[str, Any]],
        root: str,
        summary: dict[str, Any],
    ) -> bool:
        if not _robots_url_allowed(root, summary.get("_robots_rules", [])):
            summary["robots_disallowed_urls"] += 1
            return False
        root_payload, _ = self._fetch_parsed(root, "html_index_v2", lambda result: _parse_html_index(result, self.core), summary, summary["root_host"])
        if not root_payload:
            return False

        summary["html_index_pages_examined"] += 1
        matched = summary["matches"] > 0
        candidates: list[tuple[int, str]] = []
        queued_pages: set[str] = set()
        visited_pages: set[str] = {_canonical_page_url(root)}

        def inspect_links(base_url: str, payload: dict[str, Any]) -> None:
            nonlocal matched
            for link in payload.get("links", []):
                absolute = urllib.parse.urljoin(base_url, str(link.get("href", "")))
                if not _same_host_url(absolute, summary["root_host"], self.core):
                    summary["external_urls_skipped"] += 1
                    continue

                if not _robots_url_allowed(absolute, summary.get("_robots_rules", [])):
                    summary["robots_disallowed_urls"] += 1
                    continue

                path = urllib.parse.urlsplit(absolute).path
                suffix = Path(urllib.parse.unquote(path)).suffix.casefold()
                if suffix in self.core.DOWNLOAD_EXTENSIONS or suffix in self.core.PATCH_EXTENSIONS:
                    # The catalog index intentionally never stores direct game-file URLs.
                    continue

                label = _reliable_catalog_label(
                    " ".join((str(link.get("text", "")), str(link.get("title", ""))))
                )
                context = str(link.get("context", ""))
                if self._match_record(
                    source, wishlist, label or path, absolute, context, "html_listing", summary,
                    require_exact_identity=not bool(label),
                ):
                    matched = True
                    continue

                path_tokens = set(self.core.normalize_text(urllib.parse.unquote(path)).split())
                label_tokens = set(self.core.normalize_text(label).split())
                if path_tokens & LOW_VALUE_PATH_TERMS:
                    continue
                is_alphabet_index = bool(ALPHABET_INDEX_PATH.fullmatch(urllib.parse.unquote(path)))
                if not (path_tokens & CATALOG_PATH_TERMS or label_tokens & CATALOG_PATH_TERMS or is_alphabet_index):
                    continue

                candidate_url = _canonical_page_url(absolute)
                if candidate_url in visited_pages or candidate_url in queued_pages:
                    continue
                queued_pages.add(candidate_url)
                heapq.heappush(
                    candidates,
                    (self._index_priority(candidate_url, label), candidate_url),
                )

        # Start with category/catalog links from the home page, then expand
        # recursively through newly discovered same-host category indexes.
        inspect_links(root, root_payload)
        fetched = 0
        while candidates:
            _, page_url = heapq.heappop(candidates)
            if page_url in visited_pages:
                continue
            visited_pages.add(page_url)
            payload, outcome = self._fetch_parsed(
                page_url, "html_index_v2",
                lambda result: _parse_html_index(result, self.core),
                summary, summary["root_host"],
            )
            if not payload:
                if outcome == "budget":
                    summary["request_budget_reached"] = True
                    # Continue through the queue: _fetch_parsed() checks
                    # unexpired cache entries before the shared request budget,
                    # so later cached pages can be inspected without new calls.
                    continue
                if _source_stop_requested(summary):
                    break
                continue

            fetched += 1
            summary["html_index_pages_examined"] += 1
            inspect_links(page_url, payload)
            if summary["matches"] >= self.max_leads:
                summary["lead_limit_reached"] = True
                break

        return matched

    def _index_priority(self, url: str, label: str) -> int:
        parsed = urllib.parse.urlsplit(url)
        tokens = set(self.core.normalize_text(urllib.parse.unquote(parsed.path)).split())
        label_tokens = set(self.core.normalize_text(label).split())
        priority = 100 - min(24, max(0, len([p for p in parsed.path.split("/") if p]) - 1) * 4)
        if ALPHABET_INDEX_PATH.fullmatch(urllib.parse.unquote(parsed.path)):
            priority -= 12
        priority -= 18 * len(tokens & (CATALOG_PATH_TERMS - {"nintendo", "pokemon"}))
        priority -= 10 * len(label_tokens & {"games", "roms", "catalog", "library"})
        priority += 25 * len(tokens & LOW_VALUE_PATH_TERMS)
        return priority

    def _revalidate_saved_index_records(
        self,
        wishlist: list[dict[str, Any]],
        active_source_ids: set[str],
        scan_id: str,
    ) -> None:
        """Reclassify saved pages and mark all unobserved records as historical."""
        wishlist_by_key = {
            self.core.wishlist_entry_key(item): item for item in wishlist
        }
        category_status = {
            "exact": ("catalog_only", "catalog_title_match_not_file_verification"),
            "supporting": ("supporting_reference_only", "supporting_reference_not_a_game_listing"),
            "variant": ("variant_reference_only", "possible_modified_variant_of_wishlist_title"),
            "related": ("related_reference_only", "related_title_reference_not_an_exact_match"),
            "platform_mismatch": ("platform_mismatch_only", "platform_mismatch_reference_not_an_exact_match"),
        }
        now = self.core.now_iso()
        for record in self.index_entries.values():
            if not isinstance(record, dict):
                continue
            source_id = str(record.get("source_id", ""))
            record["historical"] = True
            record["historical_reason"] = (
                "source_not_currently_enabled_and_authorized"
                if source_id not in active_source_ids
                else "not_reobserved_in_current_scan"
            )
            record["historical_since"] = record.get("historical_since") or now
            record["pending_scan_id"] = scan_id
            game = wishlist_by_key.get(str(record.get("wishlist_key", "")))
            if not isinstance(game, dict):
                record["revalidation_classification"] = "wishlist_entry_removed"
                continue

            reassessed = classify_catalog_page(
                self.core,
                [game],
                str(record.get("page_title", "")),
                str(record.get("page_url", "")),
            )
            category = str(reassessed.get("classification", "no_match"))
            record["revalidation_classification"] = category
            record["revalidated_at"] = now
            if category not in category_status:
                record["historical_reason"] = "current_classifier_no_longer_confirms_identity"
                continue

            status, identity_status = category_status[category]
            record.update({
                "match_classification": category,
                "underlying_classification": reassessed.get("underlying_classification", category),
                "status": status,
                "identity_status": identity_status,
                "page_type": reassessed.get("page_type", record.get("page_type", "unknown")),
                "candidate_platform": reassessed.get("candidate_platform", ""),
                "platform_status": reassessed.get("platform_status", "unspecified"),
                "variant_markers": reassessed.get("variant_markers", []),
                "confidence": int(reassessed.get("confidence", 0)),
                "confidence_basis": "reclassified_saved_page_text_not_file_verification",
            })

    def _saved_exact_wishlist_keys(
        self,
        wishlist: list[dict[str, Any]],
        active_source_ids: set[str] | None = None,
    ) -> list[str]:
        """Return exact records reobserved in this scan from currently authorized sources."""
        if active_source_ids is None:
            raw = self.core.load_json(self.core.SOURCES_PATH, {"sources": []})
            active_source_ids = {
                str(source.get("id", ""))
                for source in raw.get("sources", [])
                if isinstance(source, dict)
                and source.get("enabled", True)
                and source.get("authorized_by_user")
                and source.get("id")
            } if isinstance(raw, dict) else set()
        current_keys = {self.core.wishlist_entry_key(item) for item in wishlist}
        return sorted({
            str(record.get("wishlist_key", ""))
            for record in self.index_entries.values()
            if isinstance(record, dict)
            and record.get("match_classification") == "exact"
            and not record.get("historical", True)
            and str(record.get("source_id", "")) in active_source_ids
            and str(record.get("wishlist_key", "")) in current_keys
        })

    def _historical_exact_wishlist_keys(self, wishlist: list[dict[str, Any]]) -> list[str]:
        """Return preserved exact-title records that were not reobserved this scan."""
        current_keys = {self.core.wishlist_entry_key(item) for item in wishlist}
        return sorted({
            str(record.get("wishlist_key", ""))
            for record in self.index_entries.values()
            if isinstance(record, dict)
            and record.get("match_classification") == "exact"
            and record.get("historical", True)
            and record.get("revalidation_classification") == "exact"
            and str(record.get("wishlist_key", "")) in current_keys
        })

    def scan(self) -> tuple[int, list[dict[str, Any]]]:
        wishlist = self.core.load_wishlist()
        if not wishlist:
            print("Your wishlist is empty. Add titles to data/wishlist.json first.")
            return 0, []

        # Build the conservative title-token prefilter once for this wishlist.
        # Every candidate still goes through the unchanged full identity classifier.
        self._prepare_no_match_candidate_index(wishlist)

        # Revalidate existing weak single-word related records under the stricter
        # identity rule. This removes previously persisted collisions such as
        # "Celeste" matching the unrelated ZX Spectrum title "Marie Celeste".
        wishlist_by_key = {
            self.core.wishlist_entry_key(item): item for item in wishlist
        }
        pruned_single_word_related_records = 0
        for record_id, record in list(self.index_entries.items()):
            if not isinstance(record, dict) or record.get("match_classification") != "related":
                continue
            game = wishlist_by_key.get(str(record.get("wishlist_key", "")))
            if not isinstance(game, dict):
                continue
            aliases = [str(game.get("title", "")), *[
                str(value) for value in game.get("aliases", [])
            ]]
            if not any(
                len(_normalized_tokens(self.core, alias)) == 1
                for alias in aliases if alias.strip()
            ):
                continue
            reassessed = classify_catalog_page(
                self.core,
                [game],
                str(record.get("page_title", "")),
                str(record.get("page_url", "")),
            )
            if reassessed.get("classification") == "no_match":
                del self.index_entries[record_id]
                pruned_single_word_related_records += 1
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
        started = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        active_source_ids = {
            str(source.get("id", ""))
            for source in sources
            if source.get("authorized_by_user") and source.get("id")
        }
        self._revalidate_saved_index_records(wishlist, active_source_ids, started)
        report_path = Path(self.core.REPORT_DIR) / f"catalog_discovery_{started}.json"
        for source in sources:
            source_url = str(source.get("url", "")).strip()
            parsed = urllib.parse.urlsplit(source_url)
            root_host = parsed.hostname or ""
            summary = {
                "source": self.core.safe_report_url(source_url),
                "source_label": source.get("label", root_host or "unknown source"),
                "scan_id": started,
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
                "robots_disallowed_urls": 0,
                "_robots_rules": [],
                "ambiguous_records": 0,
                "matches": 0,
                "variant_references": 0,
                "related_title_references": 0,
                "supporting_references": 0,
                "platform_mismatch_references": 0,
                "catalog_record_ids": set(),
                "matched_wishlist_keys": set(),
                "_no_match_page_urls": set(),
                "_no_match_candidate_samples_by_url": {},
                "errors": [],
                "request_errors": 0,
                "successful_fetches": 0,
                "catalog_successful_fetches": 0,
                "_robots_url": "",
                "http_not_found_responses": 0,
                "robots_fetch_failed": False,
                "_robots_checked": False,
                "_robots_payload": None,
                "access_blocked_http_status": None,
                "rate_limited_http_status": None,
                "retry_after": None,
                "_ambiguous_samples": [],
                "request_budget_reached": False,
                "lead_limit_reached": False,
                "adapters_used": [],
            }
            if not source.get("authorized_by_user"):
                summary["reason"] = "Source authorization was not confirmed."
                summary["matched_wishlist_keys"] = []
                self._finalize_no_match_audit(summary)
                summaries.append(summary)
                continue
            if parsed.scheme not in {"http", "https"} or not root_host:
                summary["reason"] = "Source URL must be an absolute HTTP(S) URL."
                summary["matched_wishlist_keys"] = []
                self._finalize_no_match_audit(summary)
                summaries.append(summary)
                continue

            root_host = root_host.casefold().rstrip(".")
            summary["root_host"] = root_host
            origin = _origin(source_url)
            self.fetcher = self._make_fetcher(root_host)
            try:
                robots_url = urllib.parse.urljoin(origin, "robots.txt")
                summary["_robots_url"] = robots_url
                robots_payload, _ = self._fetch_parsed(
                    robots_url, "robots_sitemaps_v2", _parse_robots,
                    summary, summary["root_host"],
                )
                summary["_robots_checked"] = True
                summary["_robots_payload"] = robots_payload
                summary["_robots_rules"] = _robots_rules_for_user_agent(
                    robots_payload, str(getattr(self.core, "USER_AGENT", "")),
                )
                if robots_payload is None and not _source_stop_requested(summary):
                    summary["robots_fetch_failed"] = bool(summary["request_errors"])
                wp_ok = False
                if not _source_stop_requested(summary):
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
                if need_fallback_indexes and not _source_stop_requested(summary):
                    sitemap_ok = self._sitemaps(source, wishlist, origin, summary)
                    if sitemap_ok or summary["sitemap_files_examined"]:
                        summary["adapters_used"].append("robots_sitemap")
                    if not _source_stop_requested(summary):
                        feed_ok = self._feed(source, wishlist, origin, summary)
                        if feed_ok or summary["feed_status"] == "available":
                            summary["adapters_used"].append("rss_atom")
                    if not _source_stop_requested(summary):
                        html_ok = self._html_indexes(source, wishlist, source_url, summary)
                        if html_ok or summary["html_index_pages_examined"]:
                            summary["adapters_used"].append("html_indexes")
                summary["status"] = (
                    "access_blocked" if summary["access_blocked_http_status"]
                    else "catalog_matches_found" if summary["matches"]
                    else "catalog_references_found" if summary["catalog_record_ids"]
                    else "no_catalog_matches"
                )
                summary["diagnosis"] = (
                    f"The source returned HTTP {summary['access_blocked_http_status']}. "
                    "NUGE stopped probing alternate catalog endpoints. This is an access "
                    "restriction, not evidence that wishlist titles are absent; no access-control "
                    "bypass is attempted."
                    if summary["access_blocked_http_status"] else
                    "Exact wishlist-title page metadata was found. Modified variants, "
                    "related editions, and supporting pages are classified separately; "
                    "none of these references verifies a game file."
                    if summary["matches"] else
                    "No exact wishlist-title metadata was found through the supported public catalog indexes. "
                    "The site may require JavaScript, an unsupported custom API, or manual inspection."
                )
                if summary["request_budget_reached"]:
                    summary["diagnosis"] += " The per-source request budget was reached."
            except Exception as exc:
                summary["status"] = "partial_scan"
                summary["reason"] = f"{type(exc).__name__}: {exc}"
            final_source_records = [
                self.index_entries[record_id]
                for record_id in summary["catalog_record_ids"]
                if record_id in self.index_entries
            ]
            final_exact_keys = {
                item.get("wishlist_key", "")
                for item in final_source_records
                if item.get("match_classification") == "exact" and item.get("wishlist_key")
            }
            summary["matches"] = len(final_exact_keys)
            summary["variant_references"] = sum(
                item.get("match_classification") == "variant" for item in final_source_records
            )
            summary["related_title_references"] = sum(
                item.get("match_classification") == "related" for item in final_source_records
            )
            summary["supporting_references"] = sum(
                item.get("match_classification") == "supporting" for item in final_source_records
            )
            summary["platform_mismatch_references"] = sum(
                item.get("match_classification") == "platform_mismatch" for item in final_source_records
            )
            summary["matched_wishlist_keys"] = final_exact_keys
            self._finalize_no_match_audit(summary)
            summary.pop("_robots_payload", None)
            summary.pop("_robots_checked", None)
            summary.pop("_robots_rules", None)
            summary.pop("_robots_url", None)
            if summary["access_blocked_http_status"]:
                summary["status"] = (
                    "partial_scan" if summary["catalog_successful_fetches"] else "access_blocked"
                )
                summary["diagnosis"] = (
                    f"The source returned HTTP {summary['access_blocked_http_status']}. "
                    "NUGE stopped probing alternate catalog endpoints. This is an access "
                    "restriction, not evidence that wishlist titles are absent; no access-control "
                    "bypass is attempted."
                )
            elif summary["rate_limited_http_status"] == 429:
                summary["status"] = (
                    "partial_scan" if summary["catalog_successful_fetches"] else "scan_failed"
                )
                retry_note = (
                    f" Retry-After: {summary['retry_after']}."
                    if summary.get("retry_after") else
                    " The server did not provide a Retry-After value."
                )
                summary["diagnosis"] = (
                    "The source rate-limited this scan with HTTP 429. NUGE stopped all further "
                    "requests to this source for this run." + retry_note
                )
            elif summary["request_errors"] or (
                summary["requests"] and not summary["successful_fetches"]
            ):
                summary["status"] = (
                    "partial_scan" if summary["catalog_successful_fetches"] else "scan_failed"
                )
                first_error = summary["errors"][0] if summary["errors"] else (
                    f"All {summary['http_not_found_responses']} probed endpoint(s) returned HTTP 404/410."
                    if summary["http_not_found_responses"] else
                    "No error detail was retained."
                )
                summary["diagnosis"] = (
                    f"{summary['request_errors']} catalog request(s) failed; "
                    f"{summary['successful_fetches']} request(s) succeeded; "
                    f"{summary['http_not_found_responses']} endpoint(s) were not found. "
                    f"First error: {first_error}"
                )
            else:
                if summary["status"] != "partial_scan":
                    summary["status"] = (
                        "catalog_matches_found" if summary["matches"]
                        else "catalog_references_found" if final_source_records
                        else "no_catalog_matches"
                    )
                summary["diagnosis"] = (
                    "Exact wishlist-title page metadata was found. Modified variants, "
                    "related editions, and supporting pages are classified separately; "
                    "none of these references verifies a game file."
                    if summary["matches"] else
                    "No exact wishlist-title metadata was found through the supported public catalog indexes. "
                    "The site may require JavaScript, an unsupported custom API, or manual inspection."
                )
            if summary["request_budget_reached"]:
                summary["diagnosis"] += " The per-source request budget was reached."
            keys = final_exact_keys
            scan_keys.update(keys)
            for record_id in summary["catalog_record_ids"]:
                item = self.index_entries.get(record_id)
                if item:
                    run_leads.append(item)
            summary["matched_wishlist_keys"] = sorted(keys)
            summary["catalog_record_ids"] = sorted(summary["catalog_record_ids"])
            del summary["root_host"]
            print(
                f"  {summary['source_label']}: {summary['status']} | "
                f"{summary['matches']} exact title matches | "
                f"{summary['variant_references']} variants | "
                f"{summary['supporting_references']} supporting pages | "
                f"{summary['requests']} requests | {summary['cache_hits']} cache hits",
                flush=True,
            )
            if summary["no_match_pages_examined"]:
                print(
                    f"    {summary['no_match_pages_examined']} page URLs examined with no wishlist-title match; "
                    "closest title-overlap examples saved in the report.",
                    flush=True,
                )
            self._save_cache()
            self._save_index()
            summaries.append(summary)
            # Checkpoint the report after each completed source.
            saved_index_keys = self._saved_exact_wishlist_keys(wishlist, active_source_ids)
            historical_exact_keys = self._historical_exact_wishlist_keys(wishlist)
            current_wishlist_keys = {self.core.wishlist_entry_key(item) for item in wishlist}
            saved_index_unmatched_keys = sorted(current_wishlist_keys - set(saved_index_keys))
            self.core.atomic_json(report_path, {
                "mode": "catalog_metadata_only",
                "scan_status": "in_progress",
                "summaries": summaries,
                # "matches" counts unique wishlist entries; page-reference
                # fields below count distinct catalog pages and may be larger.
                "catalog_matches_this_scan": len(scan_keys),
                "catalog_unique_wishlist_entries_matched_this_scan": len(scan_keys),
                "catalog_exact_page_references_this_scan": sum(
                    item.get("match_classification") == "exact" for item in run_leads
                ),
                "catalog_references_this_scan": len({item.get("id") for item in run_leads}),
                "catalog_variant_references_this_scan": sum(item.get("match_classification") == "variant" for item in run_leads),
                "catalog_related_title_references_this_scan": sum(item.get("match_classification") == "related" for item in run_leads),
                "catalog_supporting_references_this_scan": sum(item.get("match_classification") == "supporting" for item in run_leads),
                "catalog_platform_mismatch_references_this_scan": sum(item.get("match_classification") == "platform_mismatch" for item in run_leads),
                "catalog_no_match_page_urls_examined_this_scan": sum(
                    item.get("no_match_pages_examined", 0) for item in summaries
                ),
                "catalog_stale_single_word_related_records_pruned_this_scan": pruned_single_word_related_records,
                "legacy_unverified_records_preserved": len(self.legacy_entries),
                "wishlist_total": len(wishlist),
                "wishlist_matched": len(scan_keys),
                "wishlist_matched_keys_this_scan": sorted(scan_keys),
                "catalog_unique_wishlist_entries_in_saved_index": len(saved_index_keys),
                "wishlist_matched_keys_in_saved_index": saved_index_keys,
                "catalog_historical_exact_wishlist_entries_preserved": len(historical_exact_keys),
                "historical_exact_wishlist_keys_preserved": historical_exact_keys,
                "wishlist_unmatched_count_in_saved_index": len(saved_index_unmatched_keys),
                "wishlist_unmatched_keys_in_saved_index": saved_index_unmatched_keys,
                "saved_index_coverage_note": (
                    "Saved-index exact matches count only page records reobserved in this scan from currently "
                    "enabled, user-authorized sources and reclassified as exact. Older or unconfirmed records "
                    "remain preserved as historical references and are listed separately; they are not counted "
                    "as current coverage."
                ),
                "wishlist_unmatched_count_this_scan": len(wishlist) - len(scan_keys),
                "wishlist_unmatched_keys_this_scan": [
                    self.core.wishlist_entry_key(item)
                    for item in wishlist
                    if self.core.wishlist_entry_key(item) not in scan_keys
                ],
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
        final_report = self.core.load_json(report_path, None)
        if isinstance(final_report, dict) and final_report.get("mode") == "catalog_metadata_only":
            source_warning_statuses = {"access_blocked", "blocked", "partial_scan", "scan_failed"}
            final_report["scan_status"] = (
                "completed_with_source_warnings"
                if any(str(item.get("status", "")) in source_warning_statuses for item in summaries)
                else "complete"
            )
            final_report["scan_completed_at"] = self.core.now_iso()
            self.core.atomic_json(report_path, final_report)
        unmatched = [
            item.get("title", "Untitled")
            for item in wishlist
            if self.core.wishlist_entry_key(item) not in scan_keys
        ]
        saved_index_keys = self._saved_exact_wishlist_keys(wishlist, active_source_ids)
        print(
            f"\nCatalog discovery complete: {len(scan_keys)}/{len(wishlist)} wishlist entries "
            f"matched in this scan; {len(saved_index_keys)}/{len(wishlist)} have exact-title "
            f"references in the saved index. {len(run_leads)} catalog references reported."
        )
        print(f"Saved catalog index: {self.index_path}")
        print(f"Catalog report: {report_path}")
        print("This scan does not fetch game files. Use local-folder import for files you already possess.")
        return 0, summaries


def scan_catalog_sources(core: Any, config: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Entry point used by the free launcher."""
    return CatalogScanner(core, config).scan()
