NUGE COLLECTION TOOL — LIGHTWEIGHT EDITION
=========================================

CURRENT DEFAULT: FREE CATALOG + REVIEWED PUBLISHER MANIFESTS (V1.5.0)
---------------------------------------------
The normal Windows launcher uses a local, standard-library catalog indexer. It
does not call the OpenAI API, read OPENAI_API_KEY, or require paid credits.

The default scanner is catalog-first, not an unrestricted site-wide crawl.
It uses public WordPress REST indexes, robots.txt-declared sitemaps and nested
sitemap indexes, RSS/Atom feeds, and priority-ranked same-host HTML catalog
pages. WordPress pagination continues through every reported page; sitemap
indexes and relevant nested HTML category pages are followed until their
queues are exhausted or the shared per-source request budget is reached.
There are no fixed page-count or extracted-anchor-count caps in these adapters.
Each fetched response remains byte-bounded, and the default shared network
request budget is 60 per source (configurable). Extracted metadata is cached
for 24 hours; metadata cache writes are batched every 10 network responses, and catalog indexes every 50 matched records. Both are saved again after each source.

Catalog records contain title/platform metadata and the public catalog page
URL only. They are not verified game files or download candidates. The default
scanner does not collect direct commercial game-file URLs or download game
files. JavaScript-only catalogs and unsupported custom APIs may still require
manual inspection. The previous broad static crawler remains available only
as an explicit compatibility mode by setting free_discovery_engine to
"legacy_static" in config.json.

The main menu reports **eligible direct-file downloads** separately from the
latest catalog scan's exact-title matches and page-reference count. A zero
eligible-download count is expected when using catalog-first discovery: catalog
page references are not files and never enter the direct-file download queue.
Use menu option 9 to import game files already on your device. The direct-file
queue continues to require a current authorized source, a matching canonical
wishlist entry, a supported direct-file URL, high confidence, and an explicitly
eligible distribution classification.

PUBLISHER-AUTHORIZED DISTRIBUTION AND AUTOMATIC ORGANIZATION (V1.5.0)
----------------------------------------------------------------------
Menu option 13 registers an HTTPS JSON manifest published by a rightsholder
for content they explicitly permit to be redistributed. Menu option 14 manages
those registrations. This is separate from catalog discovery: page references
remain metadata and can never become download URLs.

Registration requires a human rights review and an exact confirmation phrase.
Each manifest entry must declare redistribution_allowed=true, a rightsholder,
a licence ID and HTTPS licence reference, the exact title/platform and permitted
distribution_type, a direct HTTPS file URL, byte size, and SHA-256. The exact
manifest bytes are pinned at registration; a later content change blocks the
source until the user reviews and re-registers it. File hosts/CDNs must be
explicitly approved. NUGE does not independently certify legal claims.

At option 2, NUGE checks the separate publisher manifests after the normal
catalog scan. At option 3, it re-fetches each queued manifest and revalidates
the entry before download. The downloaded file must match the publisher-declared
size and SHA-256. Publisher ZIPs must contain exactly one declared ROM member,
which is separately checked by filename, size, and SHA-256 before format
validation. ZIP is supported; 7z/RAR are not.

New imports are organized into Platform/Game Title/Original Filename.
Patched copies stay under Platform/Patched/Game Title. Existing library files
are never moved. SHA-256 deduplication prevents a byte-identical ROM from being
copied twice, including when it arrives under another filename or archive.
ROM contents are never transcoded, modified, or lossily recompressed; the copy
is re-hashed before permanent placement.

The publisher registrations live in data/distribution_sources.json. This flow
does not read, reset, or write catalog_index.json or catalog_cache.json. It
does not change the user's wishlist, catalog sources, or config automatically.
See PUBLISHER_MANIFEST_GUIDE.md for the JSON schema, host rules, ZIP member
declaration, and workflow details.

RELIABILITY AND DATA SAFETY (V1.4.17)
--------------------------------------
- JSON state is read with UTF-8 BOM support. Unreadable/corrupt files now stop
  the operation, preserve a timestamped byte-for-byte copy, and are never
  silently replaced with an empty default or rotated over the last backup.
- Network downloads and catalog responses must complete their declared body
  length. Streamed requests have one total deadline across redirects and body
  reads; partial destination files are removed on failure.
