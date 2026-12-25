"""Offline regressions from the December 2026 source audit (minimal excerpts)."""
import copy
import errno
import itertools
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import autoshift_scraper as scraper

A = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE"
B = "FFFFF-GGGGG-HHHHH-IIIII-JJJJJ"
C = "KKKKK-LLLLL-MMMMM-NNNNN-OOOOO"


def response(monkeypatch, html, *, source=None, primary=False):
    if source is not None:
        html = supplement_fragment(source, html)
    if primary:
        # Owner Q4: explicit fixture context, never a production parser fallback.
        html = mentalmars_document(html)
    monkeypatch.setattr(scraper, "fetch_source_page", lambda url: SimpleNamespace(
        content=html.encode(), text=html, status_code=200))


def mentalmars_document(owned_html, *, url=None, before="", after="", post_id="9001"):
    """Owner Q4: explicit synthetic publisher metadata for owned inline excerpts."""
    if "<article>" not in owned_html:
        owned_html = "<article>" + owned_html + "</article>"
    owned_html = owned_html.replace("<article>", f"<article class='post-{post_id}' itemtype='http://schema.org/Article'>", 1)
    return (f"<html><head><link rel='canonical' href='{url or scraper.webpages[0]['sourceURL']}'></head>"
            f"<body class='postid-{post_id}'><div id='gp-content'>" + before + owned_html + after + "</div></body></html>")


@pytest.mark.parametrize("page", scraper.webpages, ids=lambda page: page["game"])
def test_mentalmars_publisher_identity_beats_preceding_related_article(monkeypatch, page):
    data = lambda code: f"<table><tr><th>SHiFT Code</th></tr><tr><td>{code}</td></tr></table>"
    owned = f"<article><h1>{page['game']} SHiFT Codes</h1>" + data(A) + "</article>"
    related = "<article class='related-card' itemtype='http://schema.org/Article'><h2>Expired Borderlands 99 PC Codes</h2>" + data(B) + "</article>"
    response(monkeypatch, mentalmars_document(owned, url=page["sourceURL"], before=related))
    observed = scraper.scrape_codes(page)
    assert [(source["platform"], entry["code"], entry["expired"]) for source in observed for entry in source["codes"]] == [("universal", A, False)]


@pytest.mark.parametrize("damage", ["missing-body", "missing-main", "missing-identity", "duplicate-body-identity",
                                   "duplicate-article-identity", "canonical-mismatch", "missing-canonical",
                                   "duplicate-canonical", "wrong-main-parent", "unknown-article-type"])
def test_unsupported_production_mentalmars_identity_is_fatal_not_empty_success(monkeypatch, damage):
    owned = f"<article><h1>Borderlands 4 SHiFT Codes</h1><table><tr><th>SHiFT Code</th></tr><tr><td>{A}</td></tr></table></article>"
    html = mentalmars_document(owned)
    if damage == "missing-body":
        html = html.replace("<body class='postid-9001'>", "").replace("</body>", "")
    elif damage == "missing-main":
        html = html.replace("id='gp-content'", "id='unknown-main'")
    elif damage == "missing-identity":
        html = html.replace("postid-9001", "single-post")
    elif damage == "duplicate-body-identity":
        html = html.replace("postid-9001", "postid-9001 postid-9002")
    elif damage == "duplicate-article-identity":
        html = html.replace("</div>", "<article class='post-9001'></article></div>")
    elif damage == "canonical-mismatch":
        html = html.replace(scraper.webpages[0]["sourceURL"], scraper.webpages[1]["sourceURL"])
    elif damage == "missing-canonical":
        html = html.replace("rel='canonical'", "rel='unrelated'")
    elif damage == "duplicate-canonical":
        html = html.replace("</head>", f"<link rel='canonical' href='{scraper.webpages[0]['sourceURL']}'></head>")
    elif damage == "wrong-main-parent":
        html = html.replace("<article class='post-9001'", "<section><article class='post-9001'").replace("</article>", "</article></section>")
    else:
        html = html.replace("http://schema.org/Article", "http://schema.org/Unknown")
    response(monkeypatch, html)
    with pytest.raises(RuntimeError, match="Unsupported MentalMars article layout"):
        scraper.scrape_codes(scraper.webpages[0])


@pytest.mark.parametrize("publishing", [False, True])
def test_strict_mentalmars_identity_failure_precedes_generation_and_all_writes(monkeypatch, tmp_path, publishing):
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "shiftcodes.json"
    baseline = previous(dict(row(), type="shift", game="Borderlands 4", platform="universal", archived="2018-01-01", link="history"))
    output.write_text(json.dumps(baseline))
    original = output.read_bytes()
    monkeypatch.setattr(scraper, "SHIFTCODESJSONPATH", str(output))
    fetch = Mock(return_value=SimpleNamespace(content=b"<article><h1>Unsupported publisher layout</h1></article>"))
    monkeypatch.setattr(scraper, "fetch_source_page", fetch)
    monkeypatch.setattr(scraper.requests, "get", Mock(side_effect=AssertionError("network forbidden")))
    secondary = []
    for name in ["scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"]:
        parse = Mock(return_value=[])
        secondary.append(parse)
        monkeypatch.setattr(scraper, name, parse)
    generate = Mock(wraps=scraper.generateAutoshiftJSON)
    monkeypatch.setattr(scraper, "generateAutoshiftJSON", generate)
    _, remote = fake_publisher(monkeypatch, baseline)
    args = SimpleNamespace(user="unused", repo="unused", token="unused") if publishing else SimpleNamespace(user=None, repo=None, token=None)
    with pytest.raises(RuntimeError, match="Unsupported MentalMars article layout"):
        scraper.main(args)
    assert fetch.call_count == 1
    generate.assert_not_called()
    for parse in secondary:
        parse.assert_not_called()
    remote.update_file.assert_not_called()
    assert output.read_bytes() == original


def table(codes, platform="universal", game="Borderlands 4", **extra):
    return dict(game=game, platform=platform, codes=codes,
                sourceURL="https://example.invalid/primary", archived="2025-01-01T00:00:00+00:00", **extra)


def row(code=A, **extra):
    return dict(code=code, reward="1 Key", expires="Unknown", expired=False, **extra)


def previous(*codes):
    return [{"meta": {"version": "2"}, "codes": list(codes)}]


@pytest.mark.parametrize("filename,game,platforms", [('borderlands-4-layout.html', 'Borderlands 4', ['universal', 'universal', 'universal']), ('borderlands-game-of-the-year-edition-layout.html', 'Borderlands: Game of the Year Edition', ['universal', 'universal', 'universal', 'universal']), ('borderlands-2-layout.html', 'Borderlands 2', ['universal', 'universal', 'universal', 'universal', 'pc', 'xbox', 'Playstation', 'universal']), ('borderlands-3-layout.html', 'Borderlands 3', ['universal', 'universal', 'universal', 'universal', 'universal', 'universal', 'universal']), ('borderlands-the-pre-sequel-layout.html', 'Borderlands The Pre-Sequel', ['universal', 'universal', 'universal', 'universal', 'pc', 'Playstation', 'xbox']), ('tiny-tina-s-wonderlands-layout.html', "Tiny Tina's Wonderlands", ['universal', 'universal', 'universal', 'universal'])])
def test_cached_article_layout_coverage(monkeypatch, filename, game, platforms, caplog):
    html = (Path(__file__).parent / "fixtures" / filename).read_text()
    response(monkeypatch, html)
    config = next(p for p in scraper.webpages if p["game"] == game)
    tables = scraper.scrape_codes(config)
    assert [t["platform"] for t in tables] == platforms
    assert all(t["codes"] for t in tables)
    assert "figures=" in caplog.text and "tables=" in caplog.text
    assert "selected=" in caplog.text and "skipped=" in caplog.text


@pytest.mark.parametrize("title", [
    "Borderlands 2 SHiFT Codes for PC, Xbox, and PlayStation",
    "Borderlands 2 SHiFT Codes for All Platforms",
    "Borderlands 2 Universal SHiFT Codes"])
@pytest.mark.parametrize("reverse", [False, True])
def test_single_platform_section_outranks_broad_all_platform_article_title(monkeypatch, title, reverse):
    generic = f"""<h2>Permanent Codes</h2><table>
    <tr><th>SHiFT Code</th><th>Reward</th></tr>
    <tr><td>{A}</td><td>Key</td></tr><tr><td>{B}</td><td>Skin</td></tr></table>"""
    pc = f"""<h2>PC SHiFT Codes</h2><table>
    <tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>Key</td></tr></table>"""
    response(monkeypatch, f"<article><h1>{title}</h1>" + (pc + generic if reverse else generic + pc) + "</article>")
    tables = scraper.scrape_codes(dict(game="Borderlands 2", sourceURL="https://example.invalid/primary"))
    result = scraper.generateAutoshiftJSON([tables], previous(), True)[0]["codes"]
    assert {entry["platform"] for entry in result if entry["code"] == A} == {"steam", "epic"}
    assert {entry["platform"] for entry in result if entry["code"] == B} == {"universal"}
    assert {(source["platform"], source["platform_explicit"]) for source in tables} == {
        ("universal", False), ("pc", True)}


@pytest.mark.parametrize("region", ["aside", "nav", "footer", "article"])
@pytest.mark.parametrize("heading", ["Borderlands 3 SHiFT Codes", "Expired SHiFT Codes", "PC SHiFT Codes"])
@pytest.mark.parametrize("level", ["h1", "h2"])
def test_mentalmars_excluded_region_headings_do_not_classify_owned_tables(monkeypatch, region, heading, level):
    data = f"<table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>Key</td></tr></table>"
    def observed(extra):
        response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1>" + extra + data + "</article>", primary=True)
        return [(source["platform"], entry["code"], entry["expired"])
                for source in scraper.scrape_codes(scraper.webpages[0]) for entry in source["codes"]]
    control = observed("")
    assert control == [("universal", A, False)]
    assert observed(f"<{region}><{level}>{heading}</{level}></{region}>") == control


@pytest.mark.parametrize("region", ["aside", "nav", "footer", "article"])
def test_mentalmars_tables_in_excluded_regions_or_nested_articles_are_not_primary_sources(monkeypatch, region):
    def data(code):
        return f"<table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{code}</td><td>Key</td></tr></table>"
    response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1>"
             + f"<{region}>" + data(B) + f"</{region}>" + data(A) + "</article>", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert [(source["platform"], entry["code"]) for source in tables for entry in source["codes"]] == [("universal", A)]


def test_mentalmars_owned_peer_headings_and_outside_root_boundaries_remain_separate(monkeypatch):
    def data(code):
        return f"<table><tr><th>SHiFT Code</th></tr><tr><td>{code}</td></tr></table>"
    response(monkeypatch, "<aside><h1>Expired Borderlands 3 PC SHiFT Codes</h1></aside>"
             "<article><h1>Borderlands 4 SHiFT Codes</h1><h2>Expired Codes</h2>" + data(A)
             + "<h2>Active Codes</h2>" + data(C) + "</article>"
             "<article><h2>Expired Borderlands 3 PC SHiFT Codes</h2>" + data(B) + "</article>", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert [(source["platform"], entry["code"], entry["expired"]) for source in tables for entry in source["codes"]] == [
        ("universal", A, True), ("universal", C, False)]


def test_production_identity_never_enables_legacy_positional_platform_inference(monkeypatch):
    html = f"<article><table><tr><th>SHiFT Code</th></tr><tr><td>{A}</td></tr></table></article>"
    response(monkeypatch, mentalmars_document(html))
    page = dict(scraper.webpages[0], platform_ordered_tables=["xbox"])
    tables = scraper.scrape_codes(page)
    assert [(source["platform"], source["platform_authoritative"]) for source in tables] == [("universal", False)]


def test_mentalmars_heading_free_legacy_platform_fallback_is_preserved(monkeypatch):
    response(monkeypatch, f"<table><tr><th>SHiFT Code</th></tr><tr><td>{A}</td></tr></table>")
    tables = scraper.scrape_codes(dict(game="Borderlands 4", sourceURL="https://example.invalid",
                                      platform_ordered_tables=["xbox"]))
    assert [(source["platform"], source["platform_authoritative"]) for source in tables] == [("xbox", False)]


def test_section_platform_overrides_reused_header_without_positional_config(monkeypatch):
    html = f"""<article><h2>BLTPS PlayStation SHiFT Codes</h2>
    <table><tr><th>Reward</th><th>PC SHiFT Code</th></tr><tr><td>5 Keys</td><td>{A}</td></tr></table>
    <h2>Borderlands 3 SHiFT Codes</h2><table><tr><th>Reward</th><th>SHiFT Code</th></tr>
    <tr><td>Other game</td><td>{B}</td></tr></table></article>"""
    response(monkeypatch, html)
    tables = scraper.scrape_codes(dict(game="Borderlands The Pre-Sequel", sourceURL="https://example.invalid"))
    assert [(t["platform"], t["codes"][0]["code"]) for t in tables] == [("Playstation", A)]


@pytest.mark.parametrize("baseline", [None, [], [{}], [{"codes": None}], {}, [None]])
def test_generator_tolerates_empty_or_malformed_baseline(baseline):
    result = scraper.generateAutoshiftJSON([[table([row()])]], baseline, True)
    assert result[0]["codes"][0]["code"] == A


def test_generator_stores_canonical_code_and_deduplicates_game_platform():
    tables = [[table([row("  " + A.lower() + "  "), row(A), row("invalid")], "pc"),
               table([row(A)], game="Borderlands 2")]]
    original = copy.deepcopy(tables)
    result = scraper.generateAutoshiftJSON(tables, previous(), True)
    assert [(c["game"], c["code"], c["platform"]) for c in result[0]["codes"]] == [
        ("Borderlands 4", A, "steam"), ("Borderlands 4", A, "epic"), ("Borderlands 2", A, "universal")]
    assert result[0]["meta"]["newcodecount"] == 2
    assert tables == original


def isolated_main(monkeypatch, tmp_path, baseline, primary, supplements=None):
    (tmp_path / "data").mkdir(exist_ok=True)
    output = tmp_path / "data" / "shiftcodes.json"
    output.write_text(json.dumps(baseline))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scraper, "DIRNAME", str(tmp_path))
    monkeypatch.setattr(scraper, "scrape_codes", lambda page: primary if page["game"] == "Borderlands 4" else [])
    for name in ["scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"]:
        monkeypatch.setattr(scraper, name, (supplements or {}).get(name, lambda existing: []))
    monkeypatch.setattr(scraper.requests, "get", Mock(side_effect=AssertionError("network forbidden")))
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    return json.loads(output.read_text())


def fake_publisher(monkeypatch, baseline, sha="inert"):
    """Offline ContentFile contract: decoded bytes, repository path and blob SHA."""
    github = Mock()
    remote = github.return_value.get_repo.return_value
    remote.get_contents.return_value = SimpleNamespace(
        decoded_content=json.dumps(baseline).encode("utf-8"), path="shiftcodes.json", sha=sha)
    monkeypatch.setattr(scraper, "Github", github)
    return github, remote


def large_remote_content_file():
    """Real SDK object for Contents API's >1 MB inline-content response."""
    from github.ContentFile import ContentFile
    return ContentFile(SimpleNamespace(is_not_lazy=False), {}, {
        "encoding": "none", "content": "", "sha": "frozen-large-blob", "path": "shiftcodes.json"
    }, completed=True)


def test_large_remote_baseline_uses_frozen_git_blob_before_sources(monkeypatch, tmp_path):
    import base64
    baseline = isolated_main(monkeypatch, tmp_path, previous(), [table([row()])])
    output = tmp_path / "data/shiftcodes.json"
    github, remote = fake_publisher(monkeypatch, baseline)
    contents = large_remote_content_file()
    with pytest.raises(AssertionError):
        _ = contents.decoded_content
    remote.get_contents.return_value = contents
    remote.get_git_blob.return_value = SimpleNamespace(
        encoding="base64", content=base64.encodebytes(json.dumps(baseline).encode()).decode())
    events = []
    remote.get_git_blob.side_effect = lambda sha: events.append(("blob", sha)) or remote.get_git_blob.return_value
    def scrape(page):
        assert events == [("blob", "frozen-large-blob")]
        return [table([dict(row(), reward="Corrected Skin")])] if page["game"] == "Borderlands 4" else []
    monkeypatch.setattr(scraper, "scrape_codes", scrape)
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    remote.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    remote.get_git_blob.assert_called_once_with("frozen-large-blob")
    remote.update_file.assert_called_once()
    assert remote.update_file.call_args.args[0] == "shiftcodes.json"
    assert remote.update_file.call_args.args[3] == "frozen-large-blob"
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Corrected Skin"


@pytest.mark.parametrize("failure", ["read-error", "wrong-encoding", "bad-base64", "bad-json", "bad-baseline"])
def test_large_remote_blob_failures_abort_before_sources_or_writes(monkeypatch, tmp_path, failure):
    import base64
    baseline = isolated_main(monkeypatch, tmp_path, previous(), [table([row()])])
    output = tmp_path / "data/shiftcodes.json"
    original = output.read_bytes()
    _, remote = fake_publisher(monkeypatch, baseline)
    remote.get_contents.return_value = large_remote_content_file()
    payload = {"bad-json": b"not json", "bad-baseline": b"[]"}.get(failure, json.dumps(baseline).encode())
    remote.get_git_blob.return_value = SimpleNamespace(
        encoding="none" if failure == "wrong-encoding" else "base64",
        content="not!base64" if failure == "bad-base64" else base64.encodebytes(payload).decode())
    if failure == "read-error":
        remote.get_git_blob.side_effect = RuntimeError("offline blob read failure")
    fetches = []
    for name in ["scrape_codes", "scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"]:
        fetch = Mock(return_value=[])
        fetches.append(fetch)
        monkeypatch.setattr(scraper, name, fetch)
    with pytest.raises((RuntimeError, ValueError), match="baseline"):
        scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    remote.get_git_blob.assert_called_once_with("frozen-large-blob")
    for fetch in fetches:
        fetch.assert_not_called()
    remote.update_file.assert_not_called()
    assert output.read_bytes() == original


def test_local_preview_does_not_consume_remote_correction(monkeypatch, tmp_path):
    old = dict(row(), game="Borderlands 4", platform="universal", type="shift",
               archived="2019-01-01", link="https://example.invalid/primary")
    baseline = previous(old)
    primary = [table([dict(row(), reward="Corrected Skin")])]
    preview = isolated_main(monkeypatch, tmp_path, baseline, primary)
    assert preview[0]["codes"][0]["reward"] == "Corrected Skin"
    github, remote = fake_publisher(monkeypatch, baseline)
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    remote.update_file.assert_called_once()
    payload = json.loads(remote.update_file.call_args.args[2])
    assert payload[0]["meta"]["newcodecount"] == 0
    assert payload[0]["codes"][0]["reward"] == "Corrected Skin"
    github.assert_called_once_with("unused")
    github.return_value.get_repo.assert_called_once_with("unused/unused")
    remote.get_contents.assert_called_once_with("shiftcodes.json", ref="main")


@pytest.mark.parametrize("correct_reward", [False, True])
def test_remote_advance_is_authoritative_over_stale_local_history(monkeypatch, tmp_path, correct_reward):
    old = dict(row(), game="Borderlands 4", platform="universal", type="shift",
               archived="2019-01-01", link="https://example.invalid/primary")
    primary = [table([row(), row(B)])]
    isolated_main(monkeypatch, tmp_path, previous(old), primary)
    if correct_reward:
        primary[0]["codes"][0]["reward"] = "Corrected Skin"
    marked = dict(old, archived="2018-01-01", expired=True, expires="2020-01-01")
    remote_history = previous(marked, dict(old, code=B), dict(old, code=C))
    _, remote = fake_publisher(monkeypatch, remote_history)
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    result = json.loads((tmp_path / "data/shiftcodes.json").read_text())
    bycode = {entry["code"]: entry for entry in result[0]["codes"]}
    assert bycode[A]["expired"] is True
    assert bycode[A]["expires"] == "2020-01-01"
    assert bycode[A]["archived"] == "2018-01-01"
    assert bycode[C] == remote_history[0]["codes"][2]
    assert result[0]["meta"]["newcodecount"] == 0
    remote.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    if correct_reward:
        remote.update_file.assert_called_once()
        assert json.loads(remote.update_file.call_args.args[2]) == result
    else:
        remote.update_file.assert_not_called()


def test_publication_freezes_remote_sha_before_scraping_and_conflicts_without_retry(monkeypatch, tmp_path):
    primary = [table([row()])]
    baseline = isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    original = output.read_bytes()
    _, remote = fake_publisher(monkeypatch, baseline, sha="before-scrape")
    events = []
    contents = remote.get_contents.return_value
    def read_remote(*args, **kwargs):
        events.append("read")
        return copy.copy(contents)
    remote.get_contents.side_effect = read_remote
    def scrape(page):
        events.append("scrape")
        # Simulate another writer while this candidate is being built.
        contents.sha = "concurrent-advance"
        return [table([dict(row(), reward="Corrected Skin")])] if page["game"] == "Borderlands 4" else []
    monkeypatch.setattr(scraper, "scrape_codes", scrape)
    def update(path, message, payload, sha, **kwargs):
        events.append("update")
        assert sha == "before-scrape"
        raise RuntimeError("offline SHA conflict")
    remote.update_file.side_effect = update
    with pytest.raises(RuntimeError, match="offline SHA conflict"):
        scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    assert events[0] == "read"
    remote.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    remote.update_file.assert_called_once()
    assert output.read_bytes() == original


@pytest.mark.parametrize("local_content", [None, "not json", "[]"])
def test_valid_remote_supplies_baseline_when_local_history_is_missing_or_invalid(monkeypatch, tmp_path, local_content):
    primary = [table([row()])]
    baseline = isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    if local_content is None:
        output.unlink()
    else:
        output.write_text(local_content)
    _, remote = fake_publisher(monkeypatch, baseline)
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    assert scraper.semantic_records(json.loads(output.read_text())) == scraper.semantic_records(baseline)
    remote.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    remote.update_file.assert_not_called()


@pytest.mark.parametrize("remote_content", [b"not json", b"[]", b'[{"codes":null}]', b"\xff", None, "unreadable"])
def test_invalid_remote_aborts_before_sources_or_local_writes(monkeypatch, tmp_path, remote_content):
    primary = [table([row()])]
    baseline = isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    original = output.read_bytes()
    _, remote = fake_publisher(monkeypatch, baseline)
    if remote_content == "unreadable":
        remote.get_contents.side_effect = RuntimeError("offline remote read failure")
    else:
        remote.get_contents.return_value.decoded_content = remote_content
    fetches = []
    for name in ["scrape_codes", "scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"]:
        fetch = Mock(return_value=[])
        fetches.append(fetch)
        monkeypatch.setattr(scraper, name, fetch)
    with pytest.raises((ValueError, RuntimeError), match="baseline"):
        scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    for fetch in fetches:
        fetch.assert_not_called()
    remote.update_file.assert_not_called()
    assert output.read_bytes() == original


@pytest.mark.parametrize("mode", ["partial-pc", "empty", "supplement-only"])
def test_partial_current_inventory_never_consumes_unproven_historical_siblings(monkeypatch, tmp_path, mode):
    old = dict(row(), game="Borderlands 4", platform="xbox", type="shift",
               reward="Xbox-only Skin", expires="2000-01-01", expired=True,
               archived="2018-01-01T00:00:00+00:00", link="https://example.invalid/history")
    baseline = previous(old)
    primary = [table([dict(row(), reward="Unknown")], "pc", platform_authoritative=True,
                     platform_explicit=True)] if mode == "partial-pc" else []
    supplements = {"scrape_ign_bl4_codes": lambda existing: [dict(row(), reward="Unknown")]} if mode == "supplement-only" else None
    for _ in range(3):
        result = isolated_main(monkeypatch, tmp_path, baseline, primary, supplements)
        assert [entry for entry in result[0]["codes"] if entry["platform"] == "xbox"] == [old]
        assert result[0]["meta"]["newcodecount"] == 0
        baseline = result


@pytest.mark.parametrize("damage", ["missing", "malformed", "truncated", "altered", "oversized"])
def test_invalid_repair_catalog_aborts_before_sources_and_writes(monkeypatch, tmp_path, damage):
    isolated_main(monkeypatch, tmp_path, previous(), [])
    output = tmp_path / "data/shiftcodes.json"
    original = output.read_bytes()
    catalog = tmp_path / "catalog.json"
    facts = json.loads((Path(scraper.__file__).parent / "audit-platform-repairs.json").read_text())
    if damage == "malformed":
        catalog.write_text("not json")
    elif damage == "oversized":
        catalog.write_bytes(b" " * (256 * 1024 + 1))
    elif damage != "missing":
        if damage == "truncated":
            facts["repairs"].pop()
        else:
            facts["repairs"][0]["invalid_history"][0]["archived"] = "changed lineage"
        catalog.write_text(json.dumps(facts))
    monkeypatch.setattr(scraper, "PLATFORM_REPAIR_CATALOG", catalog, raising=False)
    fetch = Mock(return_value=[])
    monkeypatch.setattr(scraper, "scrape_codes", fetch)
    with pytest.raises(RuntimeError, match="repair catalog"):
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    fetch.assert_not_called()
    assert output.read_bytes() == original


