NUGE COLLECTION TOOL — LIGHTWEIGHT EDITION
=========================================

A minimalist Windows command-line utility. No desktop app, local web server,
Edge window, browser automation, or third-party Python packages.

WHAT IT DOES
------------
- Keeps a persistent wishlist, source list, discovery queue, and library manifest.
- Scans supported static HTML and XML/sitemap pages and reports exactly what
  it found, what it skipped, and why it found no candidates.
- Keeps same-title releases on different consoles as separate wishlist entries.
- Reconciles an older 242-entry import with the canonical 246-entry wishlist
  without removing or overwriting any existing entries.
- Supports read-only library audits and importing locally supplied files/folders.
- Applies local IPS, BPS, and UPS patches to user-supplied base games and stores validated patched copies separately.
- Validates selected ROM formats, detects byte-identical files, safely extracts
  ZIPs, and never silently overwrites existing files.

IMPORTANT ABOUT WEB SOURCES
---------------------------
Web auto-download is restricted to wishlist entries explicitly classified as
homebrew, public_domain, or authorized_fan_game. Existing commercial game entries
remain local-file-only by default. Do not change a commercial entry's category
just to bypass this restriction. User confirmation that a source is authorized
is a declaration, not independent proof of distribution rights.

Official patch links (.ips/.bps/.ups/.xdelta/.ppf) can be identified and reported,
but this release does not download or apply them. You can import local files you
already have; the tool copies accepted files and never moves/deletes your originals.

THE NORMAL WORKFLOW
-------------------
1. Add a permitted source once (menu 1).
2. Discover and inspect the diagnostic report (menu 2).
3. Process eligible candidates (menu 3).

For local files:
9. Import local files from a folder.
10. Apply a local IPS/BPS/UPS patch to a base game you supply.


LOCAL ROM-HACK / TRANSLATION PATCHING
------------------------------------
Menu option 10 applies a patch file you already have to a base game file you
supply locally. Supported formats in this release are IPS, BPS, and UPS. The
base ROM is never modified. The patched result is written as a separate copy
under:

  <library>\<platform>\Patched\<Title> [Patched].<rom extension>

The result must pass the same supported structural ROM validator before import.
BPS and UPS patches are checked against their embedded source size and CRC32,
then the patch CRC32 and output CRC32 are verified. CRC32 detects compatibility
and accidental corruption; it is not a cryptographic authenticity guarantee.

IPS has no embedded source/target checksum. For IPS, the tool asks for the
expected base SHA-256 from the patch creator's instructions. When no reference
hash is available, it requires an explicit confirmation that the base revision
matches the patch instructions. The patch report records which path was used.

The default limits are 64 MiB per patch and 256 MiB per base/output ROM. They
can be changed in config.json using max_patch_size_mb and max_patch_rom_mb.
The original base and patch files are not moved, renamed, overwritten, or deleted.
A patch application report and manifest provenance record are written on success.

This release does not implement xdelta/VCDIFF or PPF. It does not fetch base ROMs.
The user must provide the base game and a patch obtained from an appropriate source.

DISCOVERY DIAGNOSTICS
---------------------
Each source report now distinguishes:
- Pages attempted, parsed, failed, and skipped by content type.
- Link count, same-site links queued, external links not followed, and direct files.
- Matches, unmatched filenames, ambiguous titles, platform mismatches, duplicates,
  and web downloads blocked because distribution type is unspecified.
- Page/depth limits, response content types, representative unmatched links,
  external intermediate-link examples, and human-readable diagnosis.
- Explicit partial-scan markers when page/depth limits leave queued pages unseen.
- Separate classification for likely emulator/software downloads versus game files.
- Variant-mismatch diagnostics when names such as `Pokemon_Randomized_Red_1.gbc`
  embed a variant marker between a base title's words. These remain unmatched and
  are never promoted to the original wishlist release.
- External destination host counts; external hosts remain un-followed by default.

A successful HTTP page fetch is not the same as supported discovery. Status values
such as no_links_detected, no_direct_file_links, no_wishlist_matches,
no_game_downloads_detected, variant_mismatch_only, content_scope_not_declared,
and unsupported_content_type explain the outcome. Each report now states whether
its scan was complete within the configured limits or partial because a page/depth
limit was reached. A partial scan says nothing definitive about unscanned pages.

The crawler is intentionally limited to supported static HTML/XML pages and direct
file links. It does not execute website JavaScript, follow external interstitial
pages, or bypass login, CAPTCHA, anti-bot services, paywalls, DRM, rate limits, or
other access controls. A custom permitted adapter may be needed for unusual sites.