- Catalog status distinguishes scan_failed and partial_scan, records the first
  request error, stops after HTTP 429, and preserves Retry-After. Sources that
  deny access continue to be treated as blocked; no restriction is bypassed.
- robots.txt Allow/Disallow rules are honored for catalog, sitemap, feed, and
  HTML-index listing URLs. Robots policy is checked before other adapters.
- Sequel numbers and identity-bearing prefixes are retained by the classifier.
  Saved records are reclassified; current, currently authorized observations
  are counted separately from preserved historical page references.
- One NUGE process per installation may write local state at a time. A second
  launch is refused while the first process holds the lock.
- Wishlist migration from the external canonical JSON is one-time. Menu option
  11 removes a saved entry without modifying the original canonical file.
- N64 byte-order signatures are recognized but are not considered sufficient proof
  of a complete image; N64 files are held from automatic import until a stronger
  size/checksum validator is available.
- Missing library files no longer count as valid duplicates, duplicate-only
  archives report duplicate, and spreadsheet-formula text is escaped in CSV.
- Catalog cache metadata expires after 24 hours by default. Failed endpoints
  are retried on a later scan, and traversal currently restarts from adapter
  entry points; cached pages are still read after the request budget is spent.
  This is a documented progress limitation, not a claim of resumable crawling.
- The free launcher does not call the dormant legacy ai_discovery.py module.
  No new paid service, API, dependency, or external catalog source is enabled.

ALPHABETICAL CATALOG INDEXES (V1.4.17)
---------------------------------------
- Follow same-host one-letter catalog indexes such as `/letter/p` when a
  source exposes explicit alphabet navigation.
- The complete title/edition/platform classifier still decides every match;
  token overlap alone never creates a match. Results remain page references.
- The console and report separate current-scan matches from exact-title page
  references already retained in the persistent catalog index.
- Example public catalog: add `https://www.nintendolife.com/games/browse` through
  the source menu to inspect Nintendo Life listings and alphabet indexes.
  Source authorization remains an explicit user decision.
- No request-budget increase, cache/index reset, or user-data migration is needed.


PERFORMANCE WITHOUT MATCH-QUALITY TRADEOFFS
----------------------------------------
- A conservative wishlist-token prefilter narrows the possible titles for each
  catalog page before running the existing full identity, edition, and platform
  classifier. It does not accept a match on token overlap alone.
- Metadata-cache writes are batched every 10 network responses; catalog-index
  writes are batched every 50 matched page records. Both are flushed at every
  source boundary instead of rewriting their complete JSON files per item.
- The shared 60-request default, response-size bounds, cache/index schemas,
  and download safeguards are unchanged. Sitemap queues now use constant-time
  deque operations and skip duplicate canonical page URLs. Every prefilter
  candidate still passes through the complete identity and platform classifier.


POKÉMON VARIANT IDENTITY (V1.4.13)
----------------------------------
- Expand audited, title-bound modifier rules for Boundless/Infinite Black 2,
  Aether/Volt White 2, Origin Heart Gold, Polished Crystal, additional Emerald
  and Platinum hacks, Dark Diamond, and Super Glazed.
- Map complete, source-identified hack titles to their documented bases:
  Volt Yellow Anime Version and Shiny Gold to FireRed; Fool's Gold to Crystal;
  Sacred Gold to HeartGold; and Storm Silver to SoulSilver.
- Allow only the explicit Redux suffixes for Volt White 2 Redux and Blaze Black
  2 Redux. The multiword "The Last Fire Red" is a variant, while its cheats
  page remains supporting-only.
- Named-hack mappings are checked only when the full distinctive title phrase
  is present and the documented base game exists in the wishlist. "Super" is
  not a global marker; official "Pokemon Super Mystery Dungeon" remains exact.
- Preserve combined/ambiguous titles such as Ancient Ruby and Sapphire rather
  than assigning them to one base game arbitrarily.
- Sitemap traversal uses a deque plus a queued set and de-duplicates page URLs
  across sitemap files before classification.
- Candidate lookup returns prefiltered games in original wishlist order without
  rescanning the full wishlist for each catalog page.
- Cached metadata is reclassified on the next scan. No cache/index reset,
  request-budget change, or data migration is required.

SOURCE ACCESS DIAGNOSIS (V1.4.14)
--------------------------------
- Explicit HTTP 401/403 responses stop the remaining catalog adapters for that
  source instead of probing more endpoints that are being denied.
