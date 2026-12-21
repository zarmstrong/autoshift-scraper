import requests
from bs4 import BeautifulSoup
from bs4.dammit import EncodingDetector
from bs4.element import CData, NavigableString, Tag
import json, base64
import codecs
import re
import time
import tempfile
import stat
import errno
import hashlib
import math
import os
import socket
import threading
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from os import path, makedirs
from pathlib import Path
from urllib.parse import urlsplit

import urllib3.util.connection as urllib3_connection

try:
    from github import Github
except ModuleNotFoundError:
    Github = None

from common import _L, DEBUG, DIRNAME, INFO

SHIFTCODESJSONPATH = "data/shiftcodes.json"
PLATFORM_REPAIR_CATALOG = Path(__file__).with_name("audit-platform-repairs.json")
# Semantic digest of the owner-approved, finite audit facts (not a live source).
PLATFORM_REPAIR_DIGEST = "c8c3b42ed6f26b29fe5a2e948f32e76c7fa85b961e5b5265e76249fbed3ba940"

webpages = [
    {
        "game": "Borderlands 4",
        "sourceURL": "https://mentalmars.com/game-news/borderlands-4-shift-codes/"
    },
    {
        "game": "Borderlands: Game of the Year Edition",
        "sourceURL": "https://mentalmars.com/game-news/borderlands-golden-keys/"
    },
    {
        "game": "Borderlands 2",
        "sourceURL": "https://mentalmars.com/game-news/borderlands-2-golden-keys/"
    },
    {
        "game": "Borderlands 3",
        "sourceURL": "https://mentalmars.com/game-news/borderlands-3-golden-keys/"
    },
    {
        "game": "Borderlands The Pre-Sequel",
        "sourceURL": "https://mentalmars.com/game-news/bltps-golden-keys/"
    },
    {
        "game": "Tiny Tina's Wonderlands",
        "sourceURL": "https://mentalmars.com/game-news/tiny-tinas-wonderlands-shift-codes/"
    }
]


def remap_dict_keys(dict_keys):
    # Map a variety of possible table heading variations to a small set of
    # canonical keys. This is intentionally fuzzy: many pages prefix the
    # heading with the game name (e.g. 'Borderlands 4 SHiFT Code') or use
    # slightly different wording like 'Expire Date'. Match case-insensitively
    # using substring checks so we don't miss these variants.
    mapped = {}
    for key, value in dict_keys.items():
        if key is None:
            continue
        k = key.strip().lower()
        # handle "expired" specifically before the more generic "expire" check
        if "expired" in k:
            new_key = "expired"
        elif "shift code" in k or ("shift" in k and "code" in k):
            new_key = "code"
        elif "expire" in k or "expiration" in k or "expiry" in k:
            new_key = "expires"
        elif "reward" in k:
            new_key = "reward"
        else:
            # preserve the original heading if it doesn't match any known
            # canonical field — downstream code will either handle it or
            # ignore it.
            new_key = key
        mapped[new_key] = value
    return mapped


# convert headings to standard headings
def cleanse_codes(codes):
    clean_codes = []
    for code in codes:

        # standardise the table headings
        clean_code = remap_dict_keys(code)

        # Clean up text from expiry date
        if "expires" in clean_code:
            clean_code.update(
                {"expires": clean_code.get("expires").replace("Expires: ", "")}
            )
        else:
            clean_code.update({"expires": "Unknown"})

        # Mark expired as expired. Status cells are interpreted, not truthy: only
        # positive evidence expires a row (see status_cell_expired); unrecognised
        # text is not evidence, since expiration is sticky.
        if "expired" in clean_code:
            clean_code.update({"expired": status_cell_expired(clean_code.get("expired"))})
        else:
            clean_code.update({"expired": False})

        # Retain source text here; generation evaluates only reliable full dates.

        clean_codes.append(clean_code)

    return clean_codes


SOURCE_FETCH_TIMEOUT = (5, 15)
SOURCE_FETCH_BACKOFF = (1, 2)
SOURCE_FETCH_ATTEMPTS = len(SOURCE_FETCH_BACKOFF) + 1


class SourceFetchError(RuntimeError):
    """An unrecovered fetch of one source; run_once skips that source for this run."""


class SourceOutageError(RuntimeError):
    """A source stayed unreachable past --outage-alert-hours, or every source failed."""


def display_source_url(url):
    """The source URL without userinfo, port, query string or fragment (safe to log)."""
    source = urlsplit(url)
    return source._replace(netloc=source.hostname or "", query="", fragment="").geturl()


def _gai_error_names():
    """getaddrinfo error codes (negative on Linux, so not in errno.errorcode)."""
    names = {}
    for name in sorted(name for name in dir(socket) if name.startswith("EAI_")):
        names.setdefault(getattr(socket, name), name)
    return names


_GAI_ERROR_NAMES = _gai_error_names()

# Per-thread connect-failure recorder, active only inside fetch_source_page's GET.
_FETCH_DIAGNOSTICS = threading.local()


def _error_name(error):
    """Symbolic errno (ECONNREFUSED, EAI_NONAME, ...), else the exception class name."""
    code = getattr(error, "errno", None)
    if isinstance(error, socket.gaierror) and isinstance(code, int):
        return _GAI_ERROR_NAMES.get(code, type(error).__name__)
    if isinstance(code, int) and code in errno.errorcode:
        return errno.errorcode[code]
    return type(error).__name__


def _family_label(family):
    if family == socket.AF_INET:
        return "IPv4"
    if family == socket.AF_INET6:
        return "IPv6"
    return getattr(family, "name", str(family))


def _recording_create_connection(original):
    """urllib3's create_connection, one original call per resolved address.

    urllib3 re-raises only the last address's OSError, which hides e.g. an IPv4
    refusal behind IPv6 "network unreachable". Same resolution and address order;
    TLS, SNI and Host headers still use the connection's host, not the address.
    """
    def create_connection(address, *args, **kwargs):
        calls = getattr(_FETCH_DIAGNOSTICS, "calls", None)
        record = {"failures": [], "connected": False}
        if calls is not None:
            calls.append(record)
        host, port = address
        if host.startswith("["):
            host = host.strip("[]")
        try:
            host.encode("idna")
        except UnicodeError:
            return original(address, *args, **kwargs)  # its own LocationParseError
        try:
            resolved = socket.getaddrinfo(host, port, urllib3_connection.allowed_gai_family(), socket.SOCK_STREAM)
        except socket.gaierror as error:
            record["failures"].append(("DNS", error))
            raise
        last = None
        for family, _, _, _, sockaddr in resolved:
            ip = sockaddr[0]
            if family == socket.AF_INET6 and len(sockaddr) > 3 and sockaddr[3]:
                ip = f"{ip}%{sockaddr[3]}"  # keep a link-local scope id
            try:
                sock = original((ip, port), *args, **kwargs)
            except OSError as error:
                record["failures"].append((family, error))
                last = error
                continue
            record["connected"] = True
            return sock
        if last is not None:
            raise last
        raise OSError("getaddrinfo returns an empty list")
    return create_connection


def fetch_failure_summary(error, calls=()):
    """Sanitized root cause: per-family connect errors, else the chained errno name.

    Never raw exception messages or addresses (they can echo URLs/credentials).
    """
    last = calls[-1] if calls else None
    if last is not None and not last["connected"] and last["failures"]:
        return "; ".join(("DNS" if family == "DNS" else _family_label(family)) + " " + _error_name(failure)
                         for family, failure in last["failures"])
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, OSError) and isinstance(current.errno, int):
            return ("DNS " if isinstance(current, socket.gaierror) else "") + _error_name(current)
        current = current.__cause__ or current.__context__
    return ""


def fetch_source_page(url):
    """One retry layer: three attempts, with at most 1s then 2s backoff.

    Only explicit transport failures are retried, not proxy/TLS/HTTP errors.
    Timeouts bound connect/read inactivity, not total elapsed request time.
    """
    # Do not log userinfo, query strings, fragments, or raw request exceptions.
    display_url = display_source_url(url)
    _L.info("Requesting source page: %s", display_url)
    for attempt in range(1, SOURCE_FETCH_ATTEMPTS + 1):
        response = None
        calls = []
        try:
            original = urllib3_connection.create_connection
            _FETCH_DIAGNOSTICS.calls = calls
            urllib3_connection.create_connection = _recording_create_connection(original)
            try:
                response = requests.get(
                    url,
                    timeout=SOURCE_FETCH_TIMEOUT,
                    headers={"User-Agent": "autoshift-scraper/1.0"},
                    stream=True,
                )
            finally:
                urllib3_connection.create_connection = original
                _FETCH_DIAGNOSTICS.calls = None
            # Reject HTTP errors before reading a potentially broken or stalled body.
            response.raise_for_status()
            # Consume successful bodies inside this same retry budget.
            _ = response.content
            return response
        except Exception as error:
            # This boundary covers only fetching, never parsing. Unexpected library
            # errors are fatal and sanitized, not retried or treated as empty pages.
            reason = type(error).__name__
            if response is not None:
                reason += f" (HTTP {response.status_code})"
                response.close()
            summary = fetch_failure_summary(error, calls)
            if summary:
                reason += f": {summary}"
            retryable = isinstance(error, (
                requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError
            ))
            retryable = retryable and not isinstance(error, (
                requests.exceptions.SSLError, requests.exceptions.ProxyError
            ))
            message = (
                f"Source fetch {display_url}: attempt {attempt}/{SOURCE_FETCH_ATTEMPTS} "
                f"failed ({reason})"
            )
            if not retryable or attempt == SOURCE_FETCH_ATTEMPTS:
                message += "; skipping this source for this run"
                _L.error("%s", message)
                raise SourceFetchError(message) from None
            delay = SOURCE_FETCH_BACKOFF[attempt - 1]
            _L.warning("%s; retrying in %ss", message, delay)
            time.sleep(delay)
    raise AssertionError("unreachable: source-fetch attempt limit must be positive")


def article_owns_node(node, root):
    """DOM-identity ownership shared by data nodes and their contextual headings."""
    if root is None or (node is not root and not any(parent is root for parent in node.parents)):
        return False
    if node.find_parent(["aside", "nav", "footer"]):
        return False
    owner = root if root.name == "article" else root.find_parent("article")
    return node is root or node.find_parent("article") is owner


def section_headings(tag, root=None):
    """Return the enclosing heading stack, nearest first (not past sibling sections)."""
    headings = []
    level = 7
    if root is None:
        root = tag.find_parent("article") or tag
        while root.parent is not None and root.name != "article":
            root = root.parent
    if not article_owns_node(tag, root):
        return headings
    for heading in tag.find_all_previous(re.compile(r"^h[1-6]$")):
        if not article_owns_node(heading, root):
            continue
        current = int(heading.name[1])
        if current < level:
            headings.append(heading.get_text(" ", strip=True))
            level = current
    return headings


