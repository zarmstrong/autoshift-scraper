"""Issue #32: fail forward when a source is unreachable (fully offline).

New names (SourceOutageError, helpers) are looked up through getattr inside the
tests, so running this file against older code fails in assertions, not at import.
"""
import copy
import errno
import json
import socket
import sys
import time
import traceback
from datetime import datetime as real_datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import autoshift_scraper as scraper
from test_audit_integrity import _frozen_clock, catalog_lineage_fixture, fake_publisher, mentalmars_document, previous, supplement_page
from test_fetch_failures import empty_source_html

MM = {page["game"]: page["sourceURL"] for page in scraper.webpages}
BL4, BL2, TPS = "Borderlands 4", "Borderlands 2", "Borderlands The Pre-Sequel"
POLYGON = "https://www.polygon.com/borderlands-4-active-shift-codes-redeem/"
IGN = "https://www.ign.com/wikis/borderlands-4/Borderlands_4_SHiFT_Codes"
XSMASH = "https://xsmashx88x.github.io/bl4shiftcodes/"
SECONDARIES = [POLYGON, IGN, XSMASH]

K_MM = "MMONE-AAAAA-BBBBB-CCCCC-DDDDD"
K_SHARED = "SHARE-AAAAA-BBBBB-CCCCC-DDDDD"
K_STORE = "STORE-AAAAA-BBBBB-CCCCC-DDDDD"
K_IGN = "IGNON-AAAAA-BBBBB-CCCCC-DDDDD"
K_BL2 = "BLTWO-AAAAA-BBBBB-CCCCC-DDDDD"
K_TPS = "TPSON-AAAAA-BBBBB-CCCCC-DDDDD"
K_NEW = "NEWAA-AAAAA-BBBBB-CCCCC-DDDDD"

T = "2026-12-21T12:00:00+00:00"


def at(hours):
    return (real_datetime.fromisoformat(T) + timedelta(hours=hours)).isoformat()


class _NoSourceOutageError(Exception):
    """Never raised: older code without SourceOutageError must fail these tests."""


def outage_error():
    return getattr(scraper, "SourceOutageError", _NoSourceOutageError)


@pytest.fixture(autouse=True)
def no_sockets(monkeypatch):
    """No test here may reach the network; socket-level tests patch their own seams."""
    monkeypatch.setattr(socket.socket, "connect", Mock(side_effect=AssertionError("network forbidden")))
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=AssertionError("DNS forbidden")))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)


def rec(code, game, platform, link, *, reward="Old Reward", expires="Unknown", expired=False,
        archived="2025-01-01 00:00:00+00:00"):
    return dict(code=code, type="shift", game=game, platform=platform, reward=reward,
                archived=archived, expires=expires, expired=expired, link=link)


def mm_page(game, rows, heading="Active SHiFT Codes"):
    table = ("<table><tr><th>SHiFT Code</th><th>Reward</th></tr>"
             + "".join(f"<tr><td>{code}</td><td>{reward}</td></tr>" for code, reward in rows) + "</table>")
    return mentalmars_document(f"<article><h1>{game} SHiFT Codes</h1><h2>{heading}</h2>{table}</article>",
                               url=next(page["sourceURL"] for page in scraper.webpages if page["game"] == game))


def list_page(source, items, heading="Active SHiFT Codes"):
    anchor = " id='all-borderlands-4-shift-codes'" if source == "polygon" else ""
    return supplement_page(source, f"<h2{anchor}>{heading}</h2><ul>"
                           + "".join(f"<li>{code} ({reward})</li>" for code, reward in items) + "</ul>")


def xsmash_page(entries):
    objects = ",".join(f"{{code:'{code}',title:'{title}',expires:createDate({date})}}" for code, title, date in entries)
    return f"<script>const GOLD_KEYS_DATA = [{objects}]; const SKINS_DATA = [];</script>"


def default_pages():
    pages = {page["sourceURL"]: empty_source_html(page["sourceURL"]) for page in scraper.webpages}
    pages[POLYGON] = supplement_page("polygon", "")
    pages[IGN] = supplement_page("ign", "")
    pages[XSMASH] = xsmash_page([])
    return pages