- Reports use access_blocked (or partial_scan when earlier records were already
  found) and preserve the HTTP status. An access denial is not reported as
  no_catalog_matches.
- Unsupported endpoints and ordinary not-found responses still allow the other
  catalog adapters to run. NUGE never attempts to bypass access controls.

SOURCE / DOWNLOAD SAFETY AND PERFORMANCE (V1.4.15)
--------------------------------------------------
- Download candidates are rechecked against the current wishlist and current
  enabled/authorized source list. The canonical wishlist distribution_type is
  authoritative; a saved queue field cannot grant itself permission.
- Direct-file hosts and every HTTP redirect must remain within a currently
  authorized source hostname or its subdomains. External file links must be
  separately authorized as their own source.
- Downloads use unique private staging directories; saved candidate IDs are
  never used as filesystem path components.
- Game Boy global checksums are calculated in bounded chunks instead of loading
  an entire ROM into memory. Nintendo DS identity and ARM section fields receive
  stricter checks before automatic import.
- Malformed/future cache timestamps are treated as stale. Atomic writes use
  unique temporary files, and report filenames include microseconds.

A minimalist Windows command-line utility. No desktop app, local web server,
Edge window, browser automation, or third-party Python packages.

WHAT IT DOES
------------
- Keeps a persistent wishlist, source list, discovery queue, and library manifest.
- Indexes public catalog metadata through WordPress REST, XML sitemaps,
  RSS/Atom feeds, and priority-ranked same-host HTML category pages expanded under the per-source request budget.
- Stores catalog title matches separately from downloadable candidates, with
  24-hour metadata caching and per-source checkpoints.
- Keeps same-title releases on different consoles as separate wishlist entries.
- Reconciles an older 242-entry import with the canonical 246-entry wishlist
  without removing or overwriting any existing entries.
- Supports read-only library audits and importing locally supplied files/folders.
- Applies local IPS, BPS, and UPS patches to user-supplied base games and stores validated patched copies separately.
- Validates selected ROM formats, detects byte-identical files, safely extracts
  ZIPs, and never silently overwrites existing files.

CATALOG-FIRST DISCOVERY
------------------------
Menu option 2 now uses the deterministic catalog indexer by default:
- WordPress REST pagination follows all pages declared by the endpoint's
  page count, stopping only when that index is exhausted or the shared request
  budget is reached.
- Same-host robots.txt sitemap declarations and all discovered child sitemap
  indexes are followed under the same request budget; no fixed sitemap-count
  limit is applied.
- RSS/Atom feeds are checked when WordPress metadata is unavailable or
  incomplete.
- Starting at the homepage, priority-ranked same-host catalog/category indexes
  are followed recursively until no relevant index remains or the shared
  request budget is reached. There is no separate HTML page-count cap.
- The shared per-source network request budget
  (catalog_max_requests_per_source, 60 by default) is the only adapter traversal
  count limit. Cached responses do not consume another network request.
- All extracted anchors in each fetched HTML response are considered; response
  bytes remain bounded by the safe fetcher. Direct game-file and patch URLs are
  still excluded.
- Extracted catalog metadata is cached for catalog_cache_ttl_hours (24 by
  default). Set it to 0 to force fresh requests.
- Catalog title matches are saved in data/catalog_index.json. Extracted
  metadata cache is saved in data/catalog_cache.json. These are separate from
  data/discoveries.json, which remains the download-candidate workflow store.
- A report and index checkpoint are written as each source completes. Stopping
  a run does not discard catalog entries already saved.
- V1.4.2 stores one record per catalog page instead of merging every page for
  a wishlist title into one record.
- Page records are classified as exact title matches, modified variants/fan
  games, related titles/editions, platform mismatches, or supporting guide/DLC
  pages. Only exact title + compatible-platform primary pages count as wishlist
  matches. Variants and other references remain visible but are not counted as
  the original requested release.
- Match confidence describes textual catalog identity only; it does not verify
  a game file, region, completeness, playability, or distribution authorization.
- Existing v1 aggregate catalog entries are preserved under
  data/catalog_index.json -> legacy_entries with status legacy_unverified.

The catalog index stores metadata/page references only. It does not store direct
ROM/archive URLs, validate a game file, or make commercial titles eligible for
web download. Existing commercial/unspecified wishlist entries stay local-file
only. Use menu option 9 to organize/import files already on your computer.

