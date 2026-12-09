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
| Senate | Officiële bekendmakingen SRU (`h-ek-…`, `kst-…`) | idem |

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

## Senate

No open-data API was found on `eerstekamer.nl` (`/open_data` and `opendata.eerstekamer.nl` do not
exist). The Senate's papers and debate transcripts are in the officiële bekendmakingen SRU above,
so the `nl` pack can cover the Senate from there. Vote results of the Senate appear in its
transcripts as text; turning them into structured votes is work for the Senate milestone.

## LiDO

`linkeddata.overheid.nl`: links between laws, parliamentary papers and rulings. `get-id` is public;
`get-links` needs an account, requested through the site's feedback page.

## Still open

- A public page per House vote, if one exists.
- Rate limits of the SRU services and the XML repository: none stated; the servers cache and keep
  requests sequential until measured.