def test_only_exact_approved_lineages_are_removed_with_positive_replacement_rows():
    catalog = json.loads((Path(scraper.__file__).parent / "audit-platform-repairs.json").read_text())
    assert catalog["source_commit"] == "15b49adc6c36af72d6d797d5ba24715fefb53f83"
    assert catalog["source_blob"] == "930fefcd2285158f6bfff5acd5c593b0ce1190eb"
    assert len(catalog["repairs"]) == 138
    assert sum(len(group["invalid_history"]) for group in catalog["repairs"]) == 156
    for group in catalog["repairs"]:
        prior = previous(*(dict(row(group["code"]), type="shift", game=group["game"], **lineage)
                           for lineage in group["invalid_history"]))
        original = copy.deepcopy(prior)
        expected = set(group["replacement_platforms"])
        platform = "pc" if expected == {"steam", "epic"} else next(iter(expected))
        tables = [[table([row(group["code"])], platform, game=group["game"],
                         platform_authoritative=True, platform_explicit=platform != "universal")]]
        for _ in range(3):
            output = scraper.generateAutoshiftJSON(tables, prior, True)
            scraper.carry_forward_previous_codes(output, prior, True,
                                                 platform_mappings=scraper.authoritative_platforms(tables))
            assert {entry["platform"] for entry in output[0]["codes"]} == expected, group
            assert all(entry["archived"] == original[0]["codes"][0]["archived"] for entry in output[0]["codes"])
            assert output[0]["meta"]["newcodecount"] == 0
            prior = output


@pytest.mark.parametrize("guard", ["archived", "link", "explicit-old-platform", "lower-preference-old-platform", "absent-code"])
def test_approved_catalog_is_not_a_permanent_code_platform_blacklist(guard):
    catalog = json.loads((Path(scraper.__file__).parent / "audit-platform-repairs.json").read_text())
    group = next(group for group in catalog["repairs"] if set(group["replacement_platforms"]) == {"steam", "epic"}
                 and group["invalid_history"][0]["platform"] == "xbox")
    old = dict(row(group["code"]), type="shift", game=group["game"], **group["invalid_history"][0])
    if guard in {"archived", "link"}:
        old[guard] = str(old[guard]) + "-changed"
    prior = previous(old)
    tables = [[table([row(group["code"])], "pc", game=group["game"],
                     platform_authoritative=True, platform_explicit=True)]] if guard != "absent-code" else []
    if guard in {"explicit-old-platform", "lower-preference-old-platform"}:
        tables[0].append(table([row(group["code"])], "xbox", game=group["game"],
                               platform_authoritative=guard == "explicit-old-platform", platform_explicit=True))
    output = scraper.generateAutoshiftJSON(tables, prior, True)
    scraper.carry_forward_previous_codes(output, prior, True,
                                         platform_mappings=scraper.authoritative_platforms(tables))
    assert "xbox" in {entry["platform"] for entry in output[0]["codes"]}
    assert output[0]["meta"]["newcodecount"] == 0


@pytest.mark.parametrize("known_pc", [False, True])
@pytest.mark.parametrize("source", ["primary", "supplement"])
def test_weak_universal_fallback_projects_onto_known_platform_scopes(monkeypatch, tmp_path, caplog, known_pc, source):
    xbox = dict(row(), type="shift", game="Borderlands 4", platform="xbox", reward="Xbox Skin",
                expires="2000-01-01", expired=True, archived="2018-01-01T00:00:00Z", link="https://example.invalid/xbox")
    prior = previous(xbox)
    if known_pc:
        prior[0]["codes"].extend(dict(xbox, platform=platform, reward="PC Skin", expired=False, expires="Never")
                                 for platform in ("steam", "epic"))
    weak = dict(row(), reward="Unknown")
    primary = [table([weak], platform_authoritative=True)] if source == "primary" else []
    supplements = {"scrape_ign_bl4_codes": lambda existing: [weak]} if source == "supplement" else None
    expected_platforms = {"steam", "epic", "xbox"} if known_pc else {"xbox"}
    for _ in range(3):
        result = isolated_main(monkeypatch, tmp_path, prior, primary, supplements)
        assert {entry["platform"] for entry in result[0]["codes"]} == expected_platforms
        for entry in result[0]["codes"]:
            assert entry["expired"] is (entry["platform"] == "xbox")
            assert entry["reward"] == ("Xbox Skin" if entry["platform"] == "xbox" else "PC Skin")
            assert entry["archived"] == xbox["archived"]
        assert result[0]["meta"]["newcodecount"] == 0
        prior = result
    assert "WARNING" in caplog.text and A in caplog.text and "review" in caplog.text.lower()


def test_audited_nonoverlapping_expired_mark_requires_actionable_review_not_global_transfer(caplog):
    catalog = json.loads((Path(scraper.__file__).parent / "audit-platform-repairs.json").read_text())
    group = next(group for group in catalog["repairs"] if set(group["replacement_platforms"]) == {"steam", "epic"}
                 and group["invalid_history"][0]["platform"] == "xbox")
    old = dict(row(group["code"]), type="shift", game=group["game"], **group["invalid_history"][0])
    old.update(expired=True, reward="Xbox Manual Skin")
    tables = [[table([dict(row(group["code"]), reward="Unknown")], "pc", game=group["game"],
                     platform_authoritative=True, platform_explicit=True)]]
    prior = previous(old)
    original = copy.deepcopy(prior)
    output = scraper.generateAutoshiftJSON(tables, prior, True)
    scraper.carry_forward_previous_codes(output, prior, True,
                                         platform_mappings=scraper.authoritative_platforms(tables))
    assert {entry["platform"] for entry in output[0]["codes"]} == {"steam", "epic"}
    assert all(not entry["expired"] and entry["reward"] == "Unknown" for entry in output[0]["codes"])
    assert all(entry["archived"] == old["archived"] for entry in output[0]["codes"])
    assert output[0]["meta"]["newcodecount"] == 0
    assert group["code"] in caplog.text and "xbox" in caplog.text
    assert "WARNING" in caplog.text and "manual review" in caplog.text.lower()
    assert old["archived"] in caplog.text and old["link"] in caplog.text
    assert prior == original


@pytest.mark.parametrize("include_expired", [False, True])
def test_unrepresentable_universal_specific_expiry_conflict_refuses_both_views(include_expired):
    universal = dict(row(), game="Borderlands 4", platform="universal", archived="2018-01-01", link="history")
    prior = previous(universal, dict(universal, platform="xbox", expired=True))
    original = copy.deepcopy(prior)
    with pytest.raises(RuntimeError, match="[Mm]anual review.*universal"):
        scraper.generateAutoshiftJSON([[table([row()], platform_authoritative=True)]], prior, include_expired)
    assert prior == original


@pytest.mark.parametrize("publishing", [False, True])
def test_unrepresentable_expiry_conflict_preserves_local_and_remote_baselines(monkeypatch, tmp_path, publishing):
    universal = dict(row(), game="Borderlands 4", platform="universal", archived="2018-01-01", link="history")
    prior = previous(universal, dict(universal, platform="xbox", expired=True))
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "shiftcodes.json"
    output.write_text(json.dumps(prior))
    original = output.read_bytes()
    monkeypatch.setattr(scraper, "SHIFTCODESJSONPATH", str(output))
    monkeypatch.setattr(scraper, "scrape_codes", lambda page: [table([row()], platform_authoritative=True)] if page["game"] == "Borderlands 4" else [])
    for name in ["scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"]:
        monkeypatch.setattr(scraper, name, lambda existing: [])
    monkeypatch.setattr(scraper.requests, "get", Mock(side_effect=AssertionError("network forbidden")))
    _, remote = fake_publisher(monkeypatch, prior)
    args = SimpleNamespace(user="unused", repo="unused", token="unused") if publishing else SimpleNamespace(user=None, repo=None, token=None)
    with pytest.raises(RuntimeError, match="[Mm]anual review.*universal"):
        scraper.main(args)
    assert output.read_bytes() == original
    remote.update_file.assert_not_called()


def test_retained_sibling_receives_current_scoped_expiry_and_stays_out_of_active_view(monkeypatch, tmp_path):
    old = dict(row(), type="shift", game="Borderlands 4", platform="xbox", archived="2018-01-01", link="history")
    primary = [table([dict(row(), reward="Unknown")], "pc", platform_authoritative=True, platform_explicit=True),
               table([dict(row(), reward="Xbox Skin", expired=True, expires="2000-01-01")], "xbox")]
    captured_active = []
    carry = scraper.carry_forward_previous_codes
    def capture(*args, **kwargs):
        result = carry(*args, **kwargs)
        if args[2] is False:
            captured_active[:] = copy.deepcopy(args[0][0]["codes"])
        return result
    monkeypatch.setattr(scraper, "carry_forward_previous_codes", capture)
    output = isolated_main(monkeypatch, tmp_path, previous(old), primary)
    byplatform = {entry["platform"]: entry for entry in output[0]["codes"]}
    assert set(byplatform) == {"steam", "epic", "xbox"}
    assert (byplatform["xbox"]["expired"], byplatform["xbox"]["reward"]) == (True, "Xbox Skin")
    assert all(not byplatform[platform]["expired"] and byplatform[platform]["reward"] == "Unknown" for platform in ("steam", "epic"))
    assert {entry["platform"] for entry in captured_active} == {"steam", "epic"}
    assert output[0]["meta"]["newcodecount"] == 0


def test_main_reconciles_authoritative_platforms_preserves_absent_history(monkeypatch, tmp_path):
    old = dict(row(), game="Borderlands 4", platform="xbox", type="shift", archived="2020-01-01T00:00:00+00:00", link="old")
    baseline = previous(old, dict(old, platform="universal"), dict(old, code=B, platform="Playstation"))
    primary = [table([row()], "pc", platform_authoritative=True, platform_explicit=True),
               table([row()], "universal", platform_authoritative=True, platform_explicit=False),
               table([row(C)], "universal", platform_authoritative=True, platform_explicit=False)]
    result = isolated_main(monkeypatch, tmp_path, baseline, primary)
    bycode = {c: [e for e in result[0]["codes"] if e["code"] == c] for c in [A, B, C]}
    # Owner Q3: these synthetic lineages are not audited invalid tuples.
    assert {e["platform"] for e in bycode[A]} == {"steam", "epic", "xbox", "universal"}
    assert all(e["archived"] == old["archived"] for e in bycode[A])
    assert bycode[B] == [baseline[0]["codes"][2]]
    assert {e["platform"] for e in bycode[C]} == {"universal"}
    assert result[0]["meta"]["newcodecount"] == 1
    assert baseline == previous(old, dict(old, platform="universal"), dict(old, code=B, platform="Playstation"))


@pytest.mark.parametrize("expires,expected", [
    ("Dec 8, 2026", True), ("September 11, 2020", True), ("Sept 11, 2020", True),
    ("2020-01-01", True), ("2020-01-01T10:30:00-05:00", True),
    ("Sept 11", False), ("???", False), ("Dec 15, 2026 ?", False), ("January 1, 2999", False)])
def test_unambiguous_expiry_only_drives_expired(expires, expected):
    raw = dict(row(), expires=expires)
    result = scraper.generateAutoshiftJSON([[table([raw])]], previous(), True)
    assert result[0]["codes"][0]["expired"] is expected
    assert result[0]["codes"][0]["expires"] == expires
    prior = dict(row(), game="Borderlands 4", platform="universal", expires="2000-01-01", expired=True)
    merged = scraper.generateAutoshiftJSON([[table([raw])]], previous(prior), True)
    assert merged[0]["codes"][0]["expires"] == "2000-01-01"


@pytest.mark.parametrize("reverse", [False, True])
def test_platform_correction_keeps_generic_universal_metadata_evidence(reverse):
    specific = table([dict(row(), reward="Unknown")], "pc",
                     platform_authoritative=True, platform_explicit=True)
    generic = table([dict(row(), reward="Supplement Skin", expires="2020-01-01", expired=True)],
                    platform_authoritative=True, platform_explicit=False)
    generic["sourceURL"] = "https://example.invalid/generic-expired"
    tables = [[specific, generic] if not reverse else [generic, specific]]
    snapshot = copy.deepcopy(tables)
    result = scraper.generateAutoshiftJSON(tables, previous(), True)
    rows = result[0]["codes"]
    assert {entry["platform"] for entry in rows} == {"steam", "epic"}
    assert all((entry["expired"], entry["expires"], entry["reward"], entry["link"]) == (
        True, "2020-01-01", "Supplement Skin", generic["sourceURL"]) for entry in rows)
    assert scraper.generateAutoshiftJSON(tables, previous(), False)[0]["codes"] == []
    assert tables == snapshot


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("xbox_authoritative", [False, True])
def test_specific_platform_sibling_metadata_does_not_spread_to_pc(reverse, xbox_authoritative):
    pc = table([dict(row(), reward="Unknown")], "pc",
               platform_authoritative=True, platform_explicit=True)
    xbox = table([dict(row(), reward="Xbox Skin", expires="2020-01-01", expired=True)], "xbox",
                 platform_authoritative=xbox_authoritative, platform_explicit=True)
    tables = [[pc, xbox] if not reverse else [xbox, pc]]
    result = scraper.generateAutoshiftJSON(tables, previous(), True)[0]["codes"]
    pc_rows = [entry for entry in result if entry["platform"] in {"steam", "epic"}]
    assert len(pc_rows) == 2
    assert all((entry["expired"], entry["expires"], entry["reward"]) == (
        False, "Unknown", "Unknown") for entry in pc_rows)
    assert {entry["platform"] for entry in result} == (
        {"steam", "epic", "xbox"} if xbox_authoritative else {"steam", "epic"})
    if xbox_authoritative:
        xbox_row = next(entry for entry in result if entry["platform"] == "xbox")
        assert (xbox_row["expired"], xbox_row["expires"], xbox_row["reward"]) == (
            True, "2020-01-01", "Xbox Skin")


@pytest.mark.parametrize("active_platform,expired_platform", [
    ("pc", "xbox"), ("pc", "Playstation"), ("xbox", "pc"), ("Playstation", "pc")])
@pytest.mark.parametrize("reverse", [False, True])
def test_platform_scoped_history_stays_isolated_across_identical_runs(active_platform, expired_platform, reverse):
    active = table([dict(row(), reward="Unknown")], active_platform,
                   platform_authoritative=True, platform_explicit=True)
    expired = table([dict(row(), reward="Platform Skin", expires="2020-01-01", expired=True)],
                    expired_platform, platform_authoritative=True, platform_explicit=True)
    tables = [[active, expired] if not reverse else [expired, active]]
    snapshot = copy.deepcopy(tables)
    baseline = previous()
    active_platforms = set(scraper.expanded_platforms(active_platform))
    expired_platforms = set(scraper.expanded_platforms(expired_platform))
    for run in range(3):
        history_snapshot = copy.deepcopy(baseline)
        result = scraper.generateAutoshiftJSON(tables, baseline, True)
        rows = result[0]["codes"]
        assert {entry["platform"] for entry in rows} == active_platforms | expired_platforms
        for entry in rows:
            expected = ((False, "Unknown", "Unknown") if entry["platform"] in active_platforms
                        else (True, "2020-01-01", "Platform Skin"))
            assert (entry["expired"], entry["expires"], entry["reward"]) == expected, (run, entry)
        visible = scraper.generateAutoshiftJSON(tables, baseline, False)[0]["codes"]
        assert {entry["platform"] for entry in visible} == active_platforms
        assert result[0]["meta"]["newcodecount"] == (1 if run == 0 else 0)
        assert baseline == history_snapshot
        baseline = json.loads(json.dumps(result, default=str))
    assert tables == snapshot


@pytest.mark.parametrize("historical_platform,affected_platforms", [
    ("pc", {"steam", "epic"}), ("steam", {"steam"}), ("epic", {"epic"}),
    ("universal", {"steam", "epic"}), ("xbox", set()), ("Playstation", set())])
def test_historical_metadata_scope_is_separate_from_game_code_archive_and_newness(historical_platform, affected_platforms):
    prior = dict(row(), game="Borderlands 4", platform=historical_platform, type="shift",
                 reward="Historical Skin", expires="2020-01-01", expired=True,
                 archived="2019-01-01", link="https://example.invalid/history")
    baseline = previous(prior)
    original = copy.deepcopy(baseline)
    tables = [[table([dict(row(), reward="Unknown")], "pc",
                     platform_authoritative=True, platform_explicit=True)]]
    result = scraper.generateAutoshiftJSON(tables, baseline, True)
    mappings = scraper.authoritative_platforms(tables)
    scraper.carry_forward_previous_codes(result, baseline, True, platform_mappings=mappings)
    # Owner Q3: a preferred current PC mapping cannot erase unproven siblings.
    assert {entry["platform"] for entry in result[0]["codes"]} == {"steam", "epic", historical_platform}
    for entry in result[0]["codes"]:
        expected = ((True, "2020-01-01", "Historical Skin") if entry["platform"] in affected_platforms | {historical_platform}
                    else (False, "Unknown", "Unknown"))
        assert (entry["expired"], entry["expires"], entry["reward"]) == expected
        assert entry["archived"] == prior["archived"]
    visible = scraper.generateAutoshiftJSON(tables, baseline, False)
    scraper.carry_forward_previous_codes(visible, baseline, False, platform_mappings=mappings)
    assert {entry["platform"] for entry in visible[0]["codes"]} == {"steam", "epic"} - affected_platforms
    assert result[0]["meta"]["newcodecount"] == 0
    assert baseline == original