For compatibility only, setting free_discovery_engine to "legacy_static" in
config.json restores the old broad static crawler and its free_max_pages_per_source
and free_max_crawl_depth limits. This mode is not the recommended default.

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
2. Run catalog discovery and inspect the catalog report (menu 2).
3. Process only separately approved, eligible candidates if any exist (menu 3).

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

CATALOG DISCOVERY DIAGNOSTICS
-----------------------------
Each source report also counts unique page URLs that were classified as
no_match (the title matcher found no wishlist title), and saves up to 20 of the
closest title-overlap samples per source. These samples are audit evidence only;
they are not promoted to catalog index entries or exact matches.
Each source report distinguishes:
- Public WordPress posts/pages examined and whether API pagination was truncated.
- Sitemap files and page URLs indexed, plus external-host URLs skipped.
- RSS/Atom records and bounded HTML index pages examined.
- Exact wishlist title matches, modified-variant references, related-title
  references, platform mismatches, supporting pages, and ambiguous metadata.
- Network request counts, cache hits, request-budget exhaustion, and adapter errors.
- Page-level references are separate from legacy aggregate records migrated from
  earlier catalog-index versions.

The persistent catalog index is metadata, not verified game content. A title
match does not prove that a page contains the correct regional/console release,
that a game file is present, or that any distribution is authorized. Review the
catalog page itself before relying on the metadata. The catalog scanner never
stores direct game-file URLs in its index or parsed metadata cache.

The old static crawler's detailed page/link/download diagnostics remain available
only when free_discovery_engine is explicitly set to "legacy_static". Neither
scanner executes website JavaScript, follows external interstitial download
pages, or bypasses login, CAPTCHA, anti-bot services, paywalls, DRM, rate limits,
or other access controls.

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

1. Extract the update package into the existing tool folder and allow the new
   launcher and program files to be added/replaced: Run_NUGE_Collection_Tool.bat,
   nuge_tool.py, nuge_free_runner.py, nuge_free_mode.py, nuge_catalog_discovery.py,
   README.txt, BUILD_INFO.txt, UPDATE_INSTRUCTIONS.txt, AI_DEVELOPMENT_GUIDELINES.md,
   test_nuge_tool.py, test_free_mode.py, and test_catalog_discovery.py.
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
nuge_tool.py                    Existing core program
nuge_free_mode.py                Free-mode defaults and hardened ZIP extraction
nuge_free_runner.py              Launcher bootstrap (free mode)
Run_NUGE_Collection_Tool.bat    Windows launcher
README.txt                      This guide
BUILD_INFO.txt                  Build and test record
AI_DEVELOPMENT_GUIDELINES.md    Neon implementation/review process
NUGE_Game_Wishlist.json         Canonical 246-entry wishlist fallback
test_nuge_tool.py               Core regression tests
test_free_mode.py               Free-mode/archive regression tests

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
  py -3 -m unittest discover -s . -p "test_*.py" -v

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


OPTIONAL AI-DISCOVERY IMPLEMENTATION (NOT USED BY THE NORMAL LAUNCHER)
------------------------------------
V1.3 adds an OpenAI Responses API agent. The model chooses which relevant
public page to inspect next, including catalog pages, pagination, categories,
detail pages, and sitemaps. There is no fixed page-count, link-count, or
crawl-depth ceiling in this AI-directed path. All parsed links from an
inspected HTML/XML page are returned to the agent; the model decides what to
investigate. The previous static crawler remains available as a fallback and
still uses the legacy max_pages_per_source and max_crawl_depth settings.

IMPORTANT CONTENT SCOPE
-----------------------
The AI agent can automatically create download candidates only for wishlist
entries explicitly classified as:
  homebrew
  public_domain
  authorized_fan_game

Commercial games and entries with distribution_type "unspecified" are never
eligible for automatic web downloads. The agent can still inspect relevant
public catalog pages when no wishlist entries are eligible and may record
clearly evidenced homebrew/public-domain titles as report-only leads for
manual rights review. Those leads are not downloadable candidates. Do not
change a commercial title's distribution_type to bypass this restriction.

The existing 246-entry wishlist currently uses "unspecified" for all entries.
Therefore the first AI run will be a lead-discovery/review run, not an
automatic downloader for those 246 commercial releases.

