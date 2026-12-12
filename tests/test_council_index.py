"""The council votes index of the nl pack: built from the export snapshot, refreshed from the
change feed, counted by count_council_votes, and joined into search_council_motions. The
export pages are trimmed recordings of 2026-12-12 (Houten on iBabs, Putten on Notubiz)."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jsonschema
import pytest
from mcp.client import Client

from countries.nl import council as council_pack
from govbot.core import http as http_module
from govbot.core.errors import GovbotError, InvalidInput, NotFound, SourceUnavailable
from govbot.servers import council

FILES = Path(__file__).resolve().parent / "files"
SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
HOUTEN = [
    json.loads(line)
    for line in (FILES / "ori-export-snapshot-houten.ndjson").read_text().splitlines()
]
PUTTEN = (FILES / "ori-export-snapshot-putten.ndjson").read_bytes()
CHANGES = {
    "40300": ("ori-export-changes-houten-1.ndjson", "true", "40360"),
    "40360": ("ori-export-changes-houten-2.ndjson", "false", "40414"),
}
# the record after the last motion: ids sort by type, so the recordings follow
RECORDING = {
    "seq": 1,
    "op": "upsert",
    "entity_id": "recording:ibabs:gemeente:houten:0000",
    "entity_type": "Recording",
    "source_key": "houten",
    "payload": {"type": "Recording"},
}
# the motion with votes the tests look at: 045-2022 M Essenkade verhogen duurzaamheid
ESSENKADE = next(r for r in HOUTEN if r["payload"]["name"].startswith("045-2022 M Ess"))


def ndjson(records) -> bytes:
    return "".join(json.dumps(r) + "\n" for r in records).encode()


def schema(tool: str, direction: str) -> dict:
    return json.loads((SCHEMAS / f"council.{tool}.{direction}.json").read_text())


@pytest.fixture
def requests():
    return []


@pytest.fixture
def adapter(tmp_path, requests, monkeypatch):
    monkeypatch.setattr(council_pack, "EXPORT_PAUSE", 0)
    monkeypatch.setattr(http_module, "RETRY_DELAY", 0)
    extra: list[dict] = []  # records the refresh test adds to the second change page
    failing: set[str] = set()  # sources that answer 500
    slow: list[int] = []  # page sizes that time out

    def handler(request):
        path, params = request.url.path, request.url.params
        if path in ("/api/dcat", "/api/status"):
            name = {"/api/dcat": "ori-dcat.json", "/api/status": "ori-status.json"}
            return httpx.Response(200, content=(FILES / name[path]).read_bytes())
        requests.append((path, dict(params)))
        if params.get("source") in failing:
            return httpx.Response(500)
        if int(params.get("limit", 0)) in slow:
            raise httpx.ReadTimeout("too slow", request=request)
        if path == "/api/export/snapshot" and params["source"] == "putten":
            return httpx.Response(
                200,
                content=PUTTEN,
                headers={"X-Has-More": "false", "X-Changes-Cursor": "41325"},
            )
        if path == "/api/export/snapshot":
            first = params["cursor"] == "motion"
            page = HOUTEN[:25] if first else HOUTEN[25:] + [RECORDING]
            return httpx.Response(
                200,
                content=ndjson(page),
                headers={
                    "X-Has-More": "true",
                    "X-Next-Cursor": HOUTEN[25]["entity_id"]
                    if first
                    else "recording:x",
                    "X-Changes-Cursor": "40300" if first else "99999",
                },
            )
        if path == "/api/export/changes":
            if params["cursor"] not in CHANGES:  # nothing changed
                return httpx.Response(200, content=b"", headers={"X-Has-More": "false"})
            name, more, after = CHANGES[params["cursor"]]
            content = (FILES / name).read_bytes()
            if params["cursor"] == "40360":
                content += ndjson(extra)
            return httpx.Response(
                200,
                content=content,
                headers={"X-Has-More": more, "X-Next-Cursor": after},
            )
        return httpx.Response(404)

    found = council.make_adapter(
        "nl",
        transport=httpx.MockTransport(handler),
        index_path=tmp_path / "council.sqlite",
    )
    found.extra, found.failing, found.slow = extra, failing, slow
    return found


def build(adapter, sources=("houten", "putten")):
    return asyncio.run(adapter.refresh_index(list(sources)))


def held(adapter, motion_id):
    return adapter.index.lookup([motion_id]).get(motion_id)


def test_a_build_reads_each_snapshot_up_to_the_first_record_past_the_motions(
    adapter, requests
):
    report = build(adapter)
    assert [(p, q["source"], q["cursor"], q["limit"]) for p, q in requests] == [
        ("/api/export/snapshot", "houten", "motion", "1000"),
        ("/api/export/snapshot", "houten", HOUTEN[25]["entity_id"], "1000"),
        ("/api/export/snapshot", "putten", "motion", "1000"),
    ]
    assert report["motions"] == 50 and report["snapshot_motions"] == 50
    # each source keeps the changes cursor of its first page, for the refresh
    assert adapter.index.meta("changes:houten") == "40300"
    assert adapter.index.meta("changes:putten") == "41325"
    assert adapter.index.meta("snapshot:houten") is None
    assert adapter.index.meta("refreshed:houten") and adapter.index.meta(
        "refreshed:putten"
    )
    assert held(adapter, ESSENKADE["entity_id"]) == {
        "kind": "motion",
        "outcome": "adopted",
        "submitters": None,  # iBabs publishes no submitters
    }
    putten = json.loads(PUTTEN.splitlines()[0])
    assert held(adapter, putten["entity_id"]) == {
        "kind": "amendment",
        "outcome": "rejected",
        "submitters": ["SGP"],
    }


def test_an_interrupted_build_continues_after_its_last_page(adapter, requests):
    adapter.index.create()
    adapter.index.set_meta(**{"snapshot:houten": HOUTEN[25]["entity_id"],
                              "start:houten": "40300"})  # fmt: skip
    build(adapter, ["houten"])
    assert [q["cursor"] for _, q in requests] == [HOUTEN[25]["entity_id"]]
    assert adapter.index.meta("changes:houten") == "40300"


def test_a_refresh_applies_changes_and_deletes_until_has_more_is_false(
    adapter, requests
):
    build(adapter)
    gone = ESSENKADE["entity_id"]
    adapter.extra.append(
        {"seq": 40400, "op": "delete", "entity_id": gone, "entity_type": "Motion",
         "source_key": "houten", "reason": "removed_at_source"}
    )  # fmt: skip
    requests.clear()
    report = build(adapter)
    assert [(p, q["source"], q["cursor"]) for p, q in requests] == [
        ("/api/export/changes", "houten", "40300"),
        ("/api/export/changes", "houten", "40360"),
        ("/api/export/changes", "putten", "41325"),
    ]
    # the five motion upserts of the first page are applied, the documents skipped
    assert report["changed_motions"] == 6
    assert held(adapter, gone) is None
    assert held(
        adapter, "motion:ibabs:gemeente:houten:e285d413-0738-48e0-a231-4b4a145f1d82"
    )
    assert adapter.index.meta("changes:houten") == "40414"


def count(adapter, **args):
    result = asyncio.run(adapter.count_council_votes(args))
    jsonschema.validate(result, schema("count_council_votes", "output"))
    return result


SPAN = {"date_from": "2018-01-01", "date_to": "2026-12-12"}


def test_count_council_votes_validates_and_counts_the_groups(adapter):
    build(adapter, ["houten"])
    result = count(adapter, body="Houten", **SPAN)
    assert result["counted"] == 21  # the motions with member votes
    assert result["data_until"] and result["selection"]["body"] == "Houten"
    assert len(result["motions"]) == 21
    dates = [m["date"] for m in result["motions"]]
    assert dates == sorted(dates, reverse=True)
    groups = {r["party"]: r for r in result["parties"]}
    assert "Partij ITH" in groups
    for row in result["parties"]:
        assert row["for"] + row["against"] + row["split"] == row["took_part"]


def test_an_ibabs_motion_counts_its_groups_from_the_members(adapter):
    """One motion: each group's side as its members voted, a divided group split."""
    record = json.loads(json.dumps(ESSENKADE))
    votes = record["payload"]["votes"]
    ith = [v for v in votes if v["group_name"] == "Partij ITH"]
    assert {v["option"] for v in ith} == {"tegen"}
    ith[0]["option"] = "voor"  # ITH now split
    adapter.index.create()
    adapter.index.put([record])
    adapter.index.set_meta(**{"refreshed:houten": "2026-12-12T06:00:00+01:00"})
    result = count(adapter, body="Houten", **SPAN)
    assert result["counted"] == 1
    groups = {r["party"]: r for r in result["parties"]}
    expected = {}
    for v in votes:
        expected.setdefault(v["group_name"], set()).add(v["option"])
    for name, options in expected.items():
        row = groups[name]
        assert row["took_part"] == 1
        assert (row["for"], row["against"], row["split"]) == (
            (1, 0, 0)
            if options == {"voor"}
            else (0, 1, 0)
            if options == {"tegen"}
            else (0, 0, 1)
        )
    assert groups["Partij ITH"]["split"] == 1 and groups["Partij ITH"]["for_pct"] == 0
    agreement = count(adapter, body="Houten", view="agreement", party="D66", **SPAN)
    assert all(r["party"] != "Partij ITH" for r in agreement["agreement"])
    assert {r["pct"] for r in agreement["agreement"]} <= {0, 100}