def setup_run(monkeypatch, tmp_path, baseline, *, pages=None, down=(), when=None, publish=True, **extra):
    if when is not None:
        _frozen_clock(monkeypatch, when)
    monkeypatch.chdir(tmp_path)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    output = data / "shiftcodes.json"
    output.write_text(json.dumps(baseline))
    served = default_pages()
    served.update(pages or {})
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        if url in down:
            raise scraper.requests.ConnectionError("offline unreachable private-detail")
        response = scraper.requests.Response()
        response.status_code = 200
        response.url = url
        body = served[url]
        response._content = body if isinstance(body, bytes) else body.encode()
        response._content_consumed = True
        return response

    monkeypatch.setattr(scraper.requests, "get", get)
    monkeypatch.setattr(time, "sleep", lambda delay: None)
    remote = None
    if publish:
        _, remote = fake_publisher(monkeypatch, baseline, sha="frozen-sha")
        args = SimpleNamespace(user="unused", repo="unused", token="unused", **extra)
    else:
        monkeypatch.setattr(scraper, "Github", Mock(side_effect=AssertionError("publication forbidden")))
        args = SimpleNamespace(user=None, repo=None, token=None, **extra)
    return SimpleNamespace(output=output, remote=remote, calls=calls, args=args, state=data / "source-state.json")


def published(run):
    run.remote.update_file.assert_called_once()
    assert run.remote.update_file.call_args.args[3] == "frozen-sha"
    return json.loads(run.remote.update_file.call_args.args[2])[0]["codes"]


def read_state(run):
    return json.loads(run.state.read_text())["sources"]


def assert_contains_unchanged(records, baseline):
    for record in baseline[0]["codes"]:
        assert record in records, record


# --- Per-source isolation and frozen pairs -----------------------------------------------------


def test_unreachable_mentalmars_bl4_page_keeps_its_records_and_publishes_other_sources(monkeypatch, tmp_path, caplog, capsys):
    caplog.set_level("INFO")
    baseline = previous(
        rec(K_MM, BL4, "universal", MM[BL4], reward="MentalMars Reward"),
        # Also listed by every secondary with different reward/expiry: frozen anyway.
        rec(K_SHARED, BL4, "universal", MM[BL4], reward="MentalMars Shared Reward"),
        rec(K_STORE, BL4, "steam", MM[BL4], reward="Steam Reward"),
        rec(K_STORE, BL4, "xbox", MM[BL4], reward="Xbox Reward", expires="2024-01-01", expired=True),
        rec(K_IGN, BL4, "universal", IGN, reward="IGN Reward"),
        rec(K_BL2, BL2, "universal", MM[BL2]),
        rec(K_TPS, TPS, "Playstation", MM[TPS]),
    )
    original = copy.deepcopy(baseline)
    run = setup_run(monkeypatch, tmp_path, baseline, down={MM[BL4]}, when=T, pages={
        POLYGON: list_page("polygon", [(K_NEW, "Polygon New Skin"), (K_SHARED, "Polygon Shared Reward"),
                                       (K_STORE, "Polygon Store Reward")]),
        IGN: list_page("ign", [(K_SHARED, "IGN Different Reward"), (K_STORE, "IGN Store Reward")],
                       heading="Expired SHiFT Codes"),
        XSMASH: xsmash_page([(K_SHARED, "1 Gold Key", "2026,1,2,0,0,0"), (K_MM, "2 Gold Keys", "2026,2,2,0,0,0")]),
    })
    scraper.main(run.args)  # under the threshold: a normal exit
    records = published(run)
    assert_contains_unchanged(records, original)
    new = [record for record in records if record["code"] == K_NEW]
    assert [(r["game"], r["platform"], r["reward"], r["link"], r["expired"]) for r in new] == [
        (BL4, "universal", "Polygon New Skin", POLYGON, False)]
    assert len(records) == len(original[0]["codes"]) + 1
    assert json.loads(run.output.read_text())[0]["codes"] == records
    assert run.calls.count(MM[BL4]) == 3
    assert all(run.calls.count(url) == 1 for url in list(MM.values()) + SECONDARIES if url != MM[BL4])
    assert "Froze 3 published game/code pairs linked to skipped source " + MM[BL4] in caplog.text
    assert "Skipping source " + MM[BL4] in caplog.text
    assert capsys.readouterr().out == ""  # not on GitHub Actions: no workflow commands


