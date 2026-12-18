"""The council server of the nl pack: its tools match schemas/council.*, council_coverage resolves
a body from Open Besluitvorming, the document, meeting and motion tools read it, and the speech tool
searches what was said in the meetings."""

import asyncio
import json
import time
from pathlib import Path
from urllib.parse import quote

import httpx
import jsonschema
import pytest
from mcp.client import Client

from countries.nl import announcements
from countries.nl import council as council_pack
from govbot.core import config
from govbot.core import http as http_module
from govbot.core.errors import InvalidInput, NotFound, SourceUnavailable, error_object
from govbot.servers import council

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
TOOLS = sorted(p.name.split(".")[1] for p in SCHEMAS.glob("council.*.input.json"))


@pytest.fixture(scope="module")
def server():
    return council.make_server(council.make_adapter("nl"))


def schema(tool: str, direction: str) -> dict:
    return json.loads((SCHEMAS / f"council.{tool}.{direction}.json").read_text())


def test_the_server_lists_its_tools_with_the_schemas(server):
    async def listing():
        async with Client(server.server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(listing())
    assert sorted(t.name for t in tools) == TOOLS == sorted(council.DESCRIPTIONS)
    for tool in tools:
        assert tool.input_schema == schema(tool.name, "input"), tool.name
        assert tool.output_schema == schema(tool.name, "output"), tool.name


@pytest.mark.parametrize("section", ["council:\n", "council: {}\n"])
def test_an_empty_council_section_is_a_config_error(tmp_path, monkeypatch, section):
    nl = (config.countries_dir() / "nl" / "country.yaml").read_text()
    (tmp_path / "xx").mkdir()
    text = nl.replace("code: nl", "code: xx", 1).replace("member_of: [eu]", "")
    start, end = text.index("\ncouncil:"), text.index("\nlinks:")
    (tmp_path / "xx" / "country.yaml").write_text(
        text[:start] + "\n" + section + text[end:]
    )
    monkeypatch.setenv("GOVBOT_COUNTRIES", str(tmp_path))
    with pytest.raises(config.ConfigError, match="missing value council"):
        config.load("xx")


def ori_adapter(handler, index_path=None):
    """The nl council adapter, its requests answered by handler."""
    return council.make_adapter(
        "nl", transport=httpx.MockTransport(handler), index_path=index_path
    )


def test_the_ttl_for_open_besluitvorming_is_read_from_config():
    ttl = config.load("nl").cache_ttl("council")["openbesluitvorming.nl"]
    assert ttl == 3600
    cache = ori_adapter(lambda r: httpx.Response(200)).http._caches
    assert cache["openbesluitvorming.nl"].ttl == ttl


def test_open_besluitvorming_gets_the_user_agent():
    seen = []

    def handler(request):
        seen.append(request.headers["User-Agent"])
        return httpx.Response(200, json={})

    http = ori_adapter(handler).http
    asyncio.run(http.get("https://openbesluitvorming.nl/api/stats"))
    assert seen == ["Govbot (https://gov-bot.org; info@gov-bot.org)"]


def test_a_429_from_open_besluitvorming_is_retried_once_then_unavailable(monkeypatch):
    calls, sleeps = [], []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(http_module.asyncio, "sleep", sleep)

    def handler(request):
        calls.append(request.url)
        return httpx.Response(429, headers={"Retry-After": "30"})

    http = ori_adapter(handler).http
    with pytest.raises(SourceUnavailable) as raised:
        asyncio.run(http.get("https://openbesluitvorming.nl/api/search?query=x"))
    assert len(calls) == 2 and sleeps == [1.0]  # Retry-After is not waited for
    assert raised.value.status == 429
    error = error_object(raised.value.code, raised.value.message, "test")["error"]
    assert error["code"] == "source_unavailable" and error["retryable"] is True


FILES = Path(__file__).resolve().parent / "files"


HOUTEN_DOCUMENT = "document:ibabs:gemeente:houten:0b10f0fa-e47f-4fed-a2d1-3376a868c21f"
HOUTEN_MEETING = "meeting:ibabs:gemeente:houten:aa31465e-2018-45ed-a022-228d03110021"
PUTTEN_MEETING = "meeting:notubiz:gemeente:putten:1571034"
HOUTEN_MOTION = "motion:ibabs:gemeente:houten:46eea4d8-6d60-4d2a-ba78-719df44322fa"
WITHDRAWN_MOTION = "motion:ibabs:gemeente:houten:a8414259-e208-40ee-a456-ba668abfd4f0"
PUTTEN_MOTION = "motion:notubiz:gemeente:putten:1220508"
RECORDED = {
    "/api/dcat": "ori-dcat.json",
    "/api/status": "ori-status.json",
    "/api/search": "ori-search-houten.json",
    f"/api/entities/{HOUTEN_DOCUMENT}": "ori-document-houten.json",
    f"/api/entities/{HOUTEN_MEETING}": "ori-meeting-houten.json",
    f"/api/entities/{PUTTEN_MEETING}": "ori-meeting-putten.json",
    f"/api/entities/{HOUTEN_MOTION}": "ori-motion-houten.json",
    f"/api/entities/{WITHDRAWN_MOTION}": "ori-motion-houten-withdrawn.json",
    f"/api/entities/{PUTTEN_MOTION}": "ori-motion-putten.json",
}


def recorded(calls):
    """A handler that answers from the trimmed recordings of 2026-12-12, and counts the
    requests in calls; an entity not recorded answers 404 as the source does."""

    def handler(request):
        calls.append(request.url.path)
        name = RECORDED.get(request.url.path)
        if request.url.params.get("entityType") == "Motion":
            name = "ori-search-motions-houten.json"
        if request.url.params.get("entityType") == "Recording":
            name = "ori-search-speeches-putten.json"
        if name is None:
            return httpx.Response(
                404,
                json={"code": "entity_not_found", "error": "Resultaat niet gevonden"},
            )
        return httpx.Response(200, content=(FILES / name).read_bytes())

    return handler


@pytest.fixture
def calls():
    return []


@pytest.fixture
def adapter(calls, tmp_path):
    # an index of its own, not built: the motion search then knows no outcomes
    return ori_adapter(recorded(calls), tmp_path / "council.sqlite")


def coverage(adapter, body):
    return asyncio.run(adapter.council_coverage({"body": body}))


@pytest.mark.parametrize(
    "body, key, kind, code",
    [
        ("Houten", "houten", "municipality", "gm0321"),
        ("gm0321", "houten", "municipality", "gm0321"),
        ("GM0321", "houten", "municipality", "gm0321"),
        ("Gemeente Houten", "houten", "municipality", "gm0321"),
        ("Provincie Limburg", "provincie_limburg", "province", "pv31"),
        ("pv31", "provincie_limburg", "province", "pv31"),
        ("Delfland", "hoogheemraadschap_van_delfland", "water_board", "ws0372"),
        ("ws0372", "hoogheemraadschap_van_delfland", "water_board", "ws0372"),
        ("Alphen aan den Rijn", "alphen_aan_den_rijn", "municipality", "gm0484"),
        ("Drenthe", "drenthe", "province", None),
        ("Rijnland", "rijnland", "water_board", None),
        ("Amsterdam", "amsterdam", "municipality", "gm0363"),
        ("gm0363", "amsterdam", "municipality", "gm0363"),
        ("Amsterdam-Noord", "amsterdam_noord", "district", None),
        ("amsterdam noord", "amsterdam_noord", "district", None),
        ("Stadsgebied Weesp", "amsterdam_weesp", "district", None),
    ],
)
def test_a_body_resolves_by_name_or_code(adapter, body, key, kind, code):
    found = asyncio.run(adapter.body(body))
    assert (found.key, found.kind, found.code) == (key, kind, code)


@pytest.mark.parametrize("body", ["Limburg", "Groningen"])
def test_an_ambiguous_name_names_the_candidates(adapter, body):
    with pytest.raises(InvalidInput) as raised:
        asyncio.run(adapter.body(body))
    assert "more than one body" in raised.value.message
    assert raised.value.message.count(body) >= 3  # the name asked and two candidates


def test_an_unknown_body_names_close_matches(adapter):
    with pytest.raises(InvalidInput) as raised:
        asyncio.run(adapter.body("Houtenn"))
    assert "Close matches: Houten (municipality, gm0321)" in raised.value.message
    with pytest.raises(InvalidInput, match="No municipality") as raised:
        asyncio.run(adapter.body("Atlantis"))
    assert "Close matches" not in raised.value.message


@pytest.mark.parametrize(
    "body, covered, newest",
    [
        ("Houten", True, "2026-12-10"),  # current
        ("Leiden", True, "2022-03-30"),  # stale
        ("Alphen aan den Rijn", False, None),
        ("Provincie Limburg", True, "2026-12-11"),
        ("Flevoland", True, "2021-12-22"),
        ("Drenthe", False, None),
        ("Delfland", True, "2026-12-10"),
        ("Aa en Maas", True, "2026-11-26"),
        ("Rijnland", False, None),
        ("Amsterdam", True, "2026-12-09"),
        ("Amsterdam-Noord", True, "2026-12-02"),
    ],
)
def test_coverage_validates_against_its_schema(adapter, body, covered, newest):
    result = coverage(adapter, body)
    jsonschema.validate(result, schema("council_coverage", "output"))
    assert result["covered"] is covered and result["newest_meeting"] == newest
    if covered:
        assert isinstance(result["first_year"], int)
        assert result["reason"] is None
        assert result["sources"][0]["url"].endswith(
            f"?organization={result['sources'][0]['identifier']}"
        )
    else:
        assert result["first_year"] is None
        assert "awaits municipality approval" in result["reason"]


def test_a_notubiz_council_publishes_no_votes(adapter):
    assert not adapter.index.exists()  # without the index, as before it
    assert coverage(adapter, "Amsterdam")["votes"] is False
    assert coverage(adapter, "Houten")["votes"] is None


def motion_record(key, votes):
    return {
        "entity_id": f"motion:ibabs:gemeente:{key}:1",
        "source_key": key,
        "payload": {"name": "Motie", "result": "aangenomen", "votes": votes},
    }


def test_member_votes_in_the_index_say_votes_exist(adapter):
    adapter.index.create()
    assert coverage(adapter, "Houten")["votes"] is None  # no index rows
    vote = {"option": "voor", "voter": "p1", "voter_name": "A", "group": "g1"}
    adapter.index.put([motion_record("houten", [vote]), motion_record("rijnland", [])])
    assert coverage(adapter, "Houten")["votes"] is True
    assert coverage(adapter, "Rijnland")["votes"] is None  # a motion without votes
    assert coverage(adapter, "Delfland")["votes"] is None
    assert coverage(adapter, "Amsterdam")["votes"] is False


def test_the_bodies_are_read_once_a_day(adapter, calls, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(council_pack.time, "monotonic", lambda: clock[0])
    coverage(adapter, "Houten")
    clock[0] += 23 * 3600
    coverage(adapter, "Amsterdam")
    assert calls == ["/api/dcat", "/api/status"]
    adapter.http._caches[
        "openbesluitvorming.nl"
    ].clear()  # past the hour of the host cache
    clock[0] += 2 * 3600
    coverage(adapter, "Houten")
    assert calls == ["/api/dcat", "/api/status"] * 2


def bodies_with(*sources, datasets=()):
    """The recorded bodies, with extra /api/status sources and /api/dcat datasets."""
    dcat = json.loads((FILES / "ori-dcat.json").read_text())
    status = json.loads((FILES / "ori-status.json").read_text())
    status["sources"] += list(sources)
    dcat["@graph"] += list(datasets)
    return council_pack.Bodies(dcat, status, None)


def source(key, label, kind, **fields):
    return {
        "sourceKey": key,
        "label": label,
        "organizationType": kind,
        "supplier": "ibabs",
        "state": "not_implemented",
        **fields,
    }


def test_an_unimported_body_resolves_by_its_kind_and_name():
    # made up: no unimported body shares its name with another on 2026-12-12
    bodies = bodies_with(source("drenthe_gm", "Drenthe", "gemeente", cbsId="GM9999"))
    assert bodies.resolve("Provincie Drenthe").key == "drenthe"
    assert bodies.resolve("Gemeente Drenthe").key == "drenthe_gm"
    with pytest.raises(InvalidInput, match="more than one body"):
        bodies.resolve("Drenthe")


# the sources of /api/status of 2026-12-15 that OFFICIAL_NAMES names: key, label and cbsId
RENAMED = [
    ("bergen", "Bergen", "GM0893"),
    ("bergen_nh", "Bergen Nh", "GM0373"),
    ("bodegravenreeuwijk", "Bodegravenreeuwijk", "GM1901"),
    ("capelle_ad_ijssel", "Capelle Ad Ijssel", "GM0502"),
    ("den_bosch", "Den Bosch", "GM0796"),
    ("den_haag", "Den Haag", "GM0518"),
    ("hofvantwente", "Hofvantwente", "GM1735"),
    ("kaag_en_brasssem", "Kaag En Brasssem", "GM1884"),
    ("krimpen_ad_ijssel", "Krimpen Ad Ijssel", "GM0542"),
    ("mill_en_st_hubert", "Mill En St Hubert", "GM0815"),
    ("nuenen", "Nuenen", "GM0820"),
    ("stichtse_rijnlanden", "Stichtse Rijnlanden", None),  # ORI has no code for it
]


def test_a_body_resolves_by_its_official_name():
    recorded_names = json.loads((FILES / "tooi-names.json").read_text())
    official = {
        entry["@id"].rsplit("/", 1)[1]: entry[
            "https://identifier.overheid.nl/tooi/def/ont/officieleNaamExclSoort"
        ][0]["@value"]
        for entry in recorded_names
    }
    bodies = bodies_with(
        *(
            source(key, label, "gemeente" if cbs else "waterschap", cbsId=cbs)
            for key, label, cbs in RENAMED
        )
    )
    assert bodies.resolve("Capelle aan den IJssel").code == "gm0502"
    assert bodies.resolve("gemeente Capelle aan den IJssel").code == "gm0502"
    assert {key for key, _, _ in RENAMED} == set(council_pack.OFFICIAL_NAMES)
    for key, label, cbs in RENAMED:
        code = cbs.lower() if cbs else "ws0636"
        assert bodies.resolve(official[code]).key == key
        assert bodies.resolve(label).key == key  # ORI's own name keeps working


def test_an_odd_source_is_skipped_and_logged(capsys):
    dataset = {
        "@id": "https://openbesluitvorming.nl/api/dcat#zonder_publisher",
        "@type": ["dcat:Dataset"],
    }
    bodies = bodies_with(
        source("regio", "Regio Foodvalley", "gemeenschappelijke_regeling"),
        source("zonder_publisher", "Zonder Publisher", "gemeente"),
        datasets=[dataset],
    )
    assert "regio" not in bodies.bodies and "zonder_publisher" not in bodies.bodies
    assert bodies.resolve("Houten").key == "houten"
    logged = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    skipped = [
        line["source"] for line in logged if line["event"] == "council_source_skipped"
    ]
    assert skipped == ["regio", "zonder_publisher"]


def searched(adapter, calls, tool="search_council_documents", **args):
    """The result of a search, and the query of the one search request it sent."""
    seen = []
    handler = adapter.http._client._transport.handler

    def spy(request):
        if request.url.path == "/api/search":
            seen.append(dict(request.url.params))
        return handler(request)

    adapter.http._client._transport.handler = spy
    if tool == "search_council_documents":
        args = {"query": "begroting", **args}
    result = asyncio.run(getattr(adapter, tool)(args))
    assert len(seen) == 1, "one search per question"
    return result, seen[0]


def test_a_search_validates_and_stays_within_the_body(adapter, calls):
    result, query = searched(adapter, calls, body="gm0321", limit=4)
    jsonschema.validate(result, schema("search_council_documents", "output"))
    assert query["organization"] == "houten" and "entityType" not in query
    assert (query["sort"], query["limit"]) == ("relevance", "24")
    assert {r["body"] for r in result["results"]} == {"Houten"}
    assert [r["type"] for r in result["results"]].count("meeting") == 1
    hit = next(r for r in result["results"] if r["id"] == HOUTEN_DOCUMENT)
    assert hit["pdf_page"] == 14 and "begroting" in hit["snippet"]
    assert hit["date"] == "2026-12-08"
    source = result["sources"][hit["source"]]
    assert source["url"] == (
        "https://openbesluitvorming.nl/?organization=houten&view=document%3Aibabs%3A"
        "gemeente%3Ahouten%3A"
        "0b10f0fa-e47f-4fed-a2d1-3376a868c21f"
    )
    # reachableCount 5 with limit 4: one more page
    assert result["total"] == 5410 and result["next_offset"] == 4


def test_a_page_is_cut_to_limit_and_resumes_after_the_hits_read(adapter, calls):
    result, _ = searched(adapter, calls, body="Houten", limit=2)
    assert [r["type"] for r in result["results"]] == ["document", "meeting"]
    assert result["next_offset"] == 2
    result, query = searched(adapter, calls, body="Houten", limit=2, offset=2)
    assert query["offset"] == "2"
    # hits 4 and 5 reach reachableCount 5: the source can page no further
    result, _ = searched(adapter, calls, body="Houten", limit=2, offset=4)
    assert result["next_offset"] is None


def test_a_dropped_motion_is_filled_from_the_spare_hits(adapter, calls):
    found = json.loads((FILES / "ori-search-houten.json").read_text())
    motion = {**found["results"][0], "entityId": "motion:x", "entityType": "Motion"}
    found["results"].insert(1, motion)
    handler = adapter.http._client._transport.handler
    adapter.http._client._transport.handler = lambda r: (
        httpx.Response(200, json=found) if r.url.path == "/api/search" else handler(r)
    )
    result, _ = searched(adapter, calls, body="Houten", limit=2)
    assert [r["type"] for r in result["results"]] == ["document", "meeting"]
    assert result["next_offset"] == 3  # the motion was read and dropped


def test_a_search_passes_type_and_dates(adapter, calls):
    _, query = searched(
        adapter,
        calls,
        body="Houten",
        type="meeting",
        date_from="2026-01-01",
        date_to="2026-12-31",
    )
    assert query["entityType"] == "Meeting"
    assert (query["dateFrom"], query["dateTo"]) == ("2026-01-01", "2026-12-31")


@pytest.mark.parametrize(
    "body, key", [("Amsterdam", "amsterdam"), ("Amsterdam-Noord", "amsterdam_noord")]
)
def test_amsterdam_searches_its_main_source_and_a_stadsdeel_only_by_name(
    adapter, calls, body, key
):
    result, query = searched(adapter, calls, body=body)
    assert query["organization"] == key
    # the reader's page searches its organization first: a stadsdeel's hit links its own key
    assert {s["url"].split("&")[0] for s in result["sources"]} == {
        f"https://openbesluitvorming.nl/?organization={key}"
    }


def test_a_document_is_capped_in_pages(adapter):
    first = asyncio.run(adapter.get_council_document({"document_id": HOUTEN_DOCUMENT}))
    jsonschema.validate(first, schema("get_council_document", "output"))
    assert first["pages"] == 3  # 45,000 characters in the trimmed recording
    # the parliament cap: 20,000 characters a page, line breaks not counted
    assert len(first["text"].replace("\n", "")) <= 20_000
    assert first["text"].startswith("# VERORDENING OP DE HEFFING")
    assert first["meeting"] == {"meeting_id": HOUTEN_MEETING, "date": "2026-12-08"}
    assert first["file_url"].startswith("https://api1.ibabs.eu/")
    assert first["sources"][0]["url"].endswith(
        "?organization=houten&view=" + quote(HOUTEN_DOCUMENT, safe="")
    )
    last = asyncio.run(
        adapter.get_council_document({"document_id": HOUTEN_DOCUMENT, "page": 3})
    )
    assert last["text"] and last["text"] != first["text"]
    with pytest.raises(InvalidInput, match="beyond the 3 pages"):
        asyncio.run(
            adapter.get_council_document({"document_id": HOUTEN_DOCUMENT, "page": 4})
        )


@pytest.mark.parametrize("meeting_id", [HOUTEN_MEETING, PUTTEN_MEETING])
def test_a_meeting_lists_its_documents(adapter, meeting_id):
    result = asyncio.run(adapter.get_council_meeting({"meeting_id": meeting_id}))
    jsonschema.validate(result, schema("get_council_meeting", "output"))
    assert result["date"] == "2026-12-08" and result["agenda"]
    if meeting_id == HOUTEN_MEETING:
        documents = [d for item in result["agenda"] for d in item["documents"]]
        assert {
            "document_id": "document:ibabs:gemeente:houten:"
            "ef6f6c05-e362-444f-9272-839c94d67b3d",
            "title": "Raadsvoorstel aanpak complexe problematiek sociaal domein def",
        } in documents
        assert [m["outcome"] for m in result["motions"]] == ["adopted", "adopted"]
        assert result["recordings"] == []
    else:
        assert result["agenda"][0]["number"] == "1"
        assert result["recordings"] == [
            {
                "url": "https://putten.notubiz.nl/vergadering/1571034/"
                "Commissie+Economie%2C+Bestuur+en+Openbare+Ruimte"
            }
        ]


def test_an_undated_meeting_and_an_http_player_page(adapter):
    meeting = json.loads((FILES / "ori-meeting-putten.json").read_text())
    del meeting["sortDate"]
    meeting["recordings"][0]["player_url"] = "http://putten.notubiz.nl/vergadering/1"
    handler = adapter.http._client._transport.handler
    adapter.http._client._transport.handler = lambda r: (
        httpx.Response(200, json=meeting) if "putten" in r.url.path else handler(r)
    )
    result = asyncio.run(adapter.get_council_meeting({"meeting_id": PUTTEN_MEETING}))
    jsonschema.validate(result, schema("get_council_meeting", "output"))
    assert result["date"] is None
    assert result["recordings"][0]["url"].startswith("https://api.notubiz.nl/media/")


def test_a_motion_search_validates_and_stays_within_the_body(adapter, calls):
    result, query = searched(
        adapter, calls, "search_council_motions", body="gm0321", query="woningbouw"
    )
    jsonschema.validate(result, schema("search_council_motions", "output"))
    assert (query["organization"], query["entityType"]) == ("houten", "Motion")
    assert (query["query"], query["sort"], query["limit"]) == (
        "woningbouw",
        "relevance",
        "24",
    )
    assert len(result["results"]) == 10 and {r["body"] for r in result["results"]} == {
        "Houten"
    }
    first = result["results"][0]
    assert first["motion_id"] == WITHDRAWN_MOTION and first["kind"] == "amendment"
    assert first["date"] == "2018-07-30" and "Ingetrokken" in first["snippet"]
    assert result["sources"][first["source"]]["url"].endswith(
        "?organization=houten&view=" + quote(WITHDRAWN_MOTION, safe="")
    )
    # 24 hits read of reachableCount 25: limit 10 resumes after the tenth
    assert result["total"] == 25 and result["next_offset"] == 10


def test_a_motion_search_pages_and_needs_no_words(adapter, calls):
    result, query = searched(
        adapter, calls, "search_council_motions", body="Houten", limit=24, offset=0
    )
    assert "query" not in query and query["sort"] == "date_desc"
    assert len(result["results"]) == 24 and result["next_offset"] == 24
    result, query = searched(
        adapter, calls, "search_council_motions", body="Houten", offset=24
    )
    assert query["offset"] == "24"
    # the recording answers the same 24 hits: 24 + 10 read is past reachableCount 25
    assert result["next_offset"] is None


def motion(adapter, motion_id):
    result = asyncio.run(adapter.get_council_motion({"motion_id": motion_id}))
    jsonschema.validate(result, schema("get_council_motion", "output"))
    return result


def test_an_ibabs_motion_gives_each_member_and_the_groups(adapter):
    result = motion(adapter, HOUTEN_MOTION)
    assert (result["outcome"], result["kind"], result["votes"]) == (
        "adopted",
        "motion",
        True,
    )
    assert result["date"] == "2026-07-14"
    assert result["meeting"]["meeting_id"].endswith(
        "27925beb-09a4-4e37-990b-c4ace94b2f2e"
    )
    assert result["text"].startswith("##### Motie Meer dan woningbouw")
    assert result["document_id"].endswith("9df5307b-3afd-4c18-b798-254edfbb2252")
    # the recorded file name has spaces: encoded once, the rest of the URL kept
    assert result["file_url"].endswith(
        "/v0-unknown/020-2026%20M%20Meer%20dan%20woningbouw%20Regie%20op%20een%20"
        "gemengd%20en%20vitaal%20CMK%20gebied.pdf"
    )
    assert result["file_url"].startswith("https://fsn1.your-objectstorage.com/")
    assert len(result["members"]) == 28 and len(result["groups"]) == 9
    assert {
        "name": "Kasius, S.",
        "group": "Partij ITH",
        "position": "for",
    } in result["members"]
    assert sum(g["for"] for g in result["groups"]) == 28
    assert all(g["against"] == 0 for g in result["groups"])


def test_the_groups_are_counted_from_the_members(adapter):
    entity = json.loads((FILES / "ori-motion-houten.json").read_text())
    votes = entity["motion"]["votes"]
    ith = [v for v in votes if v["group_name"] == "Partij ITH"]
    ith[0]["option"] = "tegen"
    votes.append({**ith[0], "option": "onthouden"})  # not a position: left out
    entity["motion"]["tally"] = {"in_favour": 99, "against": 99}  # not used
    adapter.http._client._transport.handler = lambda r: httpx.Response(200, json=entity)
    result = motion(adapter, HOUTEN_MOTION)
    group = next(g for g in result["groups"] if g["group"] == "Partij ITH")
    assert (group["for"], group["against"]) == (len(ith) - 1, 1)
    assert len(result["members"]) == 28


def test_a_notubiz_motion_says_its_votes_are_not_published(adapter):
    result = motion(adapter, PUTTEN_MOTION)
    assert result["votes"] is False
    assert (result["members"], result["groups"]) == ([], [])
    assert (result["outcome"], result["submitters"]) == ("rejected", ["PRO"])
    assert result["text"] is None and result["file_url"] is None
    assert result["vote_summary"] is None
    assert result["sources"][0]["url"].startswith(
        "https://openbesluitvorming.nl/?organization=putten&view=motion%3Anotubiz"
    )
    assert result["meeting"] == {
        "meeting_id": "meeting:notubiz:gemeente:putten:1508816",
        "date": "2026-10-29",
    }


def test_a_notubiz_vote_summary_is_passed_on_verbatim(adapter):
    entity = json.loads((FILES / "ori-motion-putten.json").read_text())
    entity["motion"]["vote_summary"] = "Verworpen met 7 stemmen voor en 12 tegen"
    adapter.http._client._transport.handler = lambda r: httpx.Response(200, json=entity)
    result = motion(adapter, PUTTEN_MOTION)
    assert result["vote_summary"] == "Verworpen met 7 stemmen voor en 12 tegen"
    assert result["votes"] is False


def test_a_motion_without_result_or_meeting(adapter):
    result = motion(adapter, WITHDRAWN_MOTION)
    # the summary says withdrawn, but the source left result empty
    assert (result["outcome"], result["kind"], result["meeting"]) == (
        "other",
        "amendment",
        None,
    )
    assert result["votes"] is None and result["members"] == []
    assert result["text"]


@pytest.mark.parametrize(
    "tool, key, wanted",
    [
        ("get_council_motion", "motion_id", HOUTEN_MOTION[:-1] + "0"),
        ("get_council_motion", "motion_id", HOUTEN_MEETING),  # wrong kind
        ("get_council_document", "document_id", HOUTEN_DOCUMENT[:-1] + "0"),
        ("get_council_meeting", "meeting_id", HOUTEN_MEETING[:-1] + "0"),
        ("get_council_document", "document_id", HOUTEN_MEETING),  # wrong kind
        ("get_council_meeting", "meeting_id", "made-up-id"),
    ],
)
def test_a_missing_id_is_not_found(adapter, calls, tool, key, wanted):
    with pytest.raises(NotFound, match="There is no council"):
        asyncio.run(getattr(adapter, tool)({key: wanted}))
    assert len(calls) == (1 if wanted.startswith(key.split("_")[0]) else 0)


def test_a_429_on_a_search_is_source_unavailable(adapter, monkeypatch):
    async def sleep(seconds):
        pass

    monkeypatch.setattr(http_module.asyncio, "sleep", sleep)
    asyncio.run(adapter.bodies())
    adapter.http._client._transport.handler = lambda r: httpx.Response(429)
    with pytest.raises(SourceUnavailable):
        asyncio.run(
            adapter.search_council_documents({"body": "Houten", "query": "begroting"})
        )


# Putten's source in /api/status of 2026-12-12, trimmed: not in the shared recordings, whose
# counts the councils page tests read
PUTTEN = {
    "sourceKey": "putten",
    "label": "Putten",
    "supplier": "notubiz",
    "organizationType": "gemeente",
    "cbsId": "GM0273",
    "latestPastContentDate": "2026-12-08T19:45:00.000Z",
}


@pytest.fixture
def putten(adapter):
    adapter._bodies = bodies_with(PUTTEN)
    adapter._loaded_at = time.monotonic()
    return adapter


def test_a_speech_search_is_marked_and_stays_within_the_body(putten, calls):
    result, query = searched(
        putten, calls, "search_council_speeches", body="Putten", query="stikstof"
    )
    jsonschema.validate(result, schema("search_council_speeches", "output"))
    assert (query["organization"], query["entityType"]) == ("putten", "Recording")
    assert {r["body"] for r in result["results"]} == {"Putten"}
    assert {r["transcript"] for r in result["results"]} == {
        "machine transcript without speakers"
    }
    first = result["results"][0]
    assert first["meeting_id"] == PUTTEN_MEETING and first["date"] == "2026-12-08"
    assert "stikstof" in first["fragment"]
    # no time, and no meeting fetched for it: one search request is one unit
    assert {r["start_seconds"] for r in result["results"]} == {None}
    assert first["recording_url"] == council_pack.view_url(PUTTEN_MEETING, "putten")
    assert [c for c in calls if c.startswith("/api/entities/")] == []
    assert result["total"] == 81 and result["next_offset"] == 3


def test_an_undated_speech_hit_validates(putten, calls):
    found = json.loads((FILES / "ori-search-speeches-putten.json").read_text())
    del found["results"][0]["sortDate"]
    handler = putten.http._client._transport.handler
    putten.http._client._transport.handler = lambda r: (
        httpx.Response(200, json=found) if r.url.path == "/api/search" else handler(r)
    )
    result, _ = searched(
        putten, calls, "search_council_speeches", body="Putten", query="stikstof"
    )
    jsonschema.validate(result, schema("search_council_speeches", "output"))
    assert result["results"][0]["date"] is None


def test_a_speech_search_asks_at_most_one_unit():
    limit = schema("search_council_speeches", "input")["$defs"]["limit"]
    assert limit["maximum"] == council_pack.SEARCH_UNIT
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            {"body": "Putten", "query": "stikstof", "limit": 25},
            schema("search_council_speeches", "input"),
        )


def test_a_429_on_a_speech_search_is_source_unavailable(putten, monkeypatch):
    async def sleep(seconds):
        pass

    monkeypatch.setattr(http_module.asyncio, "sleep", sleep)
    asyncio.run(putten.bodies())
    putten.http._client._transport.handler = lambda r: httpx.Response(429)
    with pytest.raises(SourceUnavailable):
        asyncio.run(
            putten.search_council_speeches({"body": "Putten", "query": "stikstof"})
        )


# Official announcements: the gazettes in the SRU of repository.overheid.nl, recorded 2026-12-16


@pytest.fixture
def gazettes(adapter):
    """The adapter with the recorded gazettes, and the SRU queries it was asked."""
    ori = adapter.http._client._transport.handler
    queries = []

    def handler(request):
        if request.url.host != "repository.overheid.nl":
            return ori(request)
        name = "gmb-2026-576931.xml"
        if request.url.path == "/sru":
            facet = "facetLimit" in request.url.params
            name = "sru-gazette-names.xml" if facet else "sru-announcements-houten.xml"
            if not facet:
                queries.append(request.url.params["query"])
        return httpx.Response(200, content=(FILES / name).read_bytes())

    adapter.http._client._transport.handler = handler
    return adapter, queries


def announced(gazettes, **args):
    adapter, queries = gazettes
    jsonschema.validate(args, schema("search_council_announcements", "input"))
    result = asyncio.run(adapter.search_council_announcements(args))
    jsonschema.validate(result, schema("search_council_announcements", "output"))
    return result, queries[-1]


def test_an_announcement_search_finds_a_permit(gazettes):
    result, query = announced(
        gazettes,
        body="Houten",
        query='Zeilschip and "1"',
        type="omgevingsvergunning",
        date_from="2026-01-01",
        limit=2,
    )
    first = result["results"][0]
    assert first["document_id"] == "gmb-2026-576931" and first["body"] == "Houten"
    assert first["type"] == "omgevingsvergunning" and first["date"] == "2026-12-16"
    assert result["sources"][first["source"]]["url"] == (
        "https://zoek.officielebekendmakingen.nl/gmb-2026-576931.html"
    )
    assert result["total"] > 2 and result["next_offset"] == 2
    assert '(dt.creator=="Houten")' in query
    # the province and the water boards count too, where they announce something in Houten
    assert first["kind"] == "municipality"
    assert '(w.ligtInGemeente=="Houten") OR (dt.title="Houten" AND "Houten")' in query
    for gazette in ("Provinciaal blad", "Waterschapsblad", "Staatscourant"):
        assert f'w.publicatienaam=="{gazette}"' in query
    # the state's titles often name no place, its summaries do
    assert '(dt.abstract="Houten" AND "Houten")' in query
    # what Houten itself published in the Staatscourant, until 2021
    assert 'w.organisatietype=="gemeente"' in query
    assert 'dt.type=="omgevingsvergunning" AND dt.date>=2026-01-01' in query
    # a word that is an operator of the query language is searched as a word
    assert '("and" OR dt.abstract="and") AND ("1" OR dt.abstract="1") NOT (' in query
    # notices that name private persons with their date of birth stay out
    assert f"NOT {announcements.PRIVATE} sortBy" in query


@pytest.mark.parametrize(
    "body, name",
    [
        ("Alphen-Chaam", "Alphen-Chaam"),  # "Alphen Chaam" at Open Besluitvorming
        ("gm0893", "Bergen (L)"),  # a name only GAZETTE_NAMES knows
        ("Amsterdam-Noord", "Amsterdam"),  # a stadsdeel has no gazette of its own
    ],
)
def test_a_body_is_searched_by_its_name_in_the_gazette(gazettes, body, name):
    adapter, _ = gazettes
    adapter._bodies = bodies_with(
        source("alphen-chaam", "Alphen Chaam", "gemeente", cbsId="GM1723"),
        source("bergen", "Bergen", "gemeente", cbsId="GM0893"),
    )
    adapter._loaded_at = time.monotonic()
    _, query = announced(gazettes, body=body)
    assert f'(dt.creator=="{name}")' in query


def test_a_province_is_searched_alone(gazettes, monkeypatch):
    adapter, _ = gazettes

    async def publishers(kind):
        return ["Groningen"]

    monkeypatch.setattr(adapter.announcements, "publishers", publishers)
    _, query = announced(gazettes, body="Provincie Groningen")
    assert (
        '(dt.creator=="Groningen") AND (w.publicatienaam=="Provinciaal blad"' in query
    )
    assert 'w.organisatietype=="provincie"' in query
    assert "ligtInGemeente" not in query and "Waterschapsblad" not in query


def test_a_city_leaves_out_what_its_namesake_province_decides():
    located = announcements._located(["Utrecht"])
    for index in ("dt.title", "dt.abstract"):
        left_out = f'NOT ({index}="provincie Utrecht" OR {index}="staten van Utrecht")'
        assert left_out in located
    assert "staten van" not in announcements._located(["Houten"])


def test_an_announcement_of_the_state_gives_its_summary(gazettes):
    adapter, _ = gazettes
    ours = adapter.http._client._transport.handler

    def handler(request):
        if "facetLimit" in request.url.params or request.url.path != "/sru":
            return ours(request)
        return httpx.Response(
            200, content=(FILES / "sru-staatscourant-houten.xml").read_bytes()
        )

    adapter.http._client._transport.handler = handler
    result = asyncio.run(adapter.search_council_announcements({"body": "Houten"}))
    jsonschema.validate(result, schema("search_council_announcements", "output"))
    state, own = result["results"]
    assert (state["kind"], state["body"]) == ("national", "Rijkswaterstaat")
    assert "Schonauwenseweg" in state["summary"]
    # a municipality published in the Staatscourant itself until 2021
    assert (own["kind"], own["body"]) == ("municipality", "Houten")


def test_the_publisher_in_the_staatscourant_gives_the_kind():
    for organisation, kind in (
        ("gemeente", "municipality"),
        ("deelgemeente", "municipality"),
        ("regionaal samenwerkingsorgaan", "regional"),
        ("dienst en agentschap", "national"),
        (None, "national"),
    ):
        meta = {"publicatienaam": "Staatscourant", "organisatietype": organisation}
        assert announcements._kind(meta) == kind


def test_the_staatscourant_is_searched_for_a_few_types_only():
    """It also holds bankruptcies, guardianships, writs and disciplinary rulings."""
    hidden = announcements.PRIVATE
    assert f"({announcements.STATE} NOT ({announcements.STATE_TYPES} NOT (" in hidden
    assert "faillissement" not in announcements.STATE_TYPES
    for words in ('"geboren"', 'dt.title="mevrouw"', 'dt.abstract="mevrouw"'):
        assert words in hidden
    assert announcements.ID.fullmatch("stcrt-2001-161-p11-SC30599")


def test_a_query_too_long_for_the_source_asks_for_fewer_words(gazettes):
    adapter, _ = gazettes
    ours = adapter.http._client._transport.handler

    def handler(request):
        long = request.url.path == "/sru" and "facetLimit" not in request.url.params
        return httpx.Response(414) if long else ours(request)

    adapter.http._client._transport.handler = handler
    with pytest.raises(InvalidInput, match="fewer words"):
        asyncio.run(adapter.search_council_announcements({"body": "Houten"}))


def test_a_name_two_municipalities_share_is_not_searched_in_titles(gazettes):
    adapter, _ = gazettes
    adapter._bodies = bodies_with(
        source("bergen", "Bergen", "gemeente", cbsId="GM0893")
    )
    adapter._loaded_at = time.monotonic()
    _, query = announced(gazettes, body="gm0893")
    assert 'dt.title="Bergen (L)"' in query and 'dt.title="Bergen"' not in query


def test_the_private_filter_knows_the_older_notices():
    """Over a third of the notices carry another type, and many a title with only a name."""
    for words in (
        'dt.type=="uitschrijving basisregistratie personen"',
        'dt.title="onbekende bestemming"',
        '"onbekende bestemming"',
        '"ambtshalve uitschrijving"',
        '"basisregistratie"',
    ):
        assert words in announcements.PRIVATE
    # the register of addresses is another one than that of persons
    assert f"OR {announcements.ADDRESSES})" in announcements.PRIVATE


def test_an_announcement_opens_as_a_council_document(gazettes):
    adapter, queries = gazettes
    result = asyncio.run(
        adapter.get_council_document({"document_id": "gmb-2026-576931"})
    )
    # a notice about a private person cannot be opened by its id either
    assert queries[-1].endswith(f"NOT {announcements.PRIVATE}")
    jsonschema.validate(result, schema("get_council_document", "output"))
    assert "6 december 2026 aangevraagd" in result["text"]
    assert result["meeting"] is None and result["body"] == "Houten"
    with pytest.raises(InvalidInput):
        asyncio.run(
            adapter.get_council_document({"document_id": "gmb-2026-576931", "page": 2})
        )
    with pytest.raises(NotFound):
        asyncio.run(adapter.get_council_document({"document_id": "gmb-2026-1"}))
