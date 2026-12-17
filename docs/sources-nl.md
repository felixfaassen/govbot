# Dutch sources

How the `nl` country pack reaches each source and how it links a reader to it. Every entry was
checked against the live service on 2026-12-09 with the request shown.

## Summary

| Need | Source | Public link for the reader |
| --- | --- | --- |
| Laws: find | BWB SRU, metadata and title search | see "Link to a law" |
| Laws: full text per date | BWB XML repository | `wetten.overheid.nl` link (confirmed in a browser) |
| House: documents, decisions, votes, reports | Tweede Kamer OData v4 | `zoek.officielebekendmakingen.nl/<id>.html` for published papers, otherwise a page on `tweedekamer.nl` |
| House: what changed | Tweede Kamer SyncFeed | idem |
| Parliamentary papers and debate transcripts of both chambers | Officiële bekendmakingen SRU | `zoek.officielebekendmakingen.nl/<id>.html` |
| Senate: papers, votes, decisions, debates, speeches | Officiële bekendmakingen SRU (`kst-…`, `h-ek-…`) | idem |
| Senate: seats per group | Kiesraad election results (EML) | the dataset on `data.overheid.nl` |
| Municipalities, provinces and water boards: announcements, such as permits | Officiële bekendmakingen SRU (`gmb-…`, `prb-…`, `wsb-…`, `stcrt-…`) | `zoek.officielebekendmakingen.nl/<id>.html` |
| Municipalities, provinces and water boards: councils | Open Besluitvorming API | `openbesluitvorming.nl/?organization=<source key>&view=<id>` (checked in a browser) |

All sources below are free, need no account and are published under CC0 1.0 unless stated.

## Laws: Basiswettenbestand (BWB)

**Search.** SRU 1.2 at `https://zoekservice.overheid.nl/sru/Search` with `x-connection=BWB`.

```text
https://zoekservice.overheid.nl/sru/Search?x-connection=BWB&operation=searchRetrieve&version=1.2
  &query=overheidbwb.titel any huurtoeslag&maximumRecords=1
→ BWBR0050583, "Wijzigingswet Wet op de huurtoeslag (vereenvoudiging van de huurtoeslag)"
```

Supported indexes (from `operation=explain`): `dcterms.identifier`, `dcterms.modified`,
`dcterms.type`, `overheid.authority`, and in the `overheidbwb` set `rechtsgebied`,
`overheidsdomein`, `onderwerpVerdrag`, `titel`, `afkorting`, `wetsfamilie`, `geldigheidsdatum`,
`zichtdatum`, `bekendmaking`, `dossiernummer`.

**Consequence: the service searches titles and metadata, and has no index on the text of laws.**
`cql.textAndIndexes` and `dcterms.title` both return "Unsupported index". To answer "what does the
law say about X", the laws server needs its own full-text index over the XML. The full set is about
45,000 regulations and 100,000+ versions (160 GB, 14 GB zipped); an index over the versions in
force today is a fraction of that. Dataset licence CC0 1.0, updated daily
(`data.overheid.nl/dataset/basis-wetten-bestand`).

**Full text.** One manifest per law, one folder per version, named `<date>_<n>`:

```text
https://repository.officiele-overheidspublicaties.nl/bwb/BWBR0001840/                       (manifest, _latestItem)
https://repository.officiele-overheidspublicaties.nl/bwb/BWBR0001840/2023-02-22_0/xml/BWBR0001840_2023-02-22_0.xml  → 200
```

Each article in the XML carries an `id`, a path such as `/Hoofdstuk1/Artikel1`, and a juriconnect
reference such as `jci1.3:c:BWBR0001840&hoofdstuk=1&artikel=1&z=2023-02-22&g=2023-02-22`.

**Link to a law.** The form
`https://wetten.overheid.nl/BWBR0001840/2023-02-22#Hoofdstuk1_Artikel1` opens article 1 of the
Grondwet, confirmed in a browser on 2026-12-09. `wetten.overheid.nl` answers automated requests
with a bot check, so a script cannot confirm the link by request. The juriconnect reference is the
stable fallback, and LiDO's public `get-id` service turns it into a LiDO id.

## House of Representatives: Tweede Kamer open data

**OData v4** at `https://gegevensmagazijn.tweedekamer.nl/OData/v4/2.0`. JSON, at most 250 results
per request with a next-page link, no account, no stated rate limit.

```text
/Stemming?$top=1&$orderby=GewijzigdOp desc&$expand=Besluit($expand=Zaak)
→ Stemming: Soort "Tegen", ActorFractie "PRO", FractieGrootte 20
  Besluit: BesluitSoort "Stemmen - verworpen", StemmingsSoort "Met handopsteken"
  Zaak: Nummer 2026Z26415, Soort "Amendement", Kabinetsappreciatie "Ontraden"
```