def test_frozen_record_past_its_own_date_is_marked_expired(monkeypatch, tmp_path):
    """Frozen records go through carry-forward (the path the issue names), so the one
    change allowed is the record's own concrete date passing; no source evidence applies."""
    baseline = previous(
        rec(K_MM, BL4, "universal", MM[BL4], reward="MentalMars Reward", expires="2026-12-20"),
        rec(K_SHARED, BL4, "universal", MM[BL4], reward="Still Active", expires="2027-01-31"),
    )
    run = setup_run(monkeypatch, tmp_path, baseline, down={MM[BL4]}, when=T, pages={
        # A secondary still lists both as active with other rewards: ignored for frozen pairs.
        POLYGON: list_page("polygon", [(K_MM, "Polygon Reward"), (K_SHARED, "Polygon Shared")]),
    })
    scraper.main(run.args)
    records = {record["code"]: record for record in published(run)}
    assert records[K_MM] == dict(baseline[0]["codes"][0], expired=True)
    assert records[K_SHARED] == baseline[0]["codes"][1]
    assert len(records) == 2


def test_unreachable_secondary_keeps_its_records_while_mentalmars_updates(monkeypatch, tmp_path):
    baseline = previous(
        rec(K_IGN, BL4, "universal", IGN, reward="IGN Reward"),
        rec(K_SHARED, BL4, "universal", IGN, reward="IGN Shared Reward", expires="2027-03-01"),
        rec(K_BL2, BL2, "universal", MM[BL2], reward="Old BL2 Reward"),
        rec(K_MM, BL4, "universal", MM[BL4], reward="Old MentalMars Reward"),
    )
    original = copy.deepcopy(baseline)
    run = setup_run(monkeypatch, tmp_path, baseline, down={IGN}, when=T, pages={
        MM[BL4]: mm_page(BL4, [(K_SHARED, "MentalMars Different Reward"), (K_NEW, "MentalMars New Skin"),
                               (K_MM, "New MentalMars Reward")]),
        MM[BL2]: mm_page(BL2, [(K_BL2, "New BL2 Reward")]),
        XSMASH: xsmash_page([(K_SHARED, "3 Gold Keys", "2026,1,2,0,0,0")]),
    })
    scraper.main(run.args)
    records = published(run)
    by_code = {record["code"]: record for record in records}
    assert by_code[K_IGN] == original[0]["codes"][0]
    assert by_code[K_SHARED] == original[0]["codes"][1]
    assert by_code[K_BL2] == dict(original[0]["codes"][2], reward="New BL2 Reward")
    assert by_code[K_MM] == dict(original[0]["codes"][3], reward="New MentalMars Reward")
    assert (by_code[K_NEW]["reward"], by_code[K_NEW]["link"]) == ("MentalMars New Skin", MM[BL4])
    assert len(records) == 5
    assert run.calls.count(IGN) == 3


MIRROR = "https://mentalmars.com/game-news/borderlands-2-golden-keys-mirror/"


