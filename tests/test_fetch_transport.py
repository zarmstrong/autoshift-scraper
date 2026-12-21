"""Regression tests at the Requests response/adapter boundary, without sockets."""
import io
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from requests.adapters import HTTPAdapter
from urllib3.exceptions import MaxRetryError, ProxyError, SSLError
from urllib3.response import HTTPResponse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import autoshift_scraper as scraper


@pytest.mark.parametrize("status", [200, 403, 429, 503])
@pytest.mark.parametrize("body_error", [ConnectionResetError, TimeoutError])
def test_status_rejected_before_reading_an_error_body(monkeypatch, status, body_error, caplog):
    calls = []
    reads = []
    delays = []
    responses = []

    class BrokenBody(io.BytesIO):
        def read(self, *args, **kwargs):
            reads.append(True)
            raise body_error("offline body failure")

    def send(adapter, request, **kwargs):
        calls.append(kwargs)
        response = scraper.requests.Response()
        response.status_code = status
        response.url = request.url
        response.request = request
        if status >= 400 or len(calls) < 3:
            response.raw = HTTPResponse(body=BrokenBody(), preload_content=False)
        else:
            response._content = b"recovered"
            response._content_consumed = True
        responses.append(response)
        return response

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(scraper.time, "sleep", delays.append)
    if status >= 400:
        with pytest.raises(scraper.SourceFetchError, match="HTTPError"):
            scraper.fetch_source_page("https://example.invalid/source")
        assert len(calls) == 1
        assert reads == []
        assert delays == []
        assert f"HTTP {status}" in caplog.text
        assert responses[0].raw.closed
    else:
        response = scraper.fetch_source_page("https://example.invalid/source")
        assert response.content == b"recovered"
        assert len(calls) == 3
        assert len(reads) == 2
        assert delays == [1, 2]


def test_wrapped_proxy_tls_failure_is_not_retried(monkeypatch):
    # Keep the real HTTPAdapter's urllib3 -> Requests exception translation.
    pool = Mock()
    pool.urlopen.side_effect = MaxRetryError(
        None, "https://example.invalid/source",
        ProxyError("proxy TLS failed", SSLError("private certificate details")),
    )
    monkeypatch.setattr(HTTPAdapter, "get_connection_with_tls_context", lambda *a, **kw: pool)
    sleep = Mock()
    monkeypatch.setattr(scraper.time, "sleep", sleep)
    with pytest.raises(scraper.SourceFetchError, match="ProxyError") as exc:
        scraper.fetch_source_page("https://example.invalid/source")
    assert pool.urlopen.call_count == 1
    sleep.assert_not_called()
    assert "private certificate details" not in str(exc.value)


@pytest.mark.parametrize("location", ["https://[broken/", "/caf\xe9"])
@pytest.mark.parametrize("name", [
    "scrape_codes", "scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"
])
def test_malformed_redirect_is_fatal_not_a_parser_fallback(monkeypatch, location, name):
    calls = []
    sleep = Mock()

    def send(adapter, request, **kwargs):
        calls.append(request.url)
        response = scraper.requests.Response()
        response.status_code = 302
        response.headers["Location"] = location
        response.url = request.url
        response.request = request
        response._content = b""
        response._content_consumed = True
        return response

    # Preserve Requests Session.resolve_redirects and URL/header decoding.
    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setattr(scraper.time, "sleep", sleep)
    with pytest.raises(scraper.SourceFetchError) as exc:
        if name == "scrape_codes":
            scraper.scrape_codes(scraper.webpages[0])
        else:
            getattr(scraper, name)(set())
    assert "attempt 1/3" in str(exc.value)
    # Issue #32 (fail forward): a redirect error is a skippable fetch failure.
    assert "skipping this source for this run" in str(exc.value)
    assert len(calls) == 1
    sleep.assert_not_called()


@pytest.mark.parametrize("name", [
    "scrape_codes", "scrape_polygon_bl4_codes", "scrape_ign_bl4_codes", "scrape_xsmash_codes"
])
def test_unexpected_fetch_error_is_fatal_and_never_retried(monkeypatch, name):
    get = Mock(side_effect=RuntimeError("private fetch exception details"))
    sleep = Mock()
    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(scraper.time, "sleep", sleep)
    with pytest.raises(scraper.SourceFetchError) as exc:
        if name == "scrape_codes":
            scraper.scrape_codes(scraper.webpages[0])
        else:
            getattr(scraper, name)(set())
    assert "RuntimeError" in str(exc.value)
    assert "private fetch exception details" not in str(exc.value)
    assert get.call_count == 1
    sleep.assert_not_called()
