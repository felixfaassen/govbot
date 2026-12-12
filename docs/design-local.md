# Design: local government with Open Raadsinformatie

How Govbot covers Dutch municipalities, starting with Open Raadsinformatie (ORI) as the first source
(issue #15). The first half holds what the source offers, each fact with the request that showed
it; the second half is the proposal: the tool contract, where it lives, live search or an index,
how a visitor learns what is covered, and the build split. Every request was made on 2026-12-12,
one at a time, 20 in total (see "Load on the source").

## Contents

- [Summary](#summary)
- [What ORI is today](#what-ori-is-today)
- [What it offers](#what-it-offers)
- [Coverage](#coverage)
- [Licence, terms, rate limits and who runs it](#licence-terms-rate-limits-and-who-runs-it)
- [How it is queried](#how-it-is-queried)
- [Model: a `council` server in the `nl` pack](#model-a-council-server-in-the-nl-pack)
- [Live search or an index](#live-search-or-an-index)
- [Coverage shown to the visitor](#coverage-shown-to-the-visitor)
- [Other countries](#other-countries)
- [Build split](#build-split)
- [Load on the source](#load-on-the-source)

## Summary

- **ORI is now OpenBesluitvorming.** The API at `https://openbesluitvorming.nl/api/` replaced the
  Elasticsearch proxy of ORI Classic, which was switched off on 1 November 2026. It is a REST API
  with a free-text search, one entity per id, a status endpoint and a bulk export.
- **What it holds:** meetings with their agenda, documents with their full text, motions and
  amendments with their outcome, per-member votes where the council votes digitally, and video
  recordings with a machine transcript. Decisions on council proposals and party seats are not
  structured data.
- **Coverage:** 292 of the 342 municipalities are imported, 258 of them with a meeting in the last
  week; 8 of 12 provinces and 13 of 21 water boards. Most archives start between 2005 and 2014.
- **Licence CC0 1.0** for metadata, structure and extracted text; 60 requests a minute per client.
- **Proposal:** a third server kind, `council`, in the `nl` pack, with its own tool contract and a
  required `municipality` argument. The national `laws` and `parliament` contracts stay as they
  are. It searches ORI live per question; only counting votes over time needs an index, later.

## What ORI is today

Open Raadsinformatie was started by VNG Realisatie with the Open State Foundation under the Open
Government action plan. Its successor, OpenBesluitvorming, is built by Ontola as open source
(`github.com/ontola/openbesluitvorming`) and runs at `openbesluitvorming.nl`; the old domain
`zoek.openraadsinformatie.nl` serves the same application.

```text
GET https://zoek.openraadsinformatie.nl/docs/api          → the API docs, loaded from /API.md
GET https://zoek.openraadsinformatie.nl/api/stats          → 200 application/json, same answer as below
GET https://api.openraadsinformatie.nl/v1/elastic/ori_*/_search?size=0
                                                           → no connection (timeout after 75 s)
```

The site's about text says the old API "per 1 november 2026 niet meer beschikbaar is"; the
migration guide (`/docs/migration-guide.md`) maps each Classic call to the new one. ORI Classic's
numeric ids are gone and have no mapping to the new ids.

The data comes from the council information systems the bodies run themselves, read daily:
Notubiz, iBabs, GemeenteOplossingen and Parlaeus. The site states its own limit: "Geen officiële
bekendmaking en geen archief met rechtskracht. De bron blijft het bestuursorgaan zelf"
(`web/llms.txt` in the repository).

## What it offers

The entity types are `Meeting`, `Document`, `Motion` (motions and amendments) and `Recording`.
Agenda items are part of a meeting; `Party` and `Person` exist only as the ids a vote points to.
Ids are composed and stable: `<type>:<supplier>:<kind>:<source key>:<id at the supplier>`.

**A meeting** with its agenda, documents per item, motions with outcome, and recordings:

```text
GET https://openbesluitvorming.nl/api/entities/meeting%3Aibabs%3Agemeente%3Ahouten%3A27925beb-09a4-4e37-990b-c4ace94b2f2e
→ "Gemeenteraad", Houten, 2026-07-14, sourceUrl
  https://houten.bestuurlijkeinformatie.nl/Agenda/Index/27925beb-09a4-4e37-990b-c4ace94b2f2e
  29 agenda items with 82 documents; 19 motions (17 aangenomen, 2 verworpen), all 19 with votes;
  no recordings; 18 KB
```

**A motion with per-member votes** (iBabs):

```text
GET https://openbesluitvorming.nl/api/entities/motion%3Aibabs%3Agemeente%3Ahouten%3A46eea4d8-6d60-4d2a-ba78-719df44322fa
→ "020-2026 Meer dan woningbouw: Regie op een gemengd en vitaal CMK-gebied", 2026-07-14
  motion: motion_type "Moties", status "aangenomen", result "aangenomen", tally {in_favour 28, against 0}
  votes: 28 records {voter_name "Kasius, S.", group_name "Partij ITH", option "voor"}, 9 groups
  markdownText: the motion's text (2,900 characters, OCR of a scan with stray characters)
  pdfEntityId, downloadUrl, meetingId
```

**A motion without votes** (Notubiz):

```text
GET https://openbesluitvorming.nl/api/entities/motion%3Anotubiz%3Agemeente%3Aputten%3A1220508
→ "Motie M4 - Haalbaarheidsonderzoek Zuidelijke Ontsluitingsweg", 2026-10-29
  motion: result "verworpen", proposers ["S. Ruitenberg-Doest"], parties ["PRO"]; no votes, no text
```

**Votes.** Per-member votes are structured data only where the council votes with the digital
module of iBabs. The API documentation measured on 2026-07-31: "67 of 142 municipalities publish
per-member votes"; within those about 62% of motions carry votes; the module started between 2017
and 2026 per municipality. Notubiz sources give the outcome and the submitting parties only, a few
a free-text `vote_summary`. `option` is `voor` or `tegen`: an abstention and an absence look the
same, and there are no seats. Party names are free text per municipality (`Partij ITH`,
`Fractie CDA`). About 40% of motions have no attached text.

**Decisions.** `result` on a motion is normalised to `aangenomen`, `verworpen`, `ingetrokken`,
`aangehouden` or `overig`. A council proposal (raadsvoorstel) and its decision exist only as
documents, such as the proposal and the besluitenlijst of the meeting.

**Full text.** A document's detail carries `markdownText`, the text extracted from the PDF:

```text
GET https://openbesluitvorming.nl/api/entities/document%3Anotubiz%3Agemeente%3Aputten%3A17863304
→ "2026-203 Brief aan de raad over Uitgangspuntennota 2028 GGD NOG (geanonimiseerd)", 2026-11-30,
  contentType application/pdf, markdownText 5,063 characters,
  sourceUrl https://api.notubiz.nl/document/17863304/1; 3.6 KB
```

Search results carry a snippet, `matchedPage` and `pageCount`, so a hit points to its page.

**Spoken word.** A `Recording` search returns the meeting with the spoken fragment:

```text
GET https://openbesluitvorming.nl/api/search?query=stikstof&entityType=Recording&organization=putten&limit=2
→ meeting:notubiz:gemeente:putten:1571034, 2026-12-08: "quickscan op het gebied van stikstof uit te
  voeren …"; totalCount 81
```

The transcript is speech recognition without speakers. The API documentation measured 3,781
recordings across 112 sources on 2026-08-10, 88% with a transcript.

**Link for the reader.** Every meeting and document has a page `https://openbesluitvorming.nl/?view=<url-encoded id>`
(`entityUrl` in `src/exports/sitemap.ts`, the form the site's sitemaps list). The page is a
single-page application, so a script cannot confirm it by status code; it needs a check in a
browser, as `wetten.overheid.nl` did. A meeting also has `sourceUrl`, the page at the council's own
system, and a document the supplier's file.

## Coverage

Measured with three aggregate calls: `/api/stats`, `/api/status` (every source with its state,
newest meeting, document count and a weekly completeness check) and `/api/dcat` (per source the
period from the oldest to the newest date).

```text
GET https://openbesluitvorming.nl/api/stats
→ documentCount 6,582,471; organizationCount 327: 309 municipalities, 13 water boards, 8 provinces
```

From `/api/status` (generated 2026-12-12T10:34Z, 394 sources):

| Body | In the catalogue | Imported | Newest past meeting within 7 days | Within 31 days | Older or none |
| --- | --- | --- | --- | --- | --- |
| Municipality | 342 current (352 CBS codes, 10 merged away) | 292 | 258 | 20 | 14 |
| Province | 12 | 8 | 6 | 1 | 1 |
| Water board | 21 | 13 | 8 | 5 | 0 |

A municipality with more sources (Amsterdam) counts once, with its newest meeting.

- **Not imported.** The 50 municipalities not imported (among them Alphen aan den Rijn, Hengelo,
  Woerden and De Bilt) all carry "Cancelled 2026-09-10: source awaits municipality approval
  (#277)". A municipality joins through a VNG form that its griffie fills in.
- **Stale or wrong.** Leiden, Oegstgeest, Velsen and Berg en Dal have no meeting after 2022;
  Coevorden and Leiderdorp have none at all. A source like this answers searches with old data,
  so Govbot must say how current each municipality is.
- **Complete.** The weekly check compares the supplier's own list of documents for the last year
  with what ORI holds: for 308 sources the median share held is 0.998, 293 hold 95% or more,
  3 less than 80%.
- **Amsterdam** is 9 sources: the city and 8 stadsdelen (`amsterdam_noord` …).
- **How far back.** The start year per source from `/api/dcat` (330 periods): median 2011; 181
  start in 2005–2012, 36 in 2014, 20 in 2000–2002, 13 after 2018. A re-import back to 2000 was
  running in July 2026 (migration guide, "Historische dekking").
- **Size.** An imported municipality holds a median of 33,056 documents (`indexedDocuments`), the
  smallest 1,212.

On the day of measuring, the index refused new data ("Quickwit ingest failed 503"), so most
sources were `stale` for the last 36 hours. That is an outage of a day; the newest meeting date is
the measure of currency used above.

## Licence, terms, rate limits and who runs it

- **Licence.** CC0 1.0 for "de metadata, de structuur en de geëxtraheerde tekst"; the documents
  themselves are public government information of the body that published them, which "blijft
  verantwoordelijk voor de inhoud en voor een eventueel voorbehoud van auteursrecht op afzonderlijke
  stukken" (`dct:rights` in `/api/dcat`).
- **Who.** Catalogue publisher Ontola (`dct:publisher https://ontola.io/`); VNG Realisatie with
  IPO and UvW behind the information model; contact through the repository's issue tracker.
- **No account.** Every endpoint is read-only and open.
- **Rate limit.** 60 units a minute per client, a token bucket; a search with `limit` up to 24
  costs 1, `limit=100` costs 1.3, a quoted phrase 1 more per word. Every answer carries
  `RateLimit-Limit`, `RateLimit-Remaining` and `RateLimit-Reset`; past the limit 429 with
  `Retry-After`.
- **Files.** `downloadUrl` points to object storage outside the budget, with its own rules: fetch
  on demand only, at most 2 at a time and 2 a second, honour 429, cache by `ETag`, and ask before
  more than 1 GB or 500 files a day.
- **Asked of clients.** A User-Agent with a project name and a contact address; the export
  endpoints for bulk, never paging through search.

## How it is queried

There is no Elasticsearch query language any more. `GET /api/search` takes free text: punctuation
is stripped and the words are combined with AND; a phrase goes in double quotes.

| Parameter | Use |
| --- | --- |
| `query` | words; required unless `organization` is given |
| `organization` | a source key from `/api/sources`, such as `houten`; an unknown key gives 400 |
| `entityType` | `Meeting`, `Document`, `Motion` or `Recording` |
| `dateFrom`, `dateTo` | `YYYY-MM-DD`, both inclusive, on the meeting date (`sortDate`) |
| `sort` | `date_desc` (default), `date_asc`, `title_asc`, `relevance` |
| `limit`, `offset` | up to 100 per page |

The date of a document is the meeting where it was last discussed, never the date it was written.
Results without a date are never returned with a date filter.

**Paging is shallow.** A search reads a bounded window, so `reachableCount` is how far `offset` can
go:

```text
GET /api/search?query=woningbouw&organization=houten&entityType=Motion&limit=3
→ totalCount 25 (approximate), reachableCount 22
GET /api/search?query=begroting%202027&organization=putten&entityType=Document&limit=3
→ totalCount 204, reachableCount 5
GET /api/search?query=zonnepark&entityType=Motion&limit=5
→ totalCount 112, reachableCount 11; Utrecht, Maashorst, Overbetuwe, Lingewaard, Boxtel
GET /api/search?organization=houten&entityType=Motion&dateFrom=2022-03-30&dateTo=2026-03-17&limit=1
→ totalCount 355, reachableCount 16
```

A search answered in 0.07 to 0.55 s. Detail is one call per id (`/api/entities/{id}`); there is no
batch call. Bulk goes through `/api/export/snapshot?source=<key>` and `/api/export/changes`
(NDJSON, a cursor per source, deletions included).

## Model: a `council` server in the `nl` pack

**A municipality is an argument within the `nl` pack, not a pack of its own.** 342 packs with one
source between them would each repeat the same adapter, and a pack is one country with its own
laws and parliament (see "Country pack" in [architecture.md](architecture.md)). A municipality has
neither a statute book of its own in the BWB nor a chamber in the national sense.

**Not a chamber of the `parliament` server.** A chamber code per municipality would fit the
`chamber` argument, but the contract around it would not: ORI has no seats (`list_parties`,
`get_vote` totals), no debates with speakers (`search_speeches`, `get_report`), no case types or
cabinet appreciation, and 342 chambers would fill every description. Bending these tools would
change what the national tools promise.

**A third server kind, `council`,** next to `laws` and `parliament`:

- `countries/nl/council.py` with a class `Adapter(config, http)`, and a section `council:` in
  `countries/nl/country.yaml` with the adapter, publisher, licence and `cache_ttl` for
  `openbesluitvorming.nl`. A pack without the section has no council server.
- `govbot-council --country nl` (port 8005), served by `govbot-backend` at `/nl/council/mcp` and
  publicly at `/mcp/council`; the agent connects to it when `GOVBOT_COUNCIL_URL` is set. The
  `council` tools keep the server conventions (sources, errors, `limit` and `offset`, dates).
- `schemas/council.<tool>.input.json` and `.output.json`, and a section "Tool contract:
  `council`" in architecture.md. The `laws` and `parliament` contracts do not change.

**The `municipality` argument.** Required on every search, a name or a CBS code (`Houten`,
`GM0321`). The server resolves it against the municipalities in ORI's `/api/status`, which it
reads once a day (one request), and searches every source of that code (Amsterdam's 9). A name that
matches more than one, or none, gives `invalid_input` with the candidates, so the model asks the
visitor. An id from a result already names its municipality, so `get_` tools need no argument.
Provinces and water boards can follow later with the same argument renamed to `body`; they are
left out of the first build.

**Tools:**

| Tool | Arguments | Returns, from |
| --- | --- | --- |
| `search_council_documents` | `municipality`, `query`, `type` (`document`, `meeting`), `date_from`, `date_to`, `limit`, `offset` | documents and meetings with a snippet and the matched page; `/api/search` |
| `get_council_document` | `document_id`, `page` | the text in pages, its meeting and the file; `/api/entities/{id}` |
| `get_council_meeting` | `meeting_id` | the agenda with documents per item, the motions with outcome, recordings; `/api/entities/{id}` |
| `search_council_motions` | `municipality`, `query`, `outcome`, `party`, `date_from`, `date_to`, `limit`, `offset` | motions and amendments with outcome, submitters and whether votes are known; `/api/search` with `entityType=Motion` |
| `get_council_motion` | `motion_id` | the outcome, each member's vote and the counts per group, counted by the server from the members; its text when attached; `/api/entities/{id}` |
| `search_council_speeches` | `municipality`, `query`, `date_from`, `date_to`, `limit` | meetings with the spoken fragment and its time in the recording; `/api/search` with `entityType=Recording`, then the meeting for the time |
| `council_coverage` | `municipality` | whether ORI holds it, since when, the newest meeting, whether votes and recordings are published; `/api/status` and `/api/dcat`, cached for a day |

`get_council_motion` gives `by_member` only, with `voor` and `tegen`: an absence is not an
abstention, and no total is given as seats. Each source links the ORI page (`?view=<id>`) and,
where given, the council's own page.

## Live search or an index

**Live is enough for every tool above.** A question touches one municipality, ORI already holds the
full-text index, a search answers within a second, and each entity is one call. The server adds
what it does for the other sources: the cache per host and one request at a time. Spared on the
source side: no copy of 6.6 million documents, no daily harvest.

Two limits come with it:

- **The budget is per client, and Govbot is one client.** 60 units a minute shared by every visitor;
  a question takes two to five calls, so about 15 questions a minute before 429. The `SourceClient`
  retries once after 1 s; for ORI it should wait `Retry-After` while that fits within the tool
  call's 30 s, and else give `source_unavailable`. Asking ORI for a higher limit, as a named
  client, is an open point.
- **Shallow paging rules out counting.** A search reaches tens of results, so "how often did
  party X vote for in this term" cannot be answered by paging. That question needs a votes index
  like the national one: the motions with votes of every municipality, from the export feed
  (`/api/export/snapshot?source=<key>&cursor=motion`, then `/api/export/changes` daily). Estimated
  from Houten, about 355 motions in a four-year term: some 30,000 motions a year across the
  municipalities, of which about half with votes, with on average some 25 member votes each; since
  2018 roughly 250,000 motions and 3 million vote rows, a few hundred MB in SQLite. The estimate
  must be measured on two or three sources before it is built. That is the last issue of the
  build, after the live tools have shown how visitors ask.

## Coverage shown to the visitor

- **Per answer.** Every search source names the municipality and the date of ORI's newest meeting
  for it, as the national sources carry the date of the data. A search with no hits returns the
  municipality's collection as source, so "nothing found" is checkable.
- **When not covered.** For a municipality ORI does not import, every council tool returns an empty
  result whose source is the ORI status page, and `council_coverage` says why ("awaits municipality
  approval"). The prompt tells the model to say that Govbot has no council information for that
  municipality and to point to the council's own site; it never answers from memory.
- **When stale or partial.** `council_coverage` gives the newest meeting and the first year;
  the prompt has the model name these when the newest meeting is more than a month old, and say
  when a municipality publishes no votes (Notubiz) instead of suggesting nobody voted.
- **On the website.** A page "Gemeenten" lists each municipality with: covered or not, from which
  year, newest meeting, votes yes or no. It is built from `/api/status` and `/api/dcat` once a day.

## Other countries

The `council` kind is not Dutch: its tools take a municipality and return meetings, documents,
motions and votes, which councils everywhere have. Another country adds `council:` to its own pack
with its own adapter. Germany has a standard API for council information systems, OParl
(`oparl.org`), not verified here. Regions with their own legislature and statute book (German
Länder, Belgian regions, US states) are different: they fit the existing `laws` and `parliament`
contracts, so they become packs of their own with an ISO 3166-2 code (`de-by`) and `member_of`
naming the country, as `nl` names `eu`.

## Build split

In this order; each issue is one PR.

1. **Council tool contract.** The `council` server kind, its schemas and the section in
   architecture.md; config, `govbot-council`, `govbot-backend` and the agent connect it, with an
   adapter that raises `NotFound` everywhere.
2. **ORI client rules.** `Retry-After` on 429 within the 30 s budget, a User-Agent with name and
   contact, the cache TTL for `openbesluitvorming.nl`; `docs/sources-nl.md` gets an ORI section.
3. **Municipalities and coverage.** Resolving `municipality` from `/api/status` (daily, cached) and
   `council_coverage`; recorded fixtures and examples for a covered, a stale and an uncovered one.
4. **Documents and meetings.** `search_council_documents`, `get_council_document` and
   `get_council_meeting` on ORI, with reader links checked in a browser.
5. **Motions and votes.** `search_council_motions` and `get_council_motion`, counts per group from
   member votes, the Notubiz case without votes.
6. **The agent on local questions.** Prompt lines for municipality, coverage and missing votes;
   step labels; ten local questions in `tests/questions/nl.yaml`.
7. **Coverage page.** The website page "Gemeenten" from the daily status, in Dutch and English,
   and a news entry.
8. **Spoken word.** `search_council_speeches` with the time in the recording, marked as machine
   transcript without speakers.
9. **Website text (#120).** Names Open Raadsinformatie among the sources once 4 and 5 are live.
10. **Council votes index.** Measure the export feed on a few sources, then a votes index and
    `count_council_votes`, if visitors ask for counts.

Local regulations (CVDR) and municipal gazettes, the other sources issue #15 names, belong to the
`laws` side and get their own design once the council server runs.

## Load on the source

20 requests to ORI's hosts, one at a time with a pause, no bulk download: 4 for the documentation
(the docs page, its script, `/API.md`, the migration guide), 3 aggregate calls (`/api/stats`,
`/api/status`, `/api/dcat`), 7 searches with `limit` 1 to 5, `/api/stats` once more on the old domain, 4 entities,
and 1 to the old Classic API, which did not connect. The operator's GitHub repository was read through the GitHub API.