@pytest.mark.parametrize("skip_lineage_source", [True, False])
def test_repair_catalog_replay_waits_for_the_skipped_lineage_source(monkeypatch, tmp_path, skip_lineage_source):
    """The real catalog's audited lineage links the BL2 page; a fetched mirror carries the replacement."""
    group, old = catalog_lineage_fixture()  # BL2 xbox lineage -> steam+epic replacement
    assert group["invalid_history"][0]["link"] == MM[BL2]
    lineage = old[0]
    sibling = dict(lineage, platform="Playstation", archived="2024-05-05 00:00:00+00:00", reward="PS Reward")
    unrelated = rec(K_TPS, TPS, "universal", MM[TPS])
    baseline = previous(lineage, sibling, unrelated)
    original = copy.deepcopy(baseline)
    monkeypatch.setattr(scraper, "webpages", scraper.webpages + [{"game": BL2, "sourceURL": MIRROR}])
    mirror = mentalmars_document(
        f"<article><h1>Borderlands 2 SHiFT Codes</h1><h2>PC SHiFT Codes</h2><table><tr><th>SHiFT Code</th>"
        f"<th>Reward</th></tr><tr><td>{group['code']}</td><td>Mirror PC Skin</td></tr></table></article>", url=MIRROR)
    run = setup_run(monkeypatch, tmp_path, baseline, pages={MIRROR: mirror},
                    down={MM[BL2]} if skip_lineage_source else set(), when=T, publish=False)
    scraper.main(run.args)
    records = json.loads(run.output.read_text())[0]["codes"]
    assert run.calls.count(MIRROR) == 1
    if skip_lineage_source:
        # Frozen: no replacement rescopes or removes the audited lineage on this run.
        assert sorted(map(json.dumps, records)) == sorted(map(json.dumps, original[0]["codes"]))
    else:
        # The existing repair (same as before issue #32): lineage removed, catalog
        # replacement emitted from current evidence, sibling history retained.
        pair = [record for record in records if record["code"] == group["code"]]
        assert sorted(record["platform"] for record in pair) == ["Playstation", "epic", "steam"]
        assert sibling in pair
        assert all(record["reward"] == "Mirror PC Skin" and record["link"] == MIRROR
                   for record in pair if record["platform"] in ("steam", "epic"))
        assert unrelated in records


def test_every_source_unreachable_publishes_and_writes_nothing(monkeypatch, tmp_path):
    baseline = [{"meta": {"version": "1"}, "codes": [rec(K_MM, BL4, "universal", MM[BL4])]}]
    every = set(MM.values()) | set(SECONDARIES)
    run = setup_run(monkeypatch, tmp_path, baseline, down=every, when=T)
    before = run.output.read_bytes()
    with pytest.raises(outage_error()) as exc:
        scraper.main(run.args)
    assert "All 9 sources" in str(exc.value)
    run.remote.update_file.assert_not_called()
    assert run.output.read_bytes() == before  # the v1 -> v2 migration stays pending
    assert read_state(run) == {url: {"failing_since": T} for url in every}
    assert all(run.calls.count(url) == 3 for url in every)


# --- Outage clock ---------------------------------------------------------------------------


def write_state(tmp_path, sources):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "source-state.json").write_text(json.dumps({"version": 1, "sources": sources}))


NEW_ON_POLYGON = {POLYGON: list_page("polygon", [(K_NEW, "Polygon New Skin")])}


@pytest.mark.parametrize("on_actions", [True, False])
def test_skip_under_threshold_exits_zero_with_warning_annotation(monkeypatch, tmp_path, capsys, on_actions):
    write_state(tmp_path, {MM[BL4]: {"last_success": at(-6 + 1 / 60)}})  # 5h59m ago
    run = setup_run(monkeypatch, tmp_path, previous(), down={MM[BL4]}, when=T, pages=NEW_ON_POLYGON)
    if on_actions:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    scraper.main(run.args)
    published(run)
    out = capsys.readouterr().out
    if on_actions:
        lines = out.splitlines()
        assert len(lines) == 1 and lines[0].startswith("::warning::Source " + MM[BL4] + " was unreachable")
        assert "6h" in lines[0]
    else:
        assert out == ""
    state = read_state(run)
    assert state[MM[BL4]] == {"last_success": at(-6 + 1 / 60), "failing_since": T}
    assert all(state[url] == {"last_success": T} for url in list(MM.values()) + SECONDARIES if url != MM[BL4])