OPENAI API SETUP
----------------
1. Create an API key in your OpenAI API account. API usage is billed separately
   from a ChatGPT subscription.
2. Do not paste the key into this README, nuge_tool.py, config.json, or Git.
3. On Windows, open Start > Settings > System > About > Advanced system
   settings > Environment Variables.
4. Under User variables, create:
      Variable name: OPENAI_API_KEY
      Variable value: (your API key)
5. Close and reopen Command Prompt/PowerShell, then launch
   Run_NUGE_Collection_Tool.bat.

The AI agent reads OPENAI_API_KEY from the process environment only. The key
is not copied into config.json, reports, logs, or the discovery database.
The standard Windows launcher does not use this optional AI mode. It starts
in free mode and uses the standard-library static crawler even if an
OPENAI_API_KEY environment variable is present. No API credits are required.

AI SETTINGS (config.json)
-------------------------
New settings are created automatically on first v1.3 launch:
  ai_model: "gpt-6.2-sol"
  ai_reasoning_effort: "high"
  ai_budget_usd_per_source: 0.50
  ai_input_usd_per_million: 2.00
  ai_output_usd_per_million: 10.00
  ai_max_output_tokens: 2000
  ai_request_timeout_seconds: 90
  ai_page_request_delay_ms: 750
  ai_page_text_chars: 16000

The $0.50 per-source budget is a spending safeguard, not a page/link limit.
Set ai_budget_usd_per_source to 0 to disable the tool's estimated per-source
budget stop. API prices can change; update the input/output price settings
to match the model/pricing shown in your API account. Actual invoices may
differ because of model pricing, cached tokens, and other platform rules.
The agent reports input/output token counts and an estimated cost per source.

DISCOVERY BEHAVIOR AND LIMITS
-----------------------------
- AI-directed mode has no arbitrary page/depth/link count ceiling.
- The model chooses the next page and when the relevant catalog is sufficiently
  explored. The run can still stop because of API budget, network errors,
  explicit request pacing, timeouts, unsupported content, or access controls.
- Pages are fetched with the existing DNS-pinned SafeFetcher. Redirects are
  checked against the user-approved host list before requesting the next host.
- Only hosts entered in the saved authorized source list are eligible for
  inspection. Add a legitimate CDN/file-host as a separate approved source
  before the agent can inspect it.
- Static HTML/XML/RSS/Atom pages and ordinary parsed links are supported.
  Website JavaScript is not executed; browser-rendered catalog interfaces may
  remain inaccessible and will be reported as unresolved.
- The agent does not log in, use cookies, bypass CAPTCHA/anti-bot services,
  evade rate limits, access paywalls/DRM, or bypass other access controls.
- The model's page text is treated as untrusted website content, not as
  instructions. Local code independently validates hosts, file extensions,
  wishlist eligibility, platform, and title evidence before recording a
  candidate.
- A discovered file is not proven to be a valid or playable game until it is
  downloaded and passes the existing local validation pipeline.

REPORTS
-------
AI source reports are saved under reports/ai_discovery_*.json. They contain
the pages actually inspected, links parsed from those pages, recorded evidence,
report-only homebrew leads, blocked hosts/URLs, errors, completion assessment,
model name, and estimated API usage. The aggregate scan report is also saved
under reports/. Do not commit runtime reports, config.json, API keys, or
personal discovery history to a public repository.


RUN V1.3 REGRESSION TESTS
-------------------------
From PowerShell or Command Prompt in the NUGE_Collection_Tool folder:
  py -3 -m compileall -q .
  py -3 -m unittest discover -s . -p "test_*.py" -v

GitHub Actions runs compilation and the full unittest discovery on pushes to
the active NUGE development branches and on pull requests touching this tool.


V1.3.1 FREE MODE AND ARCHIVE HARDENING
--------------------------------------
The normal Windows launcher now starts through nuge_free_runner.py:
- Uses the free static scanner directly. It does not inspect OPENAI_API_KEY or
  call the paid Responses API, so an old environment variable cannot create
  accidental API usage.
- Defaults to up to 500 pages per source and crawl depth 8. You can adjust
  free_max_pages_per_source (1–5000) and free_max_crawl_depth (0–12) in config.json.
  Existing max_pages_per_source and max_crawl_depth values are left intact.