def test_a_count_over_time_and_by_words(adapter):
    build(adapter, ["houten"])
    result = count(adapter, body="Houten", view="over_time", **SPAN)
    assert sum(p["counted"] for p in result["periods"]) == result["counted"] == 21
    worded = count(adapter, body="Houten", query="Essenkade", **SPAN)
    assert ESSENKADE["entity_id"] in [m["motion_id"] for m in worded["motions"]]
    assert all("Essenkade" in m["title"] for m in worded["motions"])
    assert 0 < worded["counted"] < result["counted"]


def test_a_notubiz_council_says_member_votes_are_not_available(adapter):
    # Leiden is on Notubiz in the recorded status, as Putten is
    with pytest.raises(NotFound, match="publishes no member votes"):
        asyncio.run(adapter.count_council_votes({"body": "Leiden"}))


def test_the_notubiz_message_reaches_the_model(adapter):
    """Through the MCP server: the error text the model reads names the missing votes."""

    async def call():
        async with Client(council.make_server(adapter).server) as client:
            return await client.call_tool("count_council_votes", {"body": "Leiden"})

    result = asyncio.run(call())
    assert result.is_error
    assert result.structured_content["error"]["code"] == "not_found"
    assert "publishes no member votes" in result.content[0].text


def test_a_count_needs_a_built_index_and_a_known_group(adapter):
    with pytest.raises(GovbotError, match="missing"):
        asyncio.run(adapter.count_council_votes({"body": "Houten"}))
    adapter.index.create()
    with pytest.raises(SourceUnavailable):
        asyncio.run(adapter.count_council_votes({"body": "Houten"}))
    build(adapter, ["houten"])
    with pytest.raises(InvalidInput, match="Partij ITH"):
        count(adapter, body="Houten", view="agreement", party="Nobody", **SPAN)
    with pytest.raises(InvalidInput, match="needs a party"):
        count(adapter, body="Houten", view="agreement", **SPAN)


