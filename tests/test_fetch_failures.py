"""Offline source-failure and publication-boundary regression tests."""
import json
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import autoshift_scraper as scraper


@pytest.mark.parametrize("error_name", ["SSLError", "InvalidURL", "TooManyRedirects"])
def test_permanent_request_errors_are_not_retried(monkeypatch, error_name):
    get = Mock(side_effect=getattr(scraper.requests.exceptions, error_name)("private error"))
    sleep = Mock()
    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(time, "sleep", sleep)
    with pytest.raises(getattr(scraper, "SourceFetchError", RuntimeError)) as exc:
        scraper.fetch_source_page("https://example.invalid/source")
    assert get.call_count == 1
    sleep.assert_not_called()
    assert error_name in str(exc.value)
    assert "attempt 1/3" in str(exc.value)
    assert "private error" not in str(exc.value)


@pytest.mark.parametrize("status", [403, 404, 429, 500])
def test_http_failure_is_not_retried_or_parsed(monkeypatch, status):
    response = scraper.requests.Response()
    response.status_code = status
    response.url = "https://example.invalid/source?secret=private"
    response._content = b"<figure>must not parse an error page</figure>"
    response._content_consumed = True
    close = Mock(wraps=response.close)
    response.close = close
    get = Mock(return_value=response)
    sleep = Mock()
    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(time, "sleep", sleep)
    with pytest.raises(getattr(scraper, "SourceFetchError", RuntimeError)) as exc:
        scraper.scrape_codes({
            "game": "Offline", "sourceURL": response.url, "platform_ordered_tables": ["universal"]
        })
    assert "HTTPError" in str(exc.value)
    assert get.call_count == 1
    sleep.assert_not_called()
    close.assert_called_once()


def test_retry_diagnostics_do_not_expose_credentials(monkeypatch, caplog):
    url = "https://user:password@example.invalid/source?token=private-query#private-fragment"
    get = Mock(side_effect=scraper.requests.ConnectionError("private-error " + url))
    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(time, "sleep", lambda delay: None)
    with pytest.raises(getattr(scraper, "SourceFetchError", RuntimeError)) as exc:
        scraper.scrape_codes({
            "game": "Offline", "sourceURL": url, "platform_ordered_tables": ["universal"]
        })
    displayed = caplog.text + "".join(traceback.format_exception(exc.value))
    assert "https://example.invalid/source" in displayed
    for private in ["user:", "password", "private-query", "private-fragment", "private-error"]:
        assert private not in displayed
    assert "attempt 1/3" in caplog.text
    assert "attempt 2/3" in caplog.text
    assert "attempt 3/3" in caplog.text
    # Issue #32 (fail forward): the unrecovered source is skipped, not the whole run.
    assert "skipping this source for this run" in str(exc.value)
    assert "not publishing" not in str(exc.value)


@pytest.mark.parametrize("name", [
    "scrape_codes", "scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"
])
def test_parser_errors_are_not_fetch_retries(monkeypatch, name):
    response = SimpleNamespace(content=b"ignored", text="ignored", raise_for_status=lambda: None)
    get = Mock(return_value=response)
    sleep = Mock()
    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(time, "sleep", sleep)
    if name == "scrape_xsmash_codes":
        # xsmash starts parsing by compiling its regular expressions.
        monkeypatch.setattr(scraper.re, "compile", Mock(side_effect=ValueError("parser failure")))
    else:
        monkeypatch.setattr(scraper, "BeautifulSoup", Mock(side_effect=ValueError("parser failure")))
    if name == "scrape_codes":
        with pytest.raises(ValueError, match="parser failure"):
            scraper.scrape_codes(scraper.webpages[0])
    else:
        assert getattr(scraper, name)(set()) == []
    assert get.call_count == 1
    sleep.assert_not_called()


def empty_source_html(url):
    # Owner Q4: successful empty pages need valid synthetic publisher identity,
    # otherwise strict layout refusal masks the later source-fetch failure.
    return (f"<html><head><link rel='canonical' href='{url}'></head><body class='postid-9001'>"
            "<div id='gp-content'><article class='post-9001' itemtype='http://schema.org/Article'>"
            "No new codes</article></div></body></html>").encode()


ALL_SOURCE_HOSTS = ["mentalmars.com", "polygon.com", "ign.com", "github.io"]