Entities: Zaak, Document, Besluit, Stemming, Fractie, Persoon, Activiteit, Agendapunt, Vergadering,
Verslag, Kamerstukdossier, Toezegging and more. Votes per party and per member since
1 September 2008; debate reports as XML since 25 June 2013.

**Files.** Most documents carry a file at `/Document(<guid>)/resource`, served directly
(200, no redirect) as Word (`application/vnd.openxmlformats-officedocument.wordprocessingml.document`)
or PDF. The record gives `ContentType` and `ContentLength` before download (`search_documents`
selects them to tell per result whether there is a file to read); a letter lists its
attachments in `BijlageDocument`. Ten files from 2026-12-09, fetched one at a time:

| Document | Kind | Format | Size | Text | Read in |
| --- | --- | --- | --- | --- | --- |
| `5ad94fee…` | answers to written questions | docx | 32 KB | yes, 14,000 characters | < 0.01 s |
| `b18737db…` | government letter | docx | 61 KB | yes | < 0.01 s |
| `5bd572d8…` | government letter | docx | 64 KB | yes | < 0.01 s |
| `7fd809e0…` | motion | pdf | 272 KB | yes, 1 page | 0.05 s |
| `6a3d9e63…` | list of speakers | pdf | 123 KB | yes | < 0.01 s |
| `a8a33161…` | attachment, decision memo | pdf | 832 KB | yes, 2 pages | 0.08 s |
| `0d81d901…` | attachment, decision memo | pdf | 78 KB | no, images only | |
| `f467af3f…` | attachment, decision memo | pdf | 1.2 MB | no, images only | |
| `22c1866d…` | attachment, Kerncijfers mobiliteit 2026 | pdf | 35 MB, 68 pages | 28 of 68 pages | 0.16 s, download 9.5 s |
| `blg-1038077` | attachment on repository.overheid.nl, PDF only | pdf | 81 KB | no, a scan | |