@pytest.mark.parametrize("on_actions", [True, False])
def test_threshold_publishes_and_writes_partial_data_before_failing(monkeypatch, tmp_path, capsys, on_actions):
    write_state(tmp_path, {MM[BL4]: {"last_success": at(-6), "failing_since": at(-5)}})
    run = setup_run(monkeypatch, tmp_path, previous(rec(K_MM, BL4, "universal", MM[BL4])),
                    down={MM[BL4]}, when=T, pages=NEW_ON_POLYGON)
    if on_actions:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(outage_error()) as exc:
        scraper.main(run.args)
    assert "mentalmars.com/game-news/borderlands-4-shift-codes" in str(exc.value)
    records = published(run)  # partial publish happened before the raise
    assert {record["code"] for record in records} == {K_MM, K_NEW}
    assert json.loads(run.output.read_text())[0]["codes"] == records  # local output too
    assert read_state(run)[MM[BL4]] == {"last_success": at(-6), "failing_since": at(-5)}
    out = capsys.readouterr().out
    if on_actions:
        assert out.startswith("::error::Source " + MM[BL4] + " has been unreachable for 6h00m")
        assert "::warning::" not in out
    else:
        assert out == ""


def test_successful_fetch_resets_the_outage_clock(monkeypatch, tmp_path):
    baseline = previous()
    run = setup_run(monkeypatch, tmp_path, baseline, down={MM[BL4]}, when=T, publish=False)
    scraper.main(run.args)  # first failure, no history: the clock starts now
    assert read_state(run)[MM[BL4]] == {"failing_since": T}
    run = setup_run(monkeypatch, tmp_path, baseline, when=at(3), publish=False)
    scraper.main(run.args)  # success resets
    assert read_state(run)[MM[BL4]] == {"last_success": at(3)}
    run = setup_run(monkeypatch, tmp_path, baseline, down={MM[BL4]}, when=at(8), publish=False)
    scraper.main(run.args)  # 5h since the last success, though 8h since the first failure
    assert read_state(run)[MM[BL4]] == {"last_success": at(3), "failing_since": at(8)}
    run = setup_run(monkeypatch, tmp_path, baseline, down={MM[BL4]}, when=at(9), publish=False)
    with pytest.raises(outage_error()):
        scraper.main(run.args)


@pytest.mark.parametrize("hours,trips", [(1.0, True), (1.5, False)])
def test_outage_alert_hours_changes_the_threshold(monkeypatch, tmp_path, hours, trips):
    write_state(tmp_path, {IGN: {"last_success": at(-1)}})
    run = setup_run(monkeypatch, tmp_path, previous(), down={IGN}, when=T, publish=False, outage_alert_hours=hours)
    if trips:
        with pytest.raises(outage_error()):
            scraper.main(run.args)
    else:
        scraper.main(run.args)


def test_argparser_outage_flags():
    parser = scraper.setup_argparser()
    defaults = parser.parse_args([])
    assert getattr(defaults, "outage_alert_hours", None) == 6
    assert getattr(defaults, "source_state", "missing") is None
    args = parser.parse_args(["--outage-alert-hours", "1.5", "--source-state", "elsewhere.json"])
    assert (args.outage_alert_hours, args.source_state) == (1.5, "elsewhere.json")


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "soon"])
def test_argparser_rejects_non_positive_outage_hours(value, capsys):
    with pytest.raises(SystemExit):
        scraper.setup_argparser().parse_args(["--outage-alert-hours", value])
    assert "argument --outage-alert-hours:" in capsys.readouterr().err  # the flag's own validation


STALE = {"last_success": at(-240), "failing_since": at(-200)}  # would trip if it were trusted


@pytest.mark.parametrize("damage", ["missing", "non-json", "list", "sources-list", "wrong-version", "entry-not-dict",
                                    "bad-timestamp", "overflow-timestamp", "future-timestamp",
                                    "future-failing-since"])
