# Overview
Script aimed at scraping SHiFT Codes from websites, with primary coverage provided by the great work done at https://mentalmars.com. Borderlands 4 also uses Polygon, IGN and xsmashx88x supplements. Current MentalMars webpages scraped include:
- [Borderlands](https://mentalmars.com/game-news/borderlands-golden-keys/)
- [Borderlands 2](https://mentalmars.com/game-news/borderlands-2-golden-keys/)
- [Borderlands 3](https://mentalmars.com/game-news/borderlands-3-golden-keys/)
- [Borderlands 4](https://mentalmars.com/game-news/borderlands-4-shift-codes/)
- [Borderlands The Pre-Sequel](https://mentalmars.com/game-news/bltps-golden-keys/)
- [Tiny Tina's Wonderlands](https://mentalmars.com/game-news/tiny-tinas-wonderlands-shift-codes)

Instead of publishing this as part of [Fabbi's autoshift](https://github.com/Fabbi/autoshift), this is aimed at publishing a machine readable file that can be hit by autoshift.  This reduces the load on mentalmars as it's likely not ok to have swarms of autoshifts scraping their website.  Instead codes are published to the repo here: 
 - https://github.com/ugoogalizer/autoshift-codes
With a direct link here: 
 - https://raw.githubusercontent.com/ugoogalizer/autoshift-codes/main/shiftcodes.json


## Intent 

This script has been setup with the intent that other webpages could be scraped. The Python Dictionary `webpages` can be used to customise the webpage, the tables and their contents. This may need adjusting as mentalmars' website updates over time.

TODO List: 
- [x] Scrape mentalmars
- [x] output into a autoshift compatible json file format
- [x] discover relevant article tables by code schema and section headings, skipping images/status-only tables
- [x] publish to GitHub [here](https://raw.githubusercontent.com/ugoogalizer/autoshift-codes/main/shiftcodes.json)
- [x] dockerise and schedule
- [x] identify expired codes on website (strikethrough)
- [x] identify expired codes by full unambiguous dates (ambiguous dates remain source text)


# Use
## Command Line Use
``` bash
# If only generating locally
python ./autoshift_scraper.py 

# If pushing to GitHub:
python ./autoshift_scraper.py --user GITHUB_USERNAME --repo GITHUB_REPOSITORY_NAME --token GITHUB_AUTHTOKEN

# If scheduling: 
python ./autoshift_scraper.py --schedule 5 # scrape every 5 hours
```

## Source fetch failures

All source-page GETs (MentalMars, Polygon, IGN and xsmash) share one fetch
helper with explicit **5-second connect** and **15-second read inactivity**
timeouts and `User-Agent: autoshift-scraper/1.0`. A connection error or timeout
gets **at most 3 total attempts**, including interrupted response bodies that
Requests reports as `ChunkedEncodingError`, waiting **1 second then 2 seconds** between
attempts (3 seconds total backoff). There is no additional retry adapter.
TLS and proxy errors, HTTP errors (including 429 and 5xx), invalid URLs and redirect-limit
errors fail immediately; they are not retried. HTTP status is checked before
reading the response body, so a rejected request's broken body cannot cause a
retry. Parsing never triggers a fetch retry. These are Requests inactivity
timeouts, not a total wall-clock deadline;
DNS resolution and a server that keeps sending data can take longer.

### Fail forward: one unreachable source does not block the others

An unrecovered fetch (`SourceFetchError`: connection errors and timeouts after
their 3 attempts, and TLS, proxy, HTTP, invalid-URL and redirect errors at once)
**skips only that source for this run**. Each of the six MentalMars pages and each
of Polygon, IGN and xsmash is a separate source. The run logs a WARNING naming the
source (without credentials or query string) and continues with the others; no extra
retries or requests are made. Everything else stays fatal exactly as before: parser
errors, an unsupported MentalMars layout, a bad repair catalog, baseline and
publication errors. Fetching still runs outside parser fallback, and unexpected
fetch-library exceptions are sanitized fetch failures that are never retried.
The supplementary BL4 parsers keep their best-effort parser-error and empty-page
behavior: an HTTP-success page that is empty or can't be parsed is logged, and
published history is kept. This does not certify that a source is complete.
The version-2 output schema is unchanged.

**What stays unchanged.** A skipped source's codes are *frozen* for that run: every
`(game, code)` pair with **any** published record whose `link` is exactly that
source's configured URL. Current rows for frozen pairs are dropped from **every**
source before generation, so their published records are carried forward
unchanged (same platform rows, `reward`, `expires`, `expired`, `link` and
`archived`). This is deliberate. A partial view of a code (for example, a secondary
that lists it under a different platform or reward) must not rescope, re-expire or
repair it, and an audited platform repair must not fire, while its main source is
missing. Updates for frozen pairs wait for the next run that fetches the source.
The one change still allowed is time-based expiry: a carried record whose concrete
expiry date has passed is marked expired, as for any carried record. (Frozen records
go through the same carry-forward step as any code no source lists, so its existing
history clean-ups, such as reading an xsmash 2030 placeholder as `Unknown`, apply
too; for files this scraper wrote they change nothing else.) Codes that are
not in published history publish normally, and pairs whose history links only to
sources that were fetched update normally. A run that fetches every source produces
the same output as before.

**Run status and the outage clock.** For each source, the scraper tracks the
time since its **last successful fetch** (not a count of runs):

- Under the threshold, the run publishes the other sources' updates and **exits 0**.
  On GitHub Actions (`GITHUB_ACTIONS=true`) it also prints a `::warning::`
  annotation for each skipped source.
- Once a skipped source has been unreachable for `--outage-alert-hours` (default
  **6**) since its last successful fetch, the run still publishes and writes the
  partial update first. It then prints an `::error::` annotation and raises
  `SourceOutageError`, so the job **fails (non-zero exit)** and the outage is visible.
  A successful fetch resets that source's clock.
- If **every** source is unreachable, the run fails closed. Nothing is generated,
  published or written (a pending format migration stays pending), and it raises
  `SourceOutageError` at once, whatever the threshold.

The clock lives in a small JSON file outside the public `shiftcodes.json` schema:
`source-state.json` next to the output file (`data/source-state.json` by default;
override it with `--source-state PATH`). Its format is `{"version": 1, "sources":
{url: {"last_success": iso, "failing_since": iso}}}`. It is written atomically
whenever a fetch outcome was recorded, including runs that later fail. A write
failure is logged as an ERROR and does not fail the run by itself. Only the
sources fetched in the run are updated; entries for other URLs are kept. A missing,
unreadable, non-JSON or wrongly shaped file, or an entry with an unparseable or
future timestamp, counts as *no history* (with a WARNING). It is never an immediate
alert: the clock starts at that failure. The scheduled workflow restores and saves
`data/source-state.json` with the Actions cache (`actions/cache/restore` and
`actions/cache/save`, saved even when the run fails), so the clock survives
between runs. If the cache is evicted, the clock simply restarts.

**Diagnostics.** Each failed attempt's log line (and the `SourceFetchError`
message) names the source, the attempt and the exception type, plus the HTTP
status when there is one. It also gives the root cause per address family, for
example `failed (ConnectionError: IPv4 ECONNREFUSED; IPv6 ENETUNREACH)`, or
`DNS EAI_NONAME` for a name-resolution failure. urllib3 re-raises only the last
address's error, which would hide an IPv4 refusal behind IPv6 "network
unreachable"; during each request the scraper records every address's
connect error itself. Other failures report the errno of their underlying socket
error, when there is one. Logs never include URL userinfo, query strings,
fragments, IP addresses or raw exception messages.

Migrations are prepared in memory and saved with the final write of a run that
generates output (including a partial, fail-forward run), so an all-sources-down
run leaves legacy files unchanged and a later run can still publish a
migration-only update. With `--schedule`, a failed initial run (including a
`SourceOutageError`) exits before starting the scheduler (the existing startup
behavior); a later scheduled job failure leaves the scheduler running for the
next interval, the same as other failures.

`python -m pytest tests/ -q` runs the regression tests entirely offline, using
fixture responses, patched HTTP calls and fake sleeps. No source requests or
publication credentials are needed.

## Data integrity, provenance and publication

- All six MentalMars pages are scanned for actual article tables with SHiFT-code
  columns: current, year, legacy, permanent, cosmetic, diamond-key and event tables.
  Images and status-only tables are not code tables. Logs show figures, actual
  tables, selected/skipped counts and section headings separately.
  Tables and headings must belong to the same owning article: aside, navigation,
  footer and nested-article content cannot emit codes or classify the real article's
  tables. Excluded headings are ignored, not treated as section boundaries.
  Production MentalMars URLs additionally require the publisher's unique body
  `postid-N`, the single matching `article.post-N` directly under `div#gp-content`,
  an Article itemtype, and one canonical URL equal to the requested source URL.
  There is no first-article, schema-ranking or document-wide production fallback:
  missing/ambiguous identity or an unsupported layout aborts the run before candidate
  generation or any output/publication write. Custom non-MentalMars callers alone
  retain the heading-free legacy root/positional compatibility. This adds no requests.
- Section headings determine platforms, even when a reused column incorrectly says
  PC. PC emits `steam` and `epic`; Xbox emits `xbox`, PlayStation emits `Playstation`;
  generic sections emit `universal`. Explicit current platform sections outrank
  generic rows for the same game/code. Production configuration has no figure indices.
  Broad headings covering all supported platforms remain generic; named specific
  headings provide the explicit classification, even under an all-platform article title.
  When no enclosing section names a specific platform (neutral sections, a broad
  all-platform article title, or no heading at all), a specific code-column header
  such as `PC SHiFT Code` (only the code column's own header; `Xbox Reward` does not
  scope a table; a table with several code columns side by side, e.g. PC / Xbox /
  PlayStation, is an unsupported layout: MentalMars and IGN skip it with a WARNING
  rather than collapse its codes or guess each column's scope and expiry) is likewise explicit, authoritative scope, so a generic
  occurrence elsewhere cannot add `universal`; broad all-platform headers stay
  generic. A named section still wins over a reused column header. A table nested
  inside a row (or, on IGN, inside a list item) is parsed as its own table, never as
  part of the enclosing row or item. A strike wrapping only the nested table never
  expires the enclosing row or item; on IGN it expires the nested table's rows (MentalMars
  ignores it). The IGN item's own lead-in text (e.g. "Expired codes:" or a reward
  in parentheses) is not applied to the table's codes. MentalMars
  tables and IGN table rows use this same rule, and IGN carries the header scope
  through candidate merging into main, so an `Xbox SHiFT Code` column under a generic
  `Expired SHiFT Codes` heading expires only Xbox. Polygon parses list items only
  and has no column-header path. Heading-free tables without a specific header remain
  non-authoritative, and custom legacy callers keep their positional fallback.
  Steam-only and Epic-only sections emit only their named storefront. An explicit
  store qualifier wins the generic PC word (`PC (Steam)` means Steam only); plain
  PC and Steam+Epic cover both stores. Recognized partial groups retain exactly
  their members: Steam+Xbox does not add Epic/PlayStation, and PC+Xbox does not add
  PlayStation. Internal groups use one shared expansion helper; public platforms
  remain atomic strings. This adds no new platform classes such as Switch.
  This controls emitted platform mappings, not metadata evidence: generic universal
  rows still supply expiry/reward evidence to the selected platforms, without
  emitting a stale `universal` tuple. Platform-specific source evidence stays scoped
  to its platform (Xbox-only metadata does not spread to an explicit PC sibling).
  A current platform preference is **not a complete inventory** of historical scopes.
  Weak universal fallback projects onto legitimate known historical scopes instead
  of broadening past a known expired platform; explicit current named-platform rows
  can extend coverage. New game/code pairs without history may remain universal.
  Projection warnings identify the game/code and scopes requiring review before
  broadening. Retained historical siblings can still receive current metadata scoped
  to them; their expiration evidence never spills into an unrelated PC/console scope.
- Output codes are uppercase, trimmed and strict five groups of five alphanumeric
  characters. Rows are merged before tuple deduplication (`game`, `code`, `platform`).
  MentalMars code cells concatenate inline text without inserting separators;
  actual internal whitespace remains invalid. Reward and other text cells (MentalMars
  and IGN tables) read like the rendered page: inline markup joins its neighbours
  (`Key</strong>s` is "Keys"), line breaks and block elements separate words, and
  comments/scripts are skipped.
  Shared codes can belong to multiple games. New-code counts use game/code identity,
  not platform expansion or source candidate counts. Archive history is also
  game/code-wide, subject to the paired historical-provenance exception below.
- Archive reconciliation compares ISO **timestamps** chronologically in UTC, not
  lexically. Both `T` and space separators, `Z`/numeric offsets, and datetime objects
  are supported; timezone-free timestamps explicitly mean UTC. The exact winning
  raw value is retained, with the first input winning equal-instant ties.
  Historical archive evidence takes priority; on cold discovery, all scopes of a
  game/code share the earliest archive across its valid current source evidence.
  Meaningful unparseable legacy text is a deterministic lexical fallback only if no timestamp
  parses; blank/`Unknown`/`???` values provide no archive. Date-only, relative or
  ambiguous archive text is not guessed or passed through expiry end-of-day rules.
- BL4 supplements work without a MentalMars table. Matching records remain available
  for metadata improvement. IGN section-wide expired labels and reward cells are
  parsed. Polygon retains rows from positively owned generic expired code lists as
  expired evidence, so carry-forward cannot re-advertise an old active record. These
  rows never emit as active discoveries; there is no document-wide expired fallback.
  IGN and Polygon preserve recognized platform scope from owned code-section headings
  before merging repeated candidates: identity is code plus expanded scope, not code
  alone. Main carries those scopes into separate source tables, so an expired Xbox
  occurrence cannot expire a primary Steam/Epic sibling. Explicitly scoped Polygon
  expired sections retain their positive expiration evidence for those platforms.
  Named code headings, `Codes for Steam` forms and bounded platform-only subsections
  of supported code lists use the same classifier; unrelated sections remain excluded.
  Classification and code-section admission share the same platform-label fragments:
  universal/all-platform labels; Xbox 360/One/Series X/S model forms (including `X|S`
  and `X/S`); PlayStation/PS 3/4/5; PC and named Steam/Epic stores. Prefix, `Codes for`
  and parenthesized-store forms and recognized partial groups remain bounded code-list
  grammar, not permission to scan instructions merely mentioning a platform. No new
  platform family is inferred.
  Generic candidate rows retain their existing four-field shape; named/grouped rows
  may carry an internal optional `platform` annotation, never additional public-v2
  fields. Legacy caller exclusion sets remain per-code; main still requests all
  candidates for metadata merging. xsmash has no platform evidence and remains
  universal. Its seventh `createDate` argument is subtracted as an hours offset,
  matching its helper. A year of 2030 or later is the page's own "Permanent / Unknown
  Expiry" placeholder (`createDate(2030, 12, 31, ...)`), so it is published as
  `Unknown`, never as a 2030 expiry date; another source's own date text still applies.
  Earlier publications of that placeholder (an ISO timestamp in 2030 or later, whatever
  its link) are read from history as `Unknown`, so the correction is published even for
  codes no source lists this run.
  Polygon and IGN list items use only their own text and strikes, excluding nested
  items; nested child codes are parsed separately with their own reward/status.
  Aside, navigation, footer and nested-article descendants inside an accepted item,
  IGN table row or MentalMars table row contribute no codes, rewards, strikes or
  status text (parsed from a copy; the shared document is not modified).
  Discovery is positively bounded: Polygon uses its anchored code section inside
  the main article body (or, if that anchor changes, the first positively worded BL4
  code-list `h2` in the same body; finding none logs a WARNING); IGN uses code-list sections in the guide's `.wiki-html`
  content. Unrelated peer/nested headings close a section rather than inheriting
  the article title. Comments, redemption examples, related cards, navigation and
  sidebars are not code sources; explicit foreign-game headings/rows are rejected.
  Supported nested code subsections remain eligible, including IGN's expired lists
  and tables. Missing containers or all-excluded candidates never open a document-wide
  fallback, and do not cause additional requests.
- MentalMars and IGN explicit expiration-status columns are combined with strikes and
  section status, never overwritten by an unstruck row; an explicit `No` does not
  un-expire a struck row or one in an expired section. Status cells are matched against a closed whitelist of
  complete answers: `Yes`/`Y`/`X`/check marks, `Expired` (optionally `: Yes`, `on <date>`
  or a real ISO, numeric or month-name date), `No longer active` and `Inactive` expire a row; any other cell text
  (`No`, `Never`, `Hasn't expired`, `Expired: No`, `Not active until Jan 5`, `Valid
  until ...`, `Unknown`, `N/A`, `-`) is not expiry evidence. When a status column
  exists, its cell is not also scanned as free row text. A legacy `pc` (or other group) history row is
  preserved, and its storefronts' state applies to it: each storefront's records from
  this run, else that storefront's own retained history (current evidence ranks ahead
  of history; carried-forward history is never treated as current evidence). If some
  storefront has neither, the group row keeps its own history. The group
  row is expired only when every storefront is, and it carries a concrete date only
  when every storefront has one (the latest), so one storefront's expiry flag or date
  never spreads to its siblings on a later run. MentalMars, IGN and Polygon
  use the nearest unambiguous Active/Expired/Not expired heading; mixed-status titles
  are neutral, and neutral year/cosmetic subheadings inherit their enclosing status.
  Negated activity (`No Longer Active`, `Not Active`, `Inactive`) is expired status;
  `Not expired`, `Not yet expired` and pending wording (`Not Active Yet`, `Not Yet Active`, `Upcoming`,
  and, under MentalMars headings, `Not active until <date>` / `Inactive until/till/before ...`,
  also with punctuation such as `Not Active (until Jan 5)`; `Not Active Until Further Notice`
  is therefore treated as not yet started, while `No Longer Active ...` always means ended;
  IGN/Polygon read only recognised code-list headings and skip such sections) remain active,
  because expiration is sticky and must not block a code before it launches. Every
  expiry decision in one run uses the same instant, so two scopes sharing an expiry
  timestamp never disagree because the clock moved between checks.
- Within applicable platform scopes, explicit expired sections/strikes (including
  MentalMars section headings), previous expired flags (including manual marks),
  and past unambiguous dates are not undone by active-list appearances or `Unknown`.
  Conflicting concrete dates use the earliest expiration boundary; a concrete date
  outranks `Never`, which outranks ambiguous/unknown text. Conflicting known rewards
  use stable source order: MentalMars, Polygon, IGN, xsmash, then old publication.
  Unknown rewards cannot replace known rewards. This conservative rule may retain
  expired status if a publisher later reissues a code: reactivation needs intentional
  maintainer review, not a weaker source's false flag.
  Audited-invalid labels do not establish legitimate scope for universal projection.
  An expired mark on a repaired nonoverlapping label produces an actionable WARNING
  with game/code, old platform, archive/link lineage and replacement scopes; it is
  **not** broadcast globally. Version 2 cannot express "universal except Xbox": if
  preserving legitimate history leaves an active universal overlapping a blocked
  specific platform, the run refuses with a manual-review error rather than erasing
  history, reactivating a blocked platform or inventing exception-platform names.
  The active-only carry-forward receives this run's inclusive generated records
  (before any carry-forward) so an older active row cannot resurrect a newly expired scope. Direct callers combining
  the two views should likewise pass the inclusive generated rows (captured before
  carry-forward) as `current_records`.
- Full English dates containing a year and ISO dates/timestamps are evaluated.
  Date-only values expire at the end of that UTC day; offset-free timestamps use UTC.
  `Sept 11`, `???` and `Dec 15, 2026 ?` remain ambiguous; no year/date is invented.
  These are source designations, **not verified redemption results**.
- Except for the retained audit-lineage exception below, each record's existing
  `link` identifies the selected date/expiration evidence,
  including retained `Never` or meaningful ambiguous expiry text; otherwise it uses
  positive expiration-flag evidence, then the reward source. `Unknown`/`???` expiry
  placeholders do not take over a known reward's origin. One link cannot represent every contributor to a
  merged record. Attribution retains MentalMars and names the BL4 contributors.
- After fetching, absent game/code pairs, unproven historical siblings and every
  pair frozen by a skipped (unreachable) source carry forward. Missing/empty platform sections, unknown layouts and supplement-only
  fallback are not evidence that an old platform was invalid. Platform-repair deletion
  authority comes only from the finite, owner-approved root `audit-platform-repairs.json` catalog:
  159 audited mismatch rows, 156 distinct invalid lineage fingerprints in 138
  game/code groups, all from Borderlands 2 / The Pre-Sequel. Its pinned provenance is
  `zarmstrong/autoshift-codes` commit `15b49adc6c36af72d6d797d5ba24715fefb53f83`,
  blob `930fefcd2285158f6bfff5acd5c593b0ce1190eb`, audited December 17, 2026.
  Runtime checks a bounded regular-file read and a semantic digest covering every
  approved fact, including provenance/completeness; missing/altered catalogs fail
  closed before source/publication reads. Keep this root file beside the Python
  module (the Dockerfile's existing `COPY .` includes it); it is not generated data.
  Removal requires the exact game/code/platform **and archived/link lineage**, plus
  current positive rows establishing all approved replacement platforms. Changed
  fingerprints or current positive confirmation of an old platform preserve it.
  An audited lineage is removed only while its catalog replacement is emitted for that
  game/code in the same run: the catalog fact plus current replacement evidence adds
  the replacement (including `universal`) to weak-universal projection targets beside
  legitimate unrelated history. If that leaves an active universal over an expired
  specific scope, the representability refusal described above applies.
  Confirmation is per-run evidence: version 2 stores no confirmation marker, and every
  catalog lineage's link is its game's only (MentalMars) source URL while archives are
  game/code-wide, so a confirmed record stays field-identical to its audited lineage.
  A later run with all replacements but no confirmation therefore applies the repair.
  A missing code/page cannot consume its history. The catalog is not a new source,
  permanent code/platform blacklist, complete-inventory flag or second history store.
  Narrow provenance exception: a surviving historical scope named in that group's
  invalid-lineage facts keeps `archived` **and** `link` together from one whole input
  lineage, in both projection and carry-forward. Among same-platform duplicates,
  genuine unaudited/changed lineages take precedence over audited ones; chronological
  archive selection chooses a whole row within that class, with stable ties. Never
  assemble a catalog fingerprint from different rows or replace its source link with
  weak current evidence. This preserves partial -> repeated partial -> complete repair
  equivalence without relaxing exact matching or all-replacement requirements. Reward,
  expiration and positive flags still merge within scope; in this exception `link`
  denotes retained historical lineage, not the latest metadata contributor. Unrelated
  scopes keep game/code-wide archive normalization, and cold discoveries still share
  the earliest valid current game/code timestamp. No extra persistent fields/store exist.
  Archive/discovery/new-code identity still uses all history, including repaired
  labels. Other missing supplemental containers remain best-effort with no unbounded
  fallback. An unsupported production MentalMars identity aborts output and
  publication. An unrecovered **fetch** failure skips only that source: its
  published pairs are frozen for the run (no catalog repair or rescoping fires
  for them), and only a run where every source fails aborts output and
  publication (see "Fail forward" above). The public version-2 record fields are unchanged.
- Publication compares meaningful record fields, including corrected platform,
  reward, expiry, expired flag, archive history and link, independent of record order.
  Raw code spelling and duplicate counts remain significant so canonicalization and
  duplicate-tuple cleanup publish once. Generated timestamps and diagnostic/new-code
  counts do not trigger commits. Corrections publish even with zero newly discovered codes.
  Failed publication leaves the local baseline intact for retry; final local writes
  use a securely created, unique temporary file in the target directory, closed
  before atomic replacement. The completed temporary file preserves an existing
  target's POSIX permission mode, or uses explicit `0644` for new public-code output;
  the process umask is never changed. The replaced file's owner and group are mirrored
  when the process may do so (for example, a root container writing a host-owned file);
  if only the group can be kept it is kept, and any ownership failure (including
  `EINVAL` for unmapped IDs in user namespaces) logs a WARNING without aborting the
  write. Mode and ownership are applied through the temporary file's open descriptor
  (`fchmod`/`fchown`), not its path after close, so a directory owner cannot redirect them through
  a swapped-in symlink (on Windows, which lacks `fchmod`, the mode is set by path while the
  file is still open). Linux clears setuid/setgid bits when ownership is mirrored; those
  bits are not restored on the JSON output. Windows has no `chown`, so ownership is left to the platform. In a user
  namespace with a partial ID map (`/proc/self/uid_map`/`gid_map` other than the full
  identity range), an unmapped host owner appears as the kernel overflow ID
  (`/proc/sys/kernel/overflowuid`/`overflowgid`, normally 65534); that ID is never
  mirrored (it would hand the file to "nobody"), the other ID still is, and a WARNING
  is logged. A file genuinely owned by the namespace's own 65534 looks identical through
  `stat`, so it is treated the same way: the writer keeps ownership and the WARNING
  names the ID, rather than risk giving the file to an unrelated host principal. Outside such a namespace 65534 is an ordinary owner (e.g. `nobody`) and is
  mirrored. On Windows, a reader holding the output without delete sharing makes
  replacement fail (WinError 5 access denied or 32 sharing violation); it is retried briefly (up to 10 attempts,
  about 9 seconds) before the error is raised.
  ACLs are not mirrored. A mode-setting
  failure aborts replacement. Failures clean up only that invocation's temporary
  file. Concurrent local replacements are last-writer-wins, not freshness-ordered.
  With no credentials, a successful run writes locally.
- Local output must be a regular file in a writable directory. For container storage,
  mount the parent data **directory**, not `shiftcodes.json` itself. A file-level bind
  mount is a kernel mount point and cannot be atomically replaced. `EBUSY` may signal
  this limit (but does not prove a mount); the scraper reports directory-mount guidance
  and aborts, preserving the old file and cleaning only its own temporary file. There
  is no non-atomic in-place fallback. Remote publication may already have succeeded
  before a local replacement error. The GitHub Actions checkout uses an ordinary
  data file rather than a file-level bind mount.
- Publishing reads `shiftcodes.json` from the configured GitHub repository's `main`
  branch once, **before scraping or building a candidate**. If the Contents API omits
  inline data (`encoding="none"` for a large file), one additional Git Blobs API call
  retrieves the exact frozen SHA, requiring a valid base64 body. No moving raw ref
  or download URL is used. Small files retain the normal decoded-content path.
  The nine data-site fetches are unchanged. The decoded remote JSON
  is validated and supplies the authoritative baseline for migrations, metadata and
  archive history, new-code counts, carry-forward and semantic comparison. A prior
  local preview or stale/missing/corrupt local file cannot suppress a remote correction
  or replace newer remote history. The fetched path and SHA are frozen for the single
  update; concurrent remote changes cause a conflict, without refetching/retrying an
  older candidate against a newer SHA. Read/decode/validation failures, including
  `[]`, abort before sources or local writes. Missing PyGithub also stops before
  scraping, fails the run (nonzero exit) and leaves local history untouched. Failed updates preserve local history.
  The workflow retries a brief outage of its own baseline download (timeouts, refused
  connections, HTTP 408/429/500/502/503/504) up to seven times over about two minutes
  (under five if the requests themselves are slow), then rejects failed downloads and
  invalid downloaded JSON rather than silently erasing history. Only no-credential local
  runs use local history, and can bootstrap missing/invalid history with a warning.

The GitHub schedule is **hourly at minute 40 UTC** (`40 * * * *`), not every 40
minutes. GitHub may delay scheduled starts. The host cron schedule is unchanged;
container `--schedule` intervals are independent. The public `generated` timestamp
marks the last published artifact, not a successful-scrape heartbeat.

## Docker Use

The following docker environment variables are in use: 

| Environment Variable | Use |
| -------------------- | --- |
| GITHUB_USER | The username that owns the GitHub repo to commit to | 
| GITHUB_REPO | The name of the GitHub repository to commit to
| GITHUB_TOKEN | The GitHub fine-grained personal access token -- see below for more details | 
| PARSER_ARGS | (Optional) Additional parameters to pass in, like "--schedule 2 --verbose" |

Example: 
``` bash
docker run -d -t -i \
-e GITHUB_USER='ugoogalizer' \ 
-e GITHUB_REPO='autoshift-codes' \
-e GITHUB_TOKEN='github_pat_***' \
-e PARSER_ARGS='--verbose --schedule 2' \
-v autoshift:/autoshift/data \
--name autoshift-scraper \
zacharmstrong/autoshift-scraper:latest
```
Example localhost build image: 
``` bash
docker run -d -t -i \
-e GITHUB_USER='zacharmstrong' \
-e GITHUB_REPO='autoshift-codes' \
-e GITHUB_TOKEN='github_pat_***' \
-e PARSER_ARGS='--verbose --schedule 2' \
-v autoshift:/autoshift/data \
--name autoshift-scraper \
localhost/autoshift-scraper:latest

```

## Kubernetes Use

Example Deployment file

``` yaml

--- # deployment
apiVersion: apps/v1
kind: Deployment
metadata:
  labels:
    app: autoshift-scraper
  name: autoshift-scraper
#  namespace: autoshift
spec:
  selector:
    matchLabels:
      app: autoshift-scraper
  revisionHistoryLimit: 0
  template:
    metadata:
      labels:
        app: autoshift-scraper
    spec:
      containers:
        - name: autoshift-scraper
          image: zacharmstrong/autoshift-scraper:latest
          imagePullPolicy: IfNotPresent
          env:
            - name: GITHUB_USER
              value: "zarmstrong"
            - name: GITHUB_REPO
              value: "autoshift-codes"
            - name: GITHUB_TOKEN
              valueFrom:
                secretKeyRef:
                  name: autoshift-scraper-secret
                  key: githubtoken
            - name: PARSER_ARGS
              value: "--schedule 2"
          resources:
            requests:
              cpu: 100m
              memory: 100Mi
            limits:
              cpu: "100m"
              memory: "500Mi"
          volumeMounts:
            - mountPath: /autoshift-scraper/data
              name: autoshift-scraper-pv
      volumes:
        - name: autoshift-scraper-pv
          # If this is NFS backed, you may have to add the nolock mount option to the storage class
          persistentVolumeClaim:
            claimName: autoshift-scraper-pvc
---
apiVersion: v1
kind: PersistentVolumeClaim
# If this is NFS backed, you may have to add the nolock mount option to the storage class
metadata:
  name: autoshift-scraper-pvc
#  namespace: autoshift
spec:
  storageClassName: managed-nfs-storage-retain
  accessModes:
    - ReadWriteMany
  resources:
    requests:
      storage: 10Mi


# kubectl create namespace autoshift
# kubectl config set-context --current --namespace=autoshift
# kubectl create secret generic autoshift-scraper-secret --from-literal=githubtoken='XXX' 

# To get the username and password use: 
# kubectl get secret autoshift-scraper-secret -o jsonpath="{.data.githubtoken}" | base64 -d

```

# Configuring GitHub connectivity

Need to create a new fine-grained personal access token, with access to the only the destination repo and Read & Write access to "Contents"

The token should look something like 

```
github_pat_11p9ou8easrhsgp98sepfg97gUS98hu7ASFuASFDNOANSFDASF ... (but much longer)
```


# Setting up development environment


## Original setup

``` bash
# setup venv
python3 -m venv .venv
source ./.venv/bin/activate

# install packages
pip install requests bs4 html5lib PyGithub APScheduler

pip freeze > requirements.txt
```

## Docker Container Image Build

``` bash

# Once off setup: 
git clone TODO

# Personal parameters
export HARBORURL=harbor.test.com

git pull

#Set Build Parameters
export VERSIONTAG=0.7

#Build the Image
docker build -t autoshift-scraper:latest -t autoshift-scraper:${VERSIONTAG} . 

#Get the image name, it will be something like 41d81c9c2d99: 
export IMAGE=$(docker images -q autoshift-scraper:latest)
echo ${IMAGE}

#Tag and Push the image into local harbor
docker login ${HARBORURL}:443
docker tag ${IMAGE} ${HARBORURL}:443/autoshift/autoshift-scraper:latest
docker tag ${IMAGE} ${HARBORURL}:443/autoshift/autoshift-scraper:${VERSIONTAG}
docker push ${HARBORURL}:443/autoshift/autoshift-scraper:latest
docker push ${HARBORURL}:443/autoshift/autoshift-scraper:${VERSIONTAG}

#Tag and Push the image to public docker hub repo
docker login -u ugoogalizer docker.io/ugoogalizer/autoshift-scraper
docker tag ${IMAGE} docker.io/ugoogalizer/autoshift-scraper:latest
docker tag ${IMAGE} docker.io/ugoogalizer/autoshift-scraper:${VERSIONTAG}
docker push docker.io/ugoogalizer/autoshift-scraper:latest
docker push docker.io/ugoogalizer/autoshift-scraper:${VERSIONTAG}

```

# Testing

Unit tests are provided for the main parser logic, including the MentalMars and Polygon Borderlands 4 scrapers.

## Running the tests

1. Install test dependencies (pytest):
   ```bash
   pip install pytest
   ```

2. Run all tests from the project root:
   ```bash
   pytest
   ```

3. To run a specific test file:
   ```bash
   pytest tests/test_parsers.py
   ```

## What is tested

- Extraction and normalization of codes from sample HTML for both MentalMars and Polygon BL4 sources.
- Handling of invalid or duplicate codes.
- Error handling for missing or malformed HTML.

Test files are located in the `tests/` directory.

## Mark codes as expired (local helper)

A small helper script is included to mark one or more codes as expired in data/shiftcodes.json:

Usage:
```bash
# mark a single code (sets expires to now UTC)
python mark_expired.py BHRBJ-ZWHT3-W6JBK-BT3BB-CW3ZK

# mark multiple codes
python mark_expired.py CODE1 CODE2 CODE3

# set explicit expires timestamp (ISO)
python mark_expired.py CODE1 --expires "2025-09-26T04:19:00+00:00"
```

Upload updated file to GitHub:
- To have the script push the updated shiftcodes.json back to the repository, provide GitHub credentials when running:
```bash
python mark_expired.py CODE1 --user your-gh-username --repo your-repo-name --token your_fine_grained_token
```
The script will attempt to update `shiftcodes.json` on the `main` branch (it will create the file if missing).