MODEL_LABEL_JOIN = r"\s*(?:[/|&+]|\band\b)\s*"
PLATFORM_LABEL_PATTERNS = {
    "steam": r"steam",
    "epic": r"epic(?:\s+games(?:\s+store)?)?",
    "pc": r"pc",
    "xbox": rf"xbox(?:\s+(?:360|one(?:\s+[xs](?:{MODEL_LABEL_JOIN}[xs])?)?|series\s+[xs](?:{MODEL_LABEL_JOIN}[xs])?))?",
    "Playstation": rf"(?:playstation(?:\s*[345](?:{MODEL_LABEL_JOIN}[345])*)?|ps\s*[345](?:{MODEL_LABEL_JOIN}[345])*)",
    "universal": r"(?:universal|all[\s-]+platforms)",
}


def heading_platform(text):
    recognized = {platform for platform, pattern in PLATFORM_LABEL_PATTERNS.items()
                  if re.search(r"\b(?:" + pattern + r")\b", text, re.I)}
    # A named storefront is more specific than the incidental generic PC word.
    labels = [store for store in ("steam", "epic") if store in recognized]
    if not labels and "pc" in recognized:
        labels.append("pc")
    labels.extend(platform for platform in ("xbox", "Playstation") if platform in recognized)
    if "universal" in recognized:
        return "universal"
    if not labels:
        return None
    atoms = expanded_platforms(tuple(labels))
    if set(atoms) == {"steam", "epic", "xbox", "Playstation"}:
        return "universal"  # Broad all-platform title, not a dedicated section.
    return labels[0] if len(labels) == 1 else atoms


def section_platform(headings):
    """Use the nearest recognized platform context, never a broader title first."""
    return next((scope for heading in headings if (scope := heading_platform(heading))), None)


def code_columns(headers):
    """Positions of headers that name a SHiFT-code column."""
    return [position for position, header in enumerate(headers) if "code" in remap_dict_keys({header: None})]


def table_platform(headings, headers):
    """Section scope, else a specific code-column header; returns (scope, header_scoped).

    A dedicated named section wins over a reused header (Pre-Sequel console tables
    use a PC-labelled column). Neutral or broad all-platform context never
    suppresses a specific header such as "PC SHiFT Code": that header is dedicated scope.
    """
    section = section_platform(headings)
    # Only the code column's own header scopes the table ("Xbox Reward" does not).
    header = heading_platform(" ".join(h for h in headers if "code" in remap_dict_keys({h: None})))
    specific = header is not None and expanded_platforms(header) != ("universal",)
    if specific and (section is None or expanded_platforms(section) == ("universal",)):
        return header, True
    return (section if section is not None else header), False


def mentioned_games(text):
    patterns = {
        "Borderlands 4": r"borderlands\s*4\b|\bbl4\b",
        "Borderlands 3": r"borderlands\s*3\b|\bbl3\b",
        "Borderlands 2": r"borderlands\s*2\b|\bbl2\b",
        "Borderlands The Pre-Sequel": r"pre[- ]sequel|\bbltps\b",
        "Borderlands: Game of the Year Edition": r"borderlands\W*(?:goty|game\s+of\s+the\s+year)|\bgoty\b",
        "Tiny Tina's Wonderlands": r"wonderlands|\bttwl\b",
    }
    games = {game for game, pattern in patterns.items() if re.search(pattern, text, re.I)}
    games.update("Borderlands " + number for number in re.findall(r"\bborderlands\s+(\d+)\b", text, re.I))
    return games


# Elements that start a new line or block when rendered; text inside other (inline)
# elements joins its neighbours without a separator.
_BREAK_TAGS = frozenset({"br", "hr", "p", "div", "section", "article", "blockquote", "figure", "figcaption",
                         "ul", "ol", "li", "dl", "dt", "dd", "table", "thead", "tbody", "tfoot", "tr", "th", "td",
                         "h1", "h2", "h3", "h4", "h5", "h6", "pre", "address"})


def cell_text(node):
    """Readable text of a cell as the page renders it.

    Inline markup joins its neighbours without a separator (`5 Diamond Hunt Key</strong>s` is
    "5 Diamond Hunt Keys"); line breaks and block elements separate words; comments, scripts
    and styles are skipped; whitespace collapses to single spaces.
    """
    parts = []

    def walk(element):
        for child in element.children:
            if isinstance(child, Tag):
                block = child.name in _BREAK_TAGS
                if block:
                    parts.append(" ")
                walk(child)
                if block:
                    parts.append(" ")
            elif type(child) in (NavigableString, CData):
                parts.append(str(child))

    walk(node)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def table_headers(table):
    first = table.find("tr")
    return [c.get_text(" ", strip=True) for c in first.find_all(["th", "td"], recursive=False)] if first else []


def mentalmars_article_root(soup, source_url):
    """Require the publisher's requested-page identity; never rank related cards."""
    if urlsplit(source_url).hostname not in {"mentalmars.com", "www.mentalmars.com"}:
        # Explicit compatibility for custom/legacy callers, never production URLs.
        return soup.find("article") or soup
    bodies = soup.find_all("body")
    canonical = soup.find_all("link", rel="canonical")
    mains = soup.find_all(id="gp-content")
    identities = [value.removeprefix("postid-") for body in bodies for value in body.get("class", [])
                  if re.fullmatch(r"postid-\d+", value)]
    matches = soup.find_all("article", class_="post-" + identities[0]) if len(identities) == 1 else []
    if (len(bodies) != 1 or len(identities) != 1 or len(canonical) != 1
            or canonical[0].get("href") != source_url or len(mains) != 1 or mains[0].name != "div"
            or not any(parent is bodies[0] for parent in mains[0].parents)
            or mains[0].find_parent(["article", "aside", "nav", "footer"]) is not None
            or len(matches) != 1 or matches[0].parent is not mains[0]
            or matches[0].get("itemtype") not in {"http://schema.org/Article", "https://schema.org/Article"}):
        raise RuntimeError("Unsupported MentalMars article layout: require one body post identity, matching article "
                           "directly under div#gp-content, Article type and canonical/source agreement; "
                           "review publisher metadata before retrying (no output written)")
    return matches[0]


def scrape_codes(webpage):
    _L.info("Requesting webpage for %s", webpage.get("game"))
    r = fetch_source_page(webpage.get("sourceURL"))
    scraped_at = datetime.now(timezone.utc)
    soup = page_soup(r)
    root = mentalmars_article_root(soup, webpage.get("sourceURL"))
    tables = root.find_all("table")
    selected = []
    for index, table in enumerate(tables):
        headers = table_headers(table)
        fields = list(remap_dict_keys({h: None for h in headers}))
        headings = section_headings(table, root)
        context = " / ".join(headings)
        reason = None
        if not article_owns_node(table, root):
            reason = "outside article content"
        elif "code" not in fields:
            reason = "not a SHiFT-code schema"
        elif (games := mentioned_games(" ".join(headers))) and webpage.get("game") not in games:
            reason = "other game code column"
        else:
            # The nearest game-specific section bounds generic subheadings.
            for heading in headings + [" ".join(headers)]:
                games = mentioned_games(heading)
                if games:
                    if webpage.get("game") not in games:
                        reason = "other game section"
                    break
        if reason:
            _L.info(" Skipped table %d [%s]: %s", index, context, reason)
            continue
        # Broad all-platform context is generic evidence, not a dedicated
        # single-platform section; it must not tie with PC/console headings.
        # When no section names a specific platform, a specific code-column
        # header (e.g. "PC SHiFT Code") is dedicated scope too. Section context
        # still wins over a reused header (Pre-Sequel console tables with a PC column).
        if len(code_columns(headers)) > 1:
            # Several code columns (e.g. PC / Xbox / PlayStation side by side) are an
            # unsupported layout: skip the table loudly rather than collapse its codes
            # into one row or guess per-column scope and expiry. No source uses it today.
            _L.warning(" Skipped table %d [%s]: several SHiFT-code columns (unsupported layout)", index, context)
            continue
        platform, header_scoped = table_platform(headings, headers)
        explicit = platform is not None and expanded_platforms(platform) != ("universal",)
        # Compatibility for small heading-free legacy callers only. Production
        # config has no positional mapping, and article context always wins.
        legacy = (webpage.get("platform_ordered_tables", [])
                  if urlsplit(webpage.get("sourceURL")).hostname not in {"mentalmars.com", "www.mentalmars.com"} else [])
        if platform is None and not headings and index < len(legacy):
            platform = legacy[index]
        platform = platform or "universal"
        if platform == "discard":
            _L.info(" Skipped table %d: legacy caller discard", index)
            continue
        rows = []
        for tr in table.find_all("tr"):
            if tr.find_parent("table") is not table:
                continue
            if not tr.find_all("td", recursive=False) or tr is table.find("tr"):
                continue
            # Same ownership rule as IGN/Polygon items: excluded descendants
            # (aside/nav/footer/nested article) contribute no text, reward or strike.
            # Body cells are th+td, the same cell set table_headers() indexes, so a
            # row-header <th> cannot shift columns.
            content = list_item_own_content(tr)
            cells = content.find_all(["th", "td"], recursive=False)
            parsed = {header: (cell.get_text("", strip=False).strip()
                               if "code" in remap_dict_keys({header: None})
                               else cell_text(cell))
                      for header, cell in zip(headers, cells)}
            parsed = cleanse_codes([parsed])[0]
            parsed["expired"] = (parsed["expired"] or content.find(["s", "strike", "del"]) is not None
                                 or section_is_expired(headings))
            rows.append(parsed)
        selected.append({
            "game": webpage.get("game"), "platform": platform,
            "sourceURL": webpage.get("sourceURL"), "archived": scraped_at,
            "raw_table_html": str(table), "codes": rows,
            # A specific column header is authoritative even without headings;
            # heading-free header-neutral tables stay weak (legacy fallback).
            "platform_authoritative": bool(headings) or header_scoped, "platform_explicit": explicit,
        })
        _L.info(" Selected table %d [%s]: platform=%s rows=%d", index, context, platform, len(rows))
    _L.info(" %s: figures=%d tables=%d selected=%d skipped=%d", webpage.get("game"),
            len(root.find_all("figure")), len(tables), len(selected), len(tables) - len(selected))
    return selected


CODE_PATTERN = re.compile(r"^[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}$")


def canonical_code(value):
    value = value.strip().upper() if isinstance(value, str) else ""
    return value if CODE_PATTERN.fullmatch(value) else None


def previous_entries(previous_codes):
    if not isinstance(previous_codes, list) or not previous_codes or not isinstance(previous_codes[0], dict):
        return []
    entries = previous_codes[0].get("codes")
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def getPreviousCodeEntry(new_code, new_game, previous_codes):
    return next((entry for entry in previous_entries(previous_codes)
                 if canonical_code(entry.get("code")) == canonical_code(new_code.get("code"))
                 and entry.get("game") == new_game), None)


def earliest_archive(values):
    """Compare ISO timestamps in UTC, returning the exact first winning raw value.

    Naive timestamps mean UTC. Meaningful unparseable text is a lexical fallback
    only when no timestamp parses; missing/unknown values provide no archive.
    """
    timestamps = []
    legacy = []
    for value in values:
        if isinstance(value, str):
            if value.strip().lower() in ("", "unknown", "???"):
                continue
            legacy.append(value)
        elif not isinstance(value, datetime):
            continue
        try:
            if isinstance(value, datetime):
                parsed = value
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?", value.strip()):
                parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            else:
                continue
            parsed = (parsed.replace(tzinfo=timezone.utc) if parsed.utcoffset() is None
                      else parsed.astimezone(timezone.utc))
        except (ValueError, OverflowError):
            continue
        timestamps.append((parsed, value))
    return min(timestamps, key=lambda item: item[0])[1] if timestamps else min(legacy, key=str, default=None)