def test_unusable_state_counts_as_no_history(monkeypatch, tmp_path, caplog, damage):
    path = tmp_path / "data" / "source-state.json"
    path.parent.mkdir()
    entry = {
        "entry-not-dict": "garbage",
        "bad-timestamp": {"last_success": "yesterday-ish", "failing_since": at(-200)},
        # Parses, but converting to UTC overflows (year 0): must not abort the run.
        "overflow-timestamp": {"last_success": "0001-01-01T00:00:00+01:00", "failing_since": at(-200)},
        "future-timestamp": {"last_success": at(24)},
        "future-failing-since": {"failing_since": at(1)},
    }.get(damage, STALE)
    document = {
        "non-json": "{not json", "list": json.dumps([{MM[BL4]: STALE}]),
        "sources-list": json.dumps({"version": 1, "sources": [MM[BL4]]}),
        "wrong-version": json.dumps({"version": 99, "sources": {MM[BL4]: STALE}}),
    }.get(damage, json.dumps({"version": 1, "sources": {MM[BL4]: entry}}))
    if damage != "missing":
        path.write_text(document)
    run = setup_run(monkeypatch, tmp_path, previous(), down={MM[BL4]}, when=T, publish=False)
    scraper.main(run.args)  # no immediate failure
    assert read_state(run)[MM[BL4]] == {"failing_since": T}
    assert any(r.levelname == "WARNING" and "no fetch history" in r.getMessage() for r in caplog.records)
    if damage.startswith("future"):
        # Clock skew must not suppress the alert forever: it counts from now.
        run = setup_run(monkeypatch, tmp_path, previous(), down={MM[BL4]}, when=at(6), publish=False)
        with pytest.raises(outage_error()):
            scraper.main(run.args)


def test_state_entries_for_other_urls_are_preserved(monkeypatch, tmp_path):
    others = {"https://example.invalid/retired-source": {"last_success": "2020-01-01T00:00:00+00:00"},
              "https://example.invalid/odd": "kept verbatim"}
    write_state(tmp_path, dict(others))
    run = setup_run(monkeypatch, tmp_path, previous(), down={XSMASH}, when=T, publish=False)
    scraper.main(run.args)
    state = read_state(run)
    assert {url: state[url] for url in others} == others
    assert state[XSMASH] == {"failing_since": T}
    assert len(state) == len(others) + 9


def test_state_is_saved_when_a_parser_error_aborts_the_run(monkeypatch, tmp_path):
    goty, bl2 = scraper.webpages[1]["sourceURL"], scraper.webpages[2]["sourceURL"]
    write_state(tmp_path, {"https://example.invalid/other": {"last_success": at(-1)}})
    baseline = previous(rec(K_MM, BL4, "universal", MM[BL4]))
    run = setup_run(monkeypatch, tmp_path, baseline, down={MM[BL4]}, when=T,
                    pages={bl2: b"<article><h1>Unsupported publisher layout</h1></article>"})
    before = run.output.read_bytes()
    with pytest.raises(RuntimeError, match="Unsupported MentalMars article layout") as exc:
        scraper.main(run.args)
    assert not isinstance(exc.value, scraper.SourceFetchError)
    assert read_state(run) == {"https://example.invalid/other": {"last_success": at(-1)},
                               MM[BL4]: {"failing_since": T}, goty: {"last_success": T}}
    run.remote.update_file.assert_not_called()
    assert run.output.read_bytes() == before
    assert not any(url in run.calls for url in SECONDARIES)  # the fatal error stopped the run


def test_parser_errors_are_still_fatal_not_skipped(monkeypatch, tmp_path):
    run = setup_run(monkeypatch, tmp_path, previous(rec(K_MM, BL4, "universal", MM[BL4])), down={IGN}, when=T)
    before = run.output.read_bytes()
    monkeypatch.setattr(scraper, "page_soup", Mock(side_effect=ValueError("parser failure")))
    with pytest.raises(ValueError, match="parser failure"):
        scraper.main(run.args)
    run.remote.update_file.assert_not_called()
    assert run.output.read_bytes() == before