Many decision memos (beslisnota's) are images without text. Attachments run up to 159 MB
(Nota Ruimte, `610235a3…`); `get_document` reads files up to 40 MB.

**Votes index.** `count_votes` counts over a local copy of every Tweede Kamer vote; Senate votes
are not in it (see "Votes index" in architecture.md). It is built from `Besluit` ordered by
`Id` and paged with `Id gt <last>`: with `$top` the source gives no next-page link. One page of 250 votes with positions, cases, the
debates of each case with their committee actors, and the bill or budget cases of the dossier
with their lead committee took 4.4 s and 945 KB on 2026-12-09; some pages of votes in large
dossiers pass the 10 s request timeout and are fetched in smaller pages. 250 ids in one
`Id in (...)` filter give HTTP 414 (URI too long), 100 pass. `Commissie` (234 rows) gives each
committee's `Afkorting` and `NaamNL`; the plenary (`TK`) has neither. The hourly refresh reads
`Besluit` and `Stemming` with `GewijzigdOp ge <watermark>`. A renamed or merged group is a new
`Fractie` at the source (GroenLinks and PvdA until 26 October 2023, GroenLinks-PvdA until
10 June 2026, PRO since); `countries/nl/party_lines.yaml` joins them, each with a source on
parlement.com.

**SyncFeed** at `https://gegevensmagazijn.tweedekamer.nl/SyncFeed/2.0/Feed` (Atom, `category=`
per entity) for the facts agent.

**Link for the reader.** Published papers have a stable link on `zoek.officielebekendmakingen.nl`
(below). Everything else links to `https://www.tweedekamer.nl`. Each form was checked with a plain
request on 2026-12-09: 200 for the item, 404 for a made-up number.

| Item | Page | Checked with |
| --- | --- | --- |
| Document | `/kamerstukken/detail?id=<DocumentNummer>&did=<DocumentNummer>` | `2026D64982` |
| Case, decision, vote | `/kamerstukken/detail?id=<Zaak Nummer>&did=<DocumentNummer of the case>`; it shows the vote result per party | `id=2026Z27349&did=2026D63377` |
| Plenary debate | `/debat_en_vergadering/plenaire_vergaderingen/details/activiteit?id=<Activiteit Nummer>` | `2026A08729` |
| Committee debate | `/debat_en_vergadering/commissievergaderingen/details?id=<Activiteit Nummer>` | `2026A08563` |
| Plenary report | `/kamerstukken/plenaire_verslagen/detail/<Vergaderjaar>/<VergaderingNummer>` | `2026-2027/33` |
| Vote results in a period | `/kamerstukken/stemmingsuitslagen?fromdate=<date>&todate=<date>`; answered in 6.8 s, so the live link check may need longer | `fromdate=2026-11-01&todate=2026-11-30` |
| Party | `/kamerleden_en_commissies/fracties/<slug>`; the slug follows no rule (`partij_voor_de_vrijheid`, `d66`, `groep-markuszower`), so it is read from the links on `/kamerleden_en_commissies/fracties`, whose text is the `NaamNL` | `vvd` |

`/kamerstukken/detail?id=<Zaak Nummer>` without `did` returns 404, and so does a `did` of another
case; the page with `id=<DocumentNummer>` shows the document without the vote result. A committee
report's page (`/kamerstukken/commissieverslagen/detail?id=<DocumentNummer>&did=…`) needs a
document number that the OData `Verslag` does not give, so a committee report links to its
debate's page. A former party has no page; it links to the parties page.

## Parliamentary papers and transcripts of both chambers: officiële bekendmakingen

SRU 2.0 at `https://repository.overheid.nl/sru`, collection `c.product-area==officielepublicaties`.

```text
query=c.product-area==officielepublicaties AND dt.type=Kamerstuk AND w.dossiernummer==36200
→ 264 records, e.g. kst-36200-136 (a motion)

query=… AND dt.type=Handelingen AND dt.creator="Eerste Kamer der Staten-Generaal"
→ 11,220 records, e.g. h-ek-20162017-12-8

query=… AND dt.type=Kamerstuk AND dt.creator="Eerste Kamer der Staten-Generaal"
→ 38,468 records
```

Stable public link: `https://zoek.officielebekendmakingen.nl/<identifier>.html`, confirmed with
200 for `kst-36200-VII-45`, `kst-36200-136` and `h-ek-20162017-12-8`.

## What was said in debates: reports and Handelingen

Two sources hold the words spoken in the House, and `search_speeches` uses both.

**Uncorrected report (Tweede Kamer).** `GET /OData/v4/2.0/Verslag(<guid>)/resource` gives the
report as XML (VLOS): per turn the speaker (`spreker` with `fractie`, `verslagnaam`, `functie`), the
text, and the motions submitted in it (`draadboekfragment soort="Motie indiening"`, with
`constaterende dat` and `overwegende dat`). Each activity carries its `Activiteit` Nummer as
`parlisid`. A plenary day is about 1.5 MB and comes back in 0.5 s. There is no full-text search on
it, so the server reads the reports itself. Freshness, measured on 2026-12-09 for the plenary
meetings 7 to 34 (2026-09-29 to 2026-12-08): the first draft (`Tussenpublicatie`) is there 2 to 5
hours after a meeting starts; the final report (`Eindpublicatie`) follows 52 to 61 days later.
Committee meetings had drafts only.

**Handelingen (officiële bekendmakingen).** The final text, one record per agenda item, searchable
in full text in the SRU above:

```text
query=c.product-area==officielepublicaties AND w.publicatienaam==Handelingen
  AND dt.creator="Tweede Kamer der Staten-Generaal" AND dt.date>=2026-10-01
  AND dt.date<=2026-10-10 AND "Oekraïense ontheemden"
→ h-tk-20262027-11-14 "Opvang Oekraïne", datumVergadering 2026-10-07, vergaderjaar 2026-2027,
  publicatienummer 11 (the meeting number), handelingenitemnummer 14
```

`dt.type=Handelingen` also matches the "Aanhangsel van de Handelingen" (answers to written
questions); `w.publicatienaam==Handelingen` leaves those out. The record gives no passage, only the
XML url (about 60 KB per item): `<spreekbeurt>` with `<spreker>` (`voornaam`, `achternaam` such as
"Asten van", `politiek`) and `<tekst>`, motions included as `<motie>`. Filters: `dt.date` (the
meeting day), `w.vergaderjaar`, `w.publicatienummer`; a speaker can only be searched as a word of
the text. The Handelingen appear on the same day as the final report in OData, 52 to 61 days after
the meeting: on 2026-12-09 the newest was the meeting of 2026-10-07. Committee debates are not in
the Handelingen. Readers' link: `zoek.officielebekendmakingen.nl/h-tk-20262027-11-14.html`.

A Handelingen item's meeting is the plenary `Vergadering` with the same `Vergaderjaar` and
`VergaderingNummer`. Its debate is found by subject: the item "Opvang Oekraïne" is the
`Activiteit` "Tweeminutendebat Opvang Oekraïne (CD 2/7)" of that day.

So `search_speeches` reads the uncorrected reports for the last ten weeks, longer than the slowest delay measured (every committee
meeting, and plenary meetings until their final report), and the Handelingen for older plenary
meetings. Committee debates older than ten weeks are not searched; `search_debates` and
`get_report` still give them.

**From a vote to the debate.** A motion's `Zaak` has a decision on the agenda item "Moties
ingediend tijdens het debat" of the debate where it was submitted:

```text
/Zaak?$filter=Nummer eq '2026Z26127'&$expand=Besluit($expand=Agendapunt($expand=Activiteit))
→ Besluit "Stemmen - aangehouden" on Activiteit 2026A08674 "Water (vervolg wetgevingsoverleg …)",
  Wetgevingsoverleg, 2026-11-24; the other decisions sit on "Stemmingen" activities
```

`Zaak.Activiteit` was empty for the motions checked. The motion's text is in its paper (`kst-…`)
and in the report of that debate.

**The cabinet's appreciation.** `Zaak.Kabinetsappreciatie` gives the cabinet's view of a motion or
amendment: "Oordeel Kamer", "Ontraden", "Ontijdig", "Overbodig", "Verzocht aan te houden" and so on.
`search_votes` and `get_vote` give it as `case.appreciation`, selected with the case in the same
request. "Nog niet bekend", "Niet beschikbaar bij gewijzigde moties en/of amendementen" and
"Geen (expliciete) appreciatie" carry no appreciation and leave the field out.

## Senate

No open-data API was found on `eerstekamer.nl` (`/open_data` and `opendata.eerstekamer.nl` do not
exist). The `nl` pack serves the Senate (chamber `eerste-kamer`) from open data only: its papers
and its Handelingen in the officiële bekendmakingen SRU above (CC0), and seats per group from the
Kiesraad's election results (CC0). The server reads no page of `eerstekamer.nl`.

**Papers.** The Senate's Kamerstukken, by creator; `subrubriek` gives the kind (Motie, Voorstel
van wet, Brief, Verslag, Overig), `ondernummer` the letter, `indiener` the submitter.