def getPreviousCodeArchived(new_code, new_game, previous_codes):
    dates = [entry["archived"] for entry in previous_entries(previous_codes)
             if canonical_code(entry.get("code")) == canonical_code(new_code.get("code"))
             and entry.get("game") == new_game and entry.get("archived")]
    return earliest_archive(dates)


def expanded_platforms(platform):
    """Canonical flat atoms for a legacy scalar alias or bounded internal group."""
    scopes = platform if isinstance(platform, (tuple, list, set, frozenset)) else (platform,)
    atoms = {atom for scope in scopes for atom in (("steam", "epic") if scope == "pc" else (scope,))}
    if "universal" in atoms:
        return ("universal",)
    order = {name: index for index, name in enumerate(("steam", "epic", "xbox", "Playstation"))}
    return tuple(sorted(atoms, key=lambda atom: (order.get(atom, len(order)), str(atom))))


def metadata_applies_to_platform(scope, platform):
    """Universal evidence or overlapping actual platforms, including PC expansion."""
    scopes = expanded_platforms(scope)
    return "universal" in scopes or bool(set(scopes) & set(expanded_platforms(platform)))


def load_platform_repairs():
    """Fail closed on missing, altered or incomplete approved audit provenance."""
    try:
        catalog = Path(PLATFORM_REPAIR_CATALOG)
        info = catalog.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 256 * 1024:
            raise ValueError("catalog must be a small regular file")
        with catalog.open("rb") as handle:
            body = handle.read(256 * 1024 + 1)
        if len(body) > 256 * 1024:
            raise ValueError("catalog exceeds size limit")
        document = json.loads(body)
        digest = hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if digest != PLATFORM_REPAIR_DIGEST:
            raise ValueError("approved provenance/completeness digest mismatch")
        return {(group["game"], group["code"]): group for group in document["repairs"]}
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise RuntimeError("Invalid or missing platform repair catalog; restore the approved catalog before retrying") from error


def current_named_platforms(website_code_tables):
    """Positive named evidence remains relevant even below current tuple preference."""
    confirmed = {}
    for tables in website_code_tables:
        for table in tables:
            scopes = set(expanded_platforms(table.get("platform"))) & {"steam", "epic", "xbox", "Playstation"}
            if scopes:
                for row in table.get("codes", []):
                    if code := canonical_code(row.get("code")):
                        confirmed.setdefault((table.get("game"), code), set()).update(scopes)
    return confirmed


def audited_invalid_history(entry, current_platforms, repairs, confirmed_platforms=None):
    """Only exact approved lineage plus current replacement evidence permits removal."""
    pair = (entry.get("game"), canonical_code(entry.get("code")))
    repair = repairs.get(pair)
    observed = current_platforms.get(pair, set())
    if (repair is None or not set(repair["replacement_platforms"]).issubset(observed)
            or entry.get("platform") in observed
            or entry.get("platform") in (confirmed_platforms or {}).get(pair, set())):
        return False
    return any(all(entry.get(field) == lineage[field] for field in ("platform", "archived", "link"))
               for lineage in repair["invalid_history"])


def authoritative_platforms(website_code_tables):
    """Preferred current tuples, not proof of a complete historical inventory."""
    mappings = {}
    ranks = {}
    for tables in website_code_tables:
        for table in tables:
            if not table.get("platform_authoritative"):
                continue
            rank = 2 if table.get("platform_explicit") else 1
            for row in table.get("codes", []):
                code = canonical_code(row.get("code"))
                if code is None:
                    continue
                pair = (table.get("game"), code)
                if rank > ranks.get(pair, 0):
                    ranks[pair] = rank
                    mappings[pair] = set()
                if rank == ranks[pair]:
                    mappings[pair].update(expanded_platforms(table.get("platform")))
    return mappings


def parse_expiry(value):
    """Only full, unambiguous dates. Date-only expiry is end-of-day UTC."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?", value):
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            return dt + timedelta(days=1) if len(value) == 10 else dt
        if re.fullmatch(r"[A-Za-z]+\.? \d{1,2},? \d{4}", value):
            normalized = re.sub(r"\bSept\b", "Sep", value, flags=re.I).replace(".", "").replace(",", "")
            for fmt in ("%b %d %Y", "%B %d %Y"):
                try:
                    return datetime.strptime(normalized, fmt).replace(tzinfo=timezone.utc) + timedelta(days=1)
                except ValueError:
                    pass
    except (ValueError, OverflowError):
        pass
    return None


# xsmash renders any year >= 2030 as "Permanent / Unknown Expiry" (its permanent codes use
# createDate(2030, 12, 31, ...)); such a year is a placeholder, never a real expiry date.
XSMASH_PERMANENT_YEAR = 2030


def is_permanent_expiry_placeholder(value):
    """True for a machine timestamp (ISO date + time, which only the xsmash parser
    produces) in xsmash's placeholder year or later. Human date text such as a
    source's own "Dec 31, 2030" is not a placeholder."""
    return (isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}.*", value.strip()) is not None
            and (dt := parse_expiry(value)) is not None and dt.year >= XSMASH_PERMANENT_YEAR)


def without_permanent_expiry_placeholders(document):
    """A copy of published history whose xsmash placeholder timestamps read "Unknown",
    so an earlier publication of the placeholder can't outrank this run's evidence."""
    document = deepcopy(document)
    for record in (document[0].get("codes", []) if document else []):
        if isinstance(record, dict) and is_permanent_expiry_placeholder(record.get("expires")):
            record["expires"] = "Unknown"
    return document


_RUN_NOW = None


def run_now():
    """The run's single evaluation instant (set by main), else the current time."""
    return _RUN_NOW or datetime.now(timezone.utc)


def expiry_metadata(*rows, now=None):
    # Positive expiration evidence is monotonic. Conflicting concrete dates use
    # the earliest boundary; presence in an active list never proves redeemability.
    dates = [(dt, index, row.get("expires")) for index, row in enumerate(rows)
             if (dt := parse_expiry(row.get("expires"))) is not None]
    if dates:
        expires = min(dates)[2]
    else:
        values = [row.get("expires") for row in rows if row.get("expires") and canonical_code(row.get("expires")) is None]
        expires = max(values, key=lambda value: 2 if str(value).lower() == "never" else int(useful_text(value)), default="Unknown")
    expired = any(bool(row.get("expired")) for row in rows)
    now = now or run_now()
    expired = expired or any(dt <= now for dt, _, _ in dates)
    return {"expires": expires, "expired": expired}


def useful_text(value):
    return isinstance(value, str) and value.strip().lower() not in ("", "unknown", "???") and canonical_code(value) is None


def merge_metadata(rows):
    """Rows are in source priority order, with previous publication last."""
    merged = expiry_metadata(*rows)
    reward_row = next((r for r in rows if useful_text(r.get("reward"))), rows[0])
    merged["reward"] = reward_row.get("reward") or "Unknown"
    expiry_row = next((r for r in rows if r.get("expires") == merged["expires"] and useful_text(merged["expires"])), None)
    evidence_row = next((r for r in rows if r.get("expired")), None) if merged["expired"] else None
    origin = expiry_row or evidence_row or reward_row
    merged["link"] = origin.get("link") or rows[0].get("link")
    return merged


def require_representable_platform_expiry(rows):
    """Version 2 has no 'universal except Xbox' representation: refuse conflicts."""
    now = run_now()  # one instant for every scope, so a shared boundary never splits them
    grouped = {}
    for row in rows:
        code = canonical_code(row.get("code"))
        if code is not None:
            grouped.setdefault((row.get("game"), code), {}).setdefault(row.get("platform"), []).append(row)
    for pair, scopes in grouped.items():
        if ("universal" in scopes and not expiry_metadata(*scopes["universal"], now=now)["expired"]
                and any(expiry_metadata(*entries, now=now)["expired"]
                        for scope, entries in scopes.items() if scope != "universal")):
            raise RuntimeError("Manual review required for %s/%s: active universal overlaps expired specific history; "
                               "version 2 cannot represent platform exceptions. Reconcile the source evidence/expiry scope before retrying"
                               % pair)


def retained_audit_lineage(prior, platform, repair):
    """Keep an existing archive/link pair where normalization could erase audit proof.

    Version 2 stores one row per scope. Prefer a genuine unaudited sibling when
    duplicates mix audited and protected history; combining their fields could
    manufacture an audited fingerprint and later delete legitimate history.
    """
    if repair is None:
        return None
    fingerprints = [lineage for lineage in repair["invalid_history"] if lineage["platform"] == platform]
    entries = [entry for entry in prior if entry.get("platform") == platform]
    if not fingerprints or not entries:
        return None
    protected = [entry for entry in entries if not any(
        all(entry.get(field) == lineage[field] for field in ("archived", "link"))
        for lineage in fingerprints)]
    choices = protected or entries
    archived = earliest_archive(entry.get("archived") for entry in choices)
    return next((entry for entry in choices if entry.get("archived") is archived), choices[0])