def search_hits(adapter, motions, **args):
    """search_council_motions with a search that answers these motions as hits."""
    hits = [
        {"entityId": m["entity_id"], "entityType": "Motion",
         "title": m["payload"]["name"], "organization": "Houten"}
        for m in motions
    ]  # fmt: skip
    found = {"results": hits, "totalCount": len(hits), "reachableCount": len(hits)}
    handler = adapter.http._client._transport.handler

    def answer(request):
        if request.url.path == "/api/search":
            return httpx.Response(200, json=found)
        return handler(request)

    adapter.http._client._transport.handler = answer
    result = asyncio.run(adapter.search_council_motions({"body": "Houten", **args}))
    jsonschema.validate(result, schema("search_council_motions", "output"))
    return result


def test_the_motion_search_takes_outcome_and_kind_from_the_index(adapter):
    build(adapter, ["houten"])
    unknown = {
        "entity_id": "motion:ibabs:gemeente:houten:new",
        "payload": {"name": "New"},
    }
    result = search_hits(adapter, [ESSENKADE, HOUTEN[0], unknown])
    rows = {r["motion_id"]: r for r in result["results"]}
    assert rows[ESSENKADE["entity_id"]]["outcome"] == "adopted"
    # the title "Amendement ..." and the index agree; the index's kind is the real one
    assert rows[HOUTEN[0]["entity_id"]]["kind"] == "amendment"
    assert rows[unknown["entity_id"]]["outcome"] is None
    adopted = search_hits(adapter, [ESSENKADE, HOUTEN[0], unknown], outcome="adopted")
    assert [r["motion_id"] for r in adopted["results"]] == [ESSENKADE["entity_id"]]


def test_the_party_filter_needs_submitters(adapter):
    build(adapter, ["houten"])
    result = search_hits(adapter, [ESSENKADE], party="D66")
    assert result["results"] == []  # iBabs publishes no submitters


def test_a_filter_without_index_is_an_error(adapter):
    with pytest.raises(GovbotError, match="missing"):
        search_hits(adapter, [ESSENKADE], outcome="adopted")


