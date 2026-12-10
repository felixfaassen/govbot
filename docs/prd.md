# Govbot: product requirements and milestones

Govbot is an open-source chat service at gov-bot.org that answers questions about laws and
parliamentary decision-making. Every answer shows its source and a link, so anyone can check it.
The service starts in the Netherlands and is built so the community can add countries.

## Goal and audience

The goal is maximum democratic transparency: anyone can find out, in plain language, what the law
says, what parliament decides and how parties vote.

| Audience | What they do with Govbot |
| --- | --- |
| Citizens | Ask a question about a law or decision and read the answer at its source |
| Journalists | Find voting behaviour, debates and decisions quickly and cite them with a source link |
| Public organisations and watchdogs | Follow and scrutinise policy and decision-making |
| Developers | Connect the MCP servers to their own AI product |

## Principles

1. **A source with every answer.** Every claim in an answer refers to an official document, with
   title, publisher, date and a link a person can open.
2. **Answers come from the sources.** The language model writes the sentences; the facts come from
   the MCP servers. When Govbot finds nothing, it says so.
3. **Open source and reusable.** Everything is released under the EUPL-1.2. The MCP servers run
   separately from the website and work in any MCP client.
4. **A country is configuration plus an adapter.** The core holds no Dutch specifics; those live in
   the `nl` country pack.
5. **Politically neutral.** Govbot describes and cites; it gives no voting advice and no opinion.
6. **Private by default.** No account needed, no conversations stored without consent.
7. **Accessible to everyone.** The website meets WCAG 2.2 level AA (the standard behind EN 301 549
   and the Dutch accessibility decree): fully operable by keyboard and screen reader, sufficient
   contrast, and every chart with a text alternative and a table of its figures.
8. **English in the repository.** Code, documentation, issues and the contributing guide are in
   English, so anyone can contribute from day one. The website itself is bilingual.

## Architecture

```mermaid
flowchart LR
  U[Visitor] --> W[Website gov-bot.org<br/>chat + facts]
  W --> A[Agent<br/>language model, provider configurable]
  A --> L[MCP server laws]
  A --> P[MCP server parliament]
  X[Other AI products] --> L
  X --> P
  L --> LN[Country pack nl<br/>laws adapter]
  P --> PN[Country pack nl<br/>parliament adapter]
  LN --> BWB[(Basiswettenbestand<br/>SRU + XML repository)]
  PN --> TK[(House of Representatives<br/>OData + SyncFeed)]
  F[Facts agent<br/>periodic] --> P
  F --> L
  F --> W
```

### Two MCP servers with a fixed contract

Each server offers the same tools in every country. A country pack supplies the adapter that fills
the tools from that country's sources.

| Server | Tools (first version) |
| --- | --- |
| `laws` | `search_laws`, `get_law`, `get_article` |
| `parliament` | `search_documents`, `get_document`, `search_debates`, `get_report`, `search_decisions`, `search_votes`, `get_vote`, `list_parties` |
| `parliament` (later milestone) | `votes_by_party`, `laws_by_policy_area`, `make_chart`. Status: votes per party is built as `count_votes`; the charts are drawn by the website; `laws_by_policy_area` is not built |

### Sources in every tool result

Every result carries a list `sources`. The website shows them as footnotes under the answer.

```json
{
  "title": "Vote on motion 36 200, no. 45",
  "publisher": "Tweede Kamer der Staten-Generaal",
  "url": "https://…",
  "identifier": "Stemming(<guid>)",
  "date": "2026-11-24",
  "retrieved_at": "2026-12-09T10:15:00Z",
  "licence": "CC0 1.0"
}
```

### Country pack

A country pack is a folder with a configuration file and two adapters.

```yaml
# countries/nl/country.yaml
code: nl
name: Nederland
languages: [nl, en]
laws:
  adapter: countries.nl.laws
  source: https://zoekservice.overheid.nl/sru/Search
parliament:
  adapter: countries.nl.parliament
  chambers: [tweede-kamer]
  source: https://gegevensmagazijn.tweedekamer.nl/OData/v4/2.0
```