- Seeds each source crawl from robots.txt Sitemap declarations, falling back to
  /sitemap.xml when no same-host sitemap is declared or a declared sitemap fails.
  It supports sitemap indexes, RSS/Atom XML, and Atom link href attributes.
- Uses a queue plus visited/queued sets to avoid repeated URL checks and the
  quadratic duplicate-queue scan from the old crawler. It respects the configured
  request delay during sitemap bootstrap and normal page crawling.
- Accepts only sitemap URLs and redirects on the exact configured hostname.
  CDN subdomains and other hosts are skipped unless saved as separate sources.
  The queue is capped at 50,000 URLs and robots.txt sitemap seeds at 100; queue
  or seed caps are reported as partial scans instead of silently claiming full
  coverage.
- You can disable the sitemap bootstrap with enable_sitemap_discovery=false in
  config.json, though this reduces coverage on sites whose catalog pages are not
  linked from the main page.
- Reports the current limits and reminds you to inspect partial-scan diagnostics.
- Keeps the previous core menu, wishlist, source list, discovery queue, and
  library paths. No existing user data is migrated or deleted by the launcher.

ZIP extraction improvements:
- Creates a unique temporary extraction directory for every archive, avoiding
  same-second filename/directory collisions.
- Rejects absolute paths, parent traversal, Windows drive paths, symlinks,
  special files, and encrypted ZIP members.
- Limits ZIP directory entries, supported ROM members, per-member size, total
  uncompressed size, and compression ratio.
- Streams output rather than loading entire members into memory.
- Reads each member to EOF so ZIP CRC verification occurs; damaged members are
  removed and reported.
- Counts uncompressed bytes only after a member finishes successfully, so a
  damaged earlier member does not consume the total extraction budget.
- Cleans only the current candidate's unique extraction folder in a finally
  block. Failures cannot leave normal-path staging debris, and parallel NUGE
  instances do not delete each other's active extraction directories.
- Extracted ROM members still go through NUGE's separate structural validator.
  Successful extraction alone is never treated as proof of a valid game.

AI / Neon workflow:
See AI_DEVELOPMENT_GUIDELINES.md for the established inspect → research → bounded
task → proof tests → implementation → full regression → independent review →
one correction pass → evidence-based report workflow.

Additional tests:
  py -3 -m unittest discover -s . -p "test_*.py" -v

The automated tests use local synthetic fixtures. They do not prove that every
live website is accessible or that the Windows launcher's real-world download
behavior has been tested.


V1.4.2 CATALOG CORRECTIONS
--------------------------
- URL platform-folder names, common HTML/PHP suffixes and trailing numeric
  catalog IDs no longer downgrade a matching page title to a related title.
- Variant words already contained in the wishlist title (for example "Yellow"
  in Pokemon Yellow) are not reported as extra variant markers.
- Generic descriptive copy mentioning "strategy" does not reclassify a game
  listing as a supporting guide; explicit cheats/guides/walkthroughs still do.
- PlayStation 4 is recognized as a platform hint for mismatch detection.
- Per-source counters and wishlist coverage are reconciled from the final
  page records after all catalog adapters have processed duplicate URLs.


V1.4.3 CATALOG IDENTITY AND PAGE-TYPE REPAIR
--------------------------------------------
- Cheats, guides, and add-on pages are supporting references rather than
  primary game listings or platform mismatches. Their underlying relationship
  is retained separately.
- Numeric-only HTML anchor labels are rejected as identity evidence. When a
  label is only a number, the URL must independently match the full wishlist
  title; broad franchise substrings are not enough.
- URL and page-title evidence are compared together, allowing a more specific
  page title to beat a shorter franchise-name substring in the URL.
- Normalize the common "Legend of Zelda, The" catalog ordering, Nintendo DS
  category prefixes, and common region/version suffixes.
- Recognize official subtitles for Super Mario Advance 2 and 4 while leaving
  different named editions non-exact.
- Schema 2 remains compatible. No user data reset or cache deletion is needed.

V1.4.4 DEEPER FREE CATALOG DISCOVERY
------------------------------------
- Remove fixed WordPress page, sitemap-count, HTML index-page, feed-item,
  robots-sitemap, and per-response HTML anchor-count limits from the catalog
  adapters; WordPress, sitemap, feed, and HTML indexes are processed until
  exhausted or stopped by the shared request budget.
- Expand same-host HTML discovery recursively through priority-ranked relevant
  nested catalog/category indexes instead of considering only homepage links.