@pytest.mark.parametrize("caller", ["lookup", "generator", "carry-forward"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("values,winner", [
    (["2025-01-01 12:00:00+00:00", "2025-01-01T00:00:00+00:00"], 1),
    (["2025-01-01T00:00:00-05:00", "2025-01-01T02:00:00+00:00"], 1),
    (["2025-01-01T07:00:00+02:00", "2025-01-01 05:00:00+00:00"], None),
    ([datetime(2025, 1, 1, 2, tzinfo=timezone.utc), "2025-01-01T00:00:00-05:00"], 0),
    ([datetime.fromisoformat("2025-01-01T00:00:00-05:00"), "2025-01-01T02:00:00Z"], 1),
    (["2025-01-01 00:00:00", "2025-01-01T00:30:00+01:00"], 1),
    (["-- legacy archive", "2025-01-01T02:00:00+00:00"], 1)])
def test_archive_ordering_is_chronological_and_preserves_winning_raw_value(caller, reverse, values, winner):
    ordered = list(reversed(values)) if reverse else list(values)
    expected = ordered[0] if winner is None else values[winner]
    baseline = previous(*(dict(row(), game="Borderlands 4", platform="xbox", archived=value)
                          for value in ordered))
    snapshot = copy.deepcopy(baseline)
    if caller == "lookup":
        observed = [scraper.getPreviousCodeArchived(row(), "Borderlands 4", baseline)]
    elif caller == "generator":
        tables = [[table([row()], "pc", platform_authoritative=True, platform_explicit=True)]]
        result = scraper.generateAutoshiftJSON(tables, baseline, True)
        assert {entry["platform"] for entry in result[0]["codes"]} == {"steam", "epic"}
        assert result[0]["meta"]["newcodecount"] == 0
        observed = [entry["archived"] for entry in result[0]["codes"]]
    else:
        result = previous()
        assert scraper.carry_forward_previous_codes(result, baseline, True) == 1
        observed = [entry["archived"] for entry in result[0]["codes"]]
    assert observed and all(value == expected for value in observed)
    if isinstance(expected, datetime):
        assert all(value is expected for value in observed)
    assert baseline == snapshot


@pytest.mark.parametrize("caller", ["lookup", "generator", "carry-forward"])
@pytest.mark.parametrize("values,expected", [
    ([None, "", "Unknown", "???"], None),
    (["zeta legacy", "alpha legacy"], "alpha legacy"),
    (["2025-13-01T00:00:00Z", "2025-01-01T01:00:00Z"], "2025-01-01T01:00:00Z")])
def test_archive_missing_and_legacy_values_have_deterministic_non_guessing_fallback(caller, values, expected):
    baseline = previous(*(dict(row(), game="Borderlands 4", platform="universal", archived=value)
                          for value in values))
    original = copy.deepcopy(baseline)
    if caller == "lookup":
        observed = scraper.getPreviousCodeArchived(row(), "Borderlands 4", baseline)
    elif caller == "generator":
        source = table([row()])
        result = scraper.generateAutoshiftJSON([[source]], baseline, True)
        observed = result[0]["codes"][0]["archived"]
        expected = expected if expected is not None else source["archived"]
        assert result[0]["meta"]["newcodecount"] == 0
    else:
        result = previous()
        assert scraper.carry_forward_previous_codes(result, baseline, True) == 1
        observed = result[0]["codes"][0].get("archived")
    assert observed == expected
    assert baseline == original


def test_previous_expired_and_explicit_expiry_survive_weak_current_metadata():
    old = dict(row(), game="Borderlands 4", platform="universal", expired=True,
               expires="2020-01-01T10:30:00+00:00", archived="2019-01-01", link="old")
    tables = [[table([dict(row(), expires="January 1, 2999")])]]
    original = copy.deepcopy(tables)
    result = scraper.generateAutoshiftJSON(tables, previous(old), True)
    assert result[0]["codes"][0]["expired"] is True
    assert result[0]["codes"][0]["expires"] == old["expires"]
    assert scraper.generateAutoshiftJSON(tables, previous(old), False)[0]["codes"] == []
    assert tables == original


def test_unseen_carried_codes_age_out_without_mutating_history():
    old = dict(row(), game="Borderlands 4", platform="universal", expires="2020-01-01")
    baseline = previous(old)
    result = previous()
    scraper.carry_forward_previous_codes(result, baseline, True)
    assert result[0]["codes"][0]["expired"] is True
    assert baseline[0]["codes"][0]["expired"] is False
    active = previous()
    scraper.carry_forward_previous_codes(active, baseline, False)
    assert active[0]["codes"] == []


@pytest.mark.parametrize("status,explicit", [
    ("Yes", True), ("true", True), ("1", True), ("no", False), ("false", False), ("0", False)])
@pytest.mark.parametrize("context", ["active", "struck", "expired-section"])
def test_mentalmars_explicit_status_combines_with_row_and_section_evidence(monkeypatch, status, explicit, context):
    heading = "Expired SHiFT Codes" if context == "expired-section" else "Active SHiFT Codes"
    code = f"<s>{A}</s>" if context == "struck" else A
    response(monkeypatch, f"""<article><h1>Borderlands 4</h1><h2>{heading}</h2>
    <table><tr><th>SHiFT Code</th><th>Reward</th><th>Expired</th></tr>
    <tr><td>{code}</td><td>Skin</td><td>{status}</td></tr></table></article>""", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert tables[0]["codes"][0]["expired"] is (explicit or context != "active")


@pytest.mark.parametrize("heading,expected", [
    ("Expired SHiFT Codes", True), ("Not expired SHiFT Codes", False)])
def test_mentalmars_section_expiration_applies_to_unstruck_unknown_rows(monkeypatch, heading, expected):
    response(monkeypatch, f"""<article><h1>Borderlands 4</h1><h2>{heading}</h2>
    <h3>Bonus Codes</h3><table><tr><th>SHiFT Code</th><th>Reward</th><th>Expires</th></tr>
    <tr><td>{A}</td><td>Skin</td><td>Unknown</td></tr></table></article>""", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert len(tables) == 1
    assert tables[0]["codes"] == [dict(code=A, reward="Skin", expires="Unknown", expired=expected)]
    result = scraper.generateAutoshiftJSON([tables], previous(), True)
    assert result[0]["codes"][0]["expired"] is expected
    active = scraper.generateAutoshiftJSON([tables], previous(), False)[0]["codes"]
    assert len(active) == (0 if expected else 1)


def supplement_page(parser, body, before="", after="", title="Borderlands 4 SHiFT Codes"):
    """Review round 5: model real source containers, not document-wide fragments."""
    if parser == "polygon":
        content = ("<article class='w-article widget article layout-light-wide'>"
                   "<header><h1>" + title + "</h1></header>"
                   "<section id='article-body'><div class='content-block-regular'>" + body
                   + "</div></section></article>")
    else:
        content = ("<div class='wiki-guide-content'><h1>" + title + "</h1>"
                   "<div class='wiki-page'><div class='wiki-html'>" + body + "</div></div></div>")
    return "<main>" + before + content + after + "</main>"


def supplement_fragment(parser, html):
    """Review round 5: upgrade old excerpts with real roots; keep every assertion."""
    from bs4 import BeautifulSoup
    fragment = BeautifulSoup(html, "html.parser")
    for article in fragment.find_all("article"):
        article.unwrap()
    title = fragment.find("h1")
    title_text = title.get_text(" ", strip=True) if title else "Borderlands 4 SHiFT Codes"
    if title:
        title.extract()
    if parser == "polygon" and not fragment.find("h2", id="all-borderlands-4-shift-codes"):
        heading = fragment.find("h2")
        if heading:
            heading["id"] = "all-borderlands-4-shift-codes"
    return supplement_page(parser, str(fragment), title=title_text)


def bounded_supplement(monkeypatch, parser, body, before="", after="", existing=None):
    response(monkeypatch, supplement_page(parser, body, before, after))
    return getattr(scraper, "scrape_" + parser + "_bl4_codes")(existing or set())


@pytest.mark.parametrize("parser", ["polygon", "ign"])
@pytest.mark.parametrize("peer", ["Comments", "How to redeem Borderlands 4 SHiFT Codes", "Related"])
def test_supplement_code_sections_stop_at_unrelated_peer_headings(monkeypatch, parser, peer):
    body = f"""<h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{A} (Key)</li></ul><h2>{peer}</h2><ul><li>{B} (Example Key)</li></ul>"""
    assert [entry["code"] for entry in bounded_supplement(monkeypatch, parser, body)] == [A]


@pytest.mark.parametrize("parser", ["polygon", "ign"])
def test_supplement_root_is_actual_article_or_wiki_not_first_related_container(monkeypatch, parser):
    body = f"""<h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{A} (Key)</li></ul>"""
    before = f"""<article class='related-card'><div class='wiki-html'>
    <h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{B} (Related Card)</li></ul></div></article>"""
    after = f"<h2>Comments</h2><ul><li>{C} (Outside Comment)</li></ul>"
    assert [entry["code"] for entry in bounded_supplement(monkeypatch, parser, body, before, after)] == [A]


@pytest.mark.parametrize("parser", ["polygon", "ign"])
@pytest.mark.parametrize("region", ["nav", "aside", "article"])
def test_supplement_sidebar_and_related_headings_do_not_contaminate_following_code_rows(monkeypatch, parser, region):
    body = f"""<h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{A} (Key)</li></ul><{region}>
    <h2>Active Borderlands 3 SHiFT Codes</h2><ul><li>{B} (Sidebar Key)</li></ul></{region}>
    <ul><li>{C} (Legitimate Skin)</li></ul>"""
    assert {entry["code"] for entry in bounded_supplement(monkeypatch, parser, body)} == {A, C}


@pytest.mark.parametrize("parser", ["polygon", "ign"])
@pytest.mark.parametrize("heading", ["h1", "h3"])
def test_supplement_unrelated_higher_or_nested_headings_close_code_scope(monkeypatch, parser, heading):
    body = f"""<h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{A} (Key)</li></ul><{heading}>Comments</{heading}><ul><li>{B} (Comment)</li></ul>"""
    assert [entry["code"] for entry in bounded_supplement(monkeypatch, parser, body)] == [A]


def test_ign_comments_table_is_not_a_code_table_section(monkeypatch):
    body = f"""<h2>All Active Borderlands 4 SHiFT Codes</h2><ul><li>{A} (Key)</li></ul>
    <h2>Comments</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>
    <tr><td>{B}</td><td>Comment Skin</td></tr></table>"""
    assert [entry["code"] for entry in bounded_supplement(monkeypatch, "ign", body)] == [A]


@pytest.mark.parametrize("parser", ["polygon", "ign"])
def test_supplement_rejects_foreign_game_declared_in_own_row(monkeypatch, parser):
    body = f"""<h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{A} (Key)</li><li>Borderlands 3: {B} (Foreign Key)</li></ul>
    <h2>Active Borderlands 3 SHiFT Codes</h2><ul><li>{C} (Foreign Section)</li></ul>"""
    assert [entry["code"] for entry in bounded_supplement(monkeypatch, parser, body)] == [A]


@pytest.mark.parametrize("parser", ["polygon", "ign"])
def test_supplement_bounded_sections_keep_nested_subsections_and_owned_expired_rows(monkeypatch, parser):
    body = f"""<h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{A} (Key)<ul><li>{B} (Skin)</li></ul></li></ul>
    <h3>Cosmetic Codes</h3><ul><li>{B} (Skin)</li></ul>
    <h2>Other SHiFT Codes and Rewards</h2><ul><li>{A} (Key)</li></ul>
    <h2>Expired SHiFT codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>
    <tr><td>{C}</td><td>Expired Skin</td></tr></table><ul><li>{C} (Expired Skin)</li></ul>"""
    rows = bounded_supplement(monkeypatch, parser, body)
    actual = {entry["code"]: (entry["reward"], entry["expired"]) for entry in rows}
    expected = {A: ("Key", False), B: ("Skin", False)}
    # Round 9: both sources retain owned expired lists, not just IGN.
    expected[C] = ("Expired Skin", True)
    assert actual == expected


@pytest.mark.parametrize("parser", ["polygon", "ign"])
def test_supplement_without_positive_code_section_has_no_unbounded_fallback(monkeypatch, parser):
    assert bounded_supplement(monkeypatch, parser, f"<h2>Comments</h2><ul><li>{B} (Comment)</li></ul>") == []


@pytest.mark.parametrize("parser", ["polygon", "ign"])
def test_supplement_existing_code_exclusion_does_not_open_unrelated_fallback(monkeypatch, parser):
    body = f"""<h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{A} (Key)</li></ul><h2>Comments</h2><ul><li>{B} (Comment)</li></ul>"""
    assert bounded_supplement(monkeypatch, parser, body, existing={A}) == []


def parse_status_article(monkeypatch, parser, html):
    response(monkeypatch, html, source=parser if parser != "mentalmars" else None, primary=parser == "mentalmars")
    if parser == "mentalmars":
        return [code for source in scraper.scrape_codes(scraper.webpages[0]) for code in source["codes"]]
    return getattr(scraper, "scrape_" + parser + "_bl4_codes")(set())


@pytest.mark.parametrize("parser", ["mentalmars", "ign", "polygon"])
@pytest.mark.parametrize("parent,child,expected", [
    ("Active and Expired SHiFT Codes", "Active Codes", False),
    ("Active and Expired SHiFT Codes", "Expired Codes", True),
    ("Active and Expired SHiFT Codes", "Cosmetic Codes", False),
    ("Expired SHiFT Codes", "Active Codes", False),
    ("Expired SHiFT Codes", "2026 Cosmetic Codes", True),
    ("Expired SHiFT Codes", "Not expired Codes", False),
    ("Expired SHiFT Codes", "Never expired Codes", False)])
def test_nearest_unambiguous_section_status_overrides_mixed_or_broader_headings(monkeypatch, parser, parent, child, expected):
    rows = parse_status_article(monkeypatch, parser, f"""<article>
    <h1>Borderlands 4 {parent}</h1><h2>{child}</h2><h3>Bonus Cosmetics</h3>
    <table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>Skin</td></tr></table>
    <ul><li>{B} (Skin)</li></ul></article>""")
    # Round 9: positive expired context is metadata for Polygon as well.
    assert rows
    assert all(entry["expired"] is expected for entry in rows)


@pytest.mark.parametrize("parser", ["mentalmars", "ign", "polygon"])
def test_section_status_stays_inside_sibling_heading_hierarchy(monkeypatch, parser):
    def section(code):
        return f"""<table><tr><th>SHiFT Code</th><th>Reward</th></tr>
        <tr><td>{code}</td><td>Skin</td></tr></table><ul><li>{code} (Skin)</li></ul>"""
    html = ("<article><h1>Borderlands 4 Active and Expired SHiFT Codes</h1>"
            "<h2>Expired Codes</h2><h3>2025 Cosmetics</h3>" + section(A)
            + "<h2>Active Codes</h2><h3>2026 Cosmetics</h3>" + section(B)
            + "<h2>Expired Codes</h2><h3>Bonus Cosmetics</h3>" + section(C) + "</article>")
    rows = parse_status_article(monkeypatch, parser, html)
    actual = {entry["code"]: entry["expired"] for entry in rows}
    # Round 9: preserve both bounded expired siblings, without leaking into B.
    assert actual == {A: True, B: False, C: True}


def test_ign_section_expiration_and_actual_reward_columns(monkeypatch):
    response(monkeypatch, (Path(__file__).parent / "fixtures/ign-sections.html").read_text(), source="ign")
    codes = scraper.scrape_ign_bl4_codes(set())
    assert codes[0]["reward"] == '"Mint Chipset" Vault Hunter Skin'
    assert codes[0]["expired"] is False
    assert codes[1]["code"] == "JZF3T-T36HB-KX3BK-33J33-HTS3Z"
    assert codes[1]["expired"] is True


def test_ign_expired_table_and_not_expired_list(monkeypatch):
    response(monkeypatch, f"""<h2>Expired SHiFT codes</h2><table>
    <tr><th>SHiFT Code</th><th>Reward</th><th>Expiry</th></tr>
    <tr><td>{A}</td><td>3 Keys</td><td>2020-01-01</td></tr></table>
    <h2>Active codes</h2><ul><li>{B} (Skin) Not expired</li></ul>""", source="ign")
    codes = scraper.scrape_ign_bl4_codes(set())
    assert [(c["reward"], c["expires"], c["expired"]) for c in codes] == [
        ("3 Keys", "2020-01-01", True), ("Skin", "Unknown", False)]


@pytest.mark.parametrize("offset,expected", [
    ("1", "2026-10-30T06:25:00+00:00"),
    # Node results from the actual cached helper; fractional hours are not truncated.
    ("5.5", "2026-10-30T01:55:00+00:00"), ("-5.5", "2026-10-30T12:55:00+00:00"),
    ("8.5", "2026-10-29T22:55:00+00:00"), ("-8.5", "2026-10-30T15:55:00+00:00")])
def test_xsmash_seventh_timezone_argument_matches_create_date_helper(monkeypatch, offset, expected):
    response(monkeypatch, f"""<script>
    // Cached helper: new Date(Date.UTC(year, month - 1, day, hour, minute, second) - (timeZone * 60 * 60 * 1000))
    const GOLD_KEYS_DATA = [{{code: "CS5BT-STF9R-B9KSW-ZBJ33-BZHZF",
      expires: createDate(2026, 10, 30, 7, 25, 0, {offset}), title: "3 Golden Keys"}}];
    </script>""")
    codes = scraper.scrape_xsmash_codes(set())
    assert codes[0]["expires"] == expected
    assert codes[0]["expired"] is True


@pytest.mark.parametrize("args", ["2030", "2030, 13, 1, 0, 0, 0, 0", "2030, 0, 1"])
def test_xsmash_does_not_repair_invalid_or_incomplete_dates(monkeypatch, args):
    response(monkeypatch, f"<script>const GOLD_KEYS_DATA = [{{code: '{A}', expires: createDate({args}), title: 'Key'}}];</script>")
    codes = scraper.scrape_xsmash_codes(set())
    assert codes[0]["expires"] == args
    assert codes[0]["expired"] is False


@pytest.mark.parametrize("parser", ["polygon", "ign"])
@pytest.mark.parametrize("parent", ["active", "expired", "wrapper"])
@pytest.mark.parametrize("reverse", [False, True])
def test_nested_list_items_keep_code_reward_and_expiration_independent(monkeypatch, parser, parent, reverse):
    active = f"{A} (3 <span>Golden</span> Keys)"
    expired = f"<s>{B}</s> (Vault <span>Hunter</span> Skin)"
    if parent == "wrapper":
        children = [f"<li>{active}</li>", f"<li>{expired}</li>"]
        if reverse:
            children.reverse()
        body = "<li>Code categories<ul>" + "".join(children) + "</ul></li>"
    else:
        own, child = (active, expired) if parent == "active" else (expired, active)
        nested = f"<ul><li>{child}</li></ul>"
        body = f"<li>{nested}{own}</li>" if reverse else f"<li>{own}{nested}</li>"
    rows = parse_status_article(monkeypatch, parser,
        f"<article><h2>Active Borderlands 4 SHiFT Codes</h2><ul>{body}</ul></article>")
    assert len(rows) == 2
    assert {entry["code"]: (entry["reward"], entry["expired"]) for entry in rows} == {
        A: ("3 Golden Keys", False), B: ("Vault Hunter Skin", True)}
    baseline = previous()
    for _ in range(2):
        tables = [[table(rows)]]
        merged = scraper.generateAutoshiftJSON(tables, baseline, True)
        visible = scraper.generateAutoshiftJSON(tables, baseline, False)[0]["codes"]
        assert [entry["code"] for entry in visible] == [A]
        baseline = json.loads(json.dumps(merged, default=str))


@pytest.mark.parametrize("parser", ["polygon", "ign"])
def test_nested_list_items_keep_enclosing_expired_section_context(monkeypatch, parser):
    rows = parse_status_article(monkeypatch, parser, f"""<article>
    <h2>Expired Borderlands 4 SHiFT Codes</h2><ul>
    <li>{A} (Key)<ul><li>{B} (Skin)</li></ul></li></ul></article>""")
    # Round 9: an owned expired section supplies positive metadata, not an
    # invitation to advertise the old active row through carry-forward.
    assert {entry["code"] for entry in rows} == {A, B}
    assert all(entry["expired"] for entry in rows)


@pytest.mark.parametrize("reverse", [False, True])
def test_polygon_owned_duplicates_merge_strong_active_and_expired_metadata_in_both_orders(monkeypatch, reverse):
    weak = f"<li>{A}</li>"
    strong = f"<li><s>{A}</s> (Vault Hunter Skin)</li>"
    first, second = (strong, weak) if reverse else (weak, strong)
    response(monkeypatch, f"""<h2>Active Borderlands 4 SHiFT Codes</h2>
    <ul>{first}</ul><h3>Cosmetic Codes</h3><ul>{second}</ul>
    <h2>Expired Borderlands 4 SHiFT Codes</h2><ul>
    <li>{B} (Expired-only fallback)</li><li>{A} (Unrelated expired reward)</li></ul>""", source="polygon")
    monkeypatch.setattr(scraper.requests, "get", Mock(side_effect=AssertionError("network forbidden")))
    # Round 9: keep bounded expired-only B; retain all old duplicate/reward guards.
    expected = [dict(code=A, reward="Vault Hunter Skin", expires="Unknown", expired=True),
                dict(code=B, reward="Expired-only fallback", expires="Unknown", expired=True)]
    assert scraper.scrape_polygon_bl4_codes(set()) == expected
    assert scraper.scrape_polygon_bl4_codes({A}) == expected[1:]
    assert scraper.scrape_polygon_bl4_codes({A, B}) == []


def test_polygon_duplicate_active_keeps_bounded_expired_evidence_without_fallback(monkeypatch):
    response(monkeypatch, f"""<h2 id="all-borderlands-4-shift-codes">All Borderlands 4 Shift codes</h2>
    <ul><li>{A} (Key)</li></ul><h2>Expired Borderlands 4 codes</h2><ul><li><s>{B}</s> (Key)</li></ul>""", source="polygon")
    # Round 9: excluded active duplicates cannot suppress an owned expired row.
    assert scraper.scrape_polygon_bl4_codes({A}) == [dict(code=B, reward="Key", expires="Unknown", expired=True)]


def test_polygon_scans_whole_active_section_not_unrelated_lists(monkeypatch):
    response(monkeypatch, f"""<h2 id="all-borderlands-4-shift-codes">All Borderlands 4 Shift codes</h2>
    <ul><li>{A} (Key)</li></ul><h3>Cosmetic codes</h3><ol><li>{B} (Skin)</li></ol>
    <h2>Borderlands 3 codes</h2><ul><li>{C} (Other game)</li></ul>""", source="polygon")
    assert [c["code"] for c in scraper.scrape_polygon_bl4_codes(set())] == [A, B]


@pytest.mark.parametrize("primary", [[], [table([row()], game="Borderlands 2")]])
def test_secondary_stands_alone_with_game_scoped_identity_and_provenance(monkeypatch, tmp_path, primary):
    found = lambda existing: [] if A in existing else [row()]
    result = isolated_main(monkeypatch, tmp_path, previous(), primary,
                           {"scrape_ign_bl4_codes": found})
    bl4 = [c for c in result[0]["codes"] if c["game"] == "Borderlands 4"]
    assert len(bl4) == 1
    assert bl4[0]["link"] == "https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes"


@pytest.mark.parametrize("source_expiry,marked,selected_expiry,origin", [
    ("Never", False, "Never", "ign"),
    ("Sept 11", False, "Sept 11", "ign"),
    ("Unknown", False, "Unknown", "primary"),
    ("???", False, "Unknown", "primary"),
    ("Unknown", True, "Unknown", "ign"),
    ("Never", True, "Never", "ign")])
def test_selected_expiry_provenance_includes_non_date_evidence_without_weak_link_takeover(
        monkeypatch, tmp_path, source_expiry, marked, selected_expiry, origin):
    parse_ign = scraper.scrape_ign_bl4_codes
    code_html = f"<s>{A}</s>" if marked else A
    response(monkeypatch, f"""<h2>Active Borderlands 4 SHiFT Codes</h2><table>
    <tr><th>SHiFT Code</th><th>Reward</th><th>Expires</th></tr>
    <tr><td>{code_html}</td><td>Unknown</td><td>{source_expiry}</td></tr></table>""", source="ign")
    primary = [table([dict(row(), reward="Primary Reward")])]
    result = isolated_main(monkeypatch, tmp_path, previous(), primary,
                           {"scrape_ign_bl4_codes": parse_ign})
    assert len(result[0]["codes"]) == 1
    merged = result[0]["codes"][0]
    assert (merged["reward"], merged["expires"], merged["expired"]) == (
        "Primary Reward", selected_expiry, marked)
    assert merged["link"] == ("https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes"
                              if origin == "ign" else primary[0]["sourceURL"])


def test_main_merges_later_metadata_before_deduplication(monkeypatch, tmp_path):
    primary = [table([dict(row(), reward="Unknown")])]
    result = isolated_main(monkeypatch, tmp_path, previous(), primary, {
        "scrape_ign_bl4_codes": lambda existing: [] if A in existing else [dict(row(), reward="Vault Hunter Skin", expired=True)],
        "scrape_xsmash_codes": lambda existing: [] if A in existing else [dict(row(), expires="2020-01-01T01:00:00+00:00")],
    })
    assert len(result[0]["codes"]) == 1
    code = result[0]["codes"][0]
    assert (code["reward"], code["expires"], code["expired"]) == ("Vault Hunter Skin", "2020-01-01T01:00:00+00:00", True)
    assert code["link"] == "https://xsmashx88x.github.io/bl4shiftcodes/"
    assert result[0]["meta"]["newcodecount"] == 1


def test_merged_expiration_does_not_depend_on_source_order_or_mutate_inputs():
    tables = [[table([row()]), table([dict(row(), expires="2020-01-01", expired=True)])]]
    snapshot = copy.deepcopy(tables)
    first = scraper.generateAutoshiftJSON(tables, previous(), True)[0]["codes"]
    second = scraper.generateAutoshiftJSON([list(reversed(tables[0]))], previous(), True)[0]["codes"]
    assert first == second
    assert first[0]["expired"] is True
    assert scraper.generateAutoshiftJSON(tables, previous(), False)[0]["codes"] == []
    assert tables == snapshot


@pytest.mark.parametrize("field,value", [("reward", "Corrected Skin"), ("expires", "2020-01-01"), ("expired", True), ("platform", "xbox"), ("link", "https://example.invalid/correct-source")])
def test_main_publishes_semantic_corrections_without_new_codes(monkeypatch, tmp_path, field, value):
    old = dict(row(), game="Borderlands 4", platform="universal", type="shift", archived="2019-01-01", link="https://example.invalid/primary")
    baseline = previous(old)
    primary = [table([row()], platform_authoritative=True)]
    if field == "platform":
        primary[0]["platform"] = value
    elif field == "link":
        primary[0]["sourceURL"] = value
    else:
        primary[0]["codes"][0][field] = value
    # Prepare the normal main harness, then exercise a wholly fake publisher.
    isolated_main(monkeypatch, tmp_path, baseline, primary)
    output = tmp_path / "data/shiftcodes.json"
    output.write_text(json.dumps(baseline))
    github, remote = fake_publisher(monkeypatch, baseline)
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    remote.update_file.assert_called_once()
    payload = json.loads(remote.update_file.call_args.args[2])
    assert payload[0]["meta"]["newcodecount"] == 0
    if field == "platform":
        # Owner Q3: adding a current scope is publishable, not deletion evidence.
        assert {entry["platform"] for entry in payload[0]["codes"]} == {"universal", value}
        assert old in payload[0]["codes"]
    else:
        assert all(c[field] == value for c in payload[0]["codes"])


def test_main_does_not_publish_timestamp_or_order_only_changes(monkeypatch, tmp_path):
    primary = [table([row(), row(B)])]
    baseline = isolated_main(monkeypatch, tmp_path, previous(), primary)
    baseline[0]["codes"].reverse()
    # Review round 1: representation/duplicate cleanup is not a timestamp-only change.
    baseline[0]["meta"]["generated"] = {"human": "old heartbeat"}
    output = tmp_path / "data/shiftcodes.json"
    output.write_text(json.dumps(baseline))
    github, remote = fake_publisher(monkeypatch, baseline)
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    remote.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    remote.update_file.assert_not_called()
    # A real correction MUST still publish, even on the next zero-new-code run.
    primary[0]["codes"][0]["reward"] = "Corrected reward"
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    github.return_value.get_repo.return_value.update_file.assert_called_once()


@pytest.mark.parametrize("corruption", ["trailing-space", "lowercase", "duplicate-tuple"])
def test_main_publishes_representation_cleanup_once_then_skips_unchanged(monkeypatch, tmp_path, corruption):
    primary = [table([row(), row(B)])]
    baseline = isolated_main(monkeypatch, tmp_path, previous(), primary)
    if corruption == "duplicate-tuple":
        baseline[0]["codes"].append(copy.deepcopy(baseline[0]["codes"][0]))
    else:
        baseline[0]["codes"][0]["code"] = A + " " if corruption == "trailing-space" else A.lower()
    _, remote = fake_publisher(monkeypatch, baseline)
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    remote.update_file.assert_called_once()
    payload = json.loads(remote.update_file.call_args.args[2])
    assert len(payload[0]["codes"]) == 2
    assert {entry["code"] for entry in payload[0]["codes"]} == {A, B}
    assert payload[0]["meta"]["newcodecount"] == 0
    # Emulate the completed publication, then run with the identical sources.
    remote.get_contents.return_value = SimpleNamespace(
        decoded_content=json.dumps(payload).encode(), path="shiftcodes.json", sha="after-cleanup")
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    assert remote.update_file.call_count == 1


@pytest.mark.parametrize("content", [None, "", "not json", "[]", '[null]', '{"codes":[]}'])
def test_local_baseline_bootstrap_uses_configured_path_with_warning(monkeypatch, tmp_path, caplog, content):
    output = tmp_path / "custom/history.json"
    if content is not None:
        output.parent.mkdir()
        output.write_text(content)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scraper, "DIRNAME", str(tmp_path))
    monkeypatch.setattr(scraper, "SHIFTCODESJSONPATH", str(output))
    monkeypatch.setattr(scraper, "webpages", [scraper.webpages[0]])
    monkeypatch.setattr(scraper, "scrape_codes", lambda page: [table([row()])])
    for name in ["scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"]:
        monkeypatch.setattr(scraper, name, lambda existing: [])
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert json.loads(output.read_text())[0]["codes"][0]["code"] == A
    assert "baseline" in caplog.text.lower()
    assert not (tmp_path / "data/shiftcodes.json").exists()


@pytest.mark.parametrize("content", [None, "not json", "[]", '[{"codes":null}]'])
def test_publish_requires_valid_remote_history_even_if_local_history_is_invalid(monkeypatch, tmp_path, content):
    (tmp_path / "data").mkdir()
    output = tmp_path / "data/shiftcodes.json"
    if content is not None:
        output.write_text(content)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scraper, "DIRNAME", str(tmp_path))
    fetch = Mock(return_value=[])
    monkeypatch.setattr(scraper, "scrape_codes", fetch)
    for name in ["scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"]:
        monkeypatch.setattr(scraper, name, lambda existing: [])
    github = Mock()
    remote = github.return_value.get_repo.return_value
    remote.get_contents.return_value = SimpleNamespace(
        decoded_content=content.encode() if content is not None else None,
        path="shiftcodes.json", sha="inert")
    monkeypatch.setattr(scraper, "Github", github)
    with pytest.raises((ValueError, RuntimeError), match="baseline"):
        scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    fetch.assert_not_called()
    remote.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    remote.update_file.assert_not_called()
    assert output.read_text() == content if content is not None else not output.exists()


def workflow_baseline_script():
    workflow = (Path(__file__).parents[1] / ".github/workflows/scrape.yml").read_text()
    block = workflow.split("      - name: Ensure data/shiftcodes.json is present for scraper\n", 1)[1].split("      - name:", 1)[0]
    run = block.split("        run: |\n", 1)[1]
    # The block scalar ends at the first less-indented line (e.g. a comment above the next step).
    lines = itertools.takewhile(lambda line: not line.strip() or line.startswith(" " * 10), run.splitlines())
    script = "\n".join(line[10:] for line in lines)
    return workflow, re.sub(r"\$\{\{.*?\}\}", "unused", script)


@pytest.mark.parametrize("download", ["failure", "no-file", "malformed", "empty-array"])
def test_workflow_baseline_failure_is_fail_closed(tmp_path, download):
    import subprocess
    workflow, script = workflow_baseline_script()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "curl"
    payload = "not json" if download == "malformed" else "[]"
    # "no-file": curl 8.18 exits 0 without writing anything when Retry-After exceeds --retry-max-time.
    behaviour = {"failure": "exit 22\n", "no-file": "exit 0\n"}.get(
        download, f"printf '%s' '{payload}' > data/shiftcodes.json\n")
    stub.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > curl-args\n" + behaviour)
    stub.chmod(0o755)
    result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path,
                            env=dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ["PATH"]), capture_output=True, text=True)
    assert result.returncode != 0, result.stdout + result.stderr
    if download in ("failure", "no-file"):
        assert "refusing to erase history" in result.stdout
        assert "Downloaded" not in result.stdout
    assert '40 * * * *' in workflow
    # Retries stay bounded in count and time. Seven wait 1+2+...+64 = 127 s (issue #36); an eighth
    # would add 128 s, because curl checks --retry-max-time before a wait, not after it.
    args = (tmp_path / "curl-args").read_text().splitlines()
    assert args[args.index("--retry") + 1] == "7"
    assert args[args.index("--retry-max-time") + 1] == "180"
    assert args[args.index("--connect-timeout") + 1] == "10"
    assert args[args.index("--max-time") + 1] == "30"
    assert "--retry-connrefused" in args


@pytest.mark.parametrize("statuses, retry_after, succeeds, requests_made", [
    ([503, 200], None, True, 2),  # issue #34: one brief 503 must not cost the hourly run
    # Issue #36: a longer 503 spell. "Retry-After: 1" replaces curl's doubling waits, so all seven
    # retries take 7 s here instead of 127 s.
    ([503] * 7 + [200], "1", True, 8),
    ([503], "1", False, 8),  # an outage that outlasts the retries still fails closed
    ([503, 200], "3600", False, 1),  # a wait beyond --retry-max-time fails now instead of hanging the job
    ([404, 200], None, False, 1),  # a missing baseline is permanent: no retry, fail closed
])
def test_workflow_baseline_download_retries_only_transient_errors(tmp_path, statuses, retry_after, succeeds, requests_made):
    """Runs the workflow step with the real curl against a local server."""
    import shutil
    import subprocess
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    if shutil.which("curl") is None:
        pytest.skip("curl is not installed")
    baseline = json.dumps(previous(row())).encode()
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status = statuses[min(len(seen), len(statuses) - 1)]
            seen.append(self.path)
            body = baseline if status == 200 else b"error"
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            if retry_after and status != 200:
                self.send_header("Retry-After", retry_after)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    _, script = workflow_baseline_script()
    server = HTTPServer(("127.0.0.1", 0), Handler)
    host = "https://raw.githubusercontent.com"
    assert host in script
    script = script.replace(host, f"http://127.0.0.1:{server.server_port}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, timeout=60,
                                env=dict(os.environ, NO_PROXY="*", no_proxy="*"), capture_output=True, text=True)
    finally:
        server.shutdown()
        server.server_close()
    assert (result.returncode == 0) is succeeds, result.stdout + result.stderr
    assert seen == ["/unused/unused/refs/heads/main/shiftcodes.json"] * requests_made
    output = tmp_path / "data/shiftcodes.json"
    if succeeds:
        assert output.read_bytes() == baseline
    else:
        assert "refusing to erase history" in result.stdout