A set of contract tests checks every country pack: each tool returns the agreed format and each
result has a working source link. A new country is ready when those tests pass.

### Technology

- MCP servers and agent in Python, with the official MCP SDK.
- The language-model provider is a setting; the choice follows later.
- The website is a light web app with a chat window and a facts page.
- Charts: the tool returns the figures and a chart description; the website draws them.

## Dutch sources

| Source | What it provides | Status |
| --- | --- | --- |
| House of Representatives OData v4 (`gegevensmagazijn.tweedekamer.nl/OData/v4/2.0`) | Zaak, Document, Besluit, Stemming, Fractie, Persoon, Activiteit, Vergadering, Verslag, Kamerstukdossier, Toezegging | Verified: free, no registration, CC0 1.0, at most 250 results per request |
| House votes | Vote per party and per member (for, against, did not take part), since 1 September 2008 | Verified |
| House debate reports (`Verslag`) | Plenary and committee reports as XML, since 25 June 2013 | Verified |
| House SyncFeed (`gegevensmagazijn.tweedekamer.nl/SyncFeed/2.0`) | Change feed; feeds the facts agent | Verified |
| Laws, Basiswettenbestand: SRU (`zoekservice.overheid.nl/sru/Search`, `x-connection=BWB`) | Metadata per law: id, title, type, validity period, link to the XML | Verified: CC0 1.0, updated daily. Full-text search over law text is still to verify |
| Laws, XML repository (`repository.officiele-overheidspublicaties.nl/bwb/<id>/`) | Full text per version by date; articles with an id and a juriconnect reference | Verified. `wetten.overheid.nl` itself blocks automated requests with a bot check |
| LiDO (`linkeddata.overheid.nl`) | Links between laws, parliamentary papers and rulings | Partly open: `get-id` is public, `get-links` needs an account |
| Officiële bekendmakingen SRU (`repository.overheid.nl/sru`) | Parliamentary papers and debate transcripts of both chambers, with a stable link `zoek.officielebekendmakingen.nl/<id>.html` | Verified |
| Senate | Papers and transcripts through the officiële bekendmakingen SRU | Verified; `eerstekamer.nl` has no open-data API, and Senate votes appear as text in transcripts |
| Public link to a law article or a House vote | A link on `wetten.overheid.nl` or `tweedekamer.nl` a reader can open | To verify; see [sources-nl.md](sources-nl.md) |

Laws need an own full-text index: the BWB SRU searches titles and metadata only. Details in
[sources-nl.md](sources-nl.md).

## MVP scope

In the MVP:

- The website gov-bot.org, in Dutch and English, usable straight away without an account.
- A chat that answers questions about laws and about documents, debates, decisions and votes of the
  House of Representatives, with sources under every answer.
- Facts on the home page: an agent follows the change feed and writes short items about new laws
  and notable votes, each with its source.
- The two MCP servers, documented and installable on their own.

After the MVP:

- Parties and charts: voting behaviour per party, adopted laws per policy area.
- The Senate.
- Guide and template for adding a country.

## Website design

Style and tone follow publicspaces.net and waag.org.

**Tone.** Direct and informal. Short sentences. Public values named: open, fair, verifiable.
Examples in Dutch:

- Heading: "Wat besluit de politiek? Vraag het na."
- Subheading: "Govbot zoekt het voor je op in de wet en in de Kamer. Met de bron erbij."
- Buttons: "Stel je vraag", "Bekijk de bron", "Bouw mee", "Voeg je land toe".

**Form.** A calm page with generous whitespace, large headings, cards with a label and a short
headline, illustrations over stock photos, and a visible language switch. Colours and typefaces of
the two reference sites are taken from screenshots in the design milestone.

**Pages.** Home, Chat, Facts, Sources (where the data comes from), For developers (MCP servers),
About (manifesto and open source).

**Home page sketch.**

