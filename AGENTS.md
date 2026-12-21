# AGENTS.md

Instructions for AI coding agents working in this repository. `CLAUDE.md` is a symlink to this file. Edit this file, not the symlink.

## What this project does

This project scrapes SHiFT codes (Borderlands series, Tiny Tina's Wonderlands) from a few community sites. It merges them with the previously published list and writes an autoshift-compatible `data/shiftcodes.json`. When it runs with GitHub credentials, it commits that file to a separate public repo. Many autoshift clients pull that public repo, so this project's output is live data other people depend on.

## Layout

- `autoshift_scraper.py`: the main entry point and nearly all of the logic.
  - `webpages`: the six MentalMars game URLs. Production discovery uses actual article tables with SHiFT-code schemas and enclosing heading context, never figure positions. Images/status-only tables and other-game sections are skipped with diagnostics. `platform_ordered_tables` is only a heading-free legacy caller fallback, not production configuration.
  - `scrape_codes()`: the generic scraper for MentalMars tables. For MentalMars URLs the page must carry the publisher's post identity, Article type and matching canonical URL; unknown or ambiguous layouts are refused before anything is written (no first-article fallback).
  - `scrape_polygon_bl4_codes()`, `scrape_ign_bl4_codes()`, `scrape_xsmash_codes()`: site-specific BL4 scrapers. Each takes `existing_codes_set` to de-duplicate.
  - `page_soup()`: decodes every fetched HTML page (MentalMars, Polygon, IGN; xsmash parses JS arrays from `r.text`). Order: BOM, then a UTF-16/32 charset label, then strict UTF-8, then the HTTP charset, then the markup declaration; latin-1/ASCII labels mean windows-1252. Use it instead of `BeautifulSoup(r.content, ...)`.
  - Table rules: a table is scoped by its code column's own header (`PC SHiFT Code`) or its section heading; tables with several SHiFT-code columns side by side are skipped with a WARNING; nested tables are parsed as their own tables; explicit status cells count only from a closed whitelist of positive answers ("Yes", "Expired", "Inactive", ...), because expiry is sticky.
  - `cleanse_codes()` / `remap_dict_keys()`: normalise scraped rows into `code` / `reward` / `expires` / `expired`.
  - `generateAutoshiftJSON()`: builds the output from this run's scraped codes, keeping each code's previous `archived` date and `expired` flag. Expiry and reward evidence merge per platform; a weak universal row never reactivates a platform known to be expired.
  - `require_representable_platform_expiry()`: stops the run with an actionable error when the version 2 format can't represent a platform-specific expiry conflict. Don't "fix" this by inventing platforms or dropping evidence.
  - `carry_forward_previous_codes()`: called after all scrapers; appends previously published entries that no source returned this run, so a source outage can't drop codes from the published file. Valid published codes are only removed through the audit catalog below (codes that fail the 5x5 format are always dropped).
  - `run_migrations_on_shiftfile()`: upgrades the file format. The current `meta.version` is `"2"`. If you change the output schema, bump the version and add a migration here. Note that versions are compared as strings.
  - `fetch_source_page()`: the one fetch helper (timeouts, 3 attempts for transport errors, 1s/2s backoff, `User-Agent: autoshift-scraper/1.0`). An unrecovered fetch raises `SourceFetchError`; each failed attempt logs the sanitized root cause per address family (e.g. `IPv4 ECONNREFUSED; IPv6 ENETUNREACH`), never credentials, query strings, IPs or raw exception text.
  - `main()` / `run_once()` / `setup_argparser()`: CLI flags (`--user`, `--repo`, `--token`, `--schedule`, `--verbose`, `--source-state`, `--outage-alert-hours`, ...). Each run evaluates expiry against one fixed instant. Publishing without PyGithub installed fails with a nonzero exit before scraping. A fetch failure does **not** abort the run: `run_once()` skips that source (fail forward, issue #32), freezes every published pair linked to its URL so those records publish unchanged, and publishes the rest. It fails (`SourceOutageError`, after publishing) once a source has been down for `--outage-alert-hours` (default 6) since its last successful fetch, tracked in `data/source-state.json` (outside the public schema, kept between Actions runs by the cache). If every source fails, it publishes and writes nothing. Parser, layout, catalog and publication errors stay fatal.
- `audit-platform-repairs.json`: the approved, finite catalog of audit-proven wrong platform mappings (exact game/code/platform/archived/link lineages). A lineage is removed only when this run has positive replacement evidence. It is factual input, not a blacklist; don't edit it or infer new entries from missing sources.
- `mark_expired.py`: a manual tool that forces specific codes to expired in `data/shiftcodes.json` and can optionally push the file.
- `common.py`: the shared logger (`_L`) and path constants. It is derived from Fabbi's autoshift (LGPL), so keep its header.
- `tests/`: pytest unit tests (`test_parsers.py`, `test_audit_integrity.py`, `test_fetch_failures.py`, `test_fetch_transport.py`, `test_fail_forward.py`, fixtures in `tests/fixtures/`). They mock the network (fixture HTML, or mocked transport responses in `test_fetch_transport.py`), so they never touch the live sites.
- `.github/workflows/scrape.yml`: runs the scraper hourly (at minute 40) on `master` and publishes to the codes repo.
- `.github/workflows/docker-publish.yml`: builds and pushes the Docker Hub image on every push to `master`.
- `Dockerfile`, `cronjob.sh`: container and host scheduling.

## Setup and commands

The project targets Python 3.12 (the version CI and the Dockerfile use).

```bash
pip install -r requirements.txt
pytest tests/                    # required before any change is considered done
python autoshift_scraper.py      # local run: writes data/ only, publishes nothing
```

Use the pinned `requirements.txt` versions (a virtualenv): older system `beautifulsoup4`/`requests` packages fail a few encoding and transport tests.

## Rules

### Never publish to the live codes repo
- Never run `autoshift_scraper.py` or `mark_expired.py` with `--user`, `--repo` or `--token`, and never set `SCRAPER_*` / `GITHUB_*` credentials.
- Never trigger the workflows yourself: no `gh workflow run`, no `cronjob.sh`.
- Any of these would push to the public `shiftcodes.json` that real users consume. Only the maintainer publishes.

### Don't touch generated data
- Don't edit, commit or delete `data/shiftcodes.json` or anything else under `data/`. These files are generated output.
- If you need sample data for a test, write a fixture inside `tests/`.

### Scrape politely
- Don't add loops, retries or extra requests that raise the load on source sites. Keep the existing `timeout=` and `User-Agent: autoshift-scraper/1.0` headers.
- Don't add a new source site without asking first.
- To debug a parser, fetch the page once and save it as a fixture. Don't hit the site repeatedly.

### Testing
- `pytest tests/` must pass before you report a change as done. Report failures honestly.
- When you add or change a scraper or parser, add or update a test in `tests/` that uses mocked HTML. Follow the existing `monkeypatch` pattern.
- You don't need to scrape the live sites to verify a change.

### Git workflow
- Never commit directly to `master`. Every push to `master` rebuilds and publishes the Docker image, and the scheduled scraper runs from `master`.
- Always work in a git worktree, never in the main checkout at `/opt/autoshift-scraper`. That checkout stays on a clean `master`, because the host cron job (`cronjob.sh`) runs from it.
  ```bash
  git worktree add ../autoshift-scraper-worktrees/<branch> -b <branch> master
  cd ../autoshift-scraper-worktrees/<branch>
  ```
  - Name branches like `fix/xsmash-parser` or `feat/new-source`. Commit in the worktree and open a PR against `master`.
  - `data/` is gitignored, so a new worktree starts without it. `pytest` doesn't need it. A local scraper run does: run `mkdir -p data && echo '[]' > data/shiftcodes.json` inside the worktree. Don't copy or symlink the main checkout's `data/`.
  - In your own worktree, normal git commands are fine. In a throwaway copy of a worktree (for probes or reviews), never run `git stash`, `checkout` or `reset`: the copy still points at the shared repo, so stashes, refs and the worktree's HEAD/index change for everyone. Copy just the files you need into a plain directory instead.
  - After the PR is merged, or the work is abandoned, remove the worktree with `git worktree remove <path>`. Delete the branch only after it has been merged.
- Use Conventional Commit prefixes (`feat:`, `fix:`, `chore:`, `refactor:`, `test:`), matching recent history.

### Code style
- Match the surrounding code. Log through `_L` from `common.py`, not `print`.
- Keep code validation strict: invalid code formats must never reach the output file (see the version 2 migration).
- Don't change the output JSON field names or their meaning without a format version bump and a migration. Downstream autoshift clients parse this file.
