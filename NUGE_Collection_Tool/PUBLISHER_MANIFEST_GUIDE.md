NUGE 1.5.0 — REVIEWED PUBLISHER DISTRIBUTION MANIFESTS
=====================================================

PURPOSE
-------
This is an opt-in route for files a publisher/rightsholder explicitly permits
people to redistribute: homebrew, public-domain titles, and authorized fan
games. It is not a ROM-site crawler and does not convert catalog-page URLs into
file downloads.

NUGE cannot independently prove that a publisher's rights statement is genuine.
Before adding a manifest, you must inspect the publisher, the rightsholder, and
the licence terms yourself. The exact manifest bytes are pinned by SHA-256;
even a later manifest edit requires you to remove and re-add the source after
reviewing the changed content.

MENU WORKFLOW
-------------
1. Add a wishlist entry or edit the canonical wishlist JSON so the title has
   the correct platform and one explicit distribution_type:
     homebrew
     public_domain
     authorized_fan_game
   "unspecified" remains local-file-only. Do not relabel commercial titles to
   make them eligible.

2. Use menu option 13, Add an authorized publisher distribution manifest.
   Supply the publisher's HTTPS JSON manifest URL, a label, and any additional
   asset hostnames used by the file links. The manifest host is automatically
   allowed. Enter the exact confirmation phrase only after you have reviewed
   the publisher and every applicable licence.

3. Use menu option 2. NUGE performs its normal catalog scan separately, then
   checks each registered publisher manifest and adds only exact wishlist
   matches with matching platform and distribution classification.

4. Use option 3 to download eligible files. NUGE re-fetches the manifest and
   verifies it still has exactly the reviewed SHA-256 before considering the
   queued entry. It then downloads over HTTPS and verifies the declared file
   size and SHA-256 before validation/import.

5. Use option 14 to disable, re-enable, or remove a manifest registration.
   Disabling/removing a source does not remove any already imported library
   files. Existing queue entries from disabled/removed/changed sources are held.

MANIFEST FORMAT
---------------
A manifest is UTF-8 JSON (a BOM is accepted) and has this shape:

{
  "schema_version": 1,
  "publisher": "Example Homebrew Publisher",
  "entries": [
    {
      "id": "unique-publisher-entry-id",
      "title": "Example Homebrew",
      "platform": "GameBoyAdvance",
      "distribution_type": "homebrew",
      "redistribution_allowed": true,
      "rights_holder": "Example Homebrew Publisher",
      "license_id": "CC0-1.0",
      "license_url": "https://example.org/license",
      "url": "https://downloads.example.org/Example%20Homebrew.gba",
      "filename": "Example Homebrew.gba",
      "size_bytes": 1048576,
      "sha256": "REPLACE_WITH_64_HEX_CHARACTERS"
    }
  ]
}

Every file entry must identify the exact wishlist title and platform, explicitly
set redistribution_allowed to true, use an allowed distribution_type, identify
the rights holder and licence, and declare the exact direct-file URL, filename,
byte size, and 64-character SHA-256. The filename must match the URL basename.
The file URL must use HTTPS and a supported ROM extension (or ZIP, as described
below). Authentication/token query strings, embedded credentials, fragments,
nonstandard ports, and unapproved hosts are rejected.

The 'id' should be stable and unique within the publisher manifest. Entries
without an ID can still be identified from their title/platform/file identity,
but a publisher-provided ID is recommended.

ZIP FILES
---------
ZIP is the only archive format automatically extracted by this version.
7z, RAR, and self-extracting installers are not supported.

A publisher ZIP entry must describe exactly one ROM member. Add this object to
the entry:

      "archive_member": {
        "filename": "Example Homebrew.gba",
        "title": "Example Homebrew",
        "platform": "GameBoyAdvance",
        "size_bytes": 1048576,
        "sha256": "REPLACE_WITH_MEMBER_SHA256"
      }

The outer ZIP's size and SHA-256 verify the downloaded archive. The archive
member's exact filename, size, and SHA-256 are checked after safe extraction.
Publisher-authorized ZIPs containing zero or multiple ROM members are rejected;
NUGE will not silently import undeclared extra games from a bundle. Normal
local ZIP import retains its existing multi-member validation workflow.

HOST PERMISSIONS AND NETWORK SAFETY
-----------------------------------
- HTTPS is required for both the manifest and all file downloads/redirects.
- The manifest host is automatically allowed. Add only the specific CDN/file
  hostnames you reviewed; wildcards and URL paths are not accepted as hostnames.
- DNS is rechecked and private, reserved, loopback, link-local, multicast, and
  otherwise non-public addresses are blocked by the existing SafeFetcher.
- The licence URL is stored as attribution/evidence; NUGE does not crawl it or
  infer legal permission from the URL alone.
- A changed manifest hash or publisher identity blocks the source. Remove and
  re-add it only after reviewing the new manifest and licences.
- No login, CAPTCHA, access denial, rate limit, or anti-bot restriction is
  bypassed. No cookies, credentials, paid API, or AI API are used.

VALIDATION, DUPLICATES, AND LOSSLESS HANDLING
---------------------------------------------
- A downloaded manifest file must match its declared byte count and SHA-256.
- ROM format validation still runs after download/extraction. A filename or
  manifest declaration does not replace structural validation.
- The library is scanned for existing ROM files and exact SHA-256 hashes.
  Byte-identical files from another URL, archive, or filename are treated as
  duplicates and are not copied again.
- The temporary library copy is re-hashed before its atomic final placement.
- ROM data is never transcoded, patched, normalized, recompressed, or otherwise
  modified during import. ZIP extraction merely restores the original member
  bytes; no lossy optimization is performed.
- New imports are organized as:
      Library / Platform / Game Title / Original Filename
  Patched outputs remain under:
      Library / Platform / Patched / Game Title / Filename
- Existing files are never moved as part of the organizer change.

DATA AND INDEX PRESERVATION
---------------------------
The publisher-manifest registry is stored separately at:
    data/distribution_sources.json

Candidate records are appended to the existing:
    data/discoveries.json

Separate scan reports are written to:
    reports/authorized_distribution_*.json

This feature does not read, migrate, rewrite, clear, or replace:
    data/catalog_index.json
    data/catalog_cache.json
    data/wishlist.json
    data/sources.json
    config.json
    the existing library

The regular catalog scanner remains metadata-only. It never contributes a
catalog page reference to the download queue.