```text
┌──────────────────────────────────────────────────────────────┐
│ govbot        Weetjes  Bronnen  Ontwikkelaars  Over   nl/en  │
├──────────────────────────────────────────────────────────────┤
│                                                              │
│   Wat besluit de politiek?                                   │
│   Vraag het na.                                              │
│                                                              │
│   ┌────────────────────────────────────────────┐ ┌────────┐  │
│   │ Stel je vraag over een wet of een besluit… │ │ Vraag  │  │
│   └────────────────────────────────────────────┘ └────────┘  │
│   Probeer: "Hoe stemden de partijen over …?"                 │
│            "Wat zegt de wet over …?"                         │
├──────────────────────────────────────────────────────────────┤
│  Net gevonden                                                │
│  ┌──────────────┐ ┌──────────────┐ ┌──────────────┐          │
│  │ nieuwe wet   │ │ stemming     │ │ debat        │          │
│  │ Korte kop    │ │ Korte kop    │ │ Korte kop    │          │
│  │ Bekijk bron →│ │ Bekijk bron →│ │ Bekijk bron →│          │
│  └──────────────┘ └──────────────┘ └──────────────┘          │
├──────────────────────────────────────────────────────────────┤
│  Zo werkt het: 1 je vraagt  2 Govbot zoekt in de bronnen     │
│                3 je leest het antwoord met de bron erbij     │
├──────────────────────────────────────────────────────────────┤
│  Open source. Bouw mee of voeg je land toe.      [Bouw mee]  │
├──────────────────────────────────────────────────────────────┤
│  Bronnen · Privacy · Code · Contact                          │
└──────────────────────────────────────────────────────────────┘
```

## Milestones

Each milestone is a GitHub milestone with its own issues.

| # | Milestone | Result | Done when | Status |
| --- | --- | --- | --- | --- |
| 1 | Design | Architecture document with the tool contract and source format; source research for laws, the Senate and public links; visual design of home, chat and facts | The architecture document and screen designs are approved | Built |
| 2 | Foundation | Public repository with licence, contributing guide, CI and the empty structure for the core and the `nl` country pack | CI is green on a placeholder contract test | Built |
| 3 | Laws MCP server (nl) | Search and fetch laws and articles, with a source link to the article | Contract tests pass; ten example questions return the right article with a working link | Built, with the `eu` laws server |
| 4 | Parliament MCP server (nl) | Documents, debates, decisions and votes of the House, with a source link | Contract tests pass; ten example questions return the right vote or document | Built, with the `eu` parliament server for European Parliament votes |
| 5 | Website with chat | The website with chat, source footnotes and the chosen model provider, in Dutch and English | A visitor asks a question and opens the source from the answer; a fixed question set scores on correctness and source citation; the accessibility check (automated in CI plus a manual round with keyboard and screen reader) passes at WCAG 2.2 AA | Built; the question set runs by hand, the automated accessibility check in CI |
| 6 | Facts feed | Agent that follows the change feed and publishes facts | New facts appear daily, each with its source | Built; the facts agent finds new votes with `search_votes` and new laws in the laws index reports, not in the change feed |
| | **MVP launch** | | | |
| 7 | Parties and charts | Tools and screens for voting behaviour per party and laws per policy area | A question like "how did parties vote on climate in 2026" returns a chart with sources | Partly built: `count_votes` and the vote and count charts; laws per policy area not built |
| 8 | Add a country and the Senate | Guide, adapter template and contract tests for new countries; the Senate in the `nl` pack | An outsider adds a trial country by following the guide | Built: template, guide, contract tests and the Senate; no outside pack yet |

Milestones 3 and 4 run in parallel.

## Risks and measures

| Risk | Measure |
| --- | --- |
| The language model invents a fact | Answers only from tool results; an answer without a source is refused; fixed question set in CI |
| Cost of a free public service | Per-visitor limit, cache for frequent questions, provider choice with cost as a criterion |
| A source changes or blocks access | One adapter per source, with contract tests that run daily against the live source |
| Doubts about neutrality | Fixed instruction to describe and cite; open code and open prompts |
| Vote counts added up wrongly | Counting happens in the tool with plain code, and every figure links to the underlying votes |