def generateAutoshiftJSON(website_code_tables, previous_codes, include_expired, *, repair_catalog=None):
    """Merge every source's metadata before tuple deduplication; never mutate inputs."""
    repairs = load_platform_repairs() if repair_catalog is None else repair_catalog
    authority = authoritative_platforms(website_code_tables)
    confirmed = current_named_platforms(website_code_tables)
    history = {}
    for entry in previous_entries(previous_codes):
        if code := canonical_code(entry.get("code")):
            history.setdefault((entry.get("game"), code), []).append(entry)
    for pair, entries in history.items():
        for entry in entries:
            if (audited_invalid_history(entry, authority, repairs, confirmed) and expiry_metadata(entry)["expired"]
                    and not any(metadata_applies_to_platform(entry.get("platform"), platform)
                                for platform in authority.get(pair, set()))):
                _L.warning("Manual review required for %s/%s: audited %s lineage archived=%s link=%s "
                           "has an expired mark with nonoverlapping replacement scopes %s; "
                           "the old mark is NOT transferred globally",
                           *pair, entry.get("platform"), entry.get("archived"), entry.get("link"),
                           sorted(authority[pair]))
    known_scopes = {pair: {platform for entry in entries
                           if not audited_invalid_history(entry, authority, repairs, confirmed)
                           for platform in expanded_platforms(entry.get("platform"))}
                    for pair, entries in history.items()}
    # Catalog fact plus current positive replacement evidence establishes the
    # replacement scope: removing an audited lineage must emit its replacement.
    replacements = {pair: set(repairs[pair]["replacement_platforms"]) for pair, entries in history.items()
                    if any(audited_invalid_history(entry, authority, repairs, confirmed) for entry in entries)}
    grouped = {}
    evidence = {}
    projected = set()
    for tables in website_code_tables:
        for table in tables:
            game = table.get("game")
            for raw in table.get("codes", []):
                code = canonical_code(raw.get("code"))
                if code is None:
                    continue
                current = dict(raw, code=code, link=table.get("sourceURL"), archived=table.get("archived"))
                evidence.setdefault((game, code), []).append((table.get("platform"), current))
                pair = (game, code)
                source_scope = expanded_platforms(table.get("platform"))
                targets = source_scope
                if source_scope == ("universal",):
                    known = known_scopes.get(pair, set())
                    preferred = authority.get(pair, {"universal"})
                    targets = known | (preferred - {"universal"}) if known else preferred
                    targets = set(targets) | replacements.get(pair, set())
                    if known and "universal" not in targets and pair not in projected:
                        _L.warning("Platform ambiguity for %s/%s: universal evidence projected onto known scopes %s; "
                                   "manual review and named-platform evidence required before broadening",
                                   game, code, sorted(targets, key=str))
                        projected.add(pair)
                for platform in sorted(targets, key=str) if isinstance(targets, set) else targets:
                    if (source_scope != ("universal",) and pair in authority
                            and platform not in authority[pair] and platform not in known_scopes.get(pair, set())):
                        continue
                    grouped.setdefault((game, code, platform), []).append(current)
    autoshiftcodes = []
    new_pairs = set()
    for (game, code, platform), rows in grouped.items():
        prior = history.get((game, code), [])
        # Mapping authority controls emitted tuples, not applicable metadata.
        # Generic universal rows inform every selected platform; a specific
        # sibling's reward/expiration evidence remains scoped to that sibling.
        applicable = [row for scope, row in evidence[(game, code)]
                      if metadata_applies_to_platform(scope, platform)]
        prior_metadata = [entry for entry in prior
                          if metadata_applies_to_platform(entry.get("platform"), platform)]
        metadata = merge_metadata(applicable + prior_metadata)
        archived = earliest_archive(e["archived"] for e in prior if e.get("archived"))
        if archived is None:
            archived = earliest_archive(candidate.get("archived") for _, candidate in evidence[(game, code)])
        if not prior and (include_expired or not metadata["expired"]):
            new_pairs.add((game, code))
        archived = archived or rows[0].get("archived")
        lineage = retained_audit_lineage(prior, platform, repairs.get((game, code)))
        if lineage is not None:
            archived, metadata["link"] = lineage.get("archived"), lineage.get("link")
        autoshiftcodes.append(dict(code=code, type="shift", game=game, platform=platform,
                                   archived=archived, **metadata))
    emitted = {(entry["game"], entry["code"], entry["platform"]) for entry in autoshiftcodes}
    retained = [entry for pair, entries in history.items() for entry in entries
                if (*pair, entry.get("platform")) not in emitted
                and not audited_invalid_history(entry, authority, repairs, confirmed)]
    require_representable_platform_expiry(autoshiftcodes + retained)
    autoshiftcodes = [entry for entry in autoshiftcodes if include_expired or not entry["expired"]]
    newcodecount = len(new_pairs)

    # Add the metadata section:
    generatedDateAndTime = datetime.now(timezone.utc)
    metadata = {
        "version": "2",
        "description": "GitHub Alternate Source for Shift Codes",
        "attribution": "Data provided by https://mentalmars.com; Borderlands 4 supplements from Polygon, IGN and xsmashx88x",
        "permalink": "https://raw.githubusercontent.com/zarmstrong/autoshift-codes/main/shiftcodes.json",
        "generated": {"human": generatedDateAndTime},
        "newcodecount": newcodecount,
    }

    autoshift = [{"meta": metadata, "codes": autoshiftcodes}]

    return autoshift
    # return json.dumps(autoshiftcodes,indent=2, default=str)


# Append previously published entries that this run did not scrape, so a source
# that is temporarily down or empty can't drop codes from the published file.
# Call this once, after all scrapers have run: carried-forward codes must not be
# in the scrapers' existing_codes_set, or a source couldn't update them.
def alias_evidence(atoms, rows):
    """One evidence row for a group alias (e.g. `pc`) from its storefronts' records.

    The alias stands for every storefront, so it is expired only when all of them
    are, and it carries a concrete date only when every storefront has one (the
    latest, i.e. when the last storefront stops working). Inheriting the earliest
    sibling date or flag would let one storefront's expiry reach the others on a
    later run, because alias history applies to each of its storefronts.
    """
    per = {}
    for atom in sorted(atoms, key=str):
        atom_rows = [row for row in rows if row.get("platform") == atom]
        if not atom_rows:
            return []
        per[atom] = merge_metadata(atom_rows)
    dated = {atom: parse_expiry(m["expires"]) for atom, m in per.items()}
    order = sorted(per, key=lambda atom: (per[atom]["expired"], atom))  # active storefronts first
    if all(dt is not None for dt in dated.values()):
        source = max(per, key=lambda atom: (dated[atom], atom))
        expires = per[source]["expires"]
    else:
        source, expires = order[0], "Unknown"
    reward = next((per[atom]["reward"] for atom in order if useful_text(per[atom]["reward"])), per[order[0]]["reward"])
    return [dict(platform=None, reward=reward, expires=expires, link=per[source].get("link"),
                 expired=all(m["expired"] for m in per.values()))]


def carry_forward_previous_codes(autoshift, previous_codes, include_expired, *, platform_mappings=None,
                                 repair_catalog=None, current_records=None, confirmed_platforms=None):
    repairs = load_platform_repairs() if repair_catalog is None else repair_catalog
    platform_mappings = platform_mappings or {}
    seen = {(entry.get("game"), canonical_code(entry.get("code")), entry.get("platform"))
            for entry in autoshift[0]["codes"]}
    if not include_expired and current_records is not None:
        # A current positive expiry must not be resurrected from an older active
        # sibling in the active-only view. This is per-run evidence, not inventory.
        seen.update((entry.get("game"), canonical_code(entry.get("code")), entry.get("platform"))
                    for entry in current_records if entry.get("expired"))
    # Legacy alias/group history (e.g. "pc") is preserved (Q3), but its storefronts'
    # state (steam+epic: this run's records, else their retained history) applies
    # to it too; otherwise an old active "pc" row would sit beside expired
    # steam/epic and resurrect the code.
    current_atoms = list(autoshift[0]["codes"]) + list(current_records or [])
    groups = {}
    atom_history = {}
    for entry in previous_entries(previous_codes):
        code = canonical_code(entry.get("code"))
        if code is None:
            continue
        pair = (entry.get("game"), code)
        if audited_invalid_history(entry, platform_mappings, repairs, confirmed_platforms):
            continue
        if len(expanded_platforms(entry.get("platform"))) == 1:
            atom_history.setdefault(pair, []).append(entry)
        key = (*pair, entry.get("platform"))
        if key not in seen:
            groups.setdefault(key, []).append(entry)
    carried = 0
    require_representable_platform_expiry(autoshift[0]["codes"] + [entry for entries in groups.values() for entry in entries])
    for (game, code, platform), entries in groups.items():
        atoms = set(expanded_platforms(platform))
        evidence = []
        if len(atoms) > 1:
            # Each storefront's best known state: this run's records, else its own
            # retained history. Without either for some storefront the alias is
            # left to its own history (no partial-coverage spill).
            current = [e for e in current_atoms if e.get("game") == game and canonical_code(e.get("code")) == code]
            rows = []
            for atom in atoms:
                rows += ([e for e in current if e.get("platform") == atom]
                         or [e for e in atom_history.get((game, code), []) if e.get("platform") == atom])
            evidence = alias_evidence(atoms, rows)
        merged = merge_metadata(evidence + entries)  # current evidence first, history last
        if not include_expired and merged["expired"]:
            continue
        entry = dict(entries[0], code=code, **merged)
        archives = [e["archived"] for e in entries if e.get("archived")]
        if archives:
            entry["archived"] = earliest_archive(archives)
        lineage = retained_audit_lineage(entries, platform, repairs.get((game, code)))
        if lineage is not None:
            entry["archived"], entry["link"] = lineage.get("archived"), lineage.get("link")
        autoshift[0]["codes"].append(entry)
        carried += 1
    return carried


def run_migrations_on_shiftfile(shiftfile_path, previous_codes, *, persist=True):
    """Run migrations against the loaded shiftcodes structure.

    Returns the (possibly modified) previous_codes structure and a boolean indicating if a migration was performed.
    With persist=False, prepare migrations in memory; main writes only after all fetches succeed.
    """
    migration_performed = False
    if not previous_codes:
        return previous_codes, migration_performed

    try:
        meta = previous_codes[0].get("meta", {})
    except Exception:
        return previous_codes, migration_performed

    # If no version is set at all, initialise to version 1 and persist that
    if "version" not in meta:
        _L.info("Initial migration: setting shiftcodes file version to 1")
        previous_codes[0].setdefault("meta", {})["version"] = "1"
        try:
            if persist:
                with open(shiftfile_path, "w") as f:
                    json.dump(previous_codes, f, indent=2, default=str)
                _L.info("Wrote initial version=1 to %s", shiftfile_path)
            migration_performed = True
        except Exception as e:
            _L.error("Failed to write initial-version shiftcodes file: %s", e)
        meta = previous_codes[0].get("meta", {})

    version = str(meta.get("version", "1"))
    # Treat "0.1" as equivalent to "1"
    if version == "0.1":
        version = "1"
        previous_codes[0]["meta"]["version"] = "1"
        try:
            if persist:
                with open(shiftfile_path, "w") as f:
                    json.dump(previous_codes, f, indent=2, default=str)
                _L.info("Updated version 0.1 to 1 in %s", shiftfile_path)
            migration_performed = True
        except Exception as e:
            _L.error("Failed to update version from 0.1 to 1: %s", e)

    # if already >= 2 nothing to do
    if version >= "2":
        _L.debug("Shiftcodes file already at version %s, no migrations needed", version)
        return previous_codes, migration_performed

    # Migration: v1 -> v2
    if version == "1":
        _L.info("Running migration: v1 -> v2 on %s", shiftfile_path)
        # Only allow codes that match the 5x5 pattern
        pattern = re.compile(r"^[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}$")
        codes = previous_codes[0].get("codes", [])
        before_count = len(codes)
        filtered = []
        for c in codes:
            code_val = c.get("code")
            if code_val:
                code_val = str(code_val).strip().upper()
            if code_val and pattern.fullmatch(code_val):
                # keep original entry but normalise stored code to upper/stripped
                c["code"] = code_val
                filtered.append(c)
            else:
                _L.debug("Migration: dropping invalid code entry: %s", c)

        removed = before_count - len(filtered)
        previous_codes[0]["codes"] = filtered
        previous_codes[0].setdefault("meta", {})["version"] = "2"

        # Direct callers still persist by default; main defers this until the final write.
        try:
            if persist:
                with open(shiftfile_path, "w") as f:
                    json.dump(previous_codes, f, indent=2, default=str)
            _L.info(
                "Migration prepared: removed %d invalid codes, set version to 2",
                removed,
            )
            migration_performed = True
        except Exception as e:
            _L.error("Failed to write migrated shiftcodes file: %s", e)

    return previous_codes, migration_performed