def test_custom_state_path_and_unwritable_state_do_not_fail_the_run(monkeypatch, tmp_path, caplog):
    custom = tmp_path / "elsewhere" / "state.json"
    run = setup_run(monkeypatch, tmp_path, previous(), down={IGN}, when=T, publish=False, source_state=str(custom))
    scraper.main(run.args)
    assert json.loads(custom.read_text())["sources"][IGN] == {"failing_since": T}
    assert not run.state.exists()
    blocked = tmp_path / "blocked"
    blocked.mkdir()  # replacing a directory with the state file fails
    run = setup_run(monkeypatch, tmp_path, previous(), pages=NEW_ON_POLYGON, when=T, publish=False,
                    source_state=str(blocked))
    scraper.main(run.args)
    assert any(r.levelname == "ERROR" and "Could not save source state" in r.getMessage() for r in caplog.records)
    assert [r["code"] for r in json.loads(run.output.read_text())[0]["codes"]] == [K_NEW]
    assert list(blocked.iterdir()) == []
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".blocked.")]


def test_annotations_and_state_never_show_url_credentials(monkeypatch, tmp_path, capsys):
    private = "https://user:pw@mirror.invalid/codes?token=secret#frag"
    monkeypatch.setattr(scraper, "webpages", scraper.webpages + [{"game": BL4, "sourceURL": private}])
    run = setup_run(monkeypatch, tmp_path, previous(), down={private}, when=T, publish=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    scraper.main(run.args)
    out = capsys.readouterr().out
    assert out.startswith("::warning::Source https://mirror.invalid/codes was unreachable")
    shown = out + run.state.read_text()
    for secret in ["user:", "pw@", "token", "secret", "frag", "private-detail"]:
        assert secret not in shown


def test_annotation_data_is_escaped(monkeypatch, capsys):
    escape = getattr(scraper, "escape_annotation_data", None)
    assert escape is not None
    assert escape("100% done\r\nnext") == "100%25 done%0D%0Anext"
    assert escape("%0A") == "%250A"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    scraper.emit_annotation("error", "50%\nfail\r")
    assert capsys.readouterr().out == "::error::50%25%0Afail%0D\n"
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    scraper.emit_annotation("warning", "quiet")
    assert capsys.readouterr().out == ""


def test_workflow_caches_the_default_state_path():
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "scrape.yml").read_text()
    default = getattr(scraper, "default_source_state_path", None)
    assert default is not None
    assert scraper.SHIFTCODESJSONPATH == "data/shiftcodes.json"
    relative = default().as_posix()
    assert relative == "data/source-state.json"
    steps = workflow.split("- name: ")
    names = [step.splitlines()[0].strip() for step in steps[1:]]
    restore = next(step for step in steps if "actions/cache/restore@v6" in step)
    save = next(step for step in steps if "actions/cache/save@v6" in step)
    key = "key: scraper-source-state-${{ github.run_id }}-${{ github.run_attempt }}"
    for step in (restore, save):
        assert f"path: {relative}" in step and key in step
    assert "restore-keys: scraper-source-state-" in restore
    assert f"if: always() && hashFiles('{relative}') != ''" in save
    index = {name: position for position, name in enumerate(names)}
    restore_name, save_name = restore.splitlines()[0].strip(), save.splitlines()[0].strip()
    ensure = next(name for name in names if name.startswith("Ensure data/shiftcodes.json"))
    assert index[ensure] + 1 == index[restore_name] < index["Run scraper"] == index[save_name] - 1


# --- Per-family connect diagnostics (real requests/urllib3, socket seams patched) ---------------


import urllib3.util.connection as urllib3_connection  # noqa: E402

PRIVATE_URL = "https://user:pw@example.invalid/x?token=secret#frag"


def resolve_dual_stack(monkeypatch, *, error=None):
    lookups = []

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        lookups.append((host, port, family, type))
        if error is not None:
            raise error
        assert host == "example.invalid"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", port)),
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::10", port, 0, 0))]

    monkeypatch.setattr(urllib3_connection.socket, "getaddrinfo", getaddrinfo)
    return lookups


def assert_private_details_hidden(text):
    for secret in ["user:", "pw@", "secret", "frag", "token", "raw-detail", "192.0.2.10", "2001:db8"]:
        assert secret not in text


