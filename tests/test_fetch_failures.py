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
    assert "not publishing" in str(exc.value)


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


@pytest.mark.parametrize("failed_source", ["mentalmars.com", "polygon.com", "ign.com", "github.io"])
def test_main_never_publishes_after_unrecovered_fetch(monkeypatch, tmp_path, failed_source):
    (tmp_path / "data").mkdir()
    output = tmp_path / "data" / "shiftcodes.json"
    previous = json.dumps([{"meta": {"version": "2"}, "codes": []}])
    output.write_text(previous)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scraper, "DIRNAME", str(tmp_path))
    monkeypatch.setattr(scraper, "webpages", scraper.webpages[:1])
    github = Mock(side_effect=AssertionError("publication must not be reached"))
    monkeypatch.setattr(scraper, "Github", github)
    calls = []
    delays = []

    def get(url, **kwargs):
        calls.append(url)
        if failed_source in url:
            raise scraper.requests.ConnectionError("offline failure")
        response = scraper.requests.Response()
        response.status_code = 200
        response._content = b"<html><body>No new codes</body></html>"
        response._content_consumed = True
        return response

    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(time, "sleep", delays.append)
    # Inert truthy placeholders exercise the publication branch without any credentials.
    args = SimpleNamespace(user="unused", repo="unused", token="unused")
    with pytest.raises(getattr(scraper, "SourceFetchError", RuntimeError)):
        scraper.main(args)
    github.assert_not_called()
    assert output.read_text() == previous
    assert sum(failed_source in url for url in calls) == 3
    assert delays == [1, 2]