```text
query=c.product-area==officielepublicaties AND w.publicatienaam==Kamerstuk AND dt.type==Kamerstuk
      AND dt.creator="Eerste Kamer der Staten-Generaal" AND w.dossiernummer=="36947"
→ kst-36947-A (Voorstel van wet), kst-1278319 (Verslag, B), kst-36947-G … L (Motie), kst-1284136 (Brief, M)
```

Some papers carry a numeric id (`kst-1284136`) instead of `kst-<dossier>-<letter>`; the
`ondernummer` still gives the letter. A motion filed on 30 November was there on 3 December.

**Votes and decisions: the Handelingen.** One record per agenda item; `subrubriek` `Stemmingen` for
votes and `Hamerstukken` for bills passed without a vote; `behandeldDossier` names the dossier
(`36938`) or the motion (`36917;H`) an item treats and matches exactly.

```text
query=c.product-area==officielepublicaties AND w.publicatienaam==Handelingen
      AND dt.creator="Eerste Kamer der Staten-Generaal" AND w.subrubriek==Stemmingen
      AND w.behandeldDossier=="36917;H"
→ h-ek-20262027-6-6 "Stemmingen moties Wijziging van de Mediawet 2008 …", meeting of 2026-10-27
```

The Handelingen reach the SRU 36 to 42 days after the meeting (on 2026-12-09 the newest meeting
was that of 27 October, published 4 December), so Senate votes of the last six weeks are not yet
there. The vote result is one sentence of the chair after "In stemming komt …", the same form in
every item checked from 2015 to 2026 (80 items sampled):

```text
In stemming komt de motie-Roovers c.s. (36917, letter H).
Ik constateer dat de leden van de fracties van PRO, Volt, de ChristenUnie, … voor deze motie
  hebben gestemd en de leden van de fracties van de PVV, JA21, … ertegen, zodat zij is aanvaard.
Ik teken hierbij aan dat de Fractie-Van de Sanden afwezig is.
```