def setup_argparser():
    import argparse

    parser = argparse.ArgumentParser(formatter_class=argparse.RawTextHelpFormatter)
    # TODO add github repo and key here to publish to...
    parser.add_argument(
        "--schedule",
        type=str,
        const="2",
        nargs="?",
        help="Schedule interval. Append 'm' for minutes (e.g. '30m') otherwise treated as hours (e.g. '2' or '1.5').",
    )
    parser.add_argument(
        "-v", "--verbose", dest="verbose", action="store_true", help="Verbose mode"
    )
    # secret flag to allow official scraper to override the 2-hour minimum
    parser.add_argument(
        "--officialscraper",
        dest="officialscraper",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "-u",
        "--user",
        default=None,
        help=("GitHub Username that hosts the repo to push into"),
    )
    parser.add_argument(
        "-r",
        "--repo",
        default=None,
        help=("GitHub Repository to push the shiftcodes into (i.e. autoshift-codes)"),
    )
    parser.add_argument(
        "-t", "--token", default=None, help=("GitHub Authentication token to use ")
    )
    parser.add_argument(
        "--source-state",
        dest="source_state",
        default=None,
        help=("Per-source fetch history (outage clock) JSON file.\n"
              "Default: source-state.json next to the output file (data/source-state.json)."),
    )
    parser.add_argument(
        "--outage-alert-hours",
        dest="outage_alert_hours",
        type=positive_hours,
        default=DEFAULT_OUTAGE_ALERT_HOURS,
        help=("Fail the run (after publishing the partial update) once a source has been\n"
              "unreachable this many hours since its last successful fetch (default: %(default)s)."),
    )
    return parser


def positive_hours(value):
    import argparse
    try:
        hours = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid hours value: {value!r}") from None
    if not math.isfinite(hours) or hours <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number of hours, got {value!r}")
    return hours


DEFAULT_OUTAGE_ALERT_HOURS = 6.0
SOURCE_STATE_VERSION = 1


def default_source_state_path():
    """Next to the output file, computed at call time (tests redirect the output path)."""
    return Path(SHIFTCODESJSONPATH).with_name("source-state.json")


def escape_annotation_data(text):
    """GitHub Actions workflow-command data escaping."""
    return str(text).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def emit_annotation(level, message):
    """Log, and on GitHub Actions print a ::warning::/::error:: workflow command.

    Workflow commands must start at column 0 on stdout; _L writes coloured,
    timestamped lines to stderr, so they are printed separately.
    """
    (_L.error if level == "error" else _L.warning)("%s", message)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{level}::{escape_annotation_data(message)}", flush=True)


def format_hours(hours):
    """5.99 -> '5h59m' (rounded down, so it never reads as past the threshold early)."""
    minutes = int(hours * 60)
    return f"{minutes // 60}h{minutes % 60:02d}m"