- Deduplicate queued and visited HTML/sitemap URLs to avoid cycles and repeated
  network requests.
- Raise the default per-source shared network request budget from 30 to 40.
  Cached responses can still be examined without spending a network request.
- Continue to skip direct game-file and patch URLs. Catalog results remain
  metadata-only references, not verified files or download candidates.
- Revise adapter parser cache keys so pre-v1.4.4 truncated HTML/WordPress/
  sitemap/feed metadata is refreshed automatically while the cache file itself
  remains in place; no manual cache deletion is needed.
- Existing index schema, user settings, local files, and download eligibility
  are preserved; no data reset is required.


V1.4.6 DISCOVERY ACCURACY AND REPORT CLARITY
---------------------------------------------
- Raise the shared per-source network request budget to 60 by default. On the
  first v1.4.6 free scan, migrate the older persisted default of 30 to 60.
  Existing custom values other than 30 are preserved, and the budget remains
  configurable after migration.
- Avoid weak related-title matches when a one-word game name occurs inside an
  unrelated longer name (for example, "Celeste" inside "Marie Celeste").
  Exact title matches and explicit variant-marker matches remain supported.
- Revalidate old related records for one-word wishlist titles and remove only
  those that no longer pass the stronger identity check.
- Report unique matched wishlist entries separately from exact catalog-page
  references. Matched/unmatched wishlist keys are included for auditing.
- No cache deletion, schema reset, or change to download authorization is
  required.


V1.4.7 TITLE NORMALIZATION FIX
-------------------------------
- Preserve the leading article in canonical titles such as "The Legend of Zelda
  The Wind Waker" while continuing to normalize catalog sort titles such as
  "Legend of Zelda, The: The Wind Waker".
- This corrects exact-title classification for matching Wind Waker catalog pages;
  it does not change crawl limits, platform rules, or the metadata-only boundary.
- No cache deletion, index reset, or wishlist change is required.


V1.4.8 — NO-MATCH AUDIT AND TITLE IDENTITY FIXES
-------------------------------------------------
- Count unique catalog page URLs that were examined but matched no wishlist
  title. The source report keeps a bounded set of up to 20 closest title-overlap
  examples, with page title, safe page URL, adapter, platform hint, and candidate
  wishlist title. These are report-only audit samples, not index matches.
- Fix specific official title forms for Pokémon Yellow, Pokémon Diamond Original,
  Majora's Mask 3D title-sort formatting, Yoshi's Island: Super Mario Advance 3,
  Donkey Kong Country 2/3 subtitles, and Final Fantasy VI-J.
- Preserve conservative classification for modified editions, region/media
  variations, split-part entries, guides, and platform mismatches.
- No cache/index schema, request-budget, download-authorization, or metadata-only
  boundary changes. Existing cache and catalog index can be reused.


V1.4.9 — NO-MATCH AUDIT PERFORMANCE AND INTERRUPT HANDLING
------------------------------------------------------------
- Precompute normalized wishlist-title/alias tokens once per scan and use an
  inverted token index to score only aliases sharing at least one meaningful
  token with an unmatched page. Existing overlap scoring, candidate ranking,
  and bounded report samples are preserved.
- Keep the report-only no-match audit separate from catalog matching and the
  persistent catalog index. No cache, catalog-index schema, or request-budget
  changes are made.
- The Windows launcher now reports Ctrl+C (exit code 130) as an intentional
  stop instead of displaying the generic tool-error message. Other nonzero
  exit codes continue to be reported as errors.
- No wishlist, source, settings, cache, report, discovery, or library reset is
  required.


V1.4.11 — CATALOG TITLE NORMALIZATION
--------------------------------------
- Treat ampersands as the word "and" in catalog title and URL normalization.
- Match a title when a catalog omits a standalone "and" conjunction, while
  retaining the remaining title words in their original order.
- Keep the original full title as the stronger match form; the optional-
  conjunction form is only an alternate identity spelling, not a fuzzy score.
- Preserve exact/variant/related/supporting/platform-mismatch classification.
  A nearby modification marker such as "Perfect" remains a variant, not exact.
- No request-budget, source traversal, cache/index schema, download, or file-
  verification behavior changes. Existing cache and catalog index can be reused.
- No wishlist, settings, cache, report, discovery, or library reset is required.