Other forms: "… met algemene stemmen is aangenomen" (every group for), a roll call ("Vóór stemmen
de leden: …", "Tegen stemmen de leden: …", by name without group) and, for hamerstukken, "Deze
wetsvoorstellen worden zonder beraadslaging en zonder stemming aanvaard" after the list of bills.
A vote's id is the item and the paper, `h-ek-20262027-6-6:36917-H`. Withdrawn and held motions,
and votes on other things than a paper (the rules of procedure, a committee proposal), are left
out. The public link is the item's page, `zoek.officielebekendmakingen.nl/h-ek-….html`.

**Debates and speeches: the Handelingen.** A plenary debate is one record with `subrubriek`
`Plenair debat` (a debate held over two meetings is two records, one per meeting); its subject is
the title, searched as `dt.title=<word>`. Its turns are read from the item's XML as for the
House's `h-tk-…` items, with the speaker's group as printed (`PVV`, `Fractie-Walenkamp`).

```text
query=… AND dt.creator="Eerste Kamer der Staten-Generaal" AND w.subrubriek=="Plenair debat"
      AND w.behandeldDossier="36917"
→ h-ek-20262027-5-2 "Wijziging van de Mediawet 2008 …", meeting of 2026-10-26, where the motions
  36917-H … L were submitted
```

These are the final texts, about six weeks after the meeting. `eerstekamer.nl` publishes an
uncorrected report on the day itself (`/verslag/<date>/verslag`), as HTML only; the server does
not read it, so Senate debates of the last six weeks are not found. Committee meetings of the
Senate keep no verbatim report, so only plenary debates are served.

The repository answers bursts of requests with HTTP 429; the server fetches items one by one.

## Senate seats: Kiesraad

The chair names groups, not seats. Seats per group come from the Kiesraad's official results of
the Senate elections, as EML files on data.overheid.nl (CC0):

```text
https://data.overheid.nl/dataset/verkiezingsuitslagen-van-de-eerste-kamer  (2011 and 2015)
https://data.overheid.nl/dataset/verkiezingsuitslag-eerste-kamer-2019
https://data.overheid.nl/dataset/verkiezingsuitslag-eerste-kamer-20233
→ EML_bestanden_EK<year>.zip, of which Resultaat_EK<year>.eml.xml marks each elected candidate
  (<Elected>yes</Elected>) under the list (<AffiliationIdentifier>) they ran on
```

`countries/nl/senate_seats.yaml` holds the seats per list counted from those files for 2015, 2019
and 2023 (75 each), the date the elected members took their seats (9 June 2015, 11 June 2019,
13 June 2023, the first meeting of each term in the Handelingen) and the names the chair uses for
each group. A vote counts the seats of the election whose members sat on its date, and its sources
name that election when it counts them. Groups formed between elections, such as a member who leaves a group
(`Fractie-Walenkamp`), are not in the results, and their seats stay with the list the member was
elected on. A vote in which such a group takes part therefore gets no seat counts: its totals and
each group's `seats` are null and `seats_note` says why, while the groups for and against are
still listed. From the first day the Handelingen name a split-off group in a term
(`first_split` in the YAML: Fractie Duthler on 14 May 2019, Fractie-Otten on 10 September 2019,
Fractie-Kemperman on 20 May 2025), every vote of that term gets no seat counts, a unanimous one
included, since the seats per list no longer give the seats per group; `list_parties` then gives
the groups with `seats` null and a `seats_note`, and names the election's seats per list only in
the Kiesraad source's title. The same holds for a vote
before June 2015, for which no election is loaded, and for
a result sentence that names no groups for or against. A new election's file is added to the YAML by hand.

## Municipalities, provinces and water boards: Open Besluitvorming

**What and who.** Open Besluitvorming (`openbesluitvorming.nl`) is the successor of Open
Raadsinformatie: the meetings, documents, motions, votes and recordings of Dutch councils, read
daily from the councils' own systems (Notubiz, iBabs, GemeenteOplossingen, Parlaeus). Ontola builds
and runs it for the VNG; VNG Realisatie with IPO and UvW stand behind the information model. The
council server (`countries/nl/council.py`) reads it. `council_coverage`,
`search_council_documents`, `get_council_document`, `get_council_meeting`,
`search_council_motions`, `get_council_motion`, `count_council_votes` and
`search_council_speeches` work. The full design is in [design-local.md](design-local.md).

**Spoken word.** `search_council_speeches` searches `entityType=Recording` in one body, at most
24 hits (one unit); a hit is the meeting with the spoken fragment as `summary`, without a time.
The time is only in the meeting's `recordings[].segments` (`/api/entities/<meeting id>`, each
segment with `start_seconds`), one request per meeting, so the server leaves `start_seconds` null
and links the meeting's page. The players could not start at a time anyway: `player_url` has no
documented time parameter, and Notubiz serves `media_url` as an attachment (checked 2026-12-12).
The transcript is speech recognition without speakers.

**Bodies.** The server reads `/api/dcat` and `/api/status` at most once a day (two requests) and
resolves `body` from them. A body is a source of `/api/status`; `/api/dcat` adds its TOOI code
(`dct:publisher`) and first year (`dct:temporal`) for the imported ones, and `cbsId` gives the code
of a municipality not imported. Of the sources that share a code, the one whose `/api/dcat`
description says another is "onderdeel van" it is the main source: `gm0363` is `amsterdam`, and
`gm0882` is `landgraaf`, not `landgraaf_ibabs`. A part such as Amsterdam Noord is a `district`
without a code of its own and resolves by its name. `Limburg` and `Groningen` each name two bodies;
the server then asks which one. Recorded on 2026-12-12 (`tests/files/ori-*.json`, trimmed):