@pytest.mark.parametrize("parser", ["scrape_ign_bl4_codes", "scrape_xsmash_codes"])
def test_secondary_inpage_duplicates_merge_stronger_metadata(monkeypatch, parser):
    if parser == "scrape_ign_bl4_codes":
        html = f"""<h2>Active Borderlands 4 SHiFT codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>
        <tr><td>{A}</td><td>Unknown</td></tr></table><h2>Expired SHiFT codes</h2>
        <table><tr><th>SHiFT Code</th><th>Reward</th><th>Expires</th></tr>
        <tr><td>{A}</td><td>Skin</td><td>2020-01-01T00:00:00+00:00</td></tr></table>"""
    else:
        html = f"""<script>const GOLD_KEYS_DATA = [{{code:'{A}',title:'Unknown'}}];
        const SKINS_DATA = [{{code:'{A}',title:'Skin',expires:createDate(2020,1,1)}}];</script>"""
    response(monkeypatch, html, source="ign" if parser == "scrape_ign_bl4_codes" else None)
    rows = getattr(scraper, parser)(set())
    assert len(rows) == 1
    assert (rows[0]["reward"], rows[0]["expires"], rows[0]["expired"]) == ("Skin", "2020-01-01T00:00:00+00:00", True)


def test_permanent_expiry_metadata_is_not_lost_to_unknown():
    tables = [[table([row()]), table([dict(row(), expires="Never")])]]
    prior = dict(row(), game="Borderlands 4", platform="universal", expires="Never")
    result = scraper.generateAutoshiftJSON(tables, previous(prior), True)
    assert result[0]["codes"][0]["expires"] == "Never"


def test_carried_duplicate_history_preserves_strong_expiration():
    weak = dict(row(), game="Borderlands 4", platform="universal", archived="2025-01-01")
    strong = dict(weak, expired=True, expires="2020-01-01", archived="2019-01-01")
    result = previous()
    scraper.carry_forward_previous_codes(result, previous(weak, strong), True)
    assert len(result[0]["codes"]) == 1
    assert result[0]["codes"][0]["expired"] is True
    assert result[0]["codes"][0]["expires"] == "2020-01-01"
    assert result[0]["codes"][0]["archived"] == "2019-01-01"


def test_xsmash_logs_candidates_not_newly_published_codes(monkeypatch, caplog):
    response(monkeypatch, f"<script>const GOLD_KEYS_DATA = [{{code:'{A}',title:'Skin'}}];</script>")
    scraper.scrape_xsmash_codes(set())
    assert "relative to other sources" in caplog.text
    assert "not newly published" in caplog.text


def test_failed_publish_keeps_baseline_for_retry(monkeypatch, tmp_path):
    primary = [table([row()])]
    baseline = isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    original = output.read_text()
    primary[0]["codes"][0]["reward"] = "Corrected Skin"
    github, remote = fake_publisher(monkeypatch, baseline)
    remote.update_file.side_effect = RuntimeError("offline publication failure")
    with pytest.raises(RuntimeError, match="offline publication failure"):
        scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    assert output.read_text() == original
    remote.update_file.side_effect = None
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    assert remote.update_file.call_count == 2
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Corrected Skin"


@pytest.mark.parametrize("mode", [0o644, 0o640])
def test_atomic_replacement_preserves_existing_posix_mode(monkeypatch, tmp_path, mode):
    import stat
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    output.chmod(mode)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
    assert stat.S_IMODE(output.stat().st_mode) == mode


def test_new_atomic_output_has_public_read_mode(monkeypatch, tmp_path):
    import stat
    isolated_main(monkeypatch, tmp_path, previous(), [table([row()])])
    output = tmp_path / "data/shiftcodes.json"
    output.unlink()
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert scraper.valid_baseline(json.loads(output.read_text()))
    assert stat.S_IMODE(output.stat().st_mode) == 0o644


def test_failed_tempfile_mode_change_preserves_target_and_cleans_only_own_file(monkeypatch, tmp_path):
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    output.chmod(0o640)
    original = output.read_bytes()
    unrelated = output.with_name(".shiftcodes.json.another-writer.tmp")
    unrelated.write_text("another writer's pending bytes")
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    pending_paths = []
    def fail_chmod(fd, mode):
        # Round 13: mode is applied through the open descriptor, not the swappable path.
        pending = Path(os.readlink(f"/proc/self/fd/{fd}"))
        pending_paths.append(pending.resolve())
        assert pending.parent.resolve() == output.parent.resolve()
        assert mode == 0o640
        assert json.loads(pending.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
        raise OSError("offline chmod failure")
    monkeypatch.setattr(scraper.os, "fchmod", fail_chmod)
    original_replace = Path.replace
    replacements = []
    def replace(pending, target):
        replacements.append((pending, target))
        return original_replace(pending, target)
    monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(OSError, match="offline chmod failure"):
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert replacements == []
    assert len(pending_paths) == 1 and not pending_paths[0].exists()
    assert output.read_bytes() == original
    assert output.stat().st_mode & 0o7777 == 0o640
    assert unrelated.read_text() == "another writer's pending bytes"


def test_concurrent_local_writers_use_distinct_closed_tempfiles_and_atomic_replacements(monkeypatch, tmp_path):
    import tempfile
    import threading
    baseline = isolated_main(monkeypatch, tmp_path, previous(), [table([row()])])
    output = tmp_path / "data/shiftcodes.json"
    monkeypatch.setattr(scraper, "scrape_codes", lambda page: [table([
        dict(row(), reward=threading.current_thread().name)
    ])] if page["game"] == "Borderlands 4" else [])
    original_factory = tempfile.NamedTemporaryFile
    handles = []
    def tracked_tempfile(*args, **kwargs):
        handle = original_factory(*args, **kwargs)
        handles.append(handle)
        return handle
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", tracked_tempfile)
    original_replace = Path.replace
    ready = threading.Barrier(2)
    first_replaced = threading.Event()
    paths, observed, failures = [], [], []
    def replace(pending, target):
        if Path(target).resolve() != output.resolve():
            return original_replace(pending, target)
        paths.append(pending.resolve())
        assert pending.parent.resolve() == output.parent.resolve()
        assert all(handle.closed for handle in handles if Path(handle.name).resolve() == pending.resolve())
        observed.append(json.loads(output.read_text()))
        ready.wait(timeout=5)
        if threading.current_thread().name == "writer-b":
            assert first_replaced.wait(timeout=5)
        result = original_replace(pending, target)
        observed.append(json.loads(output.read_text()))
        if threading.current_thread().name == "writer-a":
            first_replaced.set()
        return result
    monkeypatch.setattr(Path, "replace", replace)
    def run():
        try:
            scraper.main(SimpleNamespace(user=None, repo=None, token=None))
        except BaseException as error:
            failures.append(error)
    threads = [threading.Thread(target=run, name=name) for name in ["writer-a", "writer-b"]]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert not failures, failures
    assert len(paths) == len(set(paths)) == 2
    assert len(handles) == 2 and all(handle.closed for handle in handles)
    assert all(not pending.exists() for pending in paths)
    assert all(scraper.valid_baseline(document) for document in observed)
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "writer-b"


@pytest.mark.parametrize("error_name", ["EBUSY", "EACCES", "ENOSPC"])
def test_atomic_replace_os_errors_preserve_target_with_busy_mount_guidance(monkeypatch, tmp_path, error_name):
    import errno
    import stat
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    output.chmod(0o640)
    original = output.read_bytes()
    unrelated = output.with_name(".shiftcodes.json.another-writer.tmp")
    unrelated.write_text("another writer's pending bytes")
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    failure = OSError(getattr(errno, error_name), "injected replacement failure", str(output))
    pending_paths = []
    def fail_replace(pending, target):
        pending_paths.append(pending.resolve())
        assert json.loads(pending.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
        raise failure
    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError) as raised:
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert raised.value.errno == getattr(errno, error_name)
    if error_name == "EBUSY":
        assert "mount parent data directory rather than JSON file" in str(raised.value)
    else:
        assert raised.value is failure
    assert output.read_bytes() == original
    assert stat.S_IMODE(output.stat().st_mode) == 0o640
    assert len(pending_paths) == 1 and not pending_paths[0].exists()
    assert unrelated.read_text() == "another writer's pending bytes"


def test_failed_atomic_replace_cleans_only_own_tempfile(monkeypatch, tmp_path):
    isolated_main(monkeypatch, tmp_path, previous(), [table([row()])])
    output = tmp_path / "data/shiftcodes.json"
    original = output.read_bytes()
    unrelated = output.with_name(".shiftcodes.json.another-writer.tmp")
    unrelated.write_text("another invocation's pending bytes")
    pending_paths = []
    def fail_replace(pending, target):
        pending_paths.append(pending.resolve())
        assert pending.read_text()
        raise OSError("offline replacement failure")
    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="offline replacement failure"):
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert len(pending_paths) == 1
    assert not pending_paths[0].exists()
    assert output.read_bytes() == original
    assert unrelated.read_text() == "another invocation's pending bytes"


def test_unavailable_publisher_does_not_consume_correction(monkeypatch, tmp_path):
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    original = output.read_text()
    primary[0]["codes"][0]["reward"] = "Corrected Skin"
    monkeypatch.setattr(scraper, "Github", None)
    fetches = []
    for name in ["scrape_codes", "scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"]:
        fetch = Mock(return_value=[])
        fetches.append(fetch)
        monkeypatch.setattr(scraper, name, fetch)
    with pytest.raises(RuntimeError, match="PyGithub is not installed"):  # nonzero CLI exit, not a silent no-op
        scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    for fetch in fetches:
        fetch.assert_not_called()
    assert output.read_text() == original


def test_secondary_universal_mapping_preserves_known_scope_when_primary_missing(monkeypatch, tmp_path):
    old = dict(row(), game="Borderlands 4", platform="xbox", type="shift", archived="2019-01-01", link="old")
    result = isolated_main(monkeypatch, tmp_path, previous(old), [], {"scrape_ign_bl4_codes": lambda existing: [row()]})
    # Owner Q1/Q3: generic fallback is not evidence that Xbox history is invalid.
    assert [e["platform"] for e in result[0]["codes"]] == ["xbox"]
    assert result[0]["codes"][0]["archived"] == old["archived"]
    assert result[0]["meta"]["newcodecount"] == 0


def test_other_game_header_is_rejected_inside_supported_article(monkeypatch):
    response(monkeypatch, f"""<article><h1>Borderlands 2</h1><h2>Special Event Codes</h2>
    <table><tr><th>Borderlands 3 SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>Skin</td></tr></table>
    <h2>Borderlands 99 SHiFT Codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>
    <tr><td>{B}</td><td>Other game</td></tr></table></article>""")
    assert scraper.scrape_codes(dict(game="Borderlands 2", sourceURL="https://example.invalid")) == []


def test_carried_code_shaped_expiry_is_unknown_not_preserved_corruption():
    old = dict(row(), game="Borderlands 4", platform="universal", expires=A, expired=True)
    output = previous()
    scraper.carry_forward_previous_codes(output, previous(old), True)
    assert output[0]["codes"][0]["expires"] == "Unknown"
    assert output[0]["codes"][0]["expired"] is True