def offline_main_setup(monkeypatch, tmp_path, version, failed_sources):
    """One configured MentalMars page plus the three secondaries, all offline."""
    (tmp_path / "data").mkdir()
    output = tmp_path / "data" / "shiftcodes.json"
    meta = {} if version is None else {"version": version}
    previous = json.dumps([{"meta": meta, "codes": []}])
    output.write_text(previous)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scraper, "DIRNAME", str(tmp_path))
    monkeypatch.setattr(scraper, "webpages", scraper.webpages[:1])
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    github = Mock()
    repo = github.return_value.get_repo.return_value
    repo.get_contents.return_value = SimpleNamespace(
        decoded_content=previous.encode(), path="shiftcodes.json", sha="unused-sha")
    monkeypatch.setattr(scraper, "Github", github)
    calls = []
    delays = []

    def get(url, **kwargs):
        calls.append(url)
        if any(source in url for source in failed_sources):
            raise scraper.requests.ConnectionError("offline failure")
        response = scraper.requests.Response()
        response.status_code = 200
        response._content = empty_source_html(url)
        response._content_consumed = True
        return response

    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(time, "sleep", delays.append)
    return output, previous, github, repo, calls, delays


@pytest.mark.parametrize("version", [None, "0.1", "1", "2"])
@pytest.mark.parametrize("failed_source", ALL_SOURCE_HOSTS)
def test_main_publishes_other_sources_after_one_unrecovered_fetch(monkeypatch, tmp_path, failed_source, version):
    # Rewritten for issue #32 (fail forward); was test_main_never_publishes_after_unrecovered_fetch.
    # One unreachable source is skipped: the run still publishes and exits normally.
    output, previous, github, repo, calls, delays = offline_main_setup(
        monkeypatch, tmp_path, version, [failed_source])
    # Inert truthy placeholders exercise the publication branch without any credentials.
    args = SimpleNamespace(user="unused", repo="unused", token="unused")
    scraper.main(args)
    repo.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    written = json.loads(output.read_text())
    assert written[0]["meta"]["version"] == "2"
    if version == "2":
        repo.update_file.assert_not_called()  # nothing meaningful changed
    else:
        repo.update_file.assert_called_once()
        assert repo.update_file.call_args.args[1] == "migrated shiftcodes file"
        assert repo.update_file.call_args.args[3] == "unused-sha"
    assert sum(failed_source in url for url in calls) == 3
    assert all(sum(host in url for url in calls) == 1 for host in ALL_SOURCE_HOSTS if host != failed_source)
    assert delays == [1, 2]


@pytest.mark.parametrize("version", [None, "0.1", "1", "2"])
def test_main_never_publishes_when_every_source_fetch_fails(monkeypatch, tmp_path, version):
    # Issue #32: the old "never publish after an unrecovered fetch" contract now
    # applies only when every source is unreachable.
    output, previous, github, repo, calls, delays = offline_main_setup(
        monkeypatch, tmp_path, version, ALL_SOURCE_HOSTS)
    args = SimpleNamespace(user="unused", repo="unused", token="unused")
    with pytest.raises(getattr(scraper, "SourceOutageError", RuntimeError)) as exc:
        scraper.main(args)
    assert "All 4 sources" in str(exc.value)
    repo.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    repo.update_file.assert_not_called()
    assert output.read_text() == previous
    assert all(sum(host in url for url in calls) == 3 for host in ALL_SOURCE_HOSTS)
    assert len(calls) == 12
    assert delays == [1, 2] * 4


@pytest.mark.parametrize("persistent", [False, True])
def test_response_body_reset_uses_same_retry_budget(monkeypatch, persistent):
    """Exercise real urllib3 -> Requests exception translation, not a fake GET."""
    import io
    from urllib3.response import HTTPResponse

    class ResetBody(io.BytesIO):
        def read(self, *args, **kwargs):
            raise ConnectionResetError("offline connection reset during body read")

    calls = []
    delays = []

    def send(adapter, request, **kwargs):
        calls.append(kwargs)
        response = scraper.requests.Response()
        response.status_code = 200
        response.url = request.url
        response.request = request
        if persistent or len(calls) < 3:
            response.raw = HTTPResponse(body=ResetBody(), preload_content=False)
        else:
            response._content = b"recovered body"
            response._content_consumed = True
        return response

    monkeypatch.setattr(scraper.requests.adapters.HTTPAdapter, "send", send)
    monkeypatch.setattr(time, "sleep", delays.append)
    if persistent:
        with pytest.raises(scraper.SourceFetchError, match="ChunkedEncodingError"):
            scraper.fetch_source_page("https://example.invalid/source")
    else:
        response = scraper.fetch_source_page("https://example.invalid/source")
        assert response.content == b"recovered body"
    assert len(calls) == 3
    assert delays == [1, 2]
    assert all(kwargs["timeout"] == (5, 15) for kwargs in calls)


