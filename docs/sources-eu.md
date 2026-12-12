# European Union sources

How the `eu` pack reaches each source and how it links a reader to it. Every entry was checked
against the live service on 2026-12-10 with the request shown. All requests use a generic client
name and no account.

## Summary

| Need | Source | Public link for the reader |
| --- | --- | --- |
| EU acts in force: find | CELLAR SPARQL, Dutch titles, into the pack's titles index | EUR-Lex `legal-content/NL/TXT` (pattern only) |
| EU act: text per date and language | CELLAR SPARQL for the version, the XHTML item for the text | EUR-Lex `legal-content/<NL\|EN>/TXT/?uri=CELEX:<id>#art_<n>` |
| National transposition measures | CELLAR SPARQL (`measure_national_implementing`) | EUR-Lex `legal-content/NL/NIM/?uri=CELEX:<id>` |
| Dutch law a measure made or amended | BWB SRU, index `overheidbwb.bekendmaking` (`countries/nl/eu.py`) | `zoek.officielebekendmakingen.nl/<publication>.html` |
| European Parliament: votes, decisions, groups | Open Data Portal API v2 | roll-call minutes `www.europarl.europa.eu/doceo/document/PV-…-RCV_NL.html` (pattern only) |

## Licences

From the EUR-Lex legal notice:

- metadata (titles, dates, the transposition measures): **CC0 1.0**;
- consolidated texts: **CC BY 4.0** (acknowledge the source, indicate changes);
- texts as published in the Official Journal: reuse allowed under **Commission Decision
  2011/833/EU**, given as "© European Union, Decision 2011/833/EU".

Each source entry carries the licence of what it points to. Dutch publication metadata from
Overheid.nl is CC0 1.0. European Parliament data: "© European Union – Source: European
Parliament".

## CELLAR SPARQL

Endpoint `https://publications.europa.eu/webapi/rdf/sparql` (Virtuoso), every request a GET with
`query` and `format=application/sparql-results+json` in the URL, so the fixtures keep the
`<host>/<sha1 of "GET <url>">.http` form.

**An act and its title.**

```sparql
?w cdm:resource_legal_id_celex "32016R0679"^^xsd:string ; cdm:work_date_document ?date .
?e cdm:expression_belongs_to_work ?w ; cdm:expression_uses_language <…/language/NLD> ;
   cdm:expression_title ?title .
→ "Verordening (EU) 2016/679 … (algemene verordening gegevensbescherming) …", 2016-04-27, 0.1 s
```

**Consolidated versions with their text.** `cdm:act_consolidated_based_on_resource_legal` on the
act, with `act_consolidated_date`, the expression in the language, its manifestation of type
`xhtml` and that manifestation's item whose `tdm:stream_name` ends in `html`:

```text
32019L1937 → 02019L1937-20241230, -20240725, -20240709, -20240311, -20230502, 0.2 s
```

The item name differs per manifestation (`DOC_1`, `DOC_2`), so the query returns the item
itself. `get_law` and `get_article` take the newest consolidated version on or before `date`, else
the Official Journal text; a version runs until the day before the next consolidation date.
`resource_legal_date_end-of-validity` ends an act.

**Text structure.** The XHTML marks each part with an ELI id: `cpt_III`, `cpt_III.sct_1`,
`art_17`, `anx_I`, a heading in `<id>.tit_1`. The pack splits on those ids. Acts published before
the ELI markup and never consolidated have no `xhtml` manifestation: `get_law` gives their
metadata with empty `contents`, and `get_article` answers `not_found` with a pointer to the
source page.

**Every act in force with a Dutch title** (the titles index):

```sparql
?w cdm:resource_legal_in-force "true"^^xsd:boolean ; cdm:resource_legal_id_sector "3"^^xsd:string ;
   cdm:resource_legal_id_celex ?celex ; cdm:work_date_document ?date .
?e cdm:expression_belongs_to_work ?w ; cdm:expression_uses_language <…/language/NLD> ;
   cdm:expression_title ?title .
→ 47,444 acts: decisions 17,660, regulations 16,410, Commission and other acts 12,069,
  directives 1,305
```