def test_one_failing_source_stops_no_other_in_a_build(adapter, requests):
    adapter.failing.add("houten")
    report = build(adapter)
    assert report["failed"] == ["houten"]
    putten = json.loads(PUTTEN.splitlines()[0])
    assert held(adapter, putten["entity_id"])  # Putten's motions landed
    assert adapter.index.meta("refreshed:putten")
    assert adapter.index.meta("refreshed:houten") is None
    assert adapter.index.meta("changes:houten") is None
    # a council whose source failed is not counted as one without motions
    with pytest.raises(SourceUnavailable, match="Houten is not in the council votes"):
        asyncio.run(adapter.count_council_votes({"body": "Houten"}))
    with pytest.raises(SourceUnavailable, match="Houten is not in the council votes"):
        search_hits(adapter, [ESSENKADE], outcome="adopted")
    # the next run reads the failed source's snapshot, and Putten's changes
    adapter.failing.clear()
    requests.clear()
    report = build(adapter)
    assert report["failed"] == [] and report["snapshot_motions"] == 40
    assert adapter.index.meta("changes:houten") == "40300"
    assert count(adapter, body="Houten", **SPAN)["counted"] == 21


def test_one_failing_source_stops_no_other_in_a_refresh(adapter, requests):
    build(adapter)
    adapter.failing.add("houten")
    requests.clear()
    report = build(adapter)
    assert report["failed"] == ["houten"]
    assert adapter.index.meta("changes:houten") == "40300"  # retried next run
    assert ("/api/export/changes", "putten") in [(p, q["source"]) for p, q in requests]


def test_a_source_that_keeps_failing_says_how_old_its_data_is(adapter):
    build(adapter, ["houten"])
    adapter.failing.add("houten")
    moment = datetime.now(UTC) - timedelta(days=10, minutes=1)
    old = moment.isoformat()
    day = moment.astimezone(council_pack.AMSTERDAM).date().isoformat()
    adapter.index.set_meta(**{"refreshed:houten": old})  # ten nights of failures
    build(adapter, ["houten", "putten"])
    result = count(adapter, body="Houten", **SPAN)
    assert result["data_until"] == day
    assert result["sources"][0]["title"].endswith(f"data of {day}, 10 days old")
    adopted = search_hits(adapter, [ESSENKADE], outcome="adopted")
    assert any("10 days old" in s["title"] for s in adopted["sources"])
    # every hit dropped: the age stays beside the collection source
    rejected = search_hits(adapter, [ESSENKADE], outcome="rejected")
    assert rejected["results"] == []
    assert any(s["title"].endswith("10 days old") for s in rejected["sources"])
    adapter.index.set_meta(**{"refreshed:houten": datetime.now(UTC).isoformat()})
    fresh = count(adapter, body="Houten", **SPAN)
    assert "days old" not in fresh["sources"][0]["title"]


def test_more_than_half_of_the_sources_failing_fails_the_run(adapter):
    adapter.failing.update({"houten", "putten"})
    with pytest.raises(GovbotError, match="2 of 2 sources failed"):
        build(adapter)
    assert adapter.index.meta("refreshed:houten") is None


def test_a_page_that_times_out_is_asked_again_smaller(adapter, requests):
    adapter.slow.append(1000)
    build(adapter, ["houten"])
    # the client retries once on its own, then the page comes in a quarter of the size
    assert [q["limit"] for _, q in requests[:3]] == ["1000", "1000", "250"]
    assert held(adapter, ESSENKADE["entity_id"])


def test_a_renamed_group_keeps_one_line(adapter):
    """ "Fractie D66" in one term and "D66" in the next count as one group."""
    first = json.loads(json.dumps(ESSENKADE))
    second = json.loads(json.dumps(ESSENKADE))
    second["entity_id"] += "-later"
    for v in second["payload"]["votes"]:
        if v["group_name"] == "Partij D66":
            v["group"] += "-renamed"
            v["group_name"] = "D66"
    adapter.index.create()
    adapter.index.put([first, second])
    adapter.index.set_meta(**{"refreshed:houten": "2026-12-12T06:00:00+01:00"})
    result = count(adapter, body="Houten", **SPAN)
    d66 = [r for r in result["parties"] if r["party"] in ("D66", "Partij D66")]
    assert len(d66) == 1 and d66[0]["party"] == "D66" and d66[0]["took_part"] == 2
    for party in ("D66", "Partij D66", "fractie d66"):
        found = count(adapter, body="Houten", view="agreement", party=party, **SPAN)
        assert {r["both"] for r in found["agreement"]} == {2}