def test_connect_failures_are_reported_per_address_family(monkeypatch, caplog):
    lookups = resolve_dual_stack(monkeypatch)
    attempts = []

    def original(address, *args, **kwargs):
        attempts.append(address)
        if ":" in address[0]:
            raise OSError(errno.ENETUNREACH, "Network is unreachable raw-detail")
        raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused raw-detail")

    monkeypatch.setattr(urllib3_connection, "create_connection", original)
    delays = []
    monkeypatch.setattr(time, "sleep", delays.append)
    with pytest.raises(scraper.SourceFetchError) as exc:
        scraper.fetch_source_page(PRIVATE_URL)
    assert urllib3_connection.create_connection is original  # restored
    assert attempts == [("192.0.2.10", 443), ("2001:db8::10", 443)] * 3
    assert [lookup[:2] for lookup in lookups] == [("example.invalid", 443)] * 3
    assert delays == [1, 2]
    summary = "failed (ConnectionError: IPv4 ECONNREFUSED; IPv6 ENETUNREACH)"
    for attempt in (1, 2, 3):
        assert f"https://example.invalid/x: attempt {attempt}/3 {summary}" in caplog.text
    assert summary in str(exc.value) and str(exc.value).endswith("; skipping this source for this run")
    assert_private_details_hidden(caplog.text + "".join(traceback.format_exception(exc.value)))


def test_dns_failure_is_reported(monkeypatch, caplog):
    resolve_dual_stack(monkeypatch, error=socket.gaierror(socket.EAI_NONAME, "Name or service not known raw-detail"))
    original = Mock(side_effect=AssertionError("no address to connect to"))
    monkeypatch.setattr(urllib3_connection, "create_connection", original)
    monkeypatch.setattr(time, "sleep", lambda delay: None)
    with pytest.raises(scraper.SourceFetchError) as exc:
        scraper.fetch_source_page(PRIVATE_URL)
    assert urllib3_connection.create_connection is original
    original.assert_not_called()
    assert caplog.text.count("(ConnectionError: DNS EAI_NONAME)") == 3
    assert "(ConnectionError: DNS EAI_NONAME); skipping this source for this run" in str(exc.value)
    assert_private_details_hidden(caplog.text + str(exc.value))


def test_second_family_connects_after_first_fails_and_its_socket_is_used(monkeypatch, caplog):
    resolve_dual_stack(monkeypatch)
    client, server = socket.socketpair()
    server.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
    attempts = []

    def original(address, *args, **kwargs):
        attempts.append(address)
        if ":" not in address[0]:
            raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused raw-detail")
        return client

    monkeypatch.setattr(urllib3_connection, "create_connection", original)
    monkeypatch.setattr(time, "sleep", Mock(side_effect=AssertionError("no retry expected")))
    try:
        response = scraper.fetch_source_page("http://example.invalid/ok")
        assert response.content == b"ok"
        server.settimeout(1)
        request = server.recv(65536)
    finally:
        client.close()
        server.close()
    assert attempts == [("192.0.2.10", 80), ("2001:db8::10", 80)]
    assert b"Host: example.invalid" in request  # Host header is the name, not the address
    assert urllib3_connection.create_connection is original
    assert "failed" not in caplog.text


def test_create_connection_is_restored_after_a_non_fetch_exception(monkeypatch):
    class Abort(BaseException):
        pass

    def original(address, *args, **kwargs):
        raise Abort()

    resolve_dual_stack(monkeypatch)
    monkeypatch.setattr(urllib3_connection, "create_connection", original)
    with pytest.raises(Abort):
        scraper.fetch_source_page("https://example.invalid/x")
    assert urllib3_connection.create_connection is original


def test_failures_without_connect_errors_report_the_chained_errno():
    summary = getattr(scraper, "fetch_failure_summary", None)
    assert summary is not None
    error = scraper.requests.exceptions.ChunkedEncodingError("wrapper")
    error.__context__ = ConnectionResetError(errno.ECONNRESET, "Connection reset raw-detail")
    assert summary(error) == "ECONNRESET"
    assert summary(scraper.requests.ReadTimeout("read timed out raw-detail")) == ""
    http = scraper.requests.HTTPError("403 raw-detail")
    assert summary(http) == ""