@pytest.mark.parametrize("version", [None, "0.1", "1"])
def test_failed_scrape_keeps_migration_pending_for_next_success(monkeypatch, tmp_path, version):
    # Rewritten for issue #32: a "failed" run is now one where every source is
    # unreachable (a single skipped source still publishes; see the next test).
    (tmp_path / "data").mkdir()
    output = tmp_path / "data" / "shiftcodes.json"
    meta = {} if version is None else {"version": version}
    output.write_text(json.dumps([{"meta": meta, "codes": []}]))
    original = output.read_bytes()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scraper, "DIRNAME", str(tmp_path))
    monkeypatch.setattr(scraper, "webpages", scraper.webpages[:1])
    github = Mock()
    repo = github.return_value.get_repo.return_value
    repo.get_contents.return_value = SimpleNamespace(
        decoded_content=output.read_bytes(), path="shiftcodes.json", sha="unused-sha")
    monkeypatch.setattr(scraper, "Github", github)
    failing = True

    def get(url, **kwargs):
        if failing:
            raise scraper.requests.ConnectionError("offline failure")
        response = scraper.requests.Response()
        response.status_code = 200
        response._content = empty_source_html(url)
        response._content_consumed = True
        return response

    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(time, "sleep", lambda delay: None)
    args = SimpleNamespace(user="unused", repo="unused", token="unused")
    with pytest.raises(getattr(scraper, "SourceOutageError", RuntimeError)):
        scraper.main(args)
    repo.update_file.assert_not_called()
    repo.get_contents.assert_called_once_with("shiftcodes.json", ref="main")
    assert output.read_bytes() == original  # migration still pending, nothing written
    github.reset_mock()
    failing = False
    scraper.main(args)
    github.assert_called_once_with("unused")
    repo.update_file.assert_called_once()
    assert repo.update_file.call_args.args[1] == "migrated shiftcodes file"
    published = json.loads(repo.update_file.call_args.args[2])
    assert published[0]["meta"]["version"] == "2"
    assert published[0]["meta"]["newcodecount"] == 0


@pytest.mark.parametrize("version", [None, "0.1", "1"])
@pytest.mark.parametrize("failed_source", ALL_SOURCE_HOSTS)
def test_migration_publishes_when_only_one_source_is_skipped(monkeypatch, tmp_path, version, failed_source):
    # Issue #32: a partial (fail-forward) run is a successful run, so a pending
    # migration publishes on it instead of waiting for every source to recover.
    output, previous, github, repo, calls, delays = offline_main_setup(
        monkeypatch, tmp_path, version, [failed_source])
    scraper.main(SimpleNamespace(user="unused", repo="unused", token="unused"))
    repo.update_file.assert_called_once()
    assert repo.update_file.call_args.args[1] == "migrated shiftcodes file"
    published = json.loads(repo.update_file.call_args.args[2])
    assert published[0]["meta"]["version"] == "2"
    assert published[0]["meta"]["newcodecount"] == 0
    assert json.loads(output.read_text())[0]["meta"]["version"] == "2"


@pytest.mark.parametrize("version", [None, "0.1", "1"])
@pytest.mark.parametrize("persist", [True, False])
def test_migration_direct_call_persistence_compatibility(tmp_path, version, persist):
    output = tmp_path / "legacy.json"
    meta = {} if version is None else {"version": version}
    valid = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE"
    previous = [{"meta": meta, "codes": [{"code": valid.lower()}, {"code": "invalid"}]}]
    original = json.dumps(previous)
    output.write_text(original)
    if persist:
        # Omit the new keyword: existing direct callers still write their migration.
        migrated, performed = scraper.run_migrations_on_shiftfile(output, previous)
    else:
        migrated, performed = scraper.run_migrations_on_shiftfile(output, previous, persist=False)
    assert performed is True
    assert migrated[0]["meta"]["version"] == "2"
    assert migrated[0]["codes"] == [{"code": valid}]
    if persist:
        assert json.loads(output.read_text()) == migrated
    else:
        assert output.read_text() == original
