# Design: local government with Open Raadsinformatie

How Govbot covers Dutch municipalities, provinces and water boards, starting with Open
Raadsinformatie (ORI) as the first source (issue #15). The first half holds what the source offers, each fact with the request that showed
it; the second half is the proposal: the tool contract, where it lives, live search or an index,
how a visitor learns what is covered, and the build split. The maintainer's decisions on the
open points are under "Decided". Every request was made on 2026-12-12, one at a time, 28 in total
(see "Load on the source").

## Contents

- [Summary](#summary)
- [Decided](#decided)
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
  required `body` argument for a municipality, province or water board. The national `laws` and
  `parliament` contracts stay as they are. It searches ORI live per question, and a council votes
  index of about 300 MB, refreshed daily from ORI's change feed, counts votes over time.

## Decided

The maintainer decided the open points of this note on 2026-12-12:

1. **A new server kind `council`, with the core changes it needs.** The pack rule stays as it is
   (see "The pack rule" below); the first build issue makes the core change once.
2. **ORI's rate limit.** Govbot asks ORI for a higher limit only after the build, and only if the
   60 units a minute prove too few.
3. **User-Agent.** `Govbot (https://gov-bot.org; info@gov-bot.org)` on every request to ORI.
4. **Scope.** Municipalities, provinces and water boards, all in the first build.
5. **The council votes index** is part of the first build (see "The council votes index"), and
   it raises the container's `disk_gb` to 4.

The AI-assisted line in pull requests, decided with these points, applies to the whole repository
and has its own issue, #123.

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
- **Amsterdam** is 9 sources with the code GM0363: the city (`amsterdam`) and 8 stadsdelen, Weesp
  among them (`amsterdam_noord` … `amsterdam_weesp`, "Stadsgebied Weesp").
- **How far back.** The start year per source from `/api/dcat` (330 periods): median 2011; 181
  start in 2005–2012, 36 in 2014, 20 in 2000–2002, 13 after 2018. A re-import back to 2000 was
  running in July 2026 (migration guide, "Historische dekking").
- **Provinces.** Imported: Fryslân, Groningen, Limburg, Noord-Holland, Overijssel, Utrecht,
  Zuid-Holland and Flevoland; not imported: Drenthe, Gelderland, Noord-Brabant and Zeeland.
  Flevoland's newest meeting is of 2021-12-22, so 7 provinces are current. Their archives start
  between 2001 (Utrecht) and 2011 (Zuid-Holland); they are the largest sources, up to 253,739
  documents (Noord-Holland).
- **Water boards.** 13 of 21 imported, all with a meeting since 2026-11-26; their archives start
  between 2003 (Amstel, Gooi en Vecht) and 2017 (Limburg). Not imported: Drents Overijsselse
  Delta, Noorderzijlvest, Rijn en IJssel, Rijnland, Rivierenland, Schieland en de Krimpenerwaard,
  De Stichtse Rijnlanden and Vallei en Veluwe.
- **Motions of provinces and water boards** differ per body: Limburg holds 3,510 motions and
  Delfland 131, while Noord-Holland has none dated in 2025:

  ```text
  GET /api/search?organization=provincie_limburg&entityType=Motion&limit=1
  → totalCount 3,510; newest "Gewijzigde Motie 3354 … Maastricht Aachen Airport", 2026-11-06
  GET /api/search?organization=hoogheemraadschap_van_delfland&entityType=Motion&limit=1
  → totalCount 131; newest "Amendement AWP zoetwaterstrategie", 2026-11-26
  GET /api/search?organization=noord-holland&entityType=Motion&dateFrom=2025-01-01&dateTo=2025-12-31&limit=1
  → totalCount 0
  ```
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

**A body is an argument within the `nl` pack, not a pack of its own.** 375 packs (342
municipalities, 12 provinces, 21 water boards) with one source between them would each repeat the
same adapter, and a pack is one country with its own laws and parliament (see "Country pack" in
[architecture.md](architecture.md)). A municipality has neither a statute book of its own in the
BWB nor a chamber in the national sense.

**Not a chamber of the `parliament` server.** A chamber code per municipality would fit the
`chamber` argument, but the contract around it would not: ORI has no seats (`list_parties`,
`get_vote` totals), no debates with speakers (`search_speeches`, `get_report`), no case types or
cabinet appreciation, and 375 chambers would fill every description. Bending these tools would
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
- `council.index.path` in `country.yaml` (`data/nl/council-votes.sqlite`), followed from the
  store like the other indexes, and `govbot-council-index build|refresh` for the job.

**The pack rule.** countries/AGENTS.md and architecture.md say: "A pack never changes the core,
the tools or the schemas; a need that does goes to an issue." That rule binds a pack's pull
request, and it stays. The `council` kind is that issue: the maintainer accepted it on #15, and
the first build issue adds it to the core once, with the optional `council:` section and
`council.py` in the list of a pack's files. After that, a pack adds a council adapter within its
own folder, as the rule asks.

**The `body` argument.** Required on every search: a municipality, province or water board, as a
name or its TOOI code (`Houten` or `gm0321`, `Limburg` or `pv31`, `Delfland` or `ws0372`). TOOI is
the government's own register of bodies, and ORI gives each source's code as `dct:publisher` in
`/api/dcat`; `/api/status` gives a CBS code for municipalities only. The server reads both once a
day (two requests) and maps each code to its main source. Several sources can share a code:
Amsterdam's 9 all carry `gm0363` in `/api/dcat`. The main source is then the one another source is
part of or merged into, the relation ORI itself uses to widen a key (`organizationSourceKeys`,
below), which for `gm0363` is `amsterdam`. A stadsdeel has no TOOI code of its own; it resolves by
its source name from `/api/status` (`Amsterdam Noord`, with a hyphen or a space). A name
that matches more than one body (Limburg is a province and a water board), or none, gives
`invalid_input` with the candidates, so the model asks the visitor. An id from a result already
names its body, so `get_` tools need no argument.

**One search per question, also for Amsterdam.** `organization` takes one source key: a second
`organization` in the same request is ignored, since the server reads the first value only
(`url.searchParams.get("organization")` in `web/search_params.ts`), and this request found nothing:

```text
GET /api/search?query=begroting&organization=amsterdam_noord&organization=amsterdam_oost&entityType=Motion&dateFrom=2025-01-01&dateTo=2025-12-31&limit=5
→ totalCount 0
```

The key `amsterdam` already covers the city council and Weesp, old and new (ORI widens a key to
the sources merged into it or marked part of it, `organizationSourceKeys` in `web/search_api.ts`);
the other seven stadsdelen keep keys of their own and no such relation. So a search on Amsterdam is one call on `amsterdam`,
and a stadsdeel is searched instead only when the visitor names it (`body` `Amsterdam-Noord`).

**Tools:**

| Tool | Arguments | Returns, from |
| --- | --- | --- |
| `search_council_documents` | `body`, `query`, `type` (`document`, `meeting`), `date_from`, `date_to`, `limit`, `offset` | documents and meetings with a snippet and the matched page; `/api/search` |
| `get_council_document` | `document_id`, `page` | the text in pages, its meeting and the file; `/api/entities/{id}` |
| `get_council_meeting` | `meeting_id` | the agenda with documents per item, the motions with outcome, recordings; `/api/entities/{id}` |
| `search_council_motions` | `body`, `query`, `outcome`, `party`, `date_from`, `date_to`, `limit`, `offset` | motions and amendments with a snippet; a search hit carries no outcome, submitters or votes, so outcome, kind and submitters are joined from the council votes index on motion id, and the votes come from `get_council_motion`; `/api/search` with `entityType=Motion` |
| `get_council_motion` | `motion_id` | the outcome, each member's vote and the counts per group, counted by the server from the members; its text when attached; `/api/entities/{id}` |
| `search_council_speeches` | `body`, `query`, `date_from`, `date_to`, `limit` | meetings with the spoken fragment and its time in the recording; `/api/search` with `entityType=Recording`, then the meeting for the time |
| `count_council_votes` | `body`, `query`, `party`, `view`, `date_from`, `date_to` | how groups voted over many motions, counted in code over the council votes index, with the counted motions listed, as `count_votes` does |
| `council_coverage` | `body` | whether ORI holds it, since when, the newest meeting, whether votes and recordings are published; `/api/status` and `/api/dcat`, cached for a day |

`get_council_motion` gives `by_member` only, with `voor` and `tegen`: an absence is not an
abstention, and no total is given as seats. Each source links the ORI page (`?organization=<source key>&view=<id>`) and,
where given, the council's own page.

## Live search or an index

**Live is enough for every tool above but `count_council_votes`.** A question touches one body, ORI already holds the
full-text index, a search answers within a second, and each entity is one call. The server adds
what it does for the other sources: the cache per host and one request at a time. Spared on the
source side: no copy of 6.6 million documents, no daily harvest.

Two limits come with live search:

- **The budget is per client, and Govbot is one client.** 60 units a minute shared by every visitor;
  a question takes two to five calls, one search and the rest details, for every body, Amsterdam
  included, so about 15 questions a minute before 429. The `SourceClient` keeps its behaviour for
  ORI: one retry after 1 s, then `source_unavailable`, which is retryable. It does not wait for
  `Retry-After`: that wait would hold the host's lock and make every other visitor's ORI call
  wait behind it. Govbot asks ORI for a higher limit only if this proves too few after the build.
- **Shallow paging rules out counting.** A search reaches tens of results, so "how often did
  party X vote for in this term" cannot be answered by paging. That question needs the council
  votes index below.

### The council votes index

**What it holds.** Every motion and amendment of every source: its id, body, title, kind, outcome,
date, meeting, attached document, tally and submitting parties, and per member the vote with
their group. Members and groups are stored once each and referred to by number; the title is in
an FTS5 table, so `count_council_votes` can count "on a subject".

**Measured.** One export page of Houten's motions, 200 records, 899 KB of NDJSON:

```text
GET /api/export/snapshot?source=houten&cursor=motion&limit=200
→ 200 Motion records, ids motion:ibabs:gemeente:houten:00101dbb… to …2d7e70c0…;
  112 with votes, on average 28.7 member votes each; X-Has-More true, X-Changes-Cursor 40386
```

Loaded into SQLite with the schema above, the 200 motions and their 3,212 votes take 196,608 bytes
after `VACUUM`: about 1 KB per motion. The ids are random, so the page covers 0x2d7e/0xffff, 18%
of the id range, and Houten holds about 1,100 motions in all, from 2018.

**How big.** Motions per year, from the search's `totalCount`, which is approximate: Ameland 18
(2025), Houten about 90 (355 in the term 2022–2026), Amsterdam with Weesp 632 (2025);
Limburg province 3,510 since 2005, Delfland water board 131. With about 100 a year per municipality
that is some 31,000 motions a year over the 313 imported bodies, and since 2018 about 280,000
motions. At 1 KB each: **about 300 MB, between 200 and 450 MB.** The first build measures it
exactly and puts the figure in docs/deploy.md.

**Build.** Per source, `/api/export/snapshot?source=<key>&cursor=motion&limit=1000` until a record
is no longer a motion (ids sort by type, so the motions come after the documents and meetings and
before the recordings), one request at a time. That is about 300 to 600 pages and some 1.3 GB of
NDJSON once, about 4.6 KB per motion; at one request every 2 s it takes 10 to 20 minutes and well
under the 60 units a minute. It runs as a job, like `votes-index`, and keeps each source's
`X-Changes-Cursor` from the first page.

**Refresh.** Daily, after ORI's nightly import: per source `/api/export/changes?source=<key>&cursor=<kept>&limit=1000`,
which gives every change since the cursor, documents included, with deletions as `op: "delete"`.
The job applies the motion records and skips the rest, asks again with `X-Next-Cursor` until
`X-Has-More` is false, and keeps the last cursor. Measured for
Houten:

```text
GET /api/export/changes?source=houten&cursor=40300&limit=100
→ 86 records from 2026-12-09 to 2026-12-12: 74 document upserts, 7 document deletes,
  5 motion upserts; 168 KB; X-Has-More false, X-Next-Cursor 40386
```

So a daily refresh is about one request per source, some 320 requests and 20 MB, more after a
large re-import at the source, and the index
is uploaded to the store when it changed.

**Disk.** The container's disk is 2 GB (`disk_gb`). [deploy.md](deploy.md) gives the peak as
about 1.6 GB: the three indexes (laws 650 MB, votes 125 MB, EU 40 MB) and `facts.sqlite`, plus a
new copy of the laws index beside the old one while it downloads; without that copy about
0.95 GB. The store follower downloads one file at a time, so the peak is the larger of the two
moments:

| Moment | Today | With the council index (300 MB) | With 450 MB |
| --- | --- | --- | --- |
| Steady | 0.95 GB | 1.25 GB | 1.4 GB |
| New laws index downloading | 1.6 GB | 1.9 GB | 2.05 GB |
| New council index downloading | | 1.55 GB | 1.85 GB |

At 2 GB that leaves 0.1 GB at the estimate, and at the upper bound the peak passes the disk, so
the index raises `disk_gb` to 4: about 2 GB of room for the index to grow and for the indexes that follow.
The apply of that change confirms that Scaleway accepts 4 GB of disk at 1 GB of memory, since
Scaleway does not publish the maximum per memory size; if it refuses, `memory_mb` goes to 2048
(with `cpu` 1120) as well. The job has 2 GB of its own, which holds the index and one export page
at a time.

## Coverage shown to the visitor

- **Per answer.** Every search source names the body and the date of ORI's newest meeting
  for it, as the national sources carry the date of the data. A search with no hits returns the
  body's collection as source, so "nothing found" is checkable.
- **When not covered.** For a body ORI does not import, every council tool returns an empty
  result whose source is the ORI status page, and `council_coverage` says why ("awaits municipality
  approval"). The prompt tells the model to say that Govbot has no council information for that
  body and to point to the council's own site; it never answers from memory.
- **When stale or partial.** `council_coverage` gives the newest meeting and the first year;
  the prompt has the model name these when the newest meeting is more than a month old, and say
  when a body publishes no votes (Notubiz) instead of suggesting nobody voted.
- **On the website.** A page "Gemeenten, provincies en waterschappen" lists each body with:
  covered or not, from which year, newest meeting, votes yes or no. It is built from `/api/status` and `/api/dcat` once a day.

## Other countries

The `council` kind is not Dutch: its tools take a local or regional body and return meetings, documents,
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
   adapter that raises `NotFound` everywhere; countries/AGENTS.md lists `council.py`.
2. **ORI client rules.** The User-Agent
   `Govbot (https://gov-bot.org; info@gov-bot.org)`, the cache TTL for `openbesluitvorming.nl`;
   `docs/sources-nl.md` gets an ORI section.
3. **Bodies and coverage.** Resolving `body` (municipality, province, water board) from
   `/api/dcat` and `/api/status`, daily and cached, and `council_coverage`; fixtures for a covered,
   a stale and an uncovered body of each kind, and for `Amsterdam` (main source `amsterdam`) and
   `Amsterdam-Noord` (the stadsdeel).
4. **Documents and meetings.** `search_council_documents`, `get_council_document` and
   `get_council_meeting` on ORI, with reader links checked in a browser.
5. **Motions and votes.** `search_council_motions` and `get_council_motion`, counts per group from
   member votes, the Notubiz case without votes.
6. **Council votes index.** `govbot-council-index build|refresh` from the export feed, its job
   and daily schedule, `count_council_votes`; the measured size in docs/deploy.md; `disk_gb` 4,
   with the apply confirming Scaleway accepts it at 1 GB memory, else memory 2 GB as well.
7. **The agent on local questions.** Prompt lines for the body, coverage and missing votes; step
   labels; ten local questions in `tests/questions/nl.yaml`, provinces and water boards included.
8. **Coverage page.** The website page "Gemeenten, provincies en waterschappen" from the daily
   status, in Dutch and English, and a news entry.
9. **Spoken word.** `search_council_speeches` with the time in the recording, marked as machine
   transcript without speakers.
10. **Website text (#120).** Names Open Raadsinformatie among the sources once 4 to 6 are live.

Local regulations (CVDR) and municipal gazettes, the other sources issue #15 names, belong to the
`laws` side and get their own design once the council server runs.

## Load on the source

28 requests to ORI's hosts, one at a time with a pause, no bulk download. 4 fetched the
documentation (the docs page, its script, `/API.md`, the migration guide), 3 were aggregate calls
(`/api/stats`, `/api/status`, `/api/dcat`), 13 were searches with `limit` 1 to 5, 1 checked
`/api/stats` on the old domain, 4 fetched entities, 2 read the export (one snapshot page of 200
motions, one page of changes) and 1 went to the old Classic API, which did not connect. The last 8
(the two export pages and six searches) were sent with the decided User-Agent. The operator's GitHub
repository was read through the GitHub API.