WISHLIST INTEGRITY
------------------
The canonical NUGE_Game_Wishlist.json contains 246 entries. Four titles appear
on two different consoles. V1.0 keyed entries by title alone and lost those four
alternate-platform releases, producing the observed 242 count. V1.1 keys by stable
ID (or normalized title + platform when no ID exists), so same-title releases are
preserved. On the next launch, if the canonical file is still at
E:\ROM_Downloader\NUGE_Game_Wishlist.json, the tool should restore the four
missing entries in place. Existing wishlist data is merged, not replaced.

LIBRARY LOCATION AND SAFETY
---------------------------
Default output:
  E:\ROM_Downloader\NUGE V2 Pilot

The original E:\ROM_Downloader\NUGE Games folder is not the default destination.
The local-folder importer copies accepted files, does not move/rename/delete source
files, and reports invalid files without modifying them. ZIP members are extracted
to staging and validated independently. Existing library files are never silently
overwritten. SHA-256 is used for duplicate-content detection, not as proof of game
identity or distribution authorization.

Deep structural validators currently cover GBA, GB/GBC, NES, SNES, N64, and NDS.
Other formats are held or rejected rather than falsely labeled structurally valid.
A format check does not prove that a game is playable or that its identity is exact.

FIRST RUN / UPDATE
------------------
Recommended folder:
  E:\ROM_Downloader\NUGE_Collection_Tool

1. Extract the update package into the existing tool folder and allow nuge_tool.py,
   README.txt, BUILD_INFO.txt, test_nuge_tool.py, and NUGE_Game_Wishlist.json to
   be replaced.
2. Do NOT delete or replace the existing config.json or data folder. They contain
   your library path, saved sources, wishlist, and discovery history.
3. Keep E:\ROM_Downloader\NUGE_Game_Wishlist.json in place. V1.1 reconciles
   the existing 242-entry wishlist to the canonical 246 entries on launch.
4. Double-click Run_NUGE_Collection_Tool.bat.
5. Confirm the header now says 246 games.
6. Run option 2 again. Read each source's diagnosis before processing anything.

V1.1.1 REPORT IMPROVEMENTS
-------------------------
- Randomized/modified filenames that interrupt an otherwise recognizable base
  title are categorized as variant mismatches, not ordinary missing matches.
- Common emulator, firmware, installer, and utility archives are categorized as
  software, not as game downloads.
- Partial scans explicitly disclose remaining queued pages and external hosts.

FILES
-----
nuge_tool.py                    Main program
Run_NUGE_Collection_Tool.bat    Windows launcher
README.txt                      This guide
BUILD_INFO.txt                  Build and test record
NUGE_Game_Wishlist.json         Canonical 246-entry wishlist fallback
test_nuge_tool.py               Local automated regression tests

data\wishlist.json              Persistent editable wishlist
 data\sources.json              Saved sources and user authorization declarations
 data\discoveries.json         Persistent discovery queue
 data\staging\                 Temporary downloads and ZIP extraction
reports\                       Discovery, batch, local import, and audit reports

REQUIREMENTS
------------
- Windows 10/11.
- Python 3.11 or newer.
- No pip packages or separate services.

RUN TESTS
---------
From this folder:
  py -3 -m unittest -v test_nuge_tool

V1.1.1 SOURCE DIAGNOSIS NOTES
-----------------------------
The source report distinguishes likely variant links from ordinary unmatched
links. For example, `Pokemon_Randomized_Red_1.gbc` may be reported as a likely
randomized variant of `Pokemon Red`; it is not treated as an exact match for the
original game. Common emulator and utility packages, such as
`visualboyadvance-m-Mac.zip`, are categorized separately from game downloads.

Each source report includes `scan_completeness` and `scope_note`. A value of
`partial_page_limit` or `partial_depth_limit` means pages remained unscanned; a
zero-match result is then limited to the pages actually examined. The report
also lists external host counts, but the crawler does not follow those hosts.

V1.2.0 PATCH WORKFLOW NOTES
---------------------------
- Added local IPS/BPS/UPS patch application without third-party dependencies.
- Added BPS SourceRead, TargetRead, SourceCopy, and overlapping TargetCopy support.
- Added UPS relative-offset XOR patch application.
- Added IPS normal records, RLE records, EOF parsing, and the 3-byte truncation extension.
- BPS/UPS validate source size, source CRC32, target CRC32, and patch CRC32.
- IPS requires an expected source SHA-256 or explicit confirmation of the patch's
  documented base revision because IPS has no built-in integrity checks.
- Patched files are imported to a separate <platform>/Patched folder; originals
  remain untouched. Patch format, source/patch/output hashes, and validation are
  recorded in the library manifest and JSON patch report.
- Patch input/output limits default to 64 MiB and 256 MiB respectively.
- xdelta/VCDIFF and PPF remain unsupported; no external executable is downloaded
  or invoked automatically.