def parse_state_time(value):
    """An ISO timestamp as aware UTC, else None (naive means UTC)."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        # Converting can overflow too (0001-01-01T00:00:00+01:00 parses, then has no UTC year).
        return parsed.replace(tzinfo=timezone.utc) if parsed.utcoffset() is None else parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


class SourceState:
    """Per-source fetch history for the outage clock (not part of shiftcodes.json).

    {"version": 1, "sources": {url: {"last_success": iso, "failing_since": iso}}}.
    Anything missing, unreadable or malformed is "no history" (WARNING), never
    an immediate alert. Only sources fetched in this run are rewritten.
    """

    def __init__(self, path, now):
        self.path = Path(path)
        self.now = now
        self.sources = {}
        self.recorded = False
        try:
            with self.path.open("rb") as handle:
                document = json.load(handle)
        except FileNotFoundError:
            _L.warning("No source state at %s; treating every source as having no fetch history", self.path)
            return
        except (OSError, ValueError) as error:
            _L.warning("Unreadable source state %s (%s); treating every source as having no fetch history",
                       self.path, type(error).__name__)
            return
        if (not isinstance(document, dict) or document.get("version") != SOURCE_STATE_VERSION
                or not isinstance(document.get("sources"), dict)):
            _L.warning("Unsupported source state shape in %s; treating every source as having no fetch history",
                       self.path)
            return
        self.sources = dict(document["sources"])

    def _history(self, key):
        """(last_success, failing_since) for a valid entry, else (None, None)."""
        entry = self.sources.get(key)
        if entry is None:
            return None, None
        fields = {}
        valid = isinstance(entry, dict)
        for field in ("last_success", "failing_since"):
            if valid and field in entry:
                fields[field] = parse_state_time(entry[field])
                # A future time (clock skew) would suppress the alert indefinitely.
                valid = fields[field] is not None and fields[field] <= self.now
        if not valid:
            _L.warning("Invalid source state entry for %s; treating it as having no fetch history",
                       display_source_url(key))
            return None, None
        return fields.get("last_success"), fields.get("failing_since")

    def record_success(self, key):
        self.sources[key] = {"last_success": self.now.isoformat()}
        self.recorded = True

    def record_failure(self, key):
        """Record a failed fetch and return the outage start (last success, else first failure)."""
        last_success, failing_since = self._history(key)
        failing_since = failing_since or self.now
        entry = {"failing_since": failing_since.isoformat()}
        if last_success is not None:
            entry = {"last_success": last_success.isoformat(), **entry}
        self.sources[key] = entry
        self.recorded = True
        return last_success or failing_since

    def save(self):
        """Atomic replace; a failed write is logged and never fails the run by itself."""
        pending = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # mkstemp (not NamedTemporaryFile): a separate writer from the output's.
            descriptor, name = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp")
            pending = Path(name)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"version": SOURCE_STATE_VERSION, "sources": self.sources}, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(pending, self.path)
            pending = None
        except OSError as error:
            _L.error("Could not save source state %s (%s); the outage clock may restart next run",
                     self.path, type(error).__name__)
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)


def frozen_pairs(previous_codes, url):
    """(game, code) pairs with ANY published record whose link is exactly this source URL."""
    return {(entry.get("game"), code) for entry in previous_entries(previous_codes)
            if entry.get("link") == url and (code := canonical_code(entry.get("code")))}


def without_frozen_rows(code_tables, frozen):
    """Copies of the tables without any current row for a frozen (game, code) pair."""
    return [[dict(table, codes=[row for row in table.get("codes", [])
                                if (table.get("game"), canonical_code(row.get("code"))) not in frozen])
             for table in tables] for tables in code_tables]


def merge_candidate_rows(rows):
    """Merge metadata only within game-independent code/scope candidate identity."""
    groups = {}
    for row in rows:
        scope = expanded_platforms(row.get("platform", "universal"))
        groups.setdefault((row["code"], scope), []).append(row)
    merged = []
    for (code, scope), group in groups.items():
        candidate = dict(code=code, **{k: v for k, v in merge_metadata(group).items() if k != "link"})
        if scope != ("universal",):
            candidate["platform"] = group[0]["platform"]
        merged.append(candidate)
    return merged


def list_item_own_content(item, *, tables_parsed_separately=False):
    """Own text/strikes of an accepted item or row, from a copy (never the shared tree).

    Excluded descendants (aside/nav/footer/nested article) never contribute; list
    items also exclude nested items; rows (and items, when the caller parses tables too)
    exclude nested tables. Both are parsed separately in their own context.
    """
    content = deepcopy(item)
    for excluded in content.find_all(["aside", "nav", "footer", "article"]):
        excluded.extract()
    if item.name == "li":
        for nested in content.find_all("li"):
            nested.extract()
    if item.name == "tr" or tables_parsed_separately:
        # A table nested in a row (or, for parsers that also read tables, a list
        # item) is parsed separately as its own table, so its own column rules,
        # e.g. the multi-code-column refusal, apply. Polygon reads only lists, so
        # its items keep a nested table's text.
        for nested in content.find_all("table"):
            nested.extract()
        # A strike that wrapped only the extracted table belongs to that table's
        # rows, not to this row or item: drop strikes left without any text.
        for strike in content.find_all(["s", "del", "strike"]):
            if not strike.get_text(strip=True):
                strike.extract()
    return content


def bl4_code_list_heading(text):
    """Positive code-list labels, not instructions merely mentioning SHiFT codes."""
    text = re.sub(r"\b(?:borderlands\s*4|bl4)\b", "", text, flags=re.I)
    # Fold complete recognized labels (including model separators) before
    # punctuation normalization. Scope is still classified from the raw heading.
    text = re.sub(r"\b(?:" + "|".join(PLATFORM_LABEL_PATTERNS.values()) + r")\b", "pc", text, flags=re.I)
    text = re.sub(r"[,/+&|()]|\band\b", " ", text, flags=re.I)
    text = " ".join(text.split())
    return re.fullmatch(
        r"(?:(?:all|active|inactive|expired|not|never|no longer|yet|upcoming|other|current|new|bonus|cosmetic|cosmetics|"
        r"permanent|shift|pc|20\d{2})\s+)*codes(?:\s+rewards)?"
        r"(?:\s+for\s+pc(?:\s+pc)*)?", text, re.I) is not None


def bl4_code_section_headings(node, root, context):
    """Bound code-list context without importing sidebar or broad-title sections."""
    headings = []
    listed = False
    level = 7
    for heading in node.find_all_previous(re.compile(r"^h[1-6]$")):
        if not article_owns_node(heading, context):
            continue
        current = int(heading.name[1])
        if current >= level:
            continue
        text = heading.get_text(" ", strip=True)
        if current == 1:
            return headings + [text] if listed else None
        if not article_owns_node(heading, root):
            continue
        if current == 2:
            if not bl4_code_list_heading(text):
                return None
            listed = True
        elif not bl4_code_list_heading(text) and not re.fullmatch(
                r"(?:20\d{2}|bonus|cosmetics?)(?:\s+(?:20\d{2}|bonus|cosmetics?))*", text, re.I) and not (
                    heading_platform(text) is not None and bl4_code_list_heading(text + " Codes")):
            return None
        headings.append(text)
        level = current
    return headings if listed else None


def scrape_polygon_bl4_codes(existing_codes_set):
    url = "https://www.polygon.com/borderlands-4-active-shift-codes-redeem/"
    _L.info("Requesting Polygon BL4 codes: %s", url)
    r = fetch_source_page(url)
    try:
        soup = page_soup(r)
        root = None
        # Prefer the publisher's legacy anchor, then any positively worded BL4
        # code-list h2 in the same main article body (anchors change; the owned
        # container and code-list grammar do not open a document-wide scan).
        candidates = (soup.select("main article.w-article #article-body h2#all-borderlands-4-shift-codes")
                      + [h for h in soup.select("main article.w-article #article-body h2")
                         if bl4_code_list_heading(h.get_text(" ", strip=True))
                         and not ((games := mentioned_games(h.get_text(" ", strip=True)))
                                  and "Borderlands 4" not in games)])
        for heading in candidates:
            body = heading.find_parent(id="article-body")
            if article_owns_node(heading, body):
                root = body
                break
        if root is None:
            _L.warning("Polygon BL4: no owned code-list section found in the main article body; "
                       "no Polygon codes or expiration updates this run (layout may have changed)")
        context = root.find_parent("article") if root is not None else None
        code_re = re.compile(r"(?<![A-Za-z0-9-])[A-Za-z0-9]{5}(?:-[A-Za-z0-9]{5}){4}(?![A-Za-z0-9-])")
        codes = []
        for li in root.find_all("li") if root is not None else []:
            if not article_owns_node(li, root):
                continue
            headings = bl4_code_section_headings(li, root, context)
            if headings is None:
                continue
            # No broad retry scan just because an active list was all duplicates.
            platform = section_platform(headings) or "universal"
            if any((games := mentioned_games(h)) and "Borderlands 4" not in games for h in headings):
                continue
            content = list_item_own_content(li)
            text = content.get_text(" ", strip=True)
            if (games := mentioned_games(text)) and "Borderlands 4" not in games:
                continue
            rm = re.search(r"\(([^)]+)\)", text)
            for match in code_re.findall(text):
                code = match.upper()
                if code in existing_codes_set:
                    continue
                candidate = dict(code=code, reward=rm.group(1).strip() if rm else "Unknown",
                                 expires="Unknown", expired=content.find(["s", "del", "strike"]) is not None
                                 or explicitly_expired(text) or section_is_expired(headings))
                if expanded_platforms(platform) != ("universal",):
                    candidate["platform"] = platform
                codes.append(candidate)
        codes = merge_candidate_rows(codes)
        _L.info("Polygon BL4: %d candidate codes relative to other sources (not newly published codes)", len(codes))
        return codes
    except Exception as e:
        _L.error("Polygon BL4: Error scraping codes: %s", e)
        return []


NOT_EXPIRED = (r"\b(?:not(?:\s+yet)?|never|no\s+longer|(?:has|have|had|is|are|was|were)\s+not"
               r"|(?:has|have|had|is|are|was|were)n['\u2019]?t)"
               r"(?:\s+yet)?\s+expired\b")


PROC_ROOT = Path("/proc")
REPLACE_ATTEMPTS = 10


def namespace_overflow_ids():
    """(uid, gid) overflow IDs that may stand for unmapped host owners, else None each.

    Only a partial user-namespace ID map shows unmapped owners as the kernel
    overflow ID. With the full identity map (or no /proc), 65534 is a real
    account such as nobody/nogroup and must be mirrored like any other owner.
    """
    ids = []
    for map_name, overflow_name in (("uid_map", "overflowuid"), ("gid_map", "overflowgid")):
        try:
            ranges = [line.split() for line in (PROC_ROOT / "self" / map_name).read_text().splitlines()
                      if line.strip()]
        except OSError:
            ids.append(None)
            continue
        if ranges == [["0", "0", "4294967295"]]:
            ids.append(None)
            continue
        try:
            ids.append(int((PROC_ROOT / "sys/kernel" / overflow_name).read_text().strip()))
        except (OSError, ValueError):
            ids.append(65534)
    return tuple(ids)


def explicitly_expired(text):
    text = re.sub(NOT_EXPIRED, "", text, flags=re.I)
    return bool(re.search(r"\bexpired\b", text, re.I))


# "Not active until <date>" / "Inactive until ..." announce a start, i.e. pending.
_PENDING_START = r"[\s,:(\-\u2013\u2014]+(?:until|till|before)\b"  # not "from": "Inactive from May 1" ended
NEGATED_ACTIVE = (r"\bno\s+longer\s+active\b(?!\s+yet\b)"  # "...until further notice" is still ended
                  r"|\bnot\s+active\b(?!\s+yet\b)(?!" + _PENDING_START + r")"
                  r"|\binactive\b(?!" + _PENDING_START + r")")


PENDING = (r"\bupcoming\b|\bnot\s+(?:yet\s+active|active\s+yet)\b"
           r"|\b(?:not\s+active|inactive)(?=" + _PENDING_START + r")")


_CHECKS = "\u2713\u2714\u2705"
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
          r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")
# Only an actual date may follow "Expired" (ISO, numeric or month-name forms).
_DATE = (r"(?:\d{4}-\d{1,2}-\d{1,2}(?:[ t]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d{2}:?\d{2})?)?"
         r"|\d{4}/\d{1,2}/\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4}"
         r"|" + _MONTH + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?"
         r"|\d{1,2}(?:st|nd|rd|th)?\s+" + _MONTH + r"(?:,?\s+\d{4})?)")
STATUS_CELL_EXPIRED = re.compile(
    r"(?:(?:yes|y|true|1|x|[" + _CHECKS + r"])"
    r"|expired(?:\s*[:\-\u2013]\s*(?:yes|y|(?:on\s+)?" + _DATE + r"))?(?:\s+(?:on\s+)?" + _DATE + r")?"
    r"|no\s+longer\s+active|inactive)[\s.!" + _CHECKS + r"]*", re.I)


def page_soup(response):
    """Parse a fetched page with the right text encoding.

    Order: a byte-order mark; then UTF-8 when the bytes are strictly valid UTF-8
    (pure ASCII decodes identically either way, and legacy text with bytes >= 0x80
    is practically never valid UTF-8, while servers often mislabel UTF-8 pages as
    ISO-8859-1); then the HTTP Content-Type charset; then the markup's declaration.
    A charset naming UTF-16/32 is honoured before the UTF-8 check. As in browsers
    (WHATWG), latin-1/ASCII labels mean windows-1252. bs4's own sniffing (chardet
    when installed) is the last resort because it can misread UTF-8 punctuation as
    cp1252 ("weren\u2019t" -> "weren\u00e2\u20ac\u2122t") and defeat negative-expiry
    wording, which would make an expiry sticky.
    """
    content = response.content
    # A byte-order mark is definitive (WHATWG); bs4 honours it before anything else.
    if isinstance(content, str) or content.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return BeautifulSoup(content, "html.parser")
    header = (getattr(response, "headers", None) or {}).get("Content-Type", "") or ""
    match = re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", header, re.I)
    labels = [match.group(1)] if match else []
    declared = EncodingDetector.find_declared_encoding(content, is_html=True)
    labels += [declared] if declared else []
    codecs_named = []
    for label in labels:
        try:
            codec = codecs.lookup(label).name
        except LookupError:  # e.g. charset=undefined: try the next one
            continue
        codecs_named.append("cp1252" if codec in ("latin-1", "iso8859-1", "ascii") else codec)
    wide = [codec for codec in codecs_named if codec.startswith(("utf-16", "utf-32"))]
    for codec in wide[:1] + ["utf-8"] + codecs_named:
        try:
            text = content.decode(codec)
        except (LookupError, UnicodeError):
            continue
        return BeautifulSoup(text, "html.parser")
    return BeautifulSoup(content, "html.parser")


def status_cell_expired(value):
    """Explicit expiration-status cell: only positive expiry evidence expires a row.

    A closed whitelist of complete answers is positive: `Yes`/`Y`/`X`/check marks,
    `Expired` (optionally `: Yes`, `on <date>` or a date), `No longer active` and
    `Inactive`. Any other text is not evidence (negative, contracted, inverted,
    pending, validity or placeholder answers such as `No.`, `Hasn't expired`,
    `Expired: No`, `Not active until Jan 5`, `Unknown`), because expiration is sticky
    and must not come from free text. Dates belong to the expiry column.
    """
    text = " ".join(str(value).split())
    return bool(STATUS_CELL_EXPIRED.fullmatch(text))


def section_is_expired(headings):
    """Nearest unambiguous status wins; mixed titles and neutral headings defer.

    Negated activity ("No Longer Active", "Not Active", "Inactive") is expired
    status, never active status; "Not expired" and pending wording ("Upcoming",
    "Not Yet Active") are active status, so expiration never sticks to them.
    """
    for heading in headings:
        expired = explicitly_expired(heading) or bool(re.search(NEGATED_ACTIVE, heading, re.I))
        remainder = re.sub(NEGATED_ACTIVE, "", heading, flags=re.I)
        active = bool(re.search(r"\bactive\b|" + NOT_EXPIRED + "|" + PENDING, remainder, re.I))
        if active != expired:
            return expired
    return False


def scrape_ign_bl4_codes(existing_codes_set):
    """Read IGN reward cells and active/expired section context, including lists."""
    url = "https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes"
    _L.info("Requesting IGN BL4 codes: %s", url)
    r = fetch_source_page(url)
    try:
        soup = page_soup(r)
        root = next((candidate for candidate in soup.select("main .wiki-guide-content .wiki-page .wiki-html")
                     if any(article_owns_node(h, candidate) and bl4_code_list_heading(h.get_text(" ", strip=True))
                            for h in candidate.find_all("h2"))), None)
        context = root.find_parent(class_="wiki-guide-content") if root is not None else None
        code_re = re.compile(r"(?<![A-Za-z0-9-])[A-Za-z0-9]{5}(?:-[A-Za-z0-9]{5}){4}(?![A-Za-z0-9-])")
        codes = []
        seen = set()
        nodes = root.find_all(["tr", "li"]) if root is not None else []
        skipped_tables = set()
        for node in nodes:
            if (not article_owns_node(node, root)
                    or (node.name == "li" and node.find_parent("table"))):
                continue
            content = list_item_own_content(node, tables_parsed_separately=True)  # IGN reads rows too
            text = content.get_text(" ", strip=True)
            if (games := mentioned_games(text)) and "Borderlands 4" not in games:
                continue
            matches = code_re.findall(text)
            if not matches:
                continue
            headings = bl4_code_section_headings(node, root, context)
            if headings is None:
                continue
            if any((games := mentioned_games(h)) and "Borderlands 4" not in games for h in headings):
                continue
            fields = {}
            platform = section_platform(headings) or "universal"
            if node.name == "tr":
                table = node.find_parent("table")
                if len(code_columns(table_headers(table))) > 1:
                    # Same unsupported layout MentalMars skips: several code columns.
                    if id(table) not in skipped_tables:
                        skipped_tables.add(id(table))
                        _L.warning("IGN BL4: Skipped a table with several SHiFT-code columns (unsupported layout)")
                    continue
                # Same rule as MentalMars: a specific code-column header is dedicated
                # scope under neutral/broad sections; a named section still wins.
                platform = table_platform(headings, table_headers(table))[0] or "universal"
                fields = remap_dict_keys(dict(zip(table_headers(table), (
                    cell_text(cell) for cell in content.find_all(["th", "td"], recursive=False)))))
            rm = re.search(r"\(([^)]+)\)", text)
            reward = fields.get("reward") or (rm.group(1).strip() if rm else "Unknown")
            expired = content.find(["s", "del", "strike"]) is not None
            if node.name == "tr":
                # A strike wrapping the whole table (e.g. <li><del><table>) strikes its rows.
                wrapper = node.find_parent("table").find_parent(["s", "del", "strike"])
                expired = expired or (wrapper is not None and article_owns_node(wrapper, root))
            # With an explicit status column, that cell (not free row text that
            # contains it, e.g. "Expired: No") is the row's status-word evidence.
            row_text = text
            if node.name == "tr" and "expired" in fields:
                # Exclude the status cell by position, never by substring.
                headers = table_headers(table)
                row_text = " ".join(
                    cell.get_text(" ", strip=True)
                    for index, cell in enumerate(content.find_all(["th", "td"], recursive=False))
                    if index >= len(headers) or "expired" not in remap_dict_keys({headers[index]: None}))
            expired = expired or explicitly_expired(row_text) or section_is_expired(headings)
            if "expired" in fields:
                # Explicit status column, interpreted as for MentalMars: positive
                # evidence only; "No" never un-expires a strike or expired section.
                expired = expired or cleanse_codes([{"expired": fields["expired"]}])[0]["expired"]
            for match in matches:
                code = match.upper()
                if code in existing_codes_set:
                    continue
                seen.add(code)
                parsed = dict(code=code, reward=reward, expires=fields.get("expires") or "Unknown", expired=expired)
                if expanded_platforms(platform) != ("universal",):
                    parsed["platform"] = platform
                parsed.update(expiry_metadata(parsed))
                codes.append(parsed)
        codes = merge_candidate_rows(codes)
        _L.info("IGN BL4: %d candidate codes relative to other sources (not newly published codes)", len(codes))
        if not nodes:
            _L.warning("IGN BL4: Page had no tables or lists in a supported code-section container; IGN may have served a blocked or empty page (HTTP %s, %d bytes)",
                       getattr(r, "status_code", "unknown"), len(r.content or b""))
        return codes
    except Exception as e:
        _L.error("IGN BL4: Error scraping codes: %s", e)
        return []


def scrape_xsmash_codes(existing_codes_set):
    """
    Parse xsmashx88x Shift-Codes GitHub Pages site for SHiFT codes by extracting the
    GOLD_KEYS_DATA and SKINS_DATA JavaScript arrays. Returns list of dicts:
    {code, reward, expires, expired}.
    """
    url = "https://xsmashx88x.github.io/bl4shiftcodes/"
    _L.info("Requesting xsmashx88x Shift-Codes page: " + url)
    r = fetch_source_page(url)
    try:
        text = r.text

        array_names = ("GOLD_KEYS_DATA", "SKINS_DATA")
        object_re = re.compile(r"\{(.*?)\}", re.DOTALL)
        code_re = re.compile(r"code\s*:\s*['\"](?P<code>[A-Za-z0-9\-]+)['\"]", re.IGNORECASE)
        expires_re = re.compile(r"expires\s*:\s*createDate\((?P<expires>[^)]*)\)", re.IGNORECASE)
        title_re = re.compile(r"title\s*:\s*(?P<title>'[^']*'|\"[^\"]*\")", re.IGNORECASE)

        candidates = []
        parsed_total = 0
        duplicates_existing = 0
        duplicates_inpage = 0

        found_array = False
        for array_name in array_names:
            array_match = re.search(
                rf"{array_name}\s*=\s*\[(.*?)\]\s*;",
                text,
                re.DOTALL | re.IGNORECASE,
            )
            if not array_match:
                _L.debug("xsmash: %s not found in page", array_name)
                continue

            found_array = True
            array_body = array_match.group(1)

            for object_match in object_re.finditer(array_body):
                object_body = object_match.group(1)
                code_match = code_re.search(object_body)
                expires_match = expires_re.search(object_body)
                title_match = title_re.search(object_body)

                parsed_total += 1
                code = code_match.group("code") if code_match else None
                if not code:
                    continue
                code = code.strip().upper()

                if code in existing_codes_set:
                    duplicates_existing += 1
                    continue
                if any(c["code"] == code for c in candidates):
                    duplicates_inpage += 1

                raw_title = title_match.group("title") if title_match else None
                reward = "Unknown"
                if raw_title:
                    raw_title = raw_title.strip()
                    if (raw_title.startswith("'") and raw_title.endswith("'")) or (
                        raw_title.startswith('"') and raw_title.endswith('"')
                    ):
                        raw_title = raw_title[1:-1]
                    try:
                        reward = BeautifulSoup(raw_title, "html.parser").get_text(
                            " ", strip=True
                        )
                        parts = reward.split(":", 1)
                        if len(parts) == 2:
                            after = parts[1].strip()
                            reward = re.split(r"\s[-|]\s", after)[0].strip() or reward
                    except Exception:
                        reward = raw_title

                expires_raw = expires_match.group("expires") if expires_match else None
                expires_str = "Unknown"
                expired_flag = False
                if expires_raw:
                    expires_str = expires_raw.strip()
                    try:
                        args = [n.strip() for n in expires_raw.split(",")]
                        if not 3 <= len(args) <= 7:
                            raise ValueError("incomplete createDate arguments")
                        if not all(re.fullmatch(r"[+-]?\d+", n) for n in args[:6]):
                            raise ValueError("noninteger createDate date")
                        date_parts = [int(n) for n in args[:6]]
                        date_parts += [0] * (6 - len(date_parts))
                        offset = float(args[6]) if len(args) == 7 else 0
                        # Source helper uses one-based months, then subtracts its
                        # seventh argument (hours) from Date.UTC, including rollover.
                        dt = datetime(*date_parts, tzinfo=timezone.utc) - timedelta(hours=offset)
                        if max(date_parts[0], dt.year) >= XSMASH_PERMANENT_YEAR:
                            # The page's own rule: a year of 2030 or later means
                            # "Permanent / Unknown Expiry" (its permanent codes use
                            # createDate(2030, 12, 31, ...)), not a real expiry date.
                            expires_str = "Unknown"
                        else:
                            expires_str = dt.isoformat()
                            expired_flag = run_now() >= dt
                    except (ValueError, OverflowError):
                        pass

                candidates.append(
                    {
                        "code": code,
                        "reward": reward,
                        "expires": expires_str,
                        "expired": expired_flag,
                    }
                )

        if not found_array:
            _L.debug("xsmash: no supported data arrays found in page")
            return []

        candidates = merge_candidate_rows(candidates)
        new_count = len(candidates)
        _L.info(
            "xsmash: %d candidate codes relative to other sources; not newly published codes (parsed %d rows, %d excluded by caller, %d duplicate rows merged)",
            new_count,
            parsed_total,
            duplicates_existing,
            duplicates_inpage,
        )
        return candidates
    except Exception as e:
        _L.error(f"xsmash parser: Error scraping codes: {e}")
        return []


# small helper to interpret schedule strings
def parse_schedule_arg(schedule_str):
    """
    Returns tuple (mode, value) where mode is 'minutes' or 'hours'.
    Accepts:
      - "30m" / "30M" => ('minutes', 30)
      - "2" / "1.5" / "2.0" => ('hours', 2.0)
    Returns None on invalid input.
    """
    if schedule_str is None:
        return None
    s = str(schedule_str).strip()
    if s.lower().endswith("m"):
        num = s[:-1].strip()
        try:
            minutes = int(float(num))
            if minutes <= 0:
                return None
            # enforce minimum 15 minutes
            if minutes < 15:
                _L.warning(
                    "Schedule value too short (%dm). Enforcing minimum of 15m.", minutes
                )
                minutes = 15
            return ("minutes", minutes)
        except Exception:
            return None
    else:
        try:
            hours = float(s)
            if hours <= 0:
                return None
            return ("hours", hours)
        except Exception:
            return None


def semantic_records(document):
    """Order-insensitive record data, preserving raw code spelling and multiplicity."""
    fields = ("code", "type", "game", "platform", "reward", "archived", "expires", "expired", "link")
    records = []
    for entry in previous_entries(document):
        record = {field: entry.get(field) for field in fields}
        records.append(json.dumps(record, sort_keys=True, default=str))
    return sorted(records)


def valid_baseline(document):
    return (isinstance(document, list) and len(document) == 1 and isinstance(document[0], dict)
            and isinstance(document[0].get("meta", {}), dict)
            and isinstance(document[0].get("codes"), list)
            and all(isinstance(entry, dict) for entry in document[0]["codes"]))


def main(args):
    """One run; every expiry decision in it uses the same instant (run_now)."""
    global _RUN_NOW
    _RUN_NOW = datetime.now(timezone.utc)
    try:
        return run_once(args)
    finally:
        _RUN_NOW = None


def run_once(args):

    repairs = load_platform_repairs()  # Validate configuration before source/publication reads.
    publishing = bool(args.user and args.repo and args.token)
    publication = None
    if publishing:
        if Github is None:
            # Raise like every other publication-baseline failure, so the CLI and
            # job runners see a failed run instead of a silent no-op exit 0.
            raise RuntimeError("PyGithub is not installed; cannot load publication baseline. Aborting before scraping.")
        # The actual publication target, not a local preview, supplies history.
        # Freeze its path/SHA before scraping: concurrent writers must conflict,
        # never be overwritten using a freshly fetched SHA for an older candidate.
        try:
            g = Github(args.token)
            repo = g.get_repo(args.user + "/" + args.repo)
            contents = repo.get_contents("shiftcodes.json", ref="main")
            publication = (repo, contents.path, contents.sha)
            if getattr(contents, "encoding", None) == "none":
                # Contents API omits inline data above 1 MB. Retrieve the exact
                # immutable blob, never a moving ref or expiring download URL.
                blob = repo.get_git_blob(publication[2])
                if blob.encoding != "base64":
                    raise ValueError("Unsupported publication blob encoding")
                body = base64.b64decode(blob.content.replace("\n", "").replace("\r", ""), validate=True)
            else:
                body = contents.decoded_content
            previous_codes = json.loads(body)
        except Exception:
            raise RuntimeError("Unable to read remote publication baseline; aborting before scraping") from None
        if not valid_baseline(previous_codes):
            raise ValueError("Invalid remote publication baseline; aborting before scraping")
    else:
        # Only a local no-publish run may bootstrap without published history.
        try:
            with open(SHIFTCODESJSONPATH, "rb") as f:
                previous_codes = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
            previous_codes = None
        if not valid_baseline(previous_codes):
            _L.warning("Missing or invalid local baseline; bootstrapping without published history (no publication)")
            previous_codes = [{"meta": {"version": "2"}, "codes": []}]
    code_tables = []
    # Prepare migrations without consuming their publication flag on an aborted fetch.
    previous_codes, migration_performed = run_migrations_on_shiftfile(
        SHIFTCODESJSONPATH, previous_codes, persist=False
    )

    # Fail forward (issue #32): an unrecovered fetch (SourceFetchError) skips only
    # that source. Parser, layout, catalog and publication errors stay fatal.
    alert_hours = getattr(args, "outage_alert_hours", None)
    alert_hours = DEFAULT_OUTAGE_ALERT_HOURS if alert_hours is None else float(alert_hours)
    if not math.isfinite(alert_hours) or alert_hours <= 0:
        raise ValueError("outage_alert_hours must be a positive number of hours")
    now = run_now()
    state = SourceState(getattr(args, "source_state", None) or default_source_state_path(), now)
    skipped = []  # (configured source URL, outage start)
    fetched = 0

    def skip(url):
        _L.warning("Skipping source %s for this run: unrecovered fetch failure; its published codes stay unchanged",
                   display_source_url(url))
        skipped.append((url, state.record_failure(display_source_url(url))))

    # Secondary sources are independent containers with their own provenance.
    # Fetch all metadata: using a discovery-only dedup set here would discard
    # stronger expiry/reward evidence for codes already found by another source.
    secondary_sources = [
        (scrape_polygon_bl4_codes, "Polygon", "https://www.polygon.com/borderlands-4-active-shift-codes-redeem/"),
        (scrape_ign_bl4_codes, "IGN", "https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes"),
        (scrape_xsmash_codes, "xsmash", "https://xsmashx88x.github.io/bl4shiftcodes/"),
    ]
    try:
        # Scrape the source webpage into a normalised Dictionary
        for webpage in webpages:
            try:
                tables = scrape_codes(webpage)
            except SourceFetchError:
                skip(webpage.get("sourceURL"))
                continue
            state.record_success(display_source_url(webpage.get("sourceURL")))
            fetched += 1
            code_tables.append(tables)

        known_bl4 = {canonical_code(row.get("code")) for tables in code_tables for table in tables
                     if table.get("game") == "Borderlands 4" for row in table.get("codes", [])}
        for parse, name, url in secondary_sources:
            try:
                rows = parse(set())
            except SourceFetchError:
                skip(url)
                continue
            state.record_success(display_source_url(url))
            fetched += 1
            observed = {code for row in rows if (code := canonical_code(row.get("code")))}
            _L.info("%s BL4: %d candidates relative to other sources, %d matching codes retained for metadata merge; not newly published counts",
                    name, len(observed - known_bl4), len(observed & known_bl4))
            known_bl4.update(observed)
            scoped_rows = {}
            for row in rows:
                scoped_rows.setdefault(row.get("platform", "universal"), []).append(row)
            code_tables.append([dict(game="Borderlands 4", platform=scope, sourceURL=url,
                                     archived=datetime.now(timezone.utc), codes=candidates,
                                     platform_authoritative=True,
                                     platform_explicit=expanded_platforms(scope) != ("universal",))
                                for scope, candidates in scoped_rows.items()])
    finally:
        # Outcomes recorded before a fatal parser/layout error are still kept.
        if state.recorded:
            state.save()

    if skipped and not fetched:
        message = (f"All {len(skipped)} sources were unreachable this run; nothing generated, "
                   "published or written (published data unchanged)")
        emit_annotation("error", message)
        raise SourceOutageError(message)

    tripped = []
    if skipped:
        frozen = set()
        for url, started in skipped:
            pairs = frozen_pairs(previous_codes, url)
            frozen |= pairs
            # Every code this source ever supplied keeps its published records unchanged
            # (no partial rescoping or repair from the remaining sources); it updates
            # again on the next run that fetches this source.
            _L.info("Froze %d published game/code pairs linked to skipped source %s",
                    len(pairs), display_source_url(url))
            hours = max((now - started).total_seconds(), 0) / 3600
            if hours >= alert_hours:
                tripped.append((url, hours))
            else:
                emit_annotation("warning", (
                    f"Source {display_source_url(url)} was unreachable and skipped this run; its published codes "
                    f"were kept unchanged (unreachable for {format_hours(hours)}, alert at {alert_hours:g}h)"))
        code_tables = without_frozen_rows(code_tables, frozen)
    # History for merging; previous_codes stays as published, so a cleaned-up
    # placeholder still counts as a semantic change to publish.
    history = without_permanent_expiry_placeholders(previous_codes)
    codes_inc_expired = generateAutoshiftJSON(code_tables, history, True, repair_catalog=repairs)
    codes_excl_expired = generateAutoshiftJSON(code_tables, history, False, repair_catalog=repairs)
    # This run's generated records only: carried-forward history is not current evidence.
    generated_records = list(codes_inc_expired[0]["codes"])

    # Keep previously published codes that no source returned this run
    confirmed = current_named_platforms(code_tables)
    carried_count = carry_forward_previous_codes(
        codes_inc_expired, history, True, platform_mappings=authoritative_platforms(code_tables),
        repair_catalog=repairs, confirmed_platforms=confirmed
    )
    carry_forward_previous_codes(codes_excl_expired, history, False,
                                 platform_mappings=authoritative_platforms(code_tables), repair_catalog=repairs,
                                 current_records=generated_records, confirmed_platforms=confirmed)
    if carried_count:
        _L.info(
            "Carried forward %d previously published codes not seen this run",
            carried_count,
        )

    _L.info("Scraping Complete. Now writing out shiftcodes.json file")

    _L.info(
        "Found "
        + str(codes_inc_expired[0].get("meta").get("newcodecount"))
        + " new codes."
    )

    # Serialize before opening any output; failed publication leaves the previous
    # baseline intact so a later run can retry the same semantic correction.
    serialized = json.dumps(codes_inc_expired, indent=2, default=str)

    # Commit the new file to GitHub publically if the args are set:
    if publication is not None:
        repo, publication_path, publication_sha = publication
        # Corrections matter even when no game/code pair is newly discovered.
        if semantic_records(codes_inc_expired) != semantic_records(previous_codes) or migration_performed:
            file_to_commit = serialized.encode("utf-8")

            # Push once against the authoritative baseline's frozen SHA.
            _L.info("Push and Commit")
            commit_msg = (
                "added new codes"
                if codes_inc_expired[0].get("meta").get("newcodecount") > 0
                else "migrated shiftcodes file" if migration_performed else "corrected shiftcodes metadata"
            )
            commit_return = repo.update_file(
                publication_path,
                commit_msg,
                file_to_commit,
                publication_sha,
                branch="main",
            )  # Add, commit and push branch
            _L.info("GitHub result: " + str(commit_return))
        else:
            _L.info(
                "Not committing to GitHub: no meaningful record changes or migration."
            )

    target = Path(SHIFTCODESJSONPATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        try:
            current = target.stat()
        except FileNotFoundError:
            current = None
        output_mode = stat.S_IMODE(current.st_mode) if current is not None else 0o644
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         prefix=f".{target.name}.", suffix=".tmp", delete=False) as handle:
            pending = Path(handle.name)
            handle.write(serialized)
            handle.flush()
            # Mode and ownership go through the open descriptor, never the path:
            # whoever owns the directory could swap a closed temp path for a
            # symlink, and a root writer would then chmod/chown its target.
            fchmod = getattr(os, "fchmod", None)
            if fchmod is not None:
                fchmod(handle.fileno(), output_mode)
            else:  # Windows: no fchmod/fchown; the mode is applied by path.
                pending.chmod(output_mode)
            # Keep existing readers' access: mirror the replaced file's owner/group
            # when permitted (e.g. a root container writing a host-owned file). If
            # only the group can be kept (non-root member of that group), keep it.
            # Never abort the write over ownership; ACLs are not mirrored.
            fchown = getattr(os, "fchown", None)
            if current is not None and fchown is not None:
                # In a user namespace with a partial ID map, an unmapped host owner
                # shows up as the kernel overflow ID; mirroring it would hand the
                # file to "nobody". Outside such a namespace 65534 is a real owner.
                overflow_uid, overflow_gid = namespace_overflow_ids()
                uid = -1 if current.st_uid == overflow_uid else current.st_uid
                gid = -1 if current.st_gid == overflow_gid else current.st_gid
                problems = (["user-namespace overflow owner/group (possibly unmapped) not mirrored"]
                            if -1 in (uid, gid) else [])
                if (uid, gid) != (-1, -1):
                    try:
                        fchown(handle.fileno(), uid, gid)
                    except OSError:
                        if uid != -1 and gid != -1:
                            try:
                                fchown(handle.fileno(), -1, gid)
                                problems.append("group kept; owner falls back to this process")
                            except OSError:
                                problems.append("owner and group fall back to this process")
                        else:
                            problems.append("falls back to this process")
                if problems:
                    _L.warning("Could not fully preserve ownership %s:%s of %s: %s",
                               current.st_uid, current.st_gid, target, "; ".join(problems))
        # Closed before replacement; concurrent local invocations use separate
        # files. Readers see complete JSON, with last replacement winning.
        for attempt in range(1, REPLACE_ATTEMPTS + 1):
            try:
                pending.replace(target)
                break
            except OSError as error:
                if error.errno == errno.EBUSY:
                    raise OSError(errno.EBUSY,
                                  "Atomic output replacement failed with EBUSY; if the JSON file is a bind mount, "
                                  "mount parent data directory rather than JSON file. File-level mount points "
                                  "cannot be atomically replaced.", str(target)) from error
                # Windows: a reader holding the destination without delete sharing
                # (sharing violation 32 / access denied 5) is transient; retry briefly.
                if getattr(error, "winerror", None) not in (5, 32) or attempt == REPLACE_ATTEMPTS:
                    raise
                _L.warning("Output %s is open in another process (attempt %d/%d); retrying replacement",
                           target, attempt, REPLACE_ATTEMPTS)
                time.sleep(0.2 * attempt)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)

    # The partial update is published and written; now make the outage visible.
    if tripped:
        for url, hours in tripped:
            emit_annotation("error", (
                f"Source {display_source_url(url)} has been unreachable for {format_hours(hours)} since its last "
                f"successful fetch (alert at {alert_hours:g}h); published the other sources' updates "
                "with its codes unchanged"))
        raise SourceOutageError("%d source(s) unreachable past --outage-alert-hours (%gh): %s" % (
            len(tripped), alert_hours, ", ".join(display_source_url(url) for url, _ in tripped)))


if __name__ == "__main__":
    import os

    # build argument parser
    parser = setup_argparser()
    args = parser.parse_args()

    # Setup the logger
    _L.setLevel(INFO)
    if args.verbose:
        _L.setLevel(DEBUG)
        _L.debug("Debug mode on")

    # execute the main function at least once (and only once if scheduler is not set)
    main(args)

    # scheduling: accept minutes when user supplies e.g. "30m", otherwise treat as hours
    sched = parse_schedule_arg(args.schedule)
    if sched:
        mode, val = sched
        from apscheduler.schedulers.blocking import BlockingScheduler

        scheduler = BlockingScheduler()
        if mode == "hours":
            hours = float(val)
            if hours < 2:
                if getattr(args, "officialscraper", False):
                    _L.info(
                        "Official scraper override enabled; scheduling every %.2f hours",
                        hours,
                    )
                else:
                    _L.warning(
                        f"Running this tool every {hours} hours would result in too many requests.\n"
                        "Scheduling changed to run every 2 hours!"
                    )
                    hours = 2.0
            # robust: convert total hours to total minutes (rounded) then split
            total_minutes = int(round(hours * 60))
            h, m = divmod(total_minutes, 60)
            _L.info(f"Scheduling to run every {h:02}:{m:02} hours")
            scheduler.add_job(main, "interval", args=(args,), hours=hours)
        else:  # minutes
            minutes = int(val)
            hh = minutes // 60
            mm = minutes % 60
            _L.info(f"Scheduling to run every {hh:02}:{mm:02} (hh:mm)")
            scheduler.add_job(main, "interval", args=(args,), minutes=minutes)

        print(f"Press Ctrl+{'Break' if os.name == 'nt' else 'C'} to exit")
        try:
            scheduler.start()
        except (KeyboardInterrupt, SystemExit):
            pass
    else:
        # invalid or no schedule specified -> no scheduler started
        if args.schedule:
            _L.error("Invalid schedule argument provided: %s", args.schedule)

    _L.info("Goodbye.")