def test_cached_excerpt_main_reconciliation_against_published_history(monkeypatch, tmp_path):
    fixtures = Path(__file__).parent / "fixtures"
    baseline = json.loads((fixtures / "published-v2-excerpt.json").read_text())
    layout_names = ["borderlands-4-layout.html", "borderlands-game-of-the-year-edition-layout.html",
                    "borderlands-2-layout.html", "borderlands-3-layout.html",
                    "borderlands-the-pre-sequel-layout.html", "tiny-tina-s-wonderlands-layout.html"]
    pages = {page["sourceURL"]: (fixtures / name).read_text() for page, name in zip(scraper.webpages, layout_names)}
    pages["https://www.polygon.com/borderlands-4-active-shift-codes-redeem/"] = "<article>No candidates</article>"
    pages["https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes"] = supplement_fragment(
        "ign", (fixtures / "ign-sections.html").read_text())
    pages["https://xsmashx88x.github.io/bl4shiftcodes/"] = """<script>const GOLD_KEYS_DATA = [{
       code:'CS5BT-STF9R-B9KSW-ZBJ33-BZHZF',title:'1 Gold Key',expires:createDate(2026,10,30,7,25,0,1)}];</script>"""
    seen = []
    def fetch(url):
        seen.append(url)
        return SimpleNamespace(content=pages[url].encode(), text=pages[url], status_code=200)
    monkeypatch.setattr(scraper, "fetch_source_page", fetch)
    monkeypatch.setattr(scraper.requests, "get", Mock(side_effect=AssertionError("network forbidden")))
    monkeypatch.setattr(scraper, "Github", Mock(side_effect=AssertionError("publication forbidden")))
    monkeypatch.setattr(scraper, "DIRNAME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    output = tmp_path / "data/shiftcodes.json"
    output.write_text(json.dumps(baseline))
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    result = json.loads(output.read_text())
    rows = result[0]["codes"]
    bypair = {}
    for e in rows:
        bypair.setdefault((e["game"], e["code"]), []).append(e)
    pc_pair = ("Borderlands 2", "WBK3T-BKW6T-TXTRK-JTTBT-C6BS5")
    assert {e["platform"] for e in bypair[pc_pair]} == {"steam", "epic"}
    old = next(e for e in baseline[0]["codes"] if (e["game"], e["code"]) == pc_pair)
    assert all(e["archived"] == old["archived"] for e in bypair[pc_pair])
    generic_pair = ("Borderlands The Pre-Sequel", "SXFBT-39953-J33TT-3T333-KSHW6")
    assert {e["platform"] for e in bypair[generic_pair]} == {"universal"}
    expired = bypair[("Borderlands 4", "JZF3T-T36HB-KX3BK-33J33-HTS3Z")][0]
    assert expired["expired"] is True and "ign.com" in expired["link"]
    assert bypair[("Borderlands 4", "3SX3J-3XZ55-CR33C-JBBJT-XH395")][0]["reward"] == '"Mint Chipset" Vault Hunter Skin'
    assert bypair[("Borderlands 4", "CS5BT-STF9R-B9KSW-ZBJ33-BZHZF")][0]["expires"] == "2026-10-30T06:25:00+00:00"
    oldpairs = {(e["game"], e["code"].strip().upper()) for e in baseline[0]["codes"]}
    assert oldpairs <= bypair.keys()
    assert len(rows) == len({(e["game"], e["code"], e["platform"]) for e in rows})
    assert all(re.fullmatch(r"[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}", e["code"]) for e in rows)
    assert result[0]["meta"]["version"] == "2"
    assert len(seen) == len(set(seen)) == 9


@pytest.mark.parametrize("code_html,valid", [
    ("AAAAA-<span>BBBBB</span>-CCCCC-DDDDD-EEEEE", True),
    ("<b>AAAAA-</b><span>BBBBB</span>-CCCCC-DDDDD-<a>EEEEE</a>", True),
    (" \nAAAAA-<span>BBBBB</span>-CCCCC-DDDDD-EEEEE\n ", True),
    ("AAAAA- <span>BBBBB</span>-CCCCC-DDDDD-EEEEE", False),
    ("AAAAA-<span> BBBBB</span>-CCCCC-DDDDD-EEEEE", False),
    ("AAAAA-<span>BBBBB </span>-CCCCC-DDDDD-EEEEE", False),
    ("AAAAA-BB BBB-CCCCC-DDDDD-EEEEE", False)])
def test_mentalmars_inline_code_markup_preserves_literal_text_and_reward_spacing(monkeypatch, code_html, valid):
    response(monkeypatch, f"""<article><h2>Borderlands 4 Active SHiFT Codes</h2>
    <table><tr><th>Borderlands 4 SHiFT Code</th><th>Reward</th></tr>
    <tr><td>{code_html}</td><td>3 <span>Golden</span> Keys</td></tr></table></article>""", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    parsed = tables[0]["codes"][0]
    assert parsed["reward"] == "3 Golden Keys"
    if valid:
        assert parsed["code"] == A
    else:
        assert scraper.canonical_code(parsed["code"]) is None
    result = scraper.generateAutoshiftJSON([tables], previous(), True)
    assert [entry["code"] for entry in result[0]["codes"]] == ([A] if valid else [])
    assert result[0]["meta"]["newcodecount"] == int(valid)


def scoped_source_main(monkeypatch, tmp_path, *, primary="", ign="", polygon="", baseline=None):
    """Exercise real source classification and main with only offline HTML responses."""
    pages = {page["sourceURL"]: mentalmars_document(
        "<article><h1>" + page["game"] + " SHiFT Codes</h1>"
        + (primary if page["game"] == "Borderlands 4" else "") + "</article>", url=page["sourceURL"])
        for page in scraper.webpages}
    pages["https://www.polygon.com/borderlands-4-active-shift-codes-redeem/"] = supplement_page("polygon", polygon)
    pages["https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes"] = supplement_page("ign", ign)
    pages["https://xsmashx88x.github.io/bl4shiftcodes/"] = "<script>const GOLD_KEYS_DATA = []; const SKINS_DATA = [];</script>"
    seen = []
    def fetch(url):
        seen.append(url)
        return SimpleNamespace(content=pages[url].encode(), text=pages[url], status_code=200, url=url)
    monkeypatch.setattr(scraper, "fetch_source_page", fetch)
    monkeypatch.setattr(scraper.requests, "get", Mock(side_effect=AssertionError("network forbidden")))
    monkeypatch.setattr(scraper, "Github", Mock(side_effect=AssertionError("publication forbidden")))
    output = tmp_path / "codes.json"
    output.write_text(json.dumps(baseline if baseline is not None else previous()))
    monkeypatch.setattr(scraper, "SHIFTCODESJSONPATH", str(output))
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert len(seen) == len(set(seen)) == 9
    return json.loads(output.read_text())


def scope_section(heading, reward, *, kind="li", struck=False, anchor=False):
    code = f"<s>{A}</s>" if struck else A
    title = f"<h2{' id=\"all-borderlands-4-shift-codes\"' if anchor else ''}>{heading}</h2>"
    if kind == "li":
        return title + f"<ul><li>{code} ({reward})</li></ul>"
    return title + f"<table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{code}</td><td>{reward}</td></tr></table>"


@pytest.mark.parametrize("source,kind", [("ign", "li"), ("ign", "tr"), ("polygon", "li")])
@pytest.mark.parametrize("primary_pc", [False, True])
def test_real_secondary_expired_xbox_context_never_expires_pc_or_becomes_universal(monkeypatch, tmp_path, source, primary_pc, kind):
    primary = scope_section("PC SHiFT Codes", "PC Skin", kind="tr") if primary_pc else ""
    body = scope_section("Expired Xbox SHiFT Codes", "Xbox Skin", kind=kind, anchor=True)
    result = scoped_source_main(monkeypatch, tmp_path, primary=primary, **{source: body})
    byplatform = {entry["platform"]: entry for entry in result[0]["codes"]}
    assert set(byplatform) == ({"steam", "epic", "xbox"} if primary_pc else {"xbox"})
    assert byplatform["xbox"]["expired"] is True
    assert byplatform["xbox"]["reward"] == "Xbox Skin"
    assert source in byplatform["xbox"]["link"]
    if primary_pc:
        assert all(not byplatform[platform]["expired"] and byplatform[platform]["reward"] == "PC Skin"
                   and "mentalmars.com" in byplatform[platform]["link"] for platform in ("steam", "epic"))
    assert all(set(entry) == {"code", "type", "game", "platform", "reward", "archived", "expires", "expired", "link"}
               for entry in byplatform.values())


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("reverse", [False, True])
def test_real_secondary_duplicate_code_is_merged_only_within_owned_platform_scope(monkeypatch, tmp_path, source, reverse):
    pc = scope_section("Active PC SHiFT Codes", "PC Skin", anchor=True)
    xbox = scope_section("Active Xbox SHiFT Codes", "Xbox Skin", struck=True)
    body = xbox + pc if reverse else pc + xbox
    response(monkeypatch, supplement_page(source, body))
    parse = getattr(scraper, "scrape_" + source + "_bl4_codes")
    candidates = parse(set())
    assert len(candidates) == 2
    assert parse({A}) == []  # Legacy exclusion remains per-code, not per-scope.
    result = scoped_source_main(monkeypatch, tmp_path, **{source: body})
    byplatform = {entry["platform"]: entry for entry in result[0]["codes"]}
    assert set(byplatform) == {"steam", "epic", "xbox"}
    assert all((byplatform[platform]["expired"], byplatform[platform]["reward"]) == (False, "PC Skin")
               for platform in ("steam", "epic"))
    assert (byplatform["xbox"]["expired"], byplatform["xbox"]["reward"]) == (True, "Xbox Skin")


@pytest.mark.parametrize("source", ["primary", "ign", "polygon"])
@pytest.mark.parametrize("label,expected", [
    ("Steam", {"steam"}), ("Epic", {"epic"}),
    ("PC (Steam)", {"steam"}), ("PC (Epic)", {"epic"}),
    ("Steam + Epic", {"steam", "epic"}), ("Steam and Xbox", {"steam", "xbox"}),
    ("PC + Xbox", {"steam", "epic", "xbox"}),
    ("Xbox", {"xbox"}), ("PlayStation", {"Playstation"}), ("PC", {"steam", "epic"})])
def test_owned_platform_heading_emits_exact_store_or_partial_group(monkeypatch, tmp_path, source, label, expected):
    body = scope_section(label + " SHiFT Codes", "Scoped Skin", kind="tr" if source == "primary" else "li", anchor=True)
    result = scoped_source_main(monkeypatch, tmp_path, **{source: body})
    assert {entry["platform"] for entry in result[0]["codes"]} == expected
    assert all(isinstance(entry["platform"], str) and set(entry) == {
        "code", "type", "game", "platform", "reward", "archived", "expires", "expired", "link"}
        for entry in result[0]["codes"])


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("reverse", [False, True])
def test_owned_active_steam_and_expired_xbox_occurrences_stay_independent_through_main(monkeypatch, tmp_path, source, reverse):
    steam = scope_section("Active Steam SHiFT Codes", "Steam Skin", anchor=True)
    xbox = scope_section("Expired Xbox SHiFT Codes", "Xbox Skin")
    body = xbox + steam if reverse else steam + xbox
    prior = None
    for run in range(2):
        output = scoped_source_main(monkeypatch, tmp_path, baseline=prior, **{source: body})
        entries = {entry["platform"]: entry for entry in output[0]["codes"]}
        assert set(entries) == {"steam", "xbox"}
        assert (entries["steam"]["expired"], entries["steam"]["reward"]) == (False, "Steam Skin")
        assert (entries["xbox"]["expired"], entries["xbox"]["reward"]) == (True, "Xbox Skin")
        assert output[0]["meta"]["newcodecount"] == (1 if run == 0 else 0)
        prior = output


@pytest.mark.parametrize("store,expected", [("Steam", {"steam"}), ("Epic", {"epic"}), ("PC (Steam)", {"steam"})])
def test_dedicated_store_child_outranks_generic_all_platform_title(monkeypatch, tmp_path, store, expected):
    body = ("<h1>Borderlands 4 SHiFT Codes for PC, Xbox and PlayStation</h1>"
            + scope_section("Permanent Codes", "Generic Skin", kind="tr")
            + scope_section("Permanent Codes", "Other Skin", kind="tr").replace(A, B)
            + scope_section(store + " SHiFT Codes", "Store Skin", kind="tr"))
    output = scoped_source_main(monkeypatch, tmp_path, primary=body)
    assert {entry["platform"] for entry in output[0]["codes"] if entry["code"] == A} == expected
    assert {entry["platform"] for entry in output[0]["codes"] if entry["code"] == B} == {"universal"}


@pytest.mark.parametrize("label,expected", [("Steam + Xbox", {"steam", "xbox"}), ("PC + Xbox", {"steam", "epic", "xbox"})])
def test_actual_group_heading_confirms_flat_named_scopes_without_consuming_supported_audit_lineage(monkeypatch, label, expected):
    catalog = json.loads((Path(scraper.__file__).parent / "audit-platform-repairs.json").read_text())
    group = next(group for group in catalog["repairs"] if set(group["replacement_platforms"]) == {"steam", "epic"}
                 and group["invalid_history"][0]["platform"] == "xbox")
    page = next(page for page in scraper.webpages if page["game"] == group["game"])
    html = "<article><h1>" + group["game"] + " SHiFT Codes</h1>" + scope_section(label + " SHiFT Codes", "Scoped Skin", kind="tr").replace(A, group["code"]) + "</article>"
    response(monkeypatch, mentalmars_document(html, url=page["sourceURL"]))
    tables = [scraper.scrape_codes(page)]
    pair = (group["game"], group["code"])
    assert scraper.current_named_platforms(tables).get(pair, set()) == expected
    old = dict(row(group["code"]), type="shift", game=group["game"], **group["invalid_history"][0])
    prior = previous(old)
    output = scraper.generateAutoshiftJSON(tables, prior, True)
    scraper.carry_forward_previous_codes(output, prior, True, platform_mappings=scraper.authoritative_platforms(tables))
    assert {entry["platform"] for entry in output[0]["codes"]} == expected
    assert output[0]["meta"]["newcodecount"] == 0
    assert all(entry["archived"] == old["archived"] for entry in output[0]["codes"])


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("style", ["postfix", "subsection"])
@pytest.mark.parametrize("label,expected", [("Steam", {"steam"}), ("PC (Steam)", {"steam"}), ("Steam + Xbox", {"steam", "xbox"})])
def test_owned_store_scope_survives_postfix_and_bounded_platform_subsection(monkeypatch, tmp_path, source, style, label, expected):
    if style == "postfix":
        body = scope_section("Active SHiFT Codes for " + label, "Scoped Skin", anchor=True)
    else:
        body = ("<h2 id='all-borderlands-4-shift-codes'>All Active Borderlands 4 SHiFT Codes</h2>"
                + "<h3>" + label + "</h3><ul><li>" + A + " (Scoped Skin)</li></ul>")
    result = scoped_source_main(monkeypatch, tmp_path, **{source: body})
    assert {entry["platform"] for entry in result[0]["codes"]} == expected


# Post-GREEN compatibility guards: these are not claimed as regression REDs.
@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("label,blocked", [("Steam + Xbox", {"steam", "xbox"}),
                                         ("PC + Xbox", {"steam", "epic", "xbox"}),
                                         ("Steam + Epic", {"steam", "epic"})])
def test_group_expiry_applies_only_to_its_expanded_atoms_guard(monkeypatch, tmp_path, source, label, blocked):
    primary = scope_section("PC SHiFT Codes", "PC Skin", kind="tr")
    result = scoped_source_main(monkeypatch, tmp_path, primary=primary,
                                **{source: scope_section("Expired " + label + " SHiFT Codes", "Scoped Skin", anchor=True)})
    byplatform = {entry["platform"]: entry for entry in result[0]["codes"]}
    assert set(byplatform) == {"steam", "epic"} | blocked
    assert {platform for platform, entry in byplatform.items() if entry["expired"]} == blocked


@pytest.mark.parametrize("source", ["ign", "polygon"])
def test_generic_secondary_row_shape_and_code_exclusion_remain_compatible_guard(monkeypatch, source):
    body = scope_section("All Active Borderlands 4 SHiFT Codes", "Generic Skin", anchor=True)
    response(monkeypatch, supplement_page(source, body))
    parse = getattr(scraper, "scrape_" + source + "_bl4_codes")
    assert parse(set()) == [dict(code=A, reward="Generic Skin", expires="Unknown", expired=False)]
    assert parse({A}) == []


@pytest.mark.parametrize("source", ["ign", "polygon"])
def test_pc_alias_and_both_named_storefronts_share_one_candidate_scope_guard(monkeypatch, source):
    body = (scope_section("Active PC SHiFT Codes", "Unknown", anchor=True)
            + scope_section("Expired Steam + Epic SHiFT Codes", "Store Skin"))
    response(monkeypatch, supplement_page(source, body))
    candidates = getattr(scraper, "scrape_" + source + "_bl4_codes")(set())
    assert len(candidates) == 1
    assert candidates[0]["reward"] == "Store Skin" and candidates[0]["expired"] is True


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("as_datetime", [False, True])
@pytest.mark.parametrize("prior_archive", [None, "2026-12-18T20:00:00Z"])
def test_cold_multiscope_archive_is_game_code_wide_and_warm_records_are_identical(reverse, as_datetime, prior_archive):
    steam_time = "2026-12-17T20:00:00Z"
    xbox_time = "2026-12-17T20:00:01Z"
    if as_datetime:
        steam_time = datetime.fromisoformat(steam_time)
        xbox_time = datetime.fromisoformat(xbox_time)
    steam = dict(table([dict(row(), reward="Steam Skin")], "steam", platform_authoritative=True, platform_explicit=True), archived=steam_time)
    xbox = dict(table([dict(row(), reward="Xbox Skin", expired=True)], "xbox", platform_authoritative=True, platform_explicit=True), archived=xbox_time)
    invalid = dict(table([row("not-a-valid-code")]), archived="1900-01-01T00:00:00Z")
    tables = [[xbox, steam, invalid] if reverse else [steam, xbox, invalid]]
    baseline = previous() if prior_archive is None else previous(dict(
        row(), type="shift", game="Borderlands 4", platform="Playstation", archived=prior_archive, link="history"))
    original_tables, original_history = copy.deepcopy(tables), copy.deepcopy(baseline)
    first = scraper.generateAutoshiftJSON(tables, baseline, True)
    expected = steam_time if prior_archive is None else prior_archive
    assert {entry["platform"] for entry in first[0]["codes"]} == {"steam", "xbox"}
    assert [entry["archived"] for entry in first[0]["codes"]] == [expected, expected]
    if as_datetime and prior_archive is None:
        assert all(entry["archived"] is steam_time for entry in first[0]["codes"])
    assert first[0]["meta"]["newcodecount"] == (1 if prior_archive is None else 0)
    first_snapshot = copy.deepcopy(first)
    warm = scraper.generateAutoshiftJSON(tables, first, True)
    assert warm[0]["codes"] == first[0]["codes"]
    assert warm[0]["meta"]["newcodecount"] == 0
    assert first == first_snapshot and tables == original_tables and baseline == original_history


def catalog_history_run(tables, baseline):
    output = scraper.generateAutoshiftJSON(tables, baseline, True)
    scraper.carry_forward_previous_codes(output, baseline, True,
        platform_mappings=scraper.authoritative_platforms(tables), confirmed_platforms=scraper.current_named_platforms(tables))
    return output


def catalog_lineage_fixture(code="5BW3B-F96CT-KXJFK-TB3B3-39BWZ"):
    facts = json.loads((Path(scraper.__file__).parent / "audit-platform-repairs.json").read_text())
    group = next(group for group in facts["repairs"] if group["code"] == code)
    old = [dict(row(code), type="shift", game=group["game"], **lineage) for lineage in group["invalid_history"]]
    return group, old


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("duplicate_audited", [False, True])
def test_partial_projection_preserves_audit_archive_and_link_until_complete_repair(reverse, duplicate_audited):
    group, old = catalog_lineage_fixture()
    legitimate = dict(old[0], platform="steam", archived="2000-01-01T00:00:00Z", link="https://example.invalid/steam-history")
    baseline = previous(old[0], legitimate)
    if duplicate_audited:
        baseline[0]["codes"].append(dict(old[0], expires="2001-01-01", expired=True))
    original = copy.deepcopy(baseline)
    steam = table([dict(row(group["code"]), reward="Steam Skin")], "steam", game=group["game"],
                  platform_authoritative=True, platform_explicit=True)
    weak = table([dict(row(group["code"]), reward="Weak Skin")], game=group["game"], platform_authoritative=True)
    weak["sourceURL"] = "https://example.invalid/new-weak-source"
    partial = [[weak, steam] if reverse else [steam, weak]]
    complete = [[table([dict(row(group["code"]), reward="Complete Skin")], "pc", game=group["game"],
                       platform_authoritative=True, platform_explicit=True), weak]]
    direct = catalog_history_run(complete, baseline)
    history = baseline
    for _ in range(3):
        history = catalog_history_run(partial, history)
        retained = next(entry for entry in history[0]["codes"] if entry["platform"] == "xbox")
        assert (retained["archived"], retained["link"]) == (old[0]["archived"], old[0]["link"])
        assert retained["reward"] == "Weak Skin"  # Keep useful current metadata, not just the old row.
        if duplicate_audited:
            assert (retained["expires"], retained["expired"]) == ("2001-01-01", True)
        assert history[0]["meta"]["newcodecount"] == 0
    after = catalog_history_run(complete, history)
    assert {entry["platform"]: entry for entry in after[0]["codes"]} == {
        entry["platform"]: entry for entry in direct[0]["codes"]}
    assert {entry["platform"] for entry in after[0]["codes"]} == {"steam", "epic"}
    assert baseline == original


def test_weak_expiry_and_reward_updates_do_not_destroy_retained_audit_provenance():
    group, old = catalog_lineage_fixture()
    baseline = previous(old[0], dict(old[0], platform="steam", archived="2000-01-01T00:00:00Z"))
    for index in range(3):
        weak = table([dict(row(group["code"]), reward="New Skin", expires="2001-01-01", expired=True)],
                     game=group["game"], platform_authoritative=True)
        weak["sourceURL"] = f"https://example.invalid/weak-{index}"
        steam = table([row(group["code"])], "steam", game=group["game"], platform_authoritative=True, platform_explicit=True)
        baseline = catalog_history_run([[steam, weak]], baseline)
        retained = next(entry for entry in baseline[0]["codes"] if entry["platform"] == "xbox")
        assert (retained["archived"], retained["link"]) == (old[0]["archived"], old[0]["link"])
        assert (retained["reward"], retained["expires"], retained["expired"]) == ("New Skin", "2001-01-01", True)


@pytest.mark.parametrize("changed", ["archived", "link", "both"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode", ["projection", "carry-forward"])
def test_duplicate_platform_lineages_keep_one_whole_unaudited_fingerprint(changed, reverse, mode):
    group, old = catalog_lineage_fixture()
    audited = dict(old[0], reward="Audited Skin")
    protected = dict(audited, reward="Protected Skin")
    if changed in {"archived", "both"}:
        protected["archived"] = "2000-01-01T00:00:00Z"
    if changed in {"link", "both"}:
        protected["link"] = "https://example.invalid/changed-lineage"
    entries = [protected, audited] if reverse else [audited, protected]
    baseline = previous(*entries)
    snapshot = copy.deepcopy(baseline)
    weak = table([dict(row(group["code"]), reward="Weak Skin")], game=group["game"], platform_authoritative=True)
    # This genuine old source URL plus another row's timestamp must not launder
    # a changed lineage back into an exact audited fingerprint.
    weak["sourceURL"] = audited["link"]
    steam = table([row(group["code"])], "steam", game=group["game"], platform_authoritative=True, platform_explicit=True)
    partial = [[steam, weak]] if mode == "projection" else []
    history = catalog_history_run(partial, baseline)
    retained = next(entry for entry in history[0]["codes"] if entry["platform"] == "xbox")
    assert (retained["archived"], retained["link"]) == (protected["archived"], protected["link"])
    complete = [[table([row(group["code"])], "pc", game=group["game"], platform_authoritative=True, platform_explicit=True)]]
    after = catalog_history_run(complete, history)
    still_protected = next(entry for entry in after[0]["codes"] if entry["platform"] == "xbox")
    assert (still_protected["archived"], still_protected["link"]) == (protected["archived"], protected["link"])
    assert baseline == snapshot


def test_multiple_real_audited_fingerprints_survive_partial_then_repair_together():
    facts = json.loads((Path(scraper.__file__).parent / "audit-platform-repairs.json").read_text())
    group = next(group for group in facts["repairs"] if len(group["invalid_history"]) == 2
                 and {entry["platform"] for entry in group["invalid_history"]} == {"steam", "epic"})
    group, old = catalog_lineage_fixture(group["code"])
    legitimate = dict(old[0], platform="xbox", archived="2000-01-01T00:00:00Z", link="https://example.invalid/legitimate")
    baseline = previous(*old, legitimate)
    weak = table([dict(row(group["code"]), reward="Weak Skin")], game=group["game"], platform_authoritative=True)
    named = table([row(group["code"])], "xbox", game=group["game"], platform_authoritative=True, platform_explicit=True)
    partial = [[named, weak]]
    complete = [[table([dict(row(group["code"]), reward="Complete Skin")], game=group["game"], platform_authoritative=True)]]
    history = baseline
    for _ in range(3):
        history = catalog_history_run(partial, history)
        by_platform = {entry["platform"]: entry for entry in history[0]["codes"]}
        for lineage in old:
            retained = by_platform[lineage["platform"]]
            assert (retained["archived"], retained["link"]) == (lineage["archived"], lineage["link"])
    assert catalog_history_run(complete, history)[0]["codes"] == catalog_history_run(complete, baseline)[0]["codes"]
    # Round 12 strengthening: the completed repair emits its catalog replacement
    # beside the legitimate Xbox history; it never only deletes the audited lineages.
    repaired = {entry["platform"] for entry in catalog_history_run(complete, history)[0]["codes"]}
    assert repaired == set(group["replacement_platforms"]) | {"xbox"}
    assert not repaired & {lineage["platform"] for lineage in old}


@pytest.mark.parametrize("duplicate", [False, True])
def test_current_named_confirmation_still_protects_audited_history_and_metadata(duplicate):
    group, old = catalog_lineage_fixture()
    baseline = previous(*(old + old if duplicate else old))
    sources = [[table([dict(row(group["code"]), reward="PC Skin")], "pc", game=group["game"], platform_authoritative=True, platform_explicit=True),
                table([dict(row(group["code"]), reward="Xbox Skin", expired=True)], "xbox", game=group["game"], platform_authoritative=True, platform_explicit=True)]]
    output = catalog_history_run(sources, baseline)
    by_platform = {entry["platform"]: entry for entry in output[0]["codes"]}
    assert set(by_platform) == {"steam", "epic", "xbox"}
    assert (by_platform["xbox"]["reward"], by_platform["xbox"]["expired"]) == ("Xbox Skin", True)
    assert not by_platform["steam"]["expired"] and not by_platform["epic"]["expired"]
    assert output[0]["meta"]["newcodecount"] == 0


def secondary_main_views(monkeypatch, tmp_path, baseline, source, body, *, title="Borderlands 4 SHiFT Codes"):
    """Exercise the real parser and main, inspecting main's actual two views."""
    views = {}
    with monkeypatch.context() as patch:
        response(patch, supplement_page(source, body, title=title,
            after=f"<section id='comments'><h2>Expired SHiFT Codes</h2><ul><li>{C}</li></ul></section>"))
        parse = getattr(scraper, f"scrape_{source}_bl4_codes")
        generate = scraper.generateAutoshiftJSON
        def observe(*args, **kwargs):
            result = generate(*args, **kwargs)
            views[args[2]] = result
            return result
        patch.setattr(scraper, "generateAutoshiftJSON", observe)
        output = isolated_main(patch, tmp_path, baseline, [], {f"scrape_{source}_bl4_codes": parse})
    return output, views


@pytest.mark.parametrize("struck", [False, True])
@pytest.mark.parametrize("active_duplicate", [False, True])
def test_polygon_owned_generic_expired_rows_update_published_history_and_active_view(
        monkeypatch, tmp_path, struck, active_duplicate):
    expired = f"<s>{A}</s>" if struck else A
    duplicate = f"<li>{A} (Active Key)</li>" if active_duplicate else ""
    body = (f"<h2 id='all-borderlands-4-shift-codes'>Active Borderlands 4 SHiFT Codes</h2>"
            f"<ul><li>{B} (Active Skin)</li>{duplicate}</ul>"
            f"<h2>Expired Borderlands 4 SHiFT Codes</h2><ul><li>{expired} (Expired Skin)</li></ul>"
            f"<h2>How to Redeem SHiFT Codes</h2><ul><li>{C} (Not a source)</li></ul>")
    response(monkeypatch, supplement_page("polygon", body))
    parse = scraper.scrape_polygon_bl4_codes
    rows = parse(set())
    assert {entry["code"]: entry["expired"] for entry in rows} == {A: True, B: False}
    assert parse({A}) == [entry for entry in rows if entry["code"] == B]
    assert parse({A, B}) == []
    history = previous(dict(row(), type="shift", game="Borderlands 4", platform="universal",
                            archived="2020-01-01T00:00:00Z", link="history"))
    first, views = secondary_main_views(monkeypatch, tmp_path, history, "polygon", body)
    by_code = {entry["code"]: entry for entry in first[0]["codes"]}
    assert set(by_code) == {A, B}
    assert by_code[A]["expired"] is True and by_code[B]["expired"] is False
    assert by_code[A]["archived"] == "2020-01-01T00:00:00Z"
    assert by_code[A]["link"] == "https://www.polygon.com/borderlands-4-active-shift-codes-redeem/"
    assert {entry["code"] for entry in views[False][0]["codes"]} == {B}
    warm, views = secondary_main_views(monkeypatch, tmp_path, first, "polygon", body)
    assert warm[0]["codes"] == first[0]["codes"]
    assert warm[0]["meta"]["newcodecount"] == 0
    assert {entry["code"] for entry in views[False][0]["codes"]} == {B}


def test_polygon_owned_expired_scope_does_not_open_excluded_regions_or_expire_steam(monkeypatch, tmp_path):
    body = (f"<h2 id='all-borderlands-4-shift-codes'>Active Steam SHiFT Codes</h2><ul><li>{A} (Steam Key)</li></ul>"
            + "".join(f"<{region}><h2>Expired SHiFT Codes</h2><ul><li>{C}</li></ul></{region}>"
                      for region in ("aside", "nav", "footer", "article"))
            + f"<h2>Expired Xbox SHiFT Codes</h2><ul><li>{A} (Xbox Skin)</li></ul>"
            + f"<h2>Expired Borderlands 3 SHiFT Codes</h2><ul><li>{B}</li></ul>")
    output, views = secondary_main_views(monkeypatch, tmp_path, previous(), "polygon", body)
    assert {(entry["code"], entry["platform"], entry["expired"]) for entry in output[0]["codes"]} == {
        (A, "steam", False), (A, "xbox", True)}
    assert [(entry["code"], entry["platform"]) for entry in views[False][0]["codes"]] == [(A, "steam")]


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("position", ["prefix", "postfix", "subsection"])
@pytest.mark.parametrize("label,platforms", [
    ("Universal", {"universal"}), ("All Platforms", {"universal"}), ("All-Platforms", {"universal"}),
    ("Xbox", {"xbox"}), ("Xbox 360", {"xbox"}), ("Xbox One", {"xbox"}),
    ("Xbox One X", {"xbox"}), ("Xbox One S", {"xbox"}), ("Xbox One X/S", {"xbox"}),
    ("Xbox Series X", {"xbox"}), ("Xbox Series S", {"xbox"}), ("Xbox Series X|S", {"xbox"}),
    ("Xbox Series X/S", {"xbox"}), ("Xbox Series X & S", {"xbox"}), ("Xbox Series X and S", {"xbox"}),
    ("Xbox Series S|X", {"xbox"}), ("Xbox Series X and Xbox Series S", {"xbox"}),
    ("PlayStation", {"Playstation"}), ("PlayStation 3", {"Playstation"}),
    ("PlayStation4", {"Playstation"}), ("PlayStation 5", {"Playstation"}),
    ("PlayStation 4/5", {"Playstation"}), ("PS3", {"Playstation"}), ("PS4", {"Playstation"}),
    ("PS5", {"Playstation"}), ("PS 5", {"Playstation"}), ("PS3/4/5", {"Playstation"}),
    ("PS4 and PS5", {"Playstation"}), ("Steam", {"steam"}), ("Epic", {"epic"}),
    ("Epic Games Store", {"epic"}), ("PC", {"steam", "epic"}), ("PC (Steam)", {"steam"}),
    ("PC (Epic Games Store)", {"epic"}), ("PC (Steam and Epic Games)", {"steam", "epic"}),
    ("Steam + Xbox Series X|S", {"steam", "xbox"}),
    ("PC + Xbox Series X/S", {"steam", "epic", "xbox"}),
    ("PC (Steam) + Xbox One S", {"steam", "xbox"}),
    ("Steam + PS5", {"steam", "Playstation"}),
    ("PC, Xbox and PlayStation", {"universal"})])
def test_supported_platform_labels_are_admitted_by_real_secondary_parser_and_main(
        monkeypatch, tmp_path, source, position, label, platforms):
    if position == "prefix":
        heading = f"<h2 id='all-borderlands-4-shift-codes'>Active {label} SHiFT Codes</h2>"
    elif position == "postfix":
        heading = f"<h2 id='all-borderlands-4-shift-codes'>Active SHiFT Codes for {label}</h2>"
    else:
        heading = f"<h2 id='all-borderlands-4-shift-codes'>Active SHiFT Codes</h2><h3>{label}</h3>"
    body = heading + f"<ul><li>{A} (Key)</li></ul>"
    output, views = secondary_main_views(monkeypatch, tmp_path, previous(), source, body,
                                        title="Borderlands 4 SHiFT Codes for All Platforms")
    assert {entry["platform"] for entry in output[0]["codes"]} == platforms
    assert all(entry["code"] == A and entry["expired"] is False for entry in output[0]["codes"])
    assert output[0]["meta"]["newcodecount"] == 1
    for entry in output[0]["codes"]:
        assert isinstance(entry["platform"], str)
        assert set(entry) == {"code", "type", "game", "platform", "archived", "reward", "expires", "expired", "link"}
        assert entry["link"] == ("https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes" if source == "ign"
                                 else "https://www.polygon.com/borderlands-4-active-shift-codes-redeem/")
    assert {entry["platform"] for entry in views[False][0]["codes"]} == platforms


@pytest.mark.parametrize("source", ["ign", "polygon"])
def test_new_label_admission_still_prefers_dedicated_scope_and_rejects_foreign_and_excluded_sections(
        monkeypatch, tmp_path, source):
    body = (f"<h2 id='all-borderlands-4-shift-codes'>Active Universal SHiFT Codes</h2><ul><li>{A}</li><li>{B}</li></ul>"
            + "".join(f"<{region}><h2>Active Xbox Series X|S SHiFT Codes</h2><ul><li>{C}</li></ul></{region}>"
                      for region in ("aside", "nav", "footer", "article"))
            + f"<h2>Active Xbox Series X|S SHiFT Codes</h2><ul><li>{A}</li></ul>"
            + f"<h2>Borderlands 3 Universal SHiFT Codes</h2><ul><li>{C}</li></ul>"
            + f"<h2>How to Redeem Xbox SHiFT Codes</h2><ul><li>{C}</li></ul>")
    output, _ = secondary_main_views(monkeypatch, tmp_path, previous(), source, body)
    assert {(entry["code"], entry["platform"]) for entry in output[0]["codes"]} == {(A, "xbox"), (B, "universal")}


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("label", ["Xbox controller redemption", "Universal code redemption examples", "All Platforms comments",
                                   "PC Steam troubleshooting", "Switch", "Xbox Series Fridge", "PS6"])
def test_platform_word_alone_does_not_admit_unbounded_instruction_or_unsupported_sections(monkeypatch, source, label):
    response(monkeypatch, supplement_page(source,
        f"<h2 id='all-borderlands-4-shift-codes'>{label} SHiFT Codes</h2><ul><li>{A}</li></ul>"))
    assert getattr(scraper, f"scrape_{source}_bl4_codes")(set()) == []


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode", ["projection", "carry-forward"])
def test_multiple_protected_duplicates_choose_earliest_whole_pair_without_losing_expiry(reverse, mode):
    group, old = catalog_lineage_fixture()
    audited = dict(old[0], reward="Unknown")
    early = dict(audited, archived="2000-01-01T00:00:00Z", link="https://example.invalid/early")
    late = dict(audited, archived="2010-01-01T00:00:00Z", link="https://example.invalid/late",
                reward="Known Skin", expires="2001-01-01", expired=True)
    entries = [audited, early, late]
    if reverse:
        entries.reverse()
    baseline = previous(*entries)
    original = copy.deepcopy(baseline)
    weak = table([dict(row(group["code"]), reward="Unknown")], game=group["game"], platform_authoritative=True)
    steam = table([row(group["code"])], "steam", game=group["game"], platform_authoritative=True, platform_explicit=True)
    output = catalog_history_run([[steam, weak]] if mode == "projection" else [], baseline)
    by_platform = {entry["platform"]: entry for entry in output[0]["codes"]}
    retained = by_platform["xbox"]
    assert (retained["archived"], retained["link"]) == (early["archived"], early["link"])
    assert (retained["reward"], retained["expires"], retained["expired"]) == ("Known Skin", "2001-01-01", True)
    if mode == "projection":
        assert by_platform["steam"]["expired"] is False
    assert baseline == original


def test_direct_cells_strikes_no_tbody(monkeypatch):
    response(monkeypatch, f"""<figure><table>
      <tr><th>SHiFT Code</th><th>Reward</th><th>Expire Date</th></tr>
      <tr><td><s>{A}</s></td><td><s>5 Golden Keys</s></td><td>Dec 15, 2026</td></tr>
    </table></figure>""", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert tables[0]["codes"] == [dict(code=A, reward="5 Golden Keys", expires="Dec 15, 2026", expired=True)]


# Review round 11: excluded descendants inside an accepted owned item/row.
@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("region", ["aside", "nav", "footer", "article"])
def test_excluded_descendants_inside_owned_item_emit_no_code_reward_or_strike(monkeypatch, tmp_path, source, region):
    body = (f"<h2 id='all-borderlands-4-shift-codes'>Active Borderlands 4 SHiFT Codes</h2>"
            f"<ul><li>{A} (Legit Key)<{region}><p>{B} (Sidebar example)</p>"
            f"<p><s>{C}</s> Expired sidebar</p></{region}></li></ul>")
    response(monkeypatch, supplement_page(source, body))
    parse = getattr(scraper, f"scrape_{source}_bl4_codes")
    assert parse(set()) == [dict(code=A, reward="Legit Key", expires="Unknown", expired=False)]
    output, views = secondary_main_views(monkeypatch, tmp_path, previous(), source, body)
    assert [(entry["code"], entry["platform"], entry["reward"], entry["expired"]) for entry in output[0]["codes"]] == [
        (A, "universal", "Legit Key", False)]
    assert [entry["code"] for entry in views[False][0]["codes"]] == [A]


@pytest.mark.parametrize("region", ["aside", "nav", "footer", "article"])
def test_ign_owned_table_row_ignores_excluded_descendants_in_cells(monkeypatch, region):
    body = (f"<h2>Active Borderlands 4 SHiFT Codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>"
            f"<tr><td>{A}</td><td>Legit Key<{region}>{B} <s>old</s> Expired sidebar</{region}></td></tr></table>")
    response(monkeypatch, supplement_page("ign", body))
    assert scraper.scrape_ign_bl4_codes(set()) == [dict(code=A, reward="Legit Key", expires="Unknown", expired=False)]


@pytest.mark.parametrize("source", ["ign", "polygon"])
def test_excluded_descendant_removal_keeps_legitimate_nested_code_subsections(monkeypatch, source):
    body = (f"<h2 id='all-borderlands-4-shift-codes'>Active Borderlands 4 SHiFT Codes</h2>"
            f"<ul><li>{A} (Key)<aside>{C} <s>x</s></aside><ul><li><s>{B}</s> (Skin)<nav>{C}</nav></li></ul></li></ul>"
            f"<h3>Cosmetic Codes</h3><ul><li>{C} (Cosmetic)</li></ul>")
    response(monkeypatch, supplement_page(source, body))
    rows = getattr(scraper, f"scrape_{source}_bl4_codes")(set())
    assert {entry["code"]: (entry["reward"], entry["expired"]) for entry in rows} == {
        A: ("Key", False), B: ("Skin", True), C: ("Cosmetic", False)}


# Review round 11: a specific column-header scope is dedicated, not generic.
@pytest.mark.parametrize("header,scope,explicit", [
    ("PC SHiFT Code", "pc", True), ("Xbox SHiFT Code", "xbox", True), ("Steam SHiFT Code", "steam", True),
    ("All Platforms SHiFT Code", "universal", False), ("SHiFT Code", "universal", False)])
def test_column_header_specific_scope_is_explicit_under_neutral_heading(monkeypatch, header, scope, explicit):
    response(monkeypatch, f"""<article><h1>Borderlands 4 SHiFT Codes</h1><h2>Permanent Codes</h2>
    <table><tr><th>{header}</th><th>Reward</th></tr><tr><td>{A}</td><td>Skin</td></tr></table></article>""", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert [(source["platform"], source["platform_explicit"], source["platform_authoritative"]) for source in tables] == [
        (scope, explicit, True)]


@pytest.mark.parametrize("generic", ["ign", "polygon", "primary"])
def test_column_header_pc_scope_is_not_broadened_by_generic_occurrence_through_main(monkeypatch, tmp_path, generic):
    pc = ("<h2>Permanent Codes</h2><table><tr><th>PC SHiFT Code</th><th>Reward</th></tr>"
          f"<tr><td>{A}</td><td>PC Skin</td></tr></table>")
    other = f"<h2 id='all-borderlands-4-shift-codes'>Active Borderlands 4 SHiFT Codes</h2><ul><li>{A} (Generic Skin)</li></ul>"
    sources = dict(primary=pc)
    if generic == "primary":
        sources["primary"] += ("<h2>Bonus Codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>"
                               f"<tr><td>{A}</td><td>Generic Skin</td></tr></table>")
    else:
        sources[generic] = other
    prior = None
    for run in range(2):
        output = scoped_source_main(monkeypatch, tmp_path, baseline=prior, **sources)
        byplatform = {entry["platform"]: entry for entry in output[0]["codes"]}
        assert set(byplatform) == {"steam", "epic"}
        assert all(entry["reward"] == "PC Skin" and "mentalmars.com" in entry["link"] for entry in byplatform.values())
        assert output[0]["meta"]["newcodecount"] == (1 if run == 0 else 0)
        if prior is not None:
            assert output[0]["codes"] == prior[0]["codes"]
        prior = output


def test_section_platform_still_overrides_reused_console_header_guard(monkeypatch):
    response(monkeypatch, f"""<article><h1>Borderlands The Pre-Sequel SHiFT Codes</h1><h2>Xbox SHiFT Codes</h2>
    <table><tr><th>Reward</th><th>PC SHiFT Code</th></tr><tr><td>5 Keys</td><td>{A}</td></tr></table></article>""")
    tables = scraper.scrape_codes(dict(game="Borderlands The Pre-Sequel", sourceURL="https://example.invalid"))
    assert [(source["platform"], source["platform_explicit"]) for source in tables] == [("xbox", True)]


# Review round 11: IGN explicit status columns combine with strikes/sections.
@pytest.mark.parametrize("status", ["Yes", "No", None])
@pytest.mark.parametrize("section", ["Active", "Expired"])
@pytest.mark.parametrize("struck", [False, True])
def test_ign_explicit_status_column_combines_with_row_and_section_evidence(monkeypatch, tmp_path, status, section, struck):
    column = "" if status is None else "<th>Expired</th>"
    value = "" if status is None else f"<td>{status}</td>"
    code = f"<s>{A}</s>" if struck else A
    body = (f"<h2>{section} Borderlands 4 SHiFT Codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th>{column}</tr>"
            f"<tr><td>{code}</td><td>Skin</td>{value}</tr></table>")
    expected = status == "Yes" or section == "Expired" or struck
    response(monkeypatch, supplement_page("ign", body))
    assert scraper.scrape_ign_bl4_codes(set()) == [dict(code=A, reward="Skin", expires="Unknown", expired=expected)]
    output, views = secondary_main_views(monkeypatch, tmp_path, previous(), "ign", body)
    assert [(entry["code"], entry["platform"], entry["expired"]) for entry in output[0]["codes"]] == [(A, "universal", expected)]
    assert [entry["code"] for entry in views[False][0]["codes"]] == ([] if expected else [A])


@pytest.mark.parametrize("region", ["aside", "nav", "footer", "article"])
def test_mentalmars_cell_excluded_descendants_contribute_no_reward_strike_or_status(monkeypatch, region):
    """Round 11 sibling seam: owned table rows ignore excluded descendants, like IGN/Polygon items."""
    def observed(extra):
        response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1><table>"
                 "<tr><th>SHiFT Code</th><th>Reward</th><th>Expired</th></tr>"
                 f"<tr><td>{A}</td><td>Golden Key{extra}</td><td>No</td></tr></table></article>", primary=True)
        return [(entry["code"], entry["reward"], entry["expired"])
                for source in scraper.scrape_codes(scraper.webpages[0]) for entry in source["codes"]]
    control = observed("")
    assert control == [(A, "Golden Key", False)]
    assert observed(f"<{region}><s>Sidebar Skin</s> Expired</{region}>") == control


# Review round 12: page-level offline main with caller-owned MentalMars articles
# (heading-free or broad-titled) and titled supplements; every parser stays real.
def article_source_main(monkeypatch, tmp_path, *, articles=None, primary="", ign="", polygon="",
                        ign_title="Borderlands 4 SHiFT Codes", baseline=None):
    articles = dict(articles or {})
    articles.setdefault("Borderlands 4", "<article><h1>Borderlands 4 SHiFT Codes</h1>" + primary + "</article>")
    pages = {page["sourceURL"]: mentalmars_document(
        articles.get(page["game"], "<article><h1>" + page["game"] + " SHiFT Codes</h1></article>"), url=page["sourceURL"])
        for page in scraper.webpages}
    pages["https://www.polygon.com/borderlands-4-active-shift-codes-redeem/"] = supplement_page("polygon", polygon)
    pages["https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes"] = supplement_page("ign", ign, title=ign_title)
    pages["https://xsmashx88x.github.io/bl4shiftcodes/"] = "<script>const GOLD_KEYS_DATA = []; const SKINS_DATA = [];</script>"
    seen = []
    views = {}
    generate = scraper.generateAutoshiftJSON

    def fetch(url):
        seen.append(url)
        return SimpleNamespace(content=pages[url].encode(), text=pages[url], status_code=200, url=url)

    def observe(*args, **kwargs):
        views[args[2]] = generate(*args, **kwargs)
        return views[args[2]]
    with monkeypatch.context() as patch:
        patch.setattr(scraper, "fetch_source_page", fetch)
        patch.setattr(scraper, "generateAutoshiftJSON", observe)
        patch.setattr(scraper.requests, "get", Mock(side_effect=AssertionError("network forbidden")))
        patch.setattr(scraper, "Github", Mock(side_effect=AssertionError("publication forbidden")))
        output = tmp_path / "codes.json"
        output.write_text(json.dumps(baseline if baseline is not None else previous()))
        patch.setattr(scraper, "SHIFTCODESJSONPATH", str(output))
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert len(seen) == len(set(seen)) == 9
    return json.loads(output.read_text()), views


def header_table(header, code=A, reward="Scoped Skin", heading="Permanent Codes"):
    title = f"<h2>{heading}</h2>" if heading else ""
    return (title + f"<table><tr><th>{header}</th><th>Reward</th></tr>"
            f"<tr><td>{code}</td><td>{reward}</td></tr></table>")


BROAD_TITLES = ["Borderlands 4 SHiFT Codes for PC, Xbox, and PlayStation",
                "Borderlands 4 SHiFT Codes for All Platforms", "Borderlands 4 Universal SHiFT Codes"]
SPECIFIC_HEADERS = [("PC SHiFT Code", "pc", {"steam", "epic"}), ("Xbox SHiFT Code", "xbox", {"xbox"}),
                    ("Steam SHiFT Code", "steam", {"steam"})]


# Review round 12 (finding 2): broad title context never suppresses a specific column header.
@pytest.mark.parametrize("title", BROAD_TITLES)
@pytest.mark.parametrize("header,scope,expected", SPECIFIC_HEADERS)
def test_broad_article_title_does_not_suppress_specific_column_header(monkeypatch, tmp_path, title, header, scope, expected):
    article = f"<article><h1>{title}</h1>" + header_table(header, reward="Header Skin") + "</article>"
    response(monkeypatch, article, primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert [(source["platform"], source["platform_explicit"], source["platform_authoritative"]) for source in tables] == [
        (scope, True, True)]
    generic = f"<h2>Active Borderlands 4 SHiFT Codes</h2><ul><li>{A} (Generic Skin)</li></ul>"
    prior = None
    for run in range(2):
        output, views = article_source_main(monkeypatch, tmp_path, articles={"Borderlands 4": article},
                                            ign=generic, baseline=prior)
        byplatform = {entry["platform"]: entry for entry in output[0]["codes"]}
        assert set(byplatform) == expected
        assert all(entry["reward"] == "Header Skin" and "mentalmars.com" in entry["link"] for entry in byplatform.values())
        assert {entry["platform"] for entry in views[False][0]["codes"]} == expected
        assert output[0]["meta"]["newcodecount"] == (1 if run == 0 else 0)
        if prior is not None:
            assert output[0]["codes"] == prior[0]["codes"]
        prior = output


@pytest.mark.parametrize("title", BROAD_TITLES)
@pytest.mark.parametrize("header", ["SHiFT Code", "All Platforms SHiFT Code"])
def test_broad_title_with_generic_or_broad_header_stays_universal_guard(monkeypatch, title, header):
    response(monkeypatch, f"<article><h1>{title}</h1>" + header_table(header) + "</article>", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert [(source["platform"], source["platform_explicit"], source["platform_authoritative"]) for source in tables] == [
        ("universal", False, True)]


@pytest.mark.parametrize("title", BROAD_TITLES)
def test_named_section_under_broad_title_still_beats_reused_console_header_guard(monkeypatch, title):
    title = title.replace("Borderlands 4", "Borderlands The Pre-Sequel")
    response(monkeypatch, f"<article><h1>{title}</h1>" + header_table("PC SHiFT Code", heading="Xbox SHiFT Codes") + "</article>")
    tables = scraper.scrape_codes(dict(game="Borderlands The Pre-Sequel", sourceURL="https://example.invalid"))
    assert [(source["platform"], source["platform_explicit"]) for source in tables] == [("xbox", True)]


# Review round 12 (finding 3): a heading-free specific column header is authoritative scope.
@pytest.mark.parametrize("header,scope,expected", SPECIFIC_HEADERS)
@pytest.mark.parametrize("generic", ["ign", "polygon"])
def test_heading_free_specific_column_header_is_authoritative_through_main(monkeypatch, tmp_path, header, scope, expected, generic):
    article = "<article>" + header_table(header, reward="Header Skin", heading=None) + "</article>"
    response(monkeypatch, article, primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert [(source["platform"], source["platform_explicit"], source["platform_authoritative"]) for source in tables] == [
        (scope, True, True)]
    other = f"<h2 id='all-borderlands-4-shift-codes'>Active Borderlands 4 SHiFT Codes</h2><ul><li>{A} (Generic Skin)</li></ul>"
    prior = None
    for run in range(2):
        output, views = article_source_main(monkeypatch, tmp_path, articles={"Borderlands 4": article},
                                            baseline=prior, **{generic: other})
        byplatform = {entry["platform"]: entry for entry in output[0]["codes"]}
        assert set(byplatform) == expected
        assert all(entry["reward"] == "Header Skin" and "mentalmars.com" in entry["link"] for entry in byplatform.values())
        assert {entry["platform"] for entry in views[False][0]["codes"]} == expected
        assert output[0]["meta"]["newcodecount"] == (1 if run == 0 else 0)
        if prior is not None:
            assert output[0]["codes"] == prior[0]["codes"]
        prior = output


@pytest.mark.parametrize("header", ["SHiFT Code", "All Platforms SHiFT Code"])
def test_heading_free_generic_header_stays_non_authoritative_guard(monkeypatch, header):
    response(monkeypatch, "<article>" + header_table(header, heading=None) + "</article>", primary=True)
    tables = scraper.scrape_codes(scraper.webpages[0])
    assert [(source["platform"], source["platform_explicit"], source["platform_authoritative"]) for source in tables] == [
        ("universal", False, False)]


def test_heading_free_specific_header_keeps_legacy_callers_compatible_guard(monkeypatch):
    response(monkeypatch, header_table("PC SHiFT Code", heading=None) + header_table("SHiFT Code", B, heading=None))
    tables = scraper.scrape_codes(dict(game="Borderlands 4", sourceURL="https://example.invalid",
                                      platform_ordered_tables=["xbox", "Playstation"]))
    # Header scope is dedicated; only the header-neutral table uses the positional fallback.
    assert [(source["platform"], source["platform_authoritative"]) for source in tables] == [
        ("pc", True), ("Playstation", False)]


# Review round 12 (finding 1): IGN code-column scope survives candidate merge into main.
IGN_TITLES = ["Borderlands 4 SHiFT Codes", "Borderlands 4 SHiFT Codes for All Platforms"]


@pytest.mark.parametrize("title", IGN_TITLES)
@pytest.mark.parametrize("header,scope,blocked", [("Xbox SHiFT Code", "xbox", {"xbox"}),
                                                  ("PlayStation SHiFT Code", "Playstation", {"Playstation"}),
                                                  ("Steam SHiFT Code", "steam", {"steam"})])
def test_ign_expired_section_column_scope_never_expires_other_platforms(monkeypatch, tmp_path, title, header, scope, blocked):
    ign = header_table(header, reward="Scoped Skin", heading="Expired SHiFT Codes")
    response(monkeypatch, supplement_page("ign", ign, title=title))
    assert scraper.scrape_ign_bl4_codes(set()) == [
        dict(code=A, reward="Scoped Skin", expires="Unknown", expired=True, platform=scope)]
    primary = scope_section("PC SHiFT Codes", "PC Skin", kind="tr")
    output, views = article_source_main(monkeypatch, tmp_path, primary=primary, ign=ign, ign_title=title)
    byplatform = {entry["platform"]: entry for entry in output[0]["codes"]}
    assert set(byplatform) == {"steam", "epic"} | blocked
    assert {platform for platform, entry in byplatform.items() if entry["expired"]} == blocked
    assert all(byplatform[platform]["reward"] == "PC Skin" and "mentalmars.com" in byplatform[platform]["link"]
               for platform in {"steam", "epic"} - blocked)
    assert {entry["platform"] for entry in views[False][0]["codes"]} == {"steam", "epic"} - blocked
    alone, _ = article_source_main(monkeypatch, tmp_path, ign=ign, ign_title=title)
    assert [(entry["platform"], entry["expired"]) for entry in alone[0]["codes"]] == [(platform, True) for platform in sorted(
        blocked, key=("steam", "epic", "xbox", "Playstation").index)]


@pytest.mark.parametrize("title", IGN_TITLES)
def test_ign_active_pc_column_scope_is_not_broadened_by_generic_occurrence(monkeypatch, tmp_path, title):
    ign = (header_table("PC SHiFT Code", reward="PC Skin", heading="Active SHiFT Codes")
           + f"<h2>Other SHiFT Codes</h2><ul><li>{A} (Generic Skin)</li></ul>")
    output, views = article_source_main(monkeypatch, tmp_path, ign=ign, ign_title=title)
    assert {(entry["platform"], entry["reward"], entry["expired"]) for entry in output[0]["codes"]} == {
        ("steam", "PC Skin", False), ("epic", "PC Skin", False)}


@pytest.mark.parametrize("header", ["SHiFT Code", "All Platforms SHiFT Code"])
def test_ign_generic_or_broad_column_header_stays_universal_guard(monkeypatch, tmp_path, header):
    ign = header_table(header, reward="Generic Skin", heading="Expired SHiFT Codes")
    response(monkeypatch, supplement_page("ign", ign))
    assert scraper.scrape_ign_bl4_codes(set()) == [dict(code=A, reward="Generic Skin", expires="Unknown", expired=True)]


def test_ign_named_section_still_beats_reused_column_header_guard(monkeypatch):
    response(monkeypatch, supplement_page("ign", header_table("PC SHiFT Code", heading="Expired Xbox SHiFT Codes")))
    assert scraper.scrape_ign_bl4_codes(set()) == [
        dict(code=A, reward="Scoped Skin", expires="Unknown", expired=True, platform="xbox")]


# Review round 12 (finding 4): an approved repair removes audited lineages only
# while emitting the catalog replacement for the same game/code in the same run.
REPLACEMENT_CASES = {
    # replacement class / invalid scope: (heading establishing the replacement, legitimate unrelated history)
    ("steam+epic", "xbox"): ("PC SHiFT Codes", "Playstation"),
    ("Playstation", "universal"): ("PlayStation SHiFT Codes", "xbox"),
    ("xbox", "Playstation"): ("Xbox SHiFT Codes", "steam"),
    ("universal", "steam+epic"): ("Permanent Codes", "xbox"),
    ("universal", "Playstation"): ("Permanent Codes", "xbox"),
}


def replacement_group(replacement, invalid):
    facts = json.loads((Path(scraper.__file__).parent / "audit-platform-repairs.json").read_text())
    atoms = lambda label: set(label.split("+"))
    return next(group for group in facts["repairs"] if set(group["replacement_platforms"]) == atoms(replacement)
                and {lineage["platform"] for lineage in group["invalid_history"]} == atoms(invalid))


def replacement_tables(monkeypatch, group, heading, reward="Current Skin"):
    page = next(page for page in scraper.webpages if page["game"] == group["game"])
    html = f"<article><h1>{group['game']} SHiFT Codes</h1>" + header_table("SHiFT Code", group["code"], reward, heading) + "</article>"
    response(monkeypatch, mentalmars_document(html, url=page["sourceURL"]))
    return [scraper.scrape_codes(page)]


@pytest.mark.parametrize("case", list(REPLACEMENT_CASES), ids=lambda case: "->".join(reversed(case)))
@pytest.mark.parametrize("with_legitimate", [False, True])
def test_audited_lineage_is_removed_only_with_catalog_replacement_emitted(monkeypatch, case, with_legitimate):
    group, old = catalog_lineage_fixture(replacement_group(*case)["code"])
    heading, legit_platform = REPLACEMENT_CASES[case]
    legit = dict(old[0], platform=legit_platform, archived="2000-01-01T00:00:00Z",
                 link="https://example.invalid/legitimate-history")
    baseline = previous(*old, *([legit] if with_legitimate else []))
    snapshot = copy.deepcopy(baseline)
    tables = replacement_tables(monkeypatch, group, heading)
    output = catalog_history_run(tables, baseline)
    emitted = {entry["platform"] for entry in output[0]["codes"]}
    replacement = set(scraper.expanded_platforms(tuple(group["replacement_platforms"])))
    assert emitted == replacement | ({legit_platform} if with_legitimate else set())
    if any(lineage["platform"] not in emitted for lineage in group["invalid_history"]):
        assert replacement <= emitted  # Never a catalog deletion without its replacement.
    earliest = legit["archived"] if with_legitimate else old[0]["archived"]
    assert all(entry["archived"] == earliest for entry in output[0]["codes"])
    assert output[0]["meta"]["newcodecount"] == 0
    repeat = catalog_history_run(tables, output)
    assert repeat[0]["codes"] == output[0]["codes"]
    assert repeat[0]["meta"]["newcodecount"] == 0
    assert baseline == snapshot


@pytest.mark.parametrize("case", [case for case in REPLACEMENT_CASES if case[0] == "universal"],
                         ids=lambda case: "->".join(reversed(case)))
def test_universal_replacement_over_expired_legitimate_scope_fails_closed(monkeypatch, case):
    group, old = catalog_lineage_fixture(replacement_group(*case)["code"])
    legit = dict(old[0], platform="xbox", archived="2000-01-01T00:00:00Z", link="https://example.invalid/legitimate-history",
                 expires="2001-01-01", expired=True)
    tables = replacement_tables(monkeypatch, group, "Permanent Codes")
    for include_expired in (True, False):
        with pytest.raises(RuntimeError, match="Manual review required"):
            scraper.generateAutoshiftJSON(tables, previous(*old, legit), include_expired)


@pytest.mark.parametrize("case", [case for case in REPLACEMENT_CASES if case[0] != "universal"],
                         ids=lambda case: "->".join(reversed(case)))
def test_named_replacement_with_expired_legitimate_scope_stays_scoped_guard(monkeypatch, case):
    group, old = catalog_lineage_fixture(replacement_group(*case)["code"])
    heading, legit_platform = REPLACEMENT_CASES[case]
    legit = dict(old[0], platform=legit_platform, archived="2000-01-01T00:00:00Z",
                 link="https://example.invalid/legitimate-history", expires="2001-01-01", expired=True)
    output = catalog_history_run(replacement_tables(monkeypatch, group, heading), previous(*old, legit))
    replacement = set(scraper.expanded_platforms(tuple(group["replacement_platforms"])))
    assert {entry["platform"]: entry["expired"] for entry in output[0]["codes"]} == {
        **{platform: False for platform in replacement}, legit_platform: True}


def test_universal_catalog_repair_emits_replacement_through_main(monkeypatch, tmp_path):
    group, old = catalog_lineage_fixture("5J5TT-55W5Z-TJ6TS-TJT3B-KJ9FX")
    assert (group["replacement_platforms"], sorted(lineage["platform"] for lineage in group["invalid_history"])) == (
        ["universal"], ["epic", "steam"])
    legit = dict(old[0], platform="xbox", archived="2000-01-01T00:00:00Z", link="https://example.invalid/legitimate-history")
    article = ("<article><h1>Borderlands 2 SHiFT Codes</h1>"
               + header_table("SHiFT Code", group["code"], "5 Golden Keys", "Permanent Codes") + "</article>")
    prior = previous(*old, legit)
    for run in range(2):
        output, views = article_source_main(monkeypatch, tmp_path, articles={"Borderlands 2": article}, baseline=prior)
        rows = {entry["platform"]: entry for entry in output[0]["codes"] if entry["code"] == group["code"]}
        assert set(rows) == {"xbox", "universal"}
        assert rows["universal"]["reward"] == "5 Golden Keys" and not rows["universal"]["expired"]
        assert rows["universal"]["archived"] == legit["archived"]
        assert {entry["platform"] for entry in views[False][0]["codes"] if entry["code"] == group["code"]} == {"universal", "xbox"}
        assert output[0]["meta"]["newcodecount"] == 0
        if run:
            assert output[0]["codes"] == prior[0]["codes"]
        prior = output


# Review round 12 (finding 5): negated "active" section status is expired evidence.
@pytest.mark.parametrize("parser", ["mentalmars", "ign", "polygon"])
@pytest.mark.parametrize("parent,child,expected", [
    ("SHiFT Codes", "No Longer Active Codes", True),
    ("SHiFT Codes", "Not Active Codes", True),
    ("No Longer Active SHiFT Codes", "Cosmetic Codes", True),
    ("Active SHiFT Codes", "Not Active Codes", True),
    ("No Longer Active SHiFT Codes", "Active Codes", False),
    ("Not Active SHiFT Codes", "Not expired Codes", False),
    ("Active and No Longer Active SHiFT Codes", "Cosmetic Codes", False),
    ("Expired SHiFT Codes", "Not expired Codes", False)])
def test_negated_active_section_status_is_expired_across_parsers(monkeypatch, parser, parent, child, expected):
    rows = parse_status_article(monkeypatch, parser, f"""<article>
    <h1>Borderlands 4 {parent}</h1><h2>{child}</h2><h3>Bonus Cosmetics</h3>
    <table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>Skin</td></tr></table>
    <ul><li>{B} (Skin)</li></ul></article>""")
    assert rows
    assert all(entry["expired"] is expected for entry in rows)


def test_mentalmars_inactive_section_is_expired(monkeypatch):
    rows = parse_status_article(monkeypatch, "mentalmars", f"""<article><h1>Borderlands 4</h1>
    <h2>Inactive SHiFT Codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>
    <tr><td>{A}</td><td>Skin</td></tr></table></article>""")
    assert [(entry["code"], entry["expired"]) for entry in rows] == [(A, True)]


@pytest.mark.parametrize("heading", ["Active SHiFT Codes", "Not expired SHiFT Codes", "Active and Expired SHiFT Codes",
                                     "Active and Inactive SHiFT Codes", "Cosmetic Codes"])
def test_active_not_expired_and_mixed_status_headings_stay_non_expired_guard(heading):
    assert scraper.section_is_expired([heading]) is False


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("heading", ["No Longer Active SHiFT Codes", "Not Active SHiFT Codes"])
def test_previously_active_code_in_negated_active_section_leaves_active_view(monkeypatch, tmp_path, source, heading):
    body = (f"<h2 id='all-borderlands-4-shift-codes'>Active Borderlands 4 SHiFT Codes</h2><ul><li>{B} (Active Skin)</li></ul>"
            f"<h2>{heading}</h2><ul><li>{A} (Old Skin)</li></ul>")
    history = previous(dict(row(), type="shift", game="Borderlands 4", platform="universal",
                            archived="2020-01-01T00:00:00Z", link="history"))
    output, views = secondary_main_views(monkeypatch, tmp_path, history, source, body)
    assert {entry["code"]: entry["expired"] for entry in output[0]["codes"]} == {A: True, B: False}
    assert {entry["code"] for entry in views[False][0]["codes"]} == {B}
    warm, views = secondary_main_views(monkeypatch, tmp_path, output, source, body)
    assert warm[0]["codes"] == output[0]["codes"] and warm[0]["meta"]["newcodecount"] == 0
    assert {entry["code"] for entry in views[False][0]["codes"]} == {B}


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("label", ["Inactive SHiFT Codes", "Inactive Borderlands 4 SHiFT Codes"])
def test_supplement_inactive_heading_is_an_accepted_expired_section(monkeypatch, source, label):
    """Round 12 sibling: section status treats Inactive as expired, so the grammar must admit it."""
    response(monkeypatch, f"""<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>
    <ul><li>{B} (Skin)</li></ul><h2>{label}</h2><ul><li>{A} (Key)</li></ul>""", source=source)
    codes = getattr(scraper, f"scrape_{source}_bl4_codes")(set())
    assert {(c["code"], c["expired"]) for c in codes} == {(B, False), (A, True)}


@pytest.mark.parametrize("heading,expired", [
    ("Not Active Yet", False), ("Not Yet Active SHiFT Codes", False), ("Upcoming Codes (Not Active Yet)", False),
    ("No Longer Active SHiFT Codes", True), ("Inactive Codes", True)])
def test_upcoming_not_yet_active_heading_is_not_expired(heading, expired):
    """Expiration is sticky, so pending codes must not be expired by 'not active yet' wording."""
    assert scraper.section_is_expired([heading]) is expired


@pytest.mark.parametrize("title", ["Borderlands: Game of the Year Edition SHiFT Codes",
                                   "Borderlands - Game of the Year SHiFT Codes", "Borderlands GOTY SHiFT Codes"])
def test_round13_goty_official_title_subsection_is_other_game(monkeypatch, title):
    data = lambda code: f"<table><tr><th>SHiFT Code</th></tr><tr><td>{code}</td></tr></table>"
    response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1>" + data(A)
             + f"<h2>{title}</h2>" + data(B) + "</article>", primary=True)
    codes = [entry["code"] for source in scraper.scrape_codes(scraper.webpages[0]) for entry in source["codes"]]
    assert codes == [A]


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("label", ["Not Yet Active SHiFT Codes", "Not Active Yet SHiFT Codes", "Upcoming SHiFT Codes"])
def test_round13_pending_sections_are_admitted_and_stay_active(monkeypatch, source, label):
    response(monkeypatch, f"""<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>
    <ul><li>{B} (Skin)</li></ul><h2>{label}</h2><ul><li>{A} (Key)</li></ul>""", source=source)
    codes = getattr(scraper, f"scrape_{source}_bl4_codes")(set())
    assert {(c["code"], c["expired"]) for c in codes} == {(B, False), (A, False)}


def test_round13_atomic_replacement_preserves_existing_owner_and_group(monkeypatch, tmp_path):
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    real_stat = scraper.Path.stat
    calls = []
    def fake_stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self.absolute() == output.absolute():
            fields = list(result)
            fields[4], fields[5] = 4242, 4343  # st_uid, st_gid of a host-owned file
            return os.stat_result(fields)
        return result
    monkeypatch.setattr(scraper.Path, "stat", fake_stat)
    monkeypatch.setattr(scraper.os, "fchown", lambda fd, uid, gid: calls.append((fd, uid, gid)), raising=False)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
    assert len(calls) == 1 and calls[0][1:] == (4242, 4343) and isinstance(calls[0][0], int)


def test_round13_unpermitted_ownership_preservation_warns_and_still_replaces(monkeypatch, tmp_path, caplog):
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    real_stat = scraper.Path.stat
    def fake_stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self.absolute() == output.absolute():
            fields = list(result)
            fields[4], fields[5] = 4242, 4343
            return os.stat_result(fields)
        return result
    def denied(*args):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(scraper.Path, "stat", fake_stat)
    monkeypatch.setattr(scraper.os, "fchown", denied, raising=False)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    with caplog.at_level("WARNING"):
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
    assert any("ownership" in record.getMessage().lower() for record in caplog.records)
    assert not list(output.parent.glob(".shiftcodes.json.*.tmp"))


@pytest.mark.parametrize("source", ["ign", "polygon"])
@pytest.mark.parametrize("label", ["Not Yet Expired SHiFT Codes", "Not Expired SHiFT Codes"])
def test_round13_gate_not_yet_expired_sections_stay_active(monkeypatch, source, label):
    assert scraper.section_is_expired([label]) is False
    response(monkeypatch, f"""<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>
    <ul><li>{B} (Skin)</li></ul><h2>{label}</h2><ul><li>{A} (Key)</li></ul>""", source=source)
    codes = getattr(scraper, f"scrape_{source}_bl4_codes")(set())
    assert {(c["code"], c["expired"]) for c in codes} == {(B, False), (A, False)}


def _host_owned_output(monkeypatch, tmp_path, chown):
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    real_stat = scraper.Path.stat
    def fake_stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self.absolute() == output.absolute():
            fields = list(result)
            fields[4], fields[5] = 4242, 4343
            return os.stat_result(fields)
        return result
    monkeypatch.setattr(scraper.Path, "stat", fake_stat)
    monkeypatch.setattr(scraper.os, "fchown", chown, raising=False)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    return output


def test_round13_gate_namespace_chown_einval_warns_and_still_replaces(monkeypatch, tmp_path, caplog):
    def invalid(path, uid, gid):
        raise OSError(errno.EINVAL, "Invalid argument")
    output = _host_owned_output(monkeypatch, tmp_path, invalid)
    with caplog.at_level("WARNING"):
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
    assert any("ownership" in record.getMessage().lower() for record in caplog.records)
    assert not list(output.parent.glob(".shiftcodes.json.*.tmp"))


def test_round13_gate_group_is_preserved_when_owner_cannot_be(monkeypatch, tmp_path, caplog):
    calls = []
    def owner_denied(path, uid, gid):
        calls.append((uid, gid))
        if uid != -1:
            raise PermissionError(errno.EPERM, "Operation not permitted")
    output = _host_owned_output(monkeypatch, tmp_path, owner_denied)
    with caplog.at_level("WARNING"):
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
    assert calls == [(4242, 4343), (-1, 4343)]
    assert any("owner" in record.getMessage().lower() for record in caplog.records)


def test_round13_gate_temp_mode_is_set_on_descriptor_not_swappable_path(monkeypatch, tmp_path):
    """Directory owners can swap the closed temp path for a symlink; never chmod/chown by path."""
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    output.chmod(0o640)
    victim = tmp_path / "victim"
    victim.write_text("secret")
    victim.chmod(0o600)
    real_write = scraper.tempfile.NamedTemporaryFile
    class Swapping:
        def __init__(self, *args, **kwargs):
            self.handle = real_write(*args, **kwargs)
        def __enter__(self):
            return self.handle.__enter__()
        def __exit__(self, *exc):
            result = self.handle.__exit__(*exc)
            Path(self.handle.name).unlink()
            Path(self.handle.name).symlink_to(victim)  # race: swap after close
            return result
    monkeypatch.setattr(scraper.tempfile, "NamedTemporaryFile", Swapping)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    try:
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    except OSError:
        pass
    assert victim.stat().st_mode & 0o7777 == 0o600
    assert victim.read_text() == "secret"


@pytest.mark.parametrize("heading,expired", [
    ("Upcoming and Expired SHiFT Codes", False), ("Expired & Upcoming Codes", False)])
def test_round13_gate_upcoming_counts_as_active_status(heading, expired):
    assert scraper.section_is_expired([heading]) is expired
    assert scraper.section_is_expired(["Upcoming SHiFT Codes", "Expired SHiFT Codes"]) is False


@pytest.mark.parametrize("uid,gid,expected_calls", [
    (65534, 65534, []), (65534, 4343, [(-1, 4343)]), (4242, 65534, [(4242, -1)])])
def test_round13_gate_overflow_ids_are_never_mirrored(monkeypatch, tmp_path, caplog, uid, gid, expected_calls):
    """User-namespace overflow IDs are not the real owner; mirroring them hands the file to nobody."""
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    real_stat = scraper.Path.stat
    def fake_stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self.absolute() == output.absolute():
            fields = list(result)
            fields[4], fields[5] = uid, gid
            return os.stat_result(fields)
        return result
    calls = []
    monkeypatch.setattr(scraper, "namespace_overflow_ids", lambda: (65534, 65534))
    monkeypatch.setattr(scraper.Path, "stat", fake_stat)
    monkeypatch.setattr(scraper.os, "fchown", lambda fd, u, g: calls.append((u, g)), raising=False)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    with caplog.at_level("WARNING"):
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
    assert calls == expected_calls
    assert any("ownership" in record.getMessage().lower() for record in caplog.records)


def test_round14_real_65534_owner_is_mirrored_outside_user_namespaces(monkeypatch, tmp_path):
    """Outside a partial user-namespace map, 65534 is a real account (nobody/nogroup), not 'unmapped'."""
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "sys/kernel").mkdir(parents=True)
    for name in ("uid_map", "gid_map"):
        (proc / "self" / name).write_text("         0          0 4294967295\n")
    for name in ("overflowuid", "overflowgid"):
        (proc / "sys/kernel" / name).write_text("65534\n")
    monkeypatch.setattr(scraper, "PROC_ROOT", proc)
    real_stat = scraper.Path.stat
    def fake_stat(self, *args, **kwargs):
        result = real_stat(self, *args, **kwargs)
        if self.absolute() == output.absolute():
            fields = list(result)
            fields[4], fields[5] = 65534, 65534
            return os.stat_result(fields)
        return result
    calls = []
    monkeypatch.setattr(scraper.Path, "stat", fake_stat)
    monkeypatch.setattr(scraper.os, "fchown", lambda fd, u, g: calls.append((u, g)), raising=False)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert calls == [(65534, 65534)]


@pytest.mark.parametrize("uid_map,expected", [
    ("0 0 4294967295", (None, None)), ("0 100000 65536", (65534, 65534))])
def test_round14_overflow_ids_apply_only_inside_partial_user_namespace_maps(monkeypatch, tmp_path, uid_map, expected):
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "sys/kernel").mkdir(parents=True)
    for name in ("uid_map", "gid_map"):
        (proc / "self" / name).write_text(uid_map + "\n")
    for name in ("overflowuid", "overflowgid"):
        (proc / "sys/kernel" / name).write_text("65534\n")
    monkeypatch.setattr(scraper, "PROC_ROOT", proc)
    assert scraper.namespace_overflow_ids() == expected


@pytest.mark.parametrize("winerror", [32, 5])
def test_round14_windows_sharing_violation_on_replace_is_retried(monkeypatch, tmp_path, winerror):
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    real_replace = Path.replace
    attempts = []
    def flaky(pending, target):
        attempts.append(pending)
        if len(attempts) < 3:
            error = PermissionError(13, "The process cannot access the file")
            error.winerror = winerror
            raise error
        return real_replace(pending, target)
    monkeypatch.setattr(Path, "replace", flaky)
    monkeypatch.setattr(scraper.time, "sleep", lambda seconds: None)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert len(attempts) == 3
    assert json.loads(output.read_text())[0]["codes"][0]["reward"] == "Updated Skin"
    assert not list(output.parent.glob(".shiftcodes.json.*.tmp"))


def test_round14_non_sharing_permission_error_is_not_retried(monkeypatch, tmp_path):
    primary = [table([row()])]
    isolated_main(monkeypatch, tmp_path, previous(), primary)
    output = tmp_path / "data/shiftcodes.json"
    original = output.read_bytes()
    attempts = []
    def denied(pending, target):
        attempts.append(pending)
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(Path, "replace", denied)
    monkeypatch.setattr(scraper.time, "sleep", lambda seconds: None)
    primary[0]["codes"][0]["reward"] = "Updated Skin"
    with pytest.raises(PermissionError):
        scraper.main(SimpleNamespace(user=None, repo=None, token=None))
    assert len(attempts) == 1 and output.read_bytes() == original


@pytest.mark.parametrize("value,expired", [
    ("Not expired", False), ("Not yet expired", False), ("Active", False), ("Upcoming", False),
    ("No", False), ("", False), ("Yes", True), ("Expired", True), ("No longer active", True)])
def test_round15_ign_status_cell_wording_is_interpreted_not_truthy(monkeypatch, value, expired):
    response(monkeypatch, f"""<h2>Active SHiFT Codes</h2><table>
    <tr><th>SHiFT Code</th><th>Reward</th><th>Expired</th></tr>
    <tr><td>{A}</td><td>Key</td><td>{value}</td></tr></table>""", source="ign")
    codes = scraper.scrape_ign_bl4_codes(set())
    assert [(c["code"], c["expired"]) for c in codes] == [(A, expired)]


@pytest.mark.parametrize("value,expired", [("Not expired", False), ("Yes", True), ("No", False)])
def test_round15_mentalmars_status_cell_wording_is_interpreted_not_truthy(monkeypatch, value, expired):
    response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1><table>"
             "<tr><th>SHiFT Code</th><th>Reward</th><th>Expired</th></tr>"
             f"<tr><td>{A}</td><td>Key</td><td>{value}</td></tr></table></article>", primary=True)
    rows = [entry for source in scraper.scrape_codes(scraper.webpages[0]) for entry in source["codes"]]
    assert [(r["code"], r["expired"]) for r in rows] == [(A, expired)]


@pytest.mark.parametrize("include_expired", [True, False])
def test_round15_expired_current_pc_evidence_is_not_resurrected_by_legacy_pc_history(include_expired):
    baseline = previous(dict(row(), type="shift", game="Borderlands 4", platform="pc",
                             archived="2024-01-01 00:00:00", link="https://example.invalid/old"))
    tables = [[table([dict(row(), expired=True)], "pc", platform_authoritative=True, platform_explicit=True)]]
    inclusive = scraper.generateAutoshiftJSON(tables, baseline, True)
    output = scraper.generateAutoshiftJSON(tables, baseline, include_expired)
    scraper.carry_forward_previous_codes(output, baseline, include_expired,
        platform_mappings=scraper.authoritative_platforms(tables),
        confirmed_platforms=scraper.current_named_platforms(tables), current_records=inclusive[0]["codes"])
    assert not [entry for entry in output[0]["codes"] if not entry["expired"]]
    # Owner Q3: legacy "pc" history is preserved, but carries the current expiry.
    assert ("pc" in {entry["platform"] for entry in output[0]["codes"]}) is include_expired


def test_round15_polygon_code_section_without_legacy_anchor_is_still_discovered(monkeypatch):
    body = f"""<h2 id='active-bl4-codes'>All Active Borderlands 4 SHiFT Codes</h2>
    <ul><li>{A} (Key)</li></ul><h2>Comments</h2><ul><li>{B} (Comment)</li></ul>"""
    codes = bounded_supplement(monkeypatch, "polygon", body)
    assert [(c["code"], c["expired"]) for c in codes] == [(A, False)]


def test_round15_polygon_without_any_code_section_warns(monkeypatch, caplog):
    body = f"<h2 id='how-to-redeem'>How to redeem</h2><ul><li>{A} (Example)</li></ul>"
    with caplog.at_level("WARNING"):
        codes = bounded_supplement(monkeypatch, "polygon", body)
    assert codes == []
    assert any("polygon" in r.getMessage().lower() and "section" in r.getMessage().lower() for r in caplog.records)


@pytest.mark.parametrize("value", ["Not yet", "No.", "Nope", "Never", "Unknown", "N/A", "-", "TBD", "???", "Active"])
def test_round15_gate_negative_pending_or_placeholder_status_cells_are_not_expired(monkeypatch, value):
    response(monkeypatch, f"""<h2>Active SHiFT Codes</h2><table>
    <tr><th>SHiFT Code</th><th>Reward</th><th>Expired?</th></tr>
    <tr><td>{A}</td><td>Key</td><td>{value}</td></tr></table>""", source="ign")
    assert [(c["code"], c["expired"]) for c in scraper.scrape_ign_bl4_codes(set())] == [(A, False)]
    assert scraper.status_cell_expired(value) is False


@pytest.mark.parametrize("value", ["Yes", "Y", "x", "Yes!", "yes \u2713", "\u2713", "Expired", "Expired 2025-01-01", "No longer active"])
def test_round15_gate_positive_status_cells_are_expired(value):
    assert scraper.status_cell_expired(value) is True


def _legacy_pc_history(*extra):
    pc = dict(row(), type="shift", game="Borderlands 4", platform="pc", archived="2024-01-01 00:00:00",
              link="https://example.invalid/old")
    return previous(pc, *extra)


@pytest.mark.parametrize("current_steam", [False, True])
def test_round15_gate_main_active_view_uses_only_this_runs_generated_records(monkeypatch, tmp_path, current_steam):
    """Carried history is not current evidence: both views must agree on a legacy pc row."""
    history = _legacy_pc_history(
        dict(row(), type="shift", game="Borderlands 4", platform="steam", expired=not current_steam,
             archived="2024-01-01 00:00:00", link="https://example.invalid/old"),
        dict(row(), type="shift", game="Borderlands 4", platform="epic", expired=True,
             archived="2024-01-01 00:00:00", link="https://example.invalid/old"))
    primary = [table([row()], "steam", platform_authoritative=True, platform_explicit=True)] if current_steam else []
    calls = []
    real = scraper.carry_forward_previous_codes
    def spy(autoshift, previous_codes, include_expired, **kwargs):
        result = real(autoshift, previous_codes, include_expired, **kwargs)
        calls.append((include_expired, copy.deepcopy(autoshift[0]["codes"]), kwargs.get("current_records")))
        return result
    monkeypatch.setattr(scraper, "carry_forward_previous_codes", spy)
    isolated_main(monkeypatch, tmp_path, history, primary)
    (_, inclusive, _), (_, active, current) = calls
    generated = {(e["platform"], e["expired"]) for e in current}
    assert ("pc", False) not in generated  # carried history never counts as this run's records
    active_pc = [e for e in inclusive if e["platform"] == "pc" and not e["expired"]]
    assert bool(active_pc) == bool([e for e in active if e["platform"] == "pc"])


@pytest.mark.parametrize("source", ["ign", "mentalmars"])
@pytest.mark.parametrize("value", ["Not yet - expires Jan 5, 2027", "No (expires Dec 31, 2026)", "Never (Sept 11)",
                                   "Pending (Dec 31)", "Unknown (Mar 3)", "Valid until Dec 31, 2026", "2027-01-05"])
def test_round15_gate2_dates_in_non_answers_do_not_expire(monkeypatch, source, value):
    table_html = ("<table><tr><th>SHiFT Code</th><th>Reward</th><th>Expired?</th></tr>"
                  f"<tr><td>{A}</td><td>Key</td><td>{value}</td></tr></table>")
    if source == "ign":
        response(monkeypatch, "<h2>Active SHiFT Codes</h2>" + table_html, source="ign")
        rows = scraper.scrape_ign_bl4_codes(set())
    else:
        response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1>" + table_html + "</article>", primary=True)
        rows = [entry for t in scraper.scrape_codes(scraper.webpages[0]) for entry in t["codes"]]
    assert [(r["code"], r["expired"]) for r in rows] == [(A, False)]


@pytest.mark.parametrize("include_expired", [True, False])
def test_round15_gate2_current_reward_beats_history_on_covered_alias_row(include_expired):
    baseline = previous(dict(row(), type="shift", game="Borderlands 4", platform="pc", reward="Golden Key",
                             archived="2024-01-01 00:00:00", link="https://example.invalid/old"))
    tables = [[table([dict(row(), reward="3 Golden Keys")], "pc", platform_authoritative=True, platform_explicit=True)]]
    generated = scraper.generateAutoshiftJSON(tables, baseline, True)
    current = list(generated[0]["codes"])
    output = scraper.generateAutoshiftJSON(tables, baseline, include_expired)
    scraper.carry_forward_previous_codes(output, baseline, include_expired,
        platform_mappings=scraper.authoritative_platforms(tables),
        confirmed_platforms=scraper.current_named_platforms(tables), current_records=current)
    assert {e["platform"]: e["reward"] for e in output[0]["codes"]} == {
        "steam": "3 Golden Keys", "epic": "3 Golden Keys", "pc": "3 Golden Keys"}


@pytest.mark.parametrize("source", ["ign", "mentalmars"])
@pytest.mark.parametrize("value", ["Not active until Jan 5, 2027", "Inactive until Jan 5, 2027", "Hasn't expired",
                                   "Isn\u2019t expired", "Has not expired", "Expired: No", "Expired - No", "Expired?"])
def test_round15_gate3_status_cell_non_answers_never_expire(monkeypatch, source, value):
    table_html = ("<table><tr><th>SHiFT Code</th><th>Reward</th><th>Expired?</th></tr>"
                  f"<tr><td>{A}</td><td>Key</td><td>{value}</td></tr></table>")
    if source == "ign":
        response(monkeypatch, "<h2>Active SHiFT Codes</h2>" + table_html, source="ign")
        rows = scraper.scrape_ign_bl4_codes(set())
    else:
        response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1>" + table_html + "</article>", primary=True)
        rows = [entry for t in scraper.scrape_codes(scraper.webpages[0]) for entry in t["codes"]]
    assert [(r["code"], r["expired"]) for r in rows] == [(A, False)]


@pytest.mark.parametrize("value", ["Expired: Yes", "Expired on Jan 5, 2026", "Expired 2025-01-01", "Inactive", "YES"])
def test_round15_gate3_whitelisted_positive_status_cells_expire(value):
    assert scraper.status_cell_expired(value) is True


@pytest.mark.parametrize("text", ["Hasn't expired yet", "Isn't expired", "Has not expired"])
def test_round15_gate3_contracted_negatives_are_not_expired_text(text):
    assert scraper.explicitly_expired(text) is False


@pytest.mark.parametrize("note", ["Not expired", "Not yet expired", "No longer expired", "Not expired as of Dec 1"])
def test_round15_gate4_ign_status_cell_excluded_by_position_not_substring(monkeypatch, note):
    response(monkeypatch, f"""<h2>Active SHiFT Codes</h2><table>
    <tr><th>SHiFT Code</th><th>Reward</th><th>Expired?</th><th>Notes</th></tr>
    <tr><td>{A}</td><td>Key</td><td>No</td><td>{note}</td></tr></table>""", source="ign")
    assert [(c["code"], c["expired"]) for c in scraper.scrape_ign_bl4_codes(set())] == [(A, False)]


@pytest.mark.parametrize("value", ["Expired no, valid until Jan 5, 2027", "Expired not until Jan 5, 2027",
                                   "Expired No 2027-01-05", "Expired in 5 days", "Expired unknown 2027",
                                   "Expired soon - Jan 5, 2027"])
def test_round15_gate4_expired_tail_must_be_an_actual_date(value):
    assert scraper.status_cell_expired(value) is False


@pytest.mark.parametrize("value", ["Expired 2025-01-01", "Expired on Jan 5, 2026", "Expired 01/05/2026",
                                   "Expired Sept 11", "Expired 5th Jan 2026", "Expired on 2025-01-01 12:00"])
def test_round15_gate4_expired_with_real_dates_still_expire(value):
    assert scraper.status_cell_expired(value) is True


@pytest.mark.parametrize("value", ["Expired maybe 5", "Expired maybe 12", "Expired 5 decades", "Expired mayday 3"])
def test_round15_gate5_month_prefixed_words_are_not_dates(value):
    assert scraper.status_cell_expired(value) is False


@pytest.mark.parametrize("value", ["Expired: 2025-01-05", "Expired 2025/01/05", "Expired 2025-01-01T12:00:00Z",
                                   "Expired 2025-01-01T12:00:00+00:00", "Expired January 5, 2026", "Expired Sept. 11"])
def test_round15_gate5_more_real_date_forms_expire(value):
    assert scraper.status_cell_expired(value) is True


@pytest.mark.parametrize("phrase", ["haven't expired yet", "aren't expired", "wasn't expired", "weren\u2019t expired",
                                    "have not expired", "had not expired"])
def test_round15_gate5_all_contracted_negatives_are_not_expired(monkeypatch, phrase):
    assert scraper.explicitly_expired(phrase) is False
    response(monkeypatch, f"""<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>
    <ul><li>{A} (Key) - {phrase}</li></ul>""", source="polygon")
    assert [(c["code"], c["expired"]) for c in scraper.scrape_polygon_bl4_codes(set())] == [(A, False)]


@pytest.mark.parametrize("status,expired", [("Expired: No", False), ("Yes", True)])
def test_round15_gate5_row_header_th_does_not_shift_ign_columns(monkeypatch, status, expired):
    response(monkeypatch, f"""<h2>Active SHiFT Codes</h2><table>
    <tr><th>SHiFT Code</th><th>Reward</th><th>Expired?</th><th>Notes</th></tr>
    <tr><th scope="row">{A}</th><td>Key</td><td>{status}</td><td>Works on all platforms</td></tr></table>""", source="ign")
    assert [(c["code"], c["reward"], c["expired"]) for c in scraper.scrape_ign_bl4_codes(set())] == [(A, "Key", expired)]


@pytest.mark.parametrize("status,expired", [("No", False), ("Yes", True)])
def test_round15_gate5_row_header_th_does_not_shift_mentalmars_columns(monkeypatch, status, expired):
    response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1><table>"
             "<tr><th>SHiFT Code</th><th>Reward</th><th>Expired</th></tr>"
             f"<tr><th scope='row'>{A}</th><td>Key</td><td>{status}</td></tr></table></article>", primary=True)
    rows = [entry for t in scraper.scrape_codes(scraper.webpages[0]) for entry in t["codes"]]
    assert [(r["code"], r["reward"], r["expired"]) for r in rows] == [(A, "Key", expired)]


def test_round16_mixed_storefront_status_does_not_expire_alias_or_spread_next_run(monkeypatch, tmp_path):
    """A Steam-only expiry must not mark legacy pc expired, nor reach Epic on the next identical run."""
    history = previous(dict(row(), type="shift", game="Borderlands 4", platform="pc",
                            archived="2024-01-01 00:00:00", link="https://example.invalid/old"))
    primary = [table([row()], "pc", platform_authoritative=True, platform_explicit=True),
               table([dict(row(), expired=True)], "steam", platform_authoritative=True, platform_explicit=True)]
    runs = []
    for _ in range(2):
        history = isolated_main(monkeypatch, tmp_path, history, primary)
        runs.append({e["platform"]: e["expired"] for e in history[0]["codes"] if e["code"] == A})
    assert runs == [{"steam": True, "epic": False, "pc": False}] * 2


def test_round16_all_storefronts_expired_still_expire_alias(monkeypatch, tmp_path):
    history = previous(dict(row(), type="shift", game="Borderlands 4", platform="pc",
                            archived="2024-01-01 00:00:00", link="https://example.invalid/old"))
    primary = [table([dict(row(), expired=True)], "pc", platform_authoritative=True, platform_explicit=True)]
    out = isolated_main(monkeypatch, tmp_path, history, primary)
    assert {e["platform"]: e["expired"] for e in out[0]["codes"] if e["code"] == A} == {
        "steam": True, "epic": True, "pc": True}


@pytest.mark.parametrize("headers,expected", [
    (("SHiFT Code", "Xbox Reward", "Expires"), "universal"),
    (("Reward", "Expires", "PlayStation Notes", "SHiFT Code"), "universal"),
    (("Xbox SHiFT Code", "Reward", "Expires"), "xbox"),
])
def test_round16_only_the_code_column_header_scopes_a_table(monkeypatch, headers, expected):
    cells = {"SHiFT Code": A, "Xbox SHiFT Code": A}
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join(f"<td>{cells.get(h, 'Key' if 'Reward' in h else 'Unknown')}</td>" for h in headers)
    response(monkeypatch, f"<article><h1>Borderlands 4 SHiFT Codes</h1><h2>Active SHiFT Codes</h2>"
             f"<table><tr>{head}</tr><tr>{body}</tr></table></article>", primary=True)
    assert [t["platform"] for t in scraper.scrape_codes(scraper.webpages[0])] == [expected]


@pytest.mark.parametrize("headers", [None, {"Content-Type": "text/html; charset=utf-8"}])
def test_round16_utf8_pages_decode_even_when_a_charset_sniffer_guesses_cp1252(monkeypatch, headers):
    """bs4 may consult chardet when markup has no meta charset; that guess must not beat UTF-8."""
    import bs4.dammit
    monkeypatch.setattr(bs4.dammit, "_chardet_dammit", lambda s: "windows-1252")
    html = supplement_fragment("polygon", f"""<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>
    <ul><li>{A} (Key) - weren\u2019t expired</li></ul>""")
    monkeypatch.setattr(scraper, "fetch_source_page", lambda url: SimpleNamespace(
        content=html.encode("utf-8"), text=html, status_code=200, headers=headers or {}))
    assert [(c["code"], c["expired"]) for c in scraper.scrape_polygon_bl4_codes(set())] == [(A, False)]


def test_round16_http_charset_header_is_honoured(monkeypatch):
    html = "<html><body><p>Caf\u00e9 \u2019</p></body></html>"
    response_obj = SimpleNamespace(content=html.encode("cp1252"), headers={"Content-Type": "text/html; charset=windows-1252"})
    assert scraper.page_soup(response_obj).p.get_text() == "Caf\u00e9 \u2019"


def _frozen_clock(monkeypatch, when):
    from datetime import datetime as real_datetime

    class Frozen(real_datetime):
        @classmethod
        def now(cls, tz=None):
            moment = real_datetime.fromisoformat(when)
            return moment if tz is None else moment.astimezone(tz)
    monkeypatch.setattr(scraper, "datetime", Frozen)


def test_round16_gate_alias_takes_latest_storefront_date_and_never_spreads_sibling_dates(monkeypatch, tmp_path):
    history = previous(dict(row(), type="shift", game="Borderlands 4", platform="pc",
                            archived="2024-01-01 00:00:00", link="https://example.invalid/old"))
    primary = [table([dict(row(), expires="2027-01-05")], "steam", platform_authoritative=True, platform_explicit=True),
               table([dict(row(), expires="2027-06-30")], "epic", platform_authoritative=True, platform_explicit=True)]
    runs = []
    for when in ["2026-12-18T12:00:00+00:00", "2027-01-10T12:00:00+00:00", "2027-01-11T12:00:00+00:00"]:
        _frozen_clock(monkeypatch, when)
        history = isolated_main(monkeypatch, tmp_path, history, primary)
        runs.append({e["platform"]: (e["expires"], e["expired"]) for e in history[0]["codes"] if e["code"] == A})
    assert runs[0] == {"steam": ("2027-01-05", False), "epic": ("2027-06-30", False), "pc": ("2027-06-30", False)}
    assert runs[1] == runs[2] == {"steam": ("2027-01-05", True), "epic": ("2027-06-30", False), "pc": ("2027-06-30", False)}


def test_round16_gate_alias_without_a_date_on_every_storefront_has_no_date(monkeypatch, tmp_path):
    history = previous(dict(row(), type="shift", game="Borderlands 4", platform="pc",
                            archived="2024-01-01 00:00:00", link="https://example.invalid/old"))
    primary = [table([dict(row(), expires="2027-01-05")], "steam", platform_authoritative=True, platform_explicit=True),
               table([row()], "epic", platform_authoritative=True, platform_explicit=True)]
    _frozen_clock(monkeypatch, "2027-01-10T12:00:00+00:00")
    out = isolated_main(monkeypatch, tmp_path, history, primary)
    assert {e["platform"]: (e["expires"], e["expired"]) for e in out[0]["codes"] if e["code"] == A} == {
        "steam": ("2027-01-05", True), "epic": ("Unknown", False), "pc": ("Unknown", False)}


@pytest.mark.parametrize("header,meta", [("text/html; charset=undefined", ""), ("text/html", '<meta charset="undefined">')])
def test_round16_gate_undecodable_charset_names_fall_through(monkeypatch, header, meta):
    html = supplement_fragment("polygon", f"""{meta}<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>
    <ul><li>{A} (Key) - weren\u2019t expired</li></ul>""")
    monkeypatch.setattr(scraper, "fetch_source_page", lambda url: SimpleNamespace(
        content=html.encode("utf-8"), text=html, status_code=200, headers={"Content-Type": header}))
    assert [(c["code"], c["expired"]) for c in scraper.scrape_polygon_bl4_codes(set())] == [(A, False)]


@pytest.mark.parametrize("charset", ["ISO-8859-1", "windows-1252"])
def test_round16_gate_utf8_bom_beats_a_legacy_header_charset(monkeypatch, charset):
    html = supplement_fragment("polygon", f"""<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>
    <ul><li>{A} (Key) - weren\u2019t expired</li></ul>""")
    monkeypatch.setattr(scraper, "fetch_source_page", lambda url: SimpleNamespace(
        content=b"\xef\xbb\xbf" + html.encode("utf-8"), text=html, status_code=200,
        headers={"Content-Type": f"text/html; charset={charset}"}))
    assert [(c["code"], c["expired"]) for c in scraper.scrape_polygon_bl4_codes(set())] == [(A, False)]
    soup = scraper.page_soup(SimpleNamespace(content=b"\xef\xbb\xbf<p>Caf\xc3\xa9</p>",
                                             headers={"Content-Type": f"text/html; charset={charset}"}))
    assert soup.p.get_text() == "Caf\u00e9" and "\u00ef\u00bb\u00bf" not in str(soup)


def _polygon_bytes(monkeypatch, body, content_type):
    monkeypatch.setattr(scraper, "fetch_source_page", lambda url: SimpleNamespace(
        content=body, status_code=200, headers={"Content-Type": content_type} if content_type else {}))
    return [(c["code"], c["expired"]) for c in scraper.scrape_polygon_bl4_codes(set())]


def _polygon_fragment(meta=""):
    return supplement_fragment("polygon", f"""{meta}<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>
    <ul><li>{A} (Key) - weren\u2019t expired</li></ul>""")


@pytest.mark.parametrize("content_type", ["text/html; charset=ISO-8859-1", "text/html; charset=latin1",
                                          "text/html; charset=us-ascii", "text/html; charset=windows-1252", None])
def test_round16_gate2_legacy_cp1252_page_under_latin1_labels(monkeypatch, content_type):
    assert _polygon_bytes(monkeypatch, _polygon_fragment().encode("cp1252"), content_type) == [(A, False)]


def test_round16_gate2_markup_declared_latin1_means_windows_1252(monkeypatch):
    body = _polygon_fragment('<meta charset="iso-8859-1">').encode("cp1252")
    assert _polygon_bytes(monkeypatch, body, None) == [(A, False)]


@pytest.mark.parametrize("content_type", ["text/html; charset=ISO-8859-1", "text/html; charset=windows-1252"])
def test_round16_gate2_utf8_page_mislabelled_by_the_server_stays_utf8(monkeypatch, content_type):
    body = _polygon_fragment('<meta charset="utf-8">').encode("utf-8")
    assert _polygon_bytes(monkeypatch, body, content_type) == [(A, False)]


def test_round16_gate2_bomless_utf16_label_is_honoured():
    soup = scraper.page_soup(SimpleNamespace(content="<p>Caf\u00e9</p>".encode("utf-16-le"),
                                             headers={"Content-Type": "text/html; charset=utf-16le"}))
    assert soup.p.get_text() == "Caf\u00e9"


@pytest.mark.parametrize("include_expired", [True, False])
def test_round17_alias_follows_expired_storefront_history_without_current_rows(include_expired):
    old = dict(type="shift", game="Borderlands 4", archived="2024-01-01 00:00:00", link="https://example.invalid/old")
    baseline = previous(dict(row(), platform="pc", **old), dict(row(), platform="steam", **old, expired=True),
                        dict(row(), platform="epic", **old, expired=True))
    output = scraper.generateAutoshiftJSON([], baseline, include_expired)
    scraper.carry_forward_previous_codes(output, baseline, include_expired, current_records=[])
    rows = {e["platform"]: e["expired"] for e in output[0]["codes"] if e["code"] == A}
    assert rows == ({"pc": True, "steam": True, "epic": True} if include_expired else {})


@pytest.mark.parametrize("epic_expired", [False, True])
def test_round17_alias_mixes_current_and_history_per_storefront(epic_expired):
    old = dict(type="shift", game="Borderlands 4", archived="2024-01-01 00:00:00", link="https://example.invalid/old")
    baseline = previous(dict(row(), platform="pc", **old), dict(row(), platform="epic", **old, expired=epic_expired))
    tables = [[table([dict(row(), expired=True)], "steam", platform_authoritative=True, platform_explicit=True)]]
    output = scraper.generateAutoshiftJSON(tables, baseline, True)
    current = list(output[0]["codes"])
    scraper.carry_forward_previous_codes(output, baseline, True, platform_mappings=scraper.authoritative_platforms(tables),
        confirmed_platforms=scraper.current_named_platforms(tables), current_records=current)
    rows = {e["platform"]: e["expired"] for e in output[0]["codes"] if e["code"] == A}
    assert rows == {"steam": True, "epic": epic_expired, "pc": epic_expired}


def test_round17_alias_without_state_for_every_storefront_keeps_its_history():
    old = dict(type="shift", game="Borderlands 4", archived="2024-01-01 00:00:00", link="https://example.invalid/old")
    baseline = previous(dict(row(), platform="pc", **old), dict(row(), platform="steam", **old, expired=True))
    output = scraper.generateAutoshiftJSON([], baseline, True)
    scraper.carry_forward_previous_codes(output, baseline, True, current_records=[])
    assert {e["platform"]: e["expired"] for e in output[0]["codes"] if e["code"] == A} == {"pc": False, "steam": True}


def _mm_rows(monkeypatch, body):
    response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1>" + body + "</article>", primary=True)
    return sorted((r["code"], t["platform"], r["expired"]) for t in scraper.scrape_codes(scraper.webpages[0]) for r in t["codes"])


@pytest.mark.parametrize("heading", ["Not active until January 5, 2027", "Inactive until Jan 5", "Not Active Before Launch",
                                     "Not Yet Active", "Upcoming SHiFT Codes"])
def test_round18_pending_start_headings_are_not_expired(monkeypatch, heading):
    body = f"<h2>{heading}</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>Key</td></tr></table>"
    assert _mm_rows(monkeypatch, body) == [(A, "universal", False)]


@pytest.mark.parametrize("heading", ["Not Active", "No Longer Active", "Inactive SHiFT Codes", "Inactive Codes",
                                     "Inactive from May 1", "No Longer Active Since Jan 5"])
def test_round18_negated_activity_headings_still_expire(monkeypatch, heading):
    body = f"<h2>{heading}</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>Key</td></tr></table>"
    assert _mm_rows(monkeypatch, body) == [(A, "universal", True)]


NESTED = (f"<table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}"
          f"<table><tr><th>Xbox SHiFT Code</th></tr><tr><td><s>{B}</s></td></tr></table></td><td>Key</td></tr></table>")


def test_round18_mentalmars_nested_table_is_its_own_table(monkeypatch):
    assert _mm_rows(monkeypatch, "<h2>Active SHiFT Codes</h2>" + NESTED) == [(A, "universal", False), (B, "xbox", True)]


def test_round18_ign_nested_table_is_its_own_table(monkeypatch):
    response(monkeypatch, "<h2>Active SHiFT Codes</h2>" + NESTED, source="ign")
    rows = sorted((c["code"], c.get("platform", "universal"), c["expired"]) for c in scraper.scrape_ign_bl4_codes(set()))
    assert rows == [(A, "universal", False), (B, "xbox", True)]

def test_round18_gate_no_longer_active_until_further_notice_is_expired(monkeypatch):
    body = (f"<h2>No Longer Active Until Further Notice</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>"
            f"<tr><td>{A}</td><td>Key</td></tr></table>")
    assert _mm_rows(monkeypatch, body) == [(A, "universal", True)]


def test_round18_representability_check_uses_one_instant(monkeypatch):
    from datetime import datetime as real_datetime
    ticks = iter(["2027-01-04T23:59:59+00:00"] + ["2027-01-05T00:00:01+00:00"] * 50)

    class Advancing(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime.fromisoformat(next(ticks))
    monkeypatch.setattr(scraper, "datetime", Advancing)
    rows = [dict(row(), game="Borderlands 4", platform=p, expires="2027-01-05T00:00:00+00:00") for p in ("universal", "xbox")]
    scraper.require_representable_platform_expiry(rows)  # both agree at any single instant


@pytest.mark.parametrize("heading", ["Not Active (until Jan 5)", "Not active, until Jan 5", "Inactive - till launch",
                                     "Not Active Until Further Notice"])
def test_round18_gate2_punctuated_pending_start_is_not_expired(monkeypatch, heading):
    body = f"<h2>{heading}</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>Key</td></tr></table>"
    assert _mm_rows(monkeypatch, body) == [(A, "universal", False)]


@pytest.mark.parametrize("row", [f"<td>{A}</td><td><s>{B}</s></td><td>{C}</td><td>Key</td>",
                                 f"<td colspan='3'>{A}</td><td>Key</td>", f"<td>{A}</td><td>{A}</td><td>{C} (expired)</td><td>Key</td>"])
@pytest.mark.parametrize("source", ["ign", "mentalmars"])
def test_round18_several_code_columns_are_skipped_loudly_not_guessed(monkeypatch, caplog, source, row):
    """Gate r18 (3 failing passes on per-column parsing): the layout is refused, never collapsed or guessed."""
    table_html = ("<table><tr><th>PC SHiFT Code</th><th>Xbox SHiFT Code</th><th>PlayStation SHiFT Code</th><th>Reward</th></tr>"
                  f"<tr>{row}</tr></table>")
    if source == "ign":
        response(monkeypatch, "<h2>Active SHiFT Codes</h2>" + table_html, source="ign")
        rows = scraper.scrape_ign_bl4_codes(set())
    else:
        rows = _mm_rows(monkeypatch, "<h2>Active SHiFT Codes</h2>" + table_html)
    assert rows == []
    assert "several SHiFT-code columns" in caplog.text


MULTI_IN_LI = (f"<ul><li>Platform codes:<table><tr><th>PC SHiFT Code</th><th>Xbox SHiFT Code</th><th>Reward</th></tr>"
               f"<tr><td>{A}</td><td><s>{B}</s></td><td>Key</td></tr></table></li></ul>")


def test_round18_focused_ign_list_item_does_not_swallow_a_refused_table(monkeypatch, caplog):
    response(monkeypatch, "<h2>Active SHiFT Codes</h2>" + MULTI_IN_LI, source="ign")
    assert scraper.scrape_ign_bl4_codes(set()) == []
    assert "several SHiFT-code columns" in caplog.text


def test_round18_focused_ign_list_item_with_single_column_table_parses_the_table(monkeypatch):
    html = (f"<h2>Active SHiFT Codes</h2><ul><li>Xbox: <table><tr><th>Xbox SHiFT Code</th><th>Reward</th></tr>"
            f"<tr><td><s>{B}</s></td><td>Key</td></tr></table></li><li>{A} (Skin)</li></ul>")
    response(monkeypatch, html, source="ign")
    rows = sorted((c["code"], c.get("platform", "universal"), c["expired"]) for c in scraper.scrape_ign_bl4_codes(set()))
    assert rows == [(A, "universal", False), (B, "xbox", True)]


def test_round18_focused_polygon_list_item_keeps_a_nested_table_text(monkeypatch):
    html = (f"""<h2 id="all-borderlands-4-shift-codes">Active SHiFT Codes</h2>"""
            f"<ul><li>Key codes <table><tr><td>{A}</td></tr></table></li></ul>")
    response(monkeypatch, html, source="polygon")
    assert [c["code"] for c in scraper.scrape_polygon_bl4_codes(set())] == [A]


@pytest.mark.parametrize("wrap", ["<li><del>Old: {t}</del></li>", "<li><s>{t}</s></li>", "<li>{t}</li>"])
def test_round18_focused_strike_wrapping_a_nested_table_still_expires_its_rows(monkeypatch, wrap):
    nested = f"<table><tr><th>SHiFT Code</th></tr><tr><td>{A}</td></tr></table>"
    response(monkeypatch, "<h2>Active SHiFT Codes</h2><ul>" + wrap.format(t=nested) + "</ul>", source="ign")
    assert [(c["code"], c["expired"]) for c in scraper.scrape_ign_bl4_codes(set())] == [(A, "<li>{t}</li>" != wrap)]


def test_round18_focused_table_only_strike_never_expires_the_enclosing_item_or_row(monkeypatch):
    xbox = f"<table><tr><th>Xbox SHiFT Code</th></tr><tr><td>{B}</td></tr></table>"
    response(monkeypatch, f"<h2>Active SHiFT Codes</h2><ul><li>{A} (Skin) <del>{xbox}</del></li></ul>", source="ign")
    ign = sorted((c["code"], c.get("platform", "universal"), c["expired"]) for c in scraper.scrape_ign_bl4_codes(set()))
    assert ign == [(A, "universal", False), (B, "xbox", True)]
    response(monkeypatch, f"<h2>Active SHiFT Codes</h2><table><tr><th>SHiFT Code</th></tr><tr><td>{A}<del>{xbox}</del></td></tr></table>",
             source="ign")
    assert [(c["code"], c["expired"]) for c in scraper.scrape_ign_bl4_codes(set()) if c["code"] == A] == [(A, False)]
    body = (f"<h2>Active SHiFT Codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr>"
            f"<tr><td>{A}</td><td>Key<del>{xbox}</del></td></tr></table>")
    assert (A, "universal", False) in _mm_rows(monkeypatch, body)


# xsmash's own helper: `if (codeObj.isPermanent || codeObj.expiresAt.getFullYear() >= 2030)` means
# "Permanent / Unknown Expiry"; its permanent codes use createDate(2030, 12, 31, 0, 0, 0, 0).
@pytest.mark.parametrize("args", ["2030, 12, 31, 0, 0, 0, 0", "2031, 1, 1, 2, 45, 0, 1", "2030, 1, 1, 0, 0, 0, 5"])
def test_xsmash_permanent_placeholder_year_is_not_an_expiry_date(monkeypatch, args):
    response(monkeypatch, f"<script>const GOLD_KEYS_DATA = [{{code: '{A}', expires: createDate({args}), title: 'Key'}}];</script>")
    codes = scraper.scrape_xsmash_codes(set())
    assert (codes[0]["expires"], codes[0]["expired"]) == ("Unknown", False)


def test_xsmash_real_dates_before_the_placeholder_year_are_kept(monkeypatch):
    response(monkeypatch, f"<script>const GOLD_KEYS_DATA = [{{code: '{A}', expires: createDate(2029, 12, 31, 23, 0, 0, 0), title: 'Key'}}];</script>")
    assert scraper.scrape_xsmash_codes(set())[0]["expires"] == "2029-12-31T23:00:00+00:00"


@pytest.mark.parametrize("cell,expected", [
    ("<strong><strong>5 Diamond Hunt Key</strong>s</strong>", "5 Diamond Hunt Keys"),
    ("<strong>1 Golden Key</strong><br><strong>SP 1+2 Credits</strong>", "1 Golden Key SP 1+2 Credits"),
    ("<strong>75 Golden PAX Keys</strong> <br><strong>+ 20 Diamond Keys</strong>", "75 Golden PAX Keys + 20 Diamond Keys"),
    ("<p>Weapon Skin</p><p>Golden Keys</p>", "Weapon Skin Golden Keys"),
    ("  3 <em>Golden</em>   Keys ", "3 Golden Keys"),
    ("Key<!-- hidden note -->s", "Keys"),
])
def test_reward_cells_join_inline_markup_like_the_rendered_page(monkeypatch, cell, expected):
    body = f"<h2>Active SHiFT Codes</h2><table><tr><th>SHiFT Code</th><th>Reward</th></tr><tr><td>{A}</td><td>{cell}</td></tr></table>"
    response(monkeypatch, "<article><h1>Borderlands 4 SHiFT Codes</h1>" + body + "</article>", primary=True)
    assert [r["reward"] for t in scraper.scrape_codes(scraper.webpages[0]) for r in t["codes"]] == [expected]
    response(monkeypatch, body, source="ign")
    assert [c["reward"] for c in scraper.scrape_ign_bl4_codes(set())] == [expected]



def _published(code, **extra):
    return dict(dict(code=code, type="shift", game="Borderlands 4", platform="universal", reward="1 Key",
                     archived="2025-01-01T00:00:00+00:00", expires="Unknown", expired=False,
                     link="https://xsmashx88x.github.io/bl4shiftcodes/"), **extra)


def _run_main_with_xsmash(tmp_path, monkeypatch, baseline, page):
    """Real xsmash parser + main; publication goes to an offline fake (returns whether it updated)."""
    (tmp_path / "data").mkdir(exist_ok=True)
    output = tmp_path / "data" / "shiftcodes.json"
    output.write_text(json.dumps(baseline))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scraper, "DIRNAME", str(tmp_path))
    monkeypatch.setattr(scraper, "scrape_codes", lambda page: [])
    for name in ["scrape_polygon_bl4_codes", "scrape_ign_bl4_codes"]:
        monkeypatch.setattr(scraper, name, lambda existing: [])
    response(monkeypatch, page)
    github, remote = fake_publisher(monkeypatch, baseline)
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    return json.loads(output.read_text()), remote.update_file.called


@pytest.mark.parametrize("old_link", ["https://xsmashx88x.github.io/bl4shiftcodes/",
                                      "https://mentalmars.com/game-news/borderlands-4-shift-codes/"])
def test_published_permanent_placeholder_is_replaced_and_republished(tmp_path, monkeypatch, old_link):
    """Earlier runs (this branch before the fix, and master, which links it to MentalMars)
    published xsmash's 2030 placeholder as a timestamp; history must not keep it alive."""
    baseline = previous(_published(A, expires="2030-12-31T00:00:00+00:00", link=old_link))
    page = f"<script>const GOLD_KEYS_DATA = [{{code: '{A}', expires: createDate(2030, 12, 31, 0, 0, 0, 0), title: '1 Key'}}];</script>"
    output, published = _run_main_with_xsmash(tmp_path, monkeypatch, baseline, page)
    assert [(c["expires"], c["expired"]) for c in output[0]["codes"] if c["code"] == A] == [("Unknown", False)]
    assert published, "the corrected placeholder is a semantic change and must be published"


def test_published_placeholder_is_cleaned_even_when_no_source_lists_the_code(tmp_path, monkeypatch):
    baseline = previous(_published(A, expires="2031-01-01T01:45:00+00:00"))
    output, _ = _run_main_with_xsmash(tmp_path, monkeypatch, baseline, "<script>const GOLD_KEYS_DATA = [];</script>")
    assert [c["expires"] for c in output[0]["codes"] if c["code"] == A] == ["Unknown"]


def test_human_2030_date_text_and_earlier_timestamps_are_not_placeholders():
    assert not scraper.is_permanent_expiry_placeholder("Dec 31, 2030")
    assert not scraper.is_permanent_expiry_placeholder("2029-12-31T23:00:00+00:00")
    assert not scraper.is_permanent_expiry_placeholder("2030-12-31")
    assert scraper.is_permanent_expiry_placeholder("2030-12-31T00:00:00+00:00")