```text
GET https://openbesluitvorming.nl/api/dcat     → 200 application/ld+json, 332 datasets
GET https://openbesluitvorming.nl/api/status   → 200 application/json, 394 sources
```

**Official names.** ORI's names come from its source keys, and neither answer carries the official
name: `gm0502` is "Capelle Ad Ijssel" in both. The official names are in TOOI, the government's
register of bodies (Logius), as `officieleNaamExclSoort`. Its lists have a version in their URL and
no address for the newest one, so the server does not fetch them: `OFFICIAL_NAMES` in
`countries/nl/council.py` holds the official name of the 12 sources that do not resolve by it.
Compared on 2026-12-15 over all 394 sources (`tests/files/tooi-names.json`, trimmed); compare again
when municipalities merge. The versions are listed at
`https://identifier.overheid.nl/tooi/set/rwc_gemeenten_compleet`.

```text
https://repository.officiele-overheidspublicaties.nl/waardelijsten/
GET rwc_gemeenten_compleet/7/json/rwc_gemeenten_compleet_7.json           → 200, 737 entries
GET rwc_provincies_compleet/1/json/rwc_provincies_compleet_1.json         → 200
GET rwc_waterschappen_compleet/2/json/rwc_waterschappen_compleet_2.json   → 200
```

**Documents and meetings.** A search is one `GET /api/search` on the body's source key, so a
search on Amsterdam stays on `amsterdam` and a stadsdeel is searched only by its own name. It
sorts by `relevance`, or by `date_desc` without words, and asks for at least 24 hits, the most one unit buys, so the motions and
recordings it drops are filled from the spare hits. A document or meeting is one `GET /api/entities/{id}`; a missing id answers 404 with
`entity_not_found`. A document's `markdownText` is cut into pages of 20,000 characters, as the
parliament `get_document` does. The text has no page breaks, so a hit's `matchedPage`, a page
of the PDF, is passed on as `pdf_page` and cannot be mapped to a page of text. Each result links the reader's page `?organization=<source key>&view=<id>`. That page first runs a search with its URL's filters, and since 2026-10-14 the API refuses a search with neither `query` nor `organization` (400 `missing_query`), so a bare `?view=<id>` opens only the home page. The key is the searched body's, so a stadsdeel's hit carries its own; for a single item it is the key in the id. The maintainer checked such links in a browser. Recorded on
2026-12-12 (`tests/files/ori-search-houten.json`, `ori-document-houten.json`,
`ori-meeting-*.json`, trimmed):

```text
GET https://openbesluitvorming.nl/api/search?query=begroting&organization=houten&limit=4
→ 200, 3 documents and 1 meeting; totalCount 5410 (approximate), reachableCount 5
GET https://openbesluitvorming.nl/api/entities/document%3Aibabs%3Agemeente%3Ahouten%3A0b10f0fa-…
→ 200, "Bijlage 4 Verordening leges 2027 NIEUW", markdownText 91,183 characters, meetingId
GET https://openbesluitvorming.nl/api/entities/meeting%3Aibabs%3Agemeente%3Ahouten%3Aaa31465e-…
→ 200, "Gemeenteraad", 2026-12-08, 25 agenda items with documents, 2 motions with votes
GET https://openbesluitvorming.nl/api/entities/meeting%3Anotubiz%3Agemeente%3Aputten%3A1571034
→ 200, agenda items with a number, 1 recording with player_url
```

The reader's page is a single-page application: `curl` gets the same 948-byte shell for every
id, so a link is confirmed in a browser only.

**Motions.** `search_council_motions` is the same search with `entityType=Motion`; `query` may be
left out, as `organization` alone is enough. A hit carries only the id, title, date and summary:
no outcome, type, submitters or votes, and the search has no filter on them. The server joins each
hit on its id against the council votes index (below) for outcome, kind and submitters, and the
`outcome` and `party` filters drop the hits that do not match; a motion newer than the index's
last refresh has outcome `null` and its kind read from the title. `get_council_motion` gives the
rest. That is one `GET /api/entities/{id}`:
`motion.result` is the outcome, `motion.votes` the members with `option` `voor` or `tegen` and
their `group_name`, from which the server counts the groups; it ignores `tally`. `parties` are
the submitters. A Notubiz motion has no member votes, so `votes` is `false`, as in
`council_coverage`, and the few councils that write the vote down as free text have it passed on
verbatim as `vote_summary`; an iBabs motion without votes gives `null`, since the voting module may be
unused or the motion withdrawn. The text is the attached document's `markdownText`, its first
20,000 characters, with `pdfEntityId` for the rest. Recorded on 2026-12-12
(`tests/files/ori-search-motions-houten.json`, `ori-motion-*.json`):