Virtuoso answers HTTP 500 for an `OFFSET` past 10,000 rows, so the index pages on the key
(`FILTER(STR(?celex) >= "<last>")`, 2,000 rows a page, about 3 s each). EUR-Lex offers word
search only through its SOAP service, which needs an account, and a SPARQL search in titles takes
17 s: hence the pack's own index. It holds Dutch titles only.

**National transposition measures.** One query per member state:

```sparql
?m cdm:measure_national_implementing_implemented_by_country <…/country/NLD> ;
   cdm:work_title ?title ; cdm:resource_legal_id_celex ?measure .
{ ?m cdm:measure_national_implementing_implements_resource_legal ?d }
UNION { ?m cdm:measure_national_implementing_implements_directive ?d }
OPTIONAL: …name_official_journal, …number_official_journal, …date_official_journal, …type_act
→ 7,459 Dutch measures
```

Journals named: Staatsblad 3,912, Administrative measures 1,743, Staatscourant 1,435, none 368. An
unknown date reads 1001-01-01.

## The Dutch side: `countries/nl/eu.py`

The measures carry no BWB id and no URL. The publication joins them:

1. **The publication a measure names.** The journal and number (`2004/201`, `2004, 201`,
   `Stb. 2004, nr. 201`, `97` with the journal date's year), a citation in the title
   (`Staatsblad nummer 503 van 07/10/1993`, `(Stb. 2023, 29)`), or, without a journal, the kind
   of act (`Wet` → Staatsblad, `Ministeriele regeling` → Staatscourant; a `Besluit` can be
   either and stays unresolved). This gives `stb-2023-29`.
2. **The laws in force it made or amended.**

   ```text
   https://zoekservice.overheid.nl/sru/Search?x-connection=BWB&operation=searchRetrieve&version=1.2
     &query=overheidbwb.bekendmaking==stb-2023-29 and overheidbwb.geldigheidsdatum==2026-12-10
   → 9 laws, among them BWBR0037852 Wet bescherming klokkenluiders
   ```

3. **The laws the measure names.** When the measure's title names one of those laws
   ("Wetboek van Strafrecht, artikel 262"), only those are kept; otherwise all of them.

Reader link: `https://zoek.officielebekendmakingen.nl/<publication>.html`, which answers 200 for
the Staatsblad of every year tried (1983 to 2023). Staatscourant numbers before 2010 count issues,
not publications, so those get no link.

**Count over all 7,459 Dutch measures (2026-12-10):** 5,154 name a publication (3,384
publications); 2,715 measures resolve to at least one BWB id (1,818 laws in all); 2,439 name a
publication that leads to no law in force today; 2,305 name no publication (mostly
administrative measures, and a `Besluit` without a journal). A full refresh takes about three
minutes. When more than 2 % of the BWB lookups fail, a refresh keeps the old index and
reports `source_unavailable`; a first build writes what it has.

A measure whose publication leads to no law in force (repealed since, or a publication BWB does
not index) is kept with `law_id` null and its publication link.

## European Parliament

The Open Data Portal API v2, `https://data.europarl.europa.eu/api/v2`, every request a GET with
`format=application/ld+json`, no account. Labels come in all 24 languages; the pack uses the
Dutch one, else the English.

| Need | Request | What came back (2026-12-10) |
| --- | --- | --- |
| Sittings of a year | `/meetings?year=2026` | 54 sittings, ids `MTG-PL-2026-01-20` |
| Vote items of a sitting | `/meetings/MTG-PL-2026-01-20/vote-results` | 56 items, a title per language, the report (`eli/dl/doc/A-10-2025-0272`), the decisions in `consists_of`; 0.8 MB |
| Decisions of a sitting | `/meetings/MTG-PL-2026-01-20/decisions` | 181 decisions: roll call 67, show of hands 97, electronic 17; a roll call with `number_of_votes_favor/against/abstention` and the person ids in `had_voter_favor/against/abstention`; 1.3 MB |
| Members, in batches | `/meps/101039,257028,…` | each member's memberships with dates, among them `EU_POLITICAL_GROUP` and `NATIONAL_POLITICAL_GROUP` |
| Groups and parties, in batches | `/corporate-bodies/7018,6852,…` | `label` (`PPE`, the national party's abbreviation or Danish ballot letter) and `prefLabel` per language |
| Members today | `/meps/show-current` | 696 members, each with `api:political-group` |

**Votes.** `search_votes` reads the vote items of every sitting in the range (default the last
three months), ranks them by the query words found in their Dutch and English titles, then
newest first, and gives each item's roll calls: the deciding vote first (`Voorlopig akkoord`,
`Voorstel van de Commissie`, `Ontwerpresolutie (gehele tekst)`), then the amendments. Only roll
calls name each member; a show of hands has an outcome only, and `search_decisions` gives it
with `vote_id` null. The API has no word search and no count, so a search answers `total` null
when more results follow. It reads the sittings newest first for at most 12 s and stops after
20 s with what it has, as a tool call has 30 s and an uncached sitting takes about a second;
such a search answers `total` null and a `note` to narrow `date_from` and `date_to`. `party` takes a group
(`Renew`) or a national party (`PVV`, `Partij voor de Vrijheid`); a search with `party` looks up
the members of each vote it checks.

**Members.** `get_vote` gives every member who voted, with the group and national party whose
membership covers the day of the vote, from the member batches. `PPE` is given as `EPP`, the
name the Parliament's own pages use. A few members have no group in the source on some days
(nine of today's members, among them group chairs); they show as `fractie onbekend`.
`had_voter_intended_*`, the corrections members file after a vote, do not change the official
result and are left out. `not_participating` is 0: the API lists the members who voted only.
Members and bodies are kept for a day in the server's memory.

**Groups.** `list_parties` gives the nine groups of the current term, with their seats today
from `/meps/show-current`; for another day the seats are null, and before the term (2024-07-16)
it gives no groups.

**Freshness.** The roll calls of a sitting appeared 14 days after it, the one time this was
seen.

**Rate limit.** The API answers 429 with `retry-after: 60` after a burst of requests (about a
hundred in a minute, during a fixture recording) and kept doing so for several minutes.
`get_vote` makes about twelve requests, a search one or two per sitting; the server's cache
(an hour for this host) keeps a repeated question to none. A busy hour, with many different
votes asked, can still reach the limit; a call then answers `source_unavailable`.

Documents, debates and speeches are not served yet: `search_documents`, `search_debates` and
`search_speeches` return no results with the portal as the searched source, `get_document` and
`get_report` answer `not_found`, and `count_votes` counts 0 votes, as the pack has no votes index.
`parliament.skip_tools` in `country.yaml` lists these six tools, so the server does not serve them
and the agent does not offer them to the model; take a tool off that list once its data is there.

## Reader links

`eur-lex.europa.eu` answers a script with a CloudFront challenge (HTTP 202, empty body) and
`www.europarl.europa.eu` with 403, so the contract tests check their links against the patterns
in `country.yaml`. The forms
`legal-content/<NL|EN>/TXT/?uri=CELEX:<id>#art_<n>` and `legal-content/NL/NIM/?uri=CELEX:<id>`
are the ones EUR-Lex uses in its own pages, and both open the right page in a browser. The
roll-call minutes `doceo/document/PV-10-<date>-RCV_NL.html`, the vote minutes `…-VOT_NL.html`
and the member list `meps/nl/full-list/all` are the forms the Parliament's pages link to.