```text
GET https://openbesluitvorming.nl/api/search?query=woningbouw&organization=houten&entityType=Motion&sort=relevance&limit=24
→ 200, 24 motions and amendments; totalCount 25, reachableCount 25; no outcome in the hits
GET https://openbesluitvorming.nl/api/entities/motion%3Aibabs%3Agemeente%3Ahouten%3A46eea4d8-…
→ 200, result "aangenomen", 28 votes in 9 groups, markdownText 2,891 characters
GET https://openbesluitvorming.nl/api/entities/motion%3Anotubiz%3Agemeente%3Aputten%3A1220508
→ 200, result "verworpen", parties ["PRO"], no votes, no text
GET https://openbesluitvorming.nl/api/entities/motion%3Aibabs%3Agemeente%3Ahouten%3Aa8414259-…
→ 200, an amendment whose summary says "Ingetrokken", without result or meetingId
```

**Export (the council votes index).** `govbot-council-index build` reads, per covered source,
`/api/export/snapshot?source=<key>&cursor=motion&limit=1000` page by page with `X-Next-Cursor`,
until `X-Has-More` is false or a record is no longer a motion (ids sort by type), and keeps the
`X-Changes-Cursor` of the first page. `refresh` reads `/api/export/changes?source=<key>&cursor=<kept>&limit=1000`
until `X-Has-More` is false, applies the motion upserts and deletes and skips the rest. A source
not read before gets its snapshot. One request every 2 s, not cached; a page that times out is
asked again with a quarter of the records. A source that still fails is logged
(`council_source_failed`) and keeps its cursor for the next run, and the others go on; when more
than half fail, the run fails and uploads nothing. Each source keeps the moment it was last read in
full (`refreshed:<key>`): `count_council_votes` gives it as `data_until`, a source never read
answers `source_unavailable`, and older than three days the count's source title says how old the
data is; the motion search's `outcome` and `party` filters check the same. A record's `payload` holds `name`, `motion_type`,
`result`, `votes` (with `voter`, `voter_name`, `group`, `group_name` and `option`), `tally`,
`meeting`, `attachment`, `last_discussed_at`, and on Notubiz `parties` and `proposers`; an iBabs
record has no submitters. Recorded on 2026-12-12 (`tests/files/ori-export-*.ndjson`, trimmed):

```text
GET https://openbesluitvorming.nl/api/export/snapshot?source=houten&cursor=motion&limit=100
→ 200, 466 KB, 100 motions, 57 with votes; X-Has-More true, X-Changes-Cursor 40414
GET https://openbesluitvorming.nl/api/export/snapshot?source=putten&cursor=motion&limit=40
→ 200, 34 KB, 40 motions, none with votes, each with parties; X-Changes-Cursor 41325
GET https://openbesluitvorming.nl/api/export/changes?source=houten&cursor=40300&limit=60
→ 200, 123 KB, 48 document upserts, 7 document deletes, 5 motion upserts; X-Has-More true, X-Next-Cursor 40360
GET https://openbesluitvorming.nl/api/export/changes?source=houten&cursor=40360&limit=60
→ 200, 87 KB, 54 document upserts; X-Has-More false, X-Next-Cursor 40414
```

**Licence.** CC0 1.0 for the metadata, the structure and the extracted text. The documents
themselves stay the public information of the body that published them, which remains responsible
for their content and any copyright on single documents.

**Rate limit.** 60 units a minute per client, a token bucket: a search with `limit` up to 24
costs 1. Govbot is one client, so every visitor shares those 60 units, about 15 questions a
minute. Past the limit the source answers 429 with `Retry-After`; the server retries once after
1 s and then answers `source_unavailable` (retryable). It never waits for `Retry-After`, because
that wait would hold the host's lock for every other visitor. The cache keeps an answer for an hour
(`cache_ttl` in `country.yaml`): the source itself is up to a day behind the councils.

**User-Agent.** Every request carries `Govbot (https://gov-bot.org; info@gov-bot.org)`, a project
name and contact address as the source asks of its clients. Checked on 2026-12-12:

```text
GET https://openbesluitvorming.nl/api/stats   User-Agent: Govbot (https://gov-bot.org; info@gov-bot.org)
→ 200 application/json
```

**Coverage** (`/api/stats` and `/api/status`, 2026-12-12):

| Body | In the catalogue | Imported | Newest meeting within 7 days | Within 31 days | Older or none |
| --- | --- | --- | --- | --- | --- |
| Municipality | 342 | 292 | 258 | 20 | 14 |
| Province | 12 | 8 | 6 | 1 | 1 |
| Water board | 21 | 13 | 8 | 5 | 0 |

- 6,582,471 documents across 327 organisations.
- The 50 municipalities not imported await their own approval through a VNG form.
- Archives start at a median of 2011 (330 sources); an imported municipality holds a median of
  33,056 documents.
- Per-member votes exist only where a council votes with iBabs' digital module: 67 of 142
  municipalities measured on 2026-07-31.

## Announcements of municipalities, provinces and water boards: officiële bekendmakingen

`search_council_announcements` reads the Gemeenteblad, the Provinciaal blad, the
Waterschapsblad and part of the Staatscourant from the SRU of the parliamentary papers above. Checked on 2026-12-16:

```text
query=c.product-area==officielepublicaties AND w.publicatienaam=="Gemeenteblad"
→ 4,795,528 records, from 2013 on, those of the day itself included

query=… AND dt.creator=="Houten" AND dt.type=="omgevingsvergunning"
→ 2,511 records, e.g. gmb-2026-576931

query=… AND w.publicatienaam=="Gemeenteblad", maximumRecords=1, facetLimit=1000:dt.creator
→ the 431 names that publish in it, 73 KB in 0.3 s
```

- **Names.** `dt.creator==` matches exactly: `Alphen-Chaam` gives 7,177 records, `Alphen Chaam`
  none. The server takes the names from the facet above and matches them to the bodies of Open
  Besluitvorming without capitals, accents and hyphens. Every body matched but Bergen in
  Limburg (`Bergen (L)`); `GAZETTE_NAMES` in `countries/nl/council.py` holds it and three older
  names.
- **Province and water board.** A search in a municipality also gives what its province and water
  boards announced there: records with `w.ligtInGemeente==` the municipality, or with its name in
  the title. Of their permits in 2026, 38% (province) and 25% (water boards) carry that location;
  `cd.afgeleideGemeente` is empty. For Houten this adds 63 permits in 2026. Limit: a title that
  names only the village, without a location, is missed. A term with a capital matches
  case-sensitively, which keeps "houten brug" out of Houten.
- **Staatscourant.** A search in a municipality also gives what the state announced there, such as
  the permits of Rijkswaterstaat for motorways and canals. Many titles name no place ("Kennisgeving
  melding omgevingswet"), so the search also reads the summary (`dt.abstract`, which a bare
  word does not search), and each result carries it. Until mid-2021 municipalities, provinces
  and water boards published plans and traffic decisions here themselves; `w.organisatietype`
  tells them from the state, and from the joint environment services (885 records), such as DCMR.
  Most of the 866,579 records are court notices, writs and registers
  about persons: only eight types count, 298,133 records, less those that say "geboren", or "de
  heer", "dhr", "mevrouw" or "mevr" in the title or the summary. Limit: a notice that names a person in another way still comes through, and a decision for the
  whole country, such as a ministerial regulation, is not searched here.
- **Length.** The SRU refuses a URL of over 4,109 characters (HTTP 414). The longest query with
  five search words takes about 3,700, so add to `PRIVATE` with care.
- **Types.** `dt.type` is the announcement's kind. Whether a permit was applied for, granted or
  refused is only in the title and the text.
- **Text.** The record's `gzd:url` is the XML. The reader's page is
  `zoek.officielebekendmakingen.nl/<id>.html`, the PDF `<id>.pdf`.
- **Private persons.** Notices that deregister someone from the population register give a name
  and a date of birth. `PRIVATE` in `countries/nl/announcements.py` keeps them out of searching
  and reading. The type `uitschrijving basisregistratie personen` covers 52,351 of them; the
  rest, about 29,000, carry other types and are found by the words of their title and text. Limit: a
  notice in other words, the few filed as a bylaw, policy rule or plan, and other notices that
  name a person, such as the appointment of an inspector or the sale of a claim, still come
  through.
- **Left out.** The gazette of joint arrangements; search by distance, though most records carry coordinates.

## LiDO

`linkeddata.overheid.nl`: links between laws, parliamentary papers and rulings. `get-id` is public;
`get-links` needs an account, requested through the site's feedback page.

## Still open

- A public page per House vote, if one exists.
- Rate limits of the SRU services and the XML repository: none stated; the servers cache and keep
  requests sequential until measured.
