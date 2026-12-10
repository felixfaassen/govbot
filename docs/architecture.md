# Govbot architecture

How Govbot is built: the two MCP servers and their tool contract, the source format, error
behaviour, country packs, the full-text index for laws, and the flows that use the servers. The
laws server and the parliament server can be built from this document alone. Product goals are in
[prd.md](prd.md); how the `nl` pack reaches each Dutch source is in [sources-nl.md](sources-nl.md).

## Components

```mermaid
flowchart LR
  V[Visitor] --> W[Website]
  W --> A[Agent]
  A -->|MCP| L[laws server]
  A -->|MCP| P[parliament server]
  X[Other MCP client] -->|MCP| L
  X -->|MCP| P
  F[Facts agent] -->|MCP| L
  F -->|MCP| P
  F --> FS[(facts.sqlite)]
  W --> FS
  L --> LA[laws adapter<br/>country pack]
  P --> PA[parliament adapter<br/>country pack]
  LA --> IDX[(laws index<br/>SQLite FTS5)]
  R[Index refresher<br/>daily] --> IDX
  PA --> VIDX[(votes index<br/>SQLite)]
  RV[Votes refresher<br/>hourly] --> VIDX
  LA --> SRC1[(Law sources)]
  PA --> SRC2[(Parliament sources)]
```

| Component | Process | What it does |
| --- | --- | --- |
| `laws` server | `govbot-laws` | MCP server with the laws tools; reads the laws index and fetches law text |
| `parliament` server | `govbot-parliament` | MCP server with the parliament tools |
| Index refresher | `govbot-laws-index` | Builds and refreshes the laws full-text index |
| Votes refresher | `govbot-parliament-index` | Builds and refreshes the votes index that `count_votes` counts over |
| Agent | library inside the website | Answers a question with a language model and the two servers |
| Website | `govbot-web` | Chat, facts page and static pages |
| Facts agent | `govbot-facts` | Periodically turns new decisions and laws into short facts |

Everything is Python 3.12. The servers use the official MCP Python SDK (`mcp`, FastMCP) and `httpx`
for outbound requests. The core holds no country specifics; every country-specific line lives in a
country pack.

### Repository layout

```text
src/govbot/
  core/            config, sources, errors, HTTP client, logging
  servers/         laws.py, parliament.py: tool registration, calls the adapter
  agent/           agent loop, language-model client, prompts loader
  facts/           facts agent
  web/             website
schemas/           normative JSON Schemas, one file per tool: <server>.<tool>.input.json and .output.json
prompts/           system prompts of the agent and the facts agent, in the open
AGENTS.md          points a coding agent to CONTRIBUTING.md and countries/AGENTS.md
CLAUDE.md          one line, @AGENTS.md
countries/
  AGENTS.md        instructions for a coding agent that adds or changes a pack
  CLAUDE.md        one line, @AGENTS.md, so Claude Code reads the same instructions
  _template/       a pack to copy, with every file and a TODO where country code goes
  nl/              the Dutch country pack (layout under "Country pack")
tests/
  contract/        contract tests, run against every country pack
```

## Server conventions

Both servers follow these rules for every tool.

- **Transports.** Each server runs over stdio (`govbot-laws --country nl`) or over streamable HTTP
  in stateless mode (`govbot-laws --country nl --http --port 8001`), bound to `--host` (default
  `127.0.0.1`; a container binds `0.0.0.0`). The website passes the paths `/mcp/laws` and
  `/mcp/parliament` through to these HTTP servers, without an account and with a rate limit sized
  for individual use (see "Public endpoints and self-hosting").
- **One country per process.** `--country` picks the country pack. A server process serves one
  country.
- **Structured output.** Every tool declares an `inputSchema` and an `outputSchema`. A successful
  result carries `structuredContent` that matches the output schema, and one text content block
  with the same JSON, as the SDK produces by default.
- **Normative schemas.** The files in `schemas/` are the contract. They hold the schemas in this
  document with the shared definitions (`$defs`) inlined, so each file stands alone. The contract
  tests compare each tool's advertised schemas with these files.
- **Server instructions.** Both servers set the MCP `instructions` field to: "Every fact you state
  from these tools must cite the url of a source in the result's `sources`. When a result has
  `isError` set, tell the user the information could not be retrieved and do not guess."
- **Identifiers.** Ids such as `law_id`, `document_id` and `vote_id` are strings chosen by the
  country pack and opaque to the client. A client passes back exactly what a search returned.
- **Field names and enums in English, content in the source language.** Titles and text stay as the
  source publishes them.
- **Dates** are ISO 8601: `YYYY-MM-DD` for dates, UTC `YYYY-MM-DDTHH:MM:SSZ` for timestamps.
  "Today" means today in the country's time zone from `country.yaml`.
- **Paging.** Search tools take `limit` (1 to 50, default 10) and `offset` (default 0), and return
  `total` (the number of hits, or `null` when the source does not say) and `next_offset` (`null` on
  the last page).
- **Outbound requests.** Per source host: one request at a time, plus one file download (a
  file waits only for other files, so a slow download holds up no API call), a 10 s timeout per request, one
  retry after 1 s on a connection error, a timeout, 429 or a 5xx, and an in-process cache with the
  TTL from `country.yaml` and at most 500 entries per process (a `cachetools.TTLCache` with
  `maxsize=500`, least recently used out first). The index builder bypasses the cache. A tool call
  as a whole times out after 30 s.

## Sources

Every successful tool result has a top-level array `sources` with at least one entry. Every item in
a result list, and the main object of a `get_` result, has a field `source`: the 0-based index of
its entry in `sources`. The website shows the sources as footnotes under the answer.

```json
{
  "$id": "source",
  "type": "object",
  "additionalProperties": false,
  "required": ["title", "publisher", "url", "identifier", "date", "retrieved_at", "licence"],
  "properties": {
    "title":        { "type": "string", "minLength": 1, "description": "Title a reader recognises, in the source language" },
    "publisher":    { "type": "string", "minLength": 1, "description": "Organisation that publishes the source" },
    "url":          { "type": "string", "format": "uri", "pattern": "^https://", "description": "Page a person can open in a browser" },
    "identifier":   { "type": "string", "minLength": 1, "description": "Stable id at the publisher, such as a juriconnect reference or an OData entity key" },
    "date":         { "type": "string", "format": "date", "description": "Date of the document or the version" },
    "retrieved_at": { "type": "string", "format": "date-time", "description": "When the server fetched the data, UTC" },
    "licence":      { "type": "string", "minLength": 1, "description": "Licence of the data, such as CC0 1.0" }
  }
}
```

Rules:

1. A result without a source is never sent. If an adapter returns one, the core turns it into an
   `internal` error.
2. A search with no hits still succeeds and carries a source: the collection that was searched,
   with `date` set to the date of its data (for laws, the last index refresh). "Nothing found" is
   then verifiable too.
3. The `url` is for people. When the reader page of an item is unknown, the `url` points to the
   item's open-data record at the publisher, which a browser also opens.
4. The same source appears once in `sources`; items that share it point to the same index.

In the shared definitions below, `#/$defs/source` is the schema above and:

```json
{
  "$defs": {
    "sources": { "type": "array", "minItems": 1, "items": { "$ref": "#/$defs/source" } },
    "source_ref": { "type": "integer", "minimum": 0, "description": "Index into sources" },
    "date": { "type": "string", "format": "date" },
    "limit": { "type": "integer", "minimum": 1, "maximum": 50, "default": 10 },
    "offset": { "type": "integer", "minimum": 0, "default": 0 },
    "total": { "type": ["integer", "null"], "minimum": 0 },
    "next_offset": { "type": ["integer", "null"], "minimum": 0 },
    "query": { "type": "string", "minLength": 2, "maxLength": 200 },
    "language": { "type": "string", "pattern": "^[a-z]{2}$", "description": "Language of the text, one of the pack's languages; default its first" }
  }
}
```

## Errors

A failure reaches the model as an instruction it can follow, and reaches the operator as a log line
with the detail.

**Result.** The tool returns a `CallToolResult` with `isError: true`, one text content block with
the instruction, and `structuredContent` with the error object:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["error"],
  "properties": {
    "error": {
      "type": "object",
      "additionalProperties": false,
      "required": ["code", "message", "retryable", "request_id"],
      "properties": {
        "code":       { "enum": ["invalid_input", "not_found", "source_unavailable", "source_error", "internal"] },
        "message":    { "type": "string", "description": "One plain sentence, without stack traces or upstream bodies" },
        "retryable":  { "type": "boolean" },
        "request_id": { "type": "string", "description": "Also in the log line, so an operator finds the detail" }
      }
    }
  }
}
```

The output schemas below describe successful results only; an error result carries this object
instead. The contract tests check that a client built on the official SDK accepts the error result
as it is.

| Code | When | Retryable | Instruction text (the text content block) |
| --- | --- | --- | --- |
| `invalid_input` | Arguments fail the input schema or a pack rule, such as an unknown chamber | no | `Error in <tool>: <message> Correct the arguments and call the tool again.` |
| `not_found` | The id does not exist at the source | no | `Error in <tool>: <message> Tell the user this item was not found. Do not guess its content.` |
| `source_unavailable` | Timeout, connection error, 429 or 5xx after the retry | yes | `Error in <tool>: the source could not be reached. Tell the user this information cannot be retrieved right now. Do not answer from memory and do not guess. Reference: <request_id>.` |
| `source_error` | The source answered with something the adapter cannot read | no | `Error in <tool>: the source returned data that could not be read. Tell the user this information cannot be retrieved right now. Do not answer from memory and do not guess. Reference: <request_id>.` |
| `internal` | Any other exception, or a result without a source | no | Same as `source_error`, with "an internal error occurred". |

**Log.** Each failed call writes one JSON log line to stdout with `request_id`, `tool`, `code`,
the upstream URL and status, the exception type and message, and the duration. Tool arguments are
logged only at debug level, because they derive from visitors' questions.

**Adapters** raise `InvalidInput`, `NotFound`, `SourceUnavailable` or `SourceError` from
`govbot.core.errors`; the server layer turns these into the result above. Adapters never build
error results themselves.

**Clients** treat each of these as a failed call: a protocol-level error, a timeout, a result with
`isError: true` (even though the protocol call itself succeeded), a success result that does not
match the output schema, and a success result without `sources`. A failed call never feeds a
fact into an answer.

## Tool contract: `laws`

The laws server answers from the versions in force today through the full-text index, and from
any earlier or later version when a `date` is given, fetched from the publisher.

`get_law` and `get_article` take an optional `language`, for a pack whose sources are authentic
in more than one language: one of the pack's `languages`, default the first. Another code gives
`invalid_input`. A pack whose sources have one language ignores it.

`law_id` is the publisher's id of the law, `type` its kind: the national kinds `act`, `decree`,
`ministerial_regulation` and `treaty`, and the EU kinds `regulation`, `directive` and `decision`.

### `search_laws`

Full-text search over the laws in force today. A hit is an article, or the law itself when the
query matches only its title.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["query"],
  "properties": {
    "query":  { "$ref": "#/$defs/query", "description": "Words to find. Words are combined with AND; a phrase goes in double quotes." },
    "type":   { "enum": ["act", "decree", "ministerial_regulation", "regulation", "directive", "decision", "treaty", "other"], "description": "Only laws of this type" },
    "limit":  { "$ref": "#/$defs/limit" },
    "offset": { "$ref": "#/$defs/offset" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["results", "total", "next_offset", "sources"],
  "properties": {
    "results": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["law_id", "law_title", "type", "article", "heading", "snippet", "version_date", "source"],
        "properties": {
          "law_id":       { "type": "string" },
          "law_title":    { "type": "string" },
          "type":         { "enum": ["act", "decree", "ministerial_regulation", "regulation", "directive", "decision", "treaty", "other"] },
          "article":      { "type": ["string", "null"], "description": "Article label such as \"7:2\"; null for a hit on the law title" },
          "heading":      { "type": ["string", "null"] },
          "snippet":      { "type": "string", "maxLength": 300, "description": "Text around the match" },
          "version_date": { "$ref": "#/$defs/date", "description": "Date the consolidated text in force took effect: the latest change to the law, never the date it was adopted" },
          "source":       { "$ref": "#/$defs/source_ref" }
        }
      }
    },
    "total":       { "$ref": "#/$defs/total" },
    "next_offset": { "$ref": "#/$defs/next_offset" },
    "sources":     { "$ref": "#/$defs/sources" }
  }
}
```

Errors: `invalid_input` for a query that is empty after removing search operators; `internal` when
the index is missing.

### `get_law`

A law's metadata and table of contents, for the version in force on `date`.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["law_id"],
  "properties": {
    "law_id":   { "type": "string", "minLength": 1 },
    "date":     { "$ref": "#/$defs/date", "description": "Version in force on this date; default today" },
    "language": { "$ref": "#/$defs/language" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["law_id", "title", "short_title", "type", "version_date", "valid_until", "contents", "source", "sources"],
  "properties": {
    "law_id":       { "type": "string" },
    "title":        { "type": "string" },
    "short_title":  { "type": ["string", "null"] },
    "type":         { "enum": ["act", "decree", "ministerial_regulation", "regulation", "directive", "decision", "treaty", "other"] },
    "version_date": { "$ref": "#/$defs/date" },
    "valid_until":  { "type": ["string", "null"], "format": "date", "description": "null while no end date is known" },
    "contents": {
      "type": "array",
      "maxItems": 2000,
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["kind", "label", "heading", "depth"],
        "properties": {
          "kind":    { "enum": ["part", "chapter", "section", "paragraph", "article", "annex"] },
          "label":   { "type": "string", "description": "Label to pass to get_article for kind article" },
          "heading": { "type": ["string", "null"] },
          "depth":   { "type": "integer", "minimum": 0 }
        }
      }
    },
    "source":  { "$ref": "#/$defs/source_ref" },
    "sources": { "$ref": "#/$defs/sources" }
  }
}
```

Errors: `not_found` for an unknown `law_id` or when no version is in force on `date`.

### `get_article`

The text of one article, for the version in force on `date`.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["law_id", "article"],
  "properties": {
    "law_id":   { "type": "string", "minLength": 1 },
    "article":  { "type": "string", "minLength": 1, "description": "Article label as get_law or search_laws gives it, such as \"7:2\" or \"1\"" },
    "date":     { "$ref": "#/$defs/date", "description": "Version in force on this date; default today" },
    "language": { "$ref": "#/$defs/language" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["law_id", "law_title", "article", "heading", "path", "text", "version_date", "source", "sources"],
  "properties": {
    "law_id":       { "type": "string" },
    "law_title":    { "type": "string" },
    "article":      { "type": "string" },
    "heading":      { "type": ["string", "null"] },
    "path":         { "type": "array", "items": { "type": "string" }, "description": "Labels of the enclosing parts, outermost first, such as [\"Boek 7\", \"Titel 1\"]" },
    "text":         { "type": "string", "description": "Plain text; members (leden) on their own lines, numbered as in the source" },
    "version_date": { "$ref": "#/$defs/date" },
    "source":       { "$ref": "#/$defs/source_ref" },
    "sources":      { "$ref": "#/$defs/sources" }
  }
}
```

Errors: `not_found` for an unknown law, an unknown article label, or no version in force on `date`.

### `search_transpositions`

Served only by a pack that lists it under `laws.extra_tools`, such as `eu`. The national measures
that implement an EU act in a member state, or the EU acts a member state's law implements.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["country"],
  "anyOf": [{ "required": ["act"] }, { "required": ["law_id"] }],
  "properties": {
    "country": { "type": "string", "pattern": "^[a-z]{2}$", "description": "Member state pack code, such as nl" },
    "act":     { "type": "string", "minLength": 1, "description": "Id of the EU act as get_law gives it, such as 32019L1937" },
    "law_id":  { "type": "string", "minLength": 1, "description": "Law id as the member state's laws server gives it, such as BWBR0037852" },
    "limit":   { "$ref": "#/$defs/limit" },
    "offset":  { "$ref": "#/$defs/offset" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["results", "total", "next_offset", "sources"],
  "properties": {
    "results": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["act", "measure_id", "title", "publication", "date", "law_id", "law_title", "source", "publication_source"],
        "properties": {
          "act":                { "type": "object", "required": ["law_id", "title"], "description": "The EU act the measure implements" },
          "measure_id":         { "type": "string", "description": "Id of the notified national measure" },
          "title":              { "type": "string", "description": "Title of the measure as notified" },
          "publication":        { "type": ["string", "null"], "description": "Id of the national publication, such as stb-2023-29" },
          "date":               { "oneOf": [{ "$ref": "#/$defs/date" }, { "type": "null" }] },
          "law_id":             { "type": ["string", "null"], "description": "Law in force that the measure made or amended; null when unresolved" },
          "law_title":          { "type": ["string", "null"] },
          "source":             { "$ref": "#/$defs/source_ref" },
          "publication_source": { "oneOf": [{ "$ref": "#/$defs/source_ref" }, { "type": "null" }], "description": "The national publication" }
        }
      }
    },
    "total":       { "$ref": "#/$defs/total" },
    "next_offset": { "$ref": "#/$defs/next_offset" },
    "sources":     { "$ref": "#/$defs/sources" }
  }
}
```

An act or a law with no measures gives an empty `results` with the act's EUR-Lex transposition
page, or the EUR-Lex collection, as source. Errors: `invalid_input` for a `country` the index holds
no measures for.

## Tool contract: `parliament`

Every parliament tool that searches takes an optional `chamber`: one of the chamber codes in
`country.yaml`, default the first one listed. An unknown code gives `invalid_input`.

Shared definitions for this server:

```json
{
  "$defs": {
    "chamber": { "type": "string", "minLength": 1, "description": "Chamber code from the country pack" },
    "document_type": { "enum": ["bill", "amendment", "motion", "letter", "written_questions", "answers", "report", "other"] },
    "outcome": { "enum": ["adopted", "rejected", "withdrawn", "postponed", "other"] },
    "position": { "enum": ["for", "against", "abstain", "not_participating"], "description": "abstain only where the chamber records abstentions" },
    "case": {
      "type": "object",
      "additionalProperties": false,
      "required": ["case_id", "number", "title", "type"],
      "properties": {
        "case_id": { "type": "string" },
        "number":  { "type": ["string", "null"], "description": "Number used by the chamber, such as 2026Z26415; in the Senate the dossier, with the letter for a motion, such as 36938 or 36917-H" },
        "title":   { "type": "string" },
        "type":    { "$ref": "#/$defs/document_type" }
      }
    },
    "debate": {
      "type": ["object", "null"],
      "additionalProperties": false,
      "required": ["debate_id", "report_id", "title", "date"],
      "description": "The debate in which the motion or amendment was submitted",
      "properties": {
        "debate_id": { "type": "string" },
        "report_id": { "type": ["string", "null"], "description": "Pass to get_report or search_speeches" },
        "title":     { "type": "string" },
        "date":      { "$ref": "#/$defs/date" }
      }
    }
  }
}
```

### `search_documents`

Search parliamentary documents by words in their title and subject.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "properties": {
    "query":     { "$ref": "#/$defs/query" },
    "type":      { "$ref": "#/$defs/document_type" },
    "dossier":   { "type": "string", "description": "Dossier number, such as \"36200\"" },
    "date_from": { "$ref": "#/$defs/date" },
    "date_to":   { "$ref": "#/$defs/date" },
    "chamber":   { "$ref": "#/$defs/chamber" },
    "limit":     { "$ref": "#/$defs/limit" },
    "offset":    { "$ref": "#/$defs/offset" }
  },
  "anyOf": [{ "required": ["query"] }, { "required": ["dossier"] }]
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["results", "total", "next_offset", "sources"],
  "properties": {
    "results": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["document_id", "title", "type", "date", "dossier", "number", "source"],
        "properties": {
          "document_id": { "type": "string" },
          "title":       { "type": "string" },
          "type":        { "$ref": "#/$defs/document_type" },
          "date":        { "$ref": "#/$defs/date" },
          "dossier":     { "type": ["string", "null"] },
          "number":      { "type": ["string", "null"], "description": "Number within the dossier" },
          "text_status": { "enum": ["ok", "not_read", "reading_off", "no_file", "too_large", "unsupported_format"] },
          "format":      { "enum": ["xml", "pdf", "docx", null] },
          "size":        { "type": ["integer", "null"], "minimum": 0 },
          "source":      { "$ref": "#/$defs/source_ref" }
        }
      }
    },
    "total":       { "$ref": "#/$defs/total" },
    "next_offset": { "$ref": "#/$defs/next_offset" },
    "sources":     { "$ref": "#/$defs/sources" }
  }
}
```

The optional `text_status`, `format` and `size` say per result, without a download, what
`get_document` without `read_file` would say: published text (`ok`, `xml`), or a file with its
format and size, `not_read` when the server reads files on request and `reading_off` when it
does not. The agent offers to read a cited result that is `not_read`.

### `get_document`

One document with its submitters, the case it belongs to, its attachments and its text: the
published paper when there is one, otherwise, on request, the text of the document's own file
(PDF or Word).

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["document_id"],
  "properties": {
    "document_id": { "type": "string", "minLength": 1, "description": "The document_id from a result, or the number the chamber gives the document, such as 2026D55799, or a published paper such as kst-36947-K" },
    "page":        { "type": "integer", "minimum": 1, "default": 1, "description": "Page of the text, 20,000 characters each" },
    "read_file":   { "type": "boolean", "default": false, "description": "Download and read the document's file (PDF or Word) when it has no published text; slow, so only when the visitor asks to read the document or its attachments" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["document_id", "title", "type", "date", "dossier", "number", "submitters", "case", "text", "page", "pages", "format", "text_status", "pages_with_text", "pages_total", "size", "attachments", "source", "sources"],
  "properties": {
    "document_id": { "type": "string" },
    "title":       { "type": "string" },
    "type":        { "$ref": "#/$defs/document_type" },
    "date":        { "$ref": "#/$defs/date" },
    "dossier":     { "type": ["string", "null"] },
    "number":      { "type": ["string", "null"] },
    "submitters": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["name", "party"],
        "properties": { "name": { "type": "string" }, "party": { "type": ["string", "null"] } }
      }
    },
    "case":  { "oneOf": [{ "$ref": "#/$defs/case" }, { "type": "null" }] },
    "text":  { "type": ["string", "null"], "description": "Plain text of this page; null when the text could not be read, see text_status" },
    "page":  { "type": "integer", "minimum": 1 },
    "pages": { "type": "integer", "minimum": 0 },
    "format":          { "enum": ["xml", "pdf", "docx", null], "description": "Where the text comes from: the published XML of the paper, or the file behind the document; null when there is neither" },
    "text_status":     { "enum": ["ok", "not_read", "reading_off", "no_file", "no_text_layer", "too_large", "unsupported_format"] },
    "pages_with_text": { "type": ["integer", "null"], "minimum": 0, "description": "For a PDF file, the pages that had text" },
    "pages_total":     { "type": ["integer", "null"], "minimum": 0, "description": "For a PDF file, its number of pages" },
    "size":            { "type": ["integer", "null"], "minimum": 0, "description": "Bytes of the document's file; null when it has none" },
    "attachments": {
      "type": "array",
      "description": "Files attached to this document; read one with get_document",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["document_id", "title", "type", "format", "size"],
        "properties": {
          "document_id": { "type": "string" },
          "title":       { "type": "string" },
          "type":        { "$ref": "#/$defs/document_type" },
          "format":      { "enum": ["pdf", "docx", null] },
          "size":        { "type": ["integer", "null"], "minimum": 0, "description": "Bytes" }
        }
      }
    },
    "source":  { "$ref": "#/$defs/source_ref" },
    "sources": { "$ref": "#/$defs/sources" }
  }
}
```

Reading a file slows an answer down, so it happens only when two things hold: the server runs
with `GOVBOT_READ_FILES=1` (default off), and the call passes `read_file: true`. Otherwise a
document without published text returns `text` null, its `format`, `size`, `attachments` and
the file as source, and a `text_status` that tells the two cases apart: `not_read` when the
server reads files but the call did not ask (the agent can offer to read it), `reading_off` when
the server does not read files (the agent gives the link only). A file read before, for any
page, serves every later page from the kept text, with or without `read_file`.

A file that cannot be read is a normal result, not an error: `text` is null and `text_status`
says why. `no_file`: the document has neither a file nor a published text. `no_text_layer`: the
file is a scan, or no page has 20 characters or more. `too_large`: the file is over 40 MB (known
before download, so also without `read_file`) or over 500 pages. `unsupported_format`: the file is neither PDF nor Word, or
is damaged. When some PDF pages have text and others do not, `text` holds what was read and
`pages_with_text` of `pages_total` says how much. The source of a text read from a file is the
file itself, so the reader can open it, also when it could not be read.

The file is fetched without the HTTP cache, in a lane of its own per host (one file and one
API call at a time), and its extracted text is kept per document version, so later pages need
no second download. A file is read only when it comes from a host in `parliament.files.hosts`
in `country.yaml`; redirects are followed first, so a file from another host is refused after
it was downloaded. After 20 s for download and extraction together the reply stops; an
extraction that is still running finishes in the background.

Errors: `not_found` for an unknown id; `invalid_input` for a page beyond `pages`;
`source_error` for a file served from a host outside `parliament.files.hosts`;
`source_unavailable` when reading the file takes longer than 20 s.

### `search_debates`

Search debates (plenary and committee meetings) by words in their subject.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["query"],
  "properties": {
    "query":     { "$ref": "#/$defs/query" },
    "kind":      { "enum": ["plenary", "committee"] },
    "date_from": { "$ref": "#/$defs/date" },
    "date_to":   { "$ref": "#/$defs/date" },
    "chamber":   { "$ref": "#/$defs/chamber" },
    "limit":     { "$ref": "#/$defs/limit" },
    "offset":    { "$ref": "#/$defs/offset" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["results", "total", "next_offset", "sources"],
  "properties": {
    "results": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["debate_id", "title", "kind", "date", "committee", "report_id", "source"],
        "properties": {
          "debate_id": { "type": "string" },
          "title":     { "type": "string" },
          "kind":      { "enum": ["plenary", "committee"] },
          "date":      { "$ref": "#/$defs/date" },
          "committee": { "type": ["string", "null"] },
          "report_id": { "type": ["string", "null"], "description": "Pass to get_report; null while no report exists" },
          "source":    { "$ref": "#/$defs/source_ref" }
        }
      }
    },
    "total":       { "$ref": "#/$defs/total" },
    "next_offset": { "$ref": "#/$defs/next_offset" },
    "sources":     { "$ref": "#/$defs/sources" }
  }
}
```

### `get_report`

The report (verbatim record) of a debate, as speaker turns, in pages.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["report_id"],
  "properties": {
    "report_id": { "type": "string", "minLength": 1 },
    "page":      { "type": "integer", "minimum": 1, "default": 1, "description": "Page of turns, about 20,000 characters each" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["report_id", "title", "date", "status", "turns", "page", "pages", "source", "sources"],
  "properties": {
    "report_id": { "type": "string" },
    "title":     { "type": "string" },
    "date":      { "$ref": "#/$defs/date" },
    "status":    { "enum": ["draft", "final"] },
    "turns": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["speaker", "party", "role", "text"],
        "properties": {
          "speaker": { "type": "string" },
          "party":   { "type": ["string", "null"] },
          "role":    { "type": ["string", "null"], "description": "Such as chair or minister" },
          "text":    { "type": "string" }
        }
      }
    },
    "page":    { "type": "integer", "minimum": 1 },
    "pages":   { "type": "integer", "minimum": 1 },
    "source":  { "$ref": "#/$defs/source_ref" },
    "sources": { "$ref": "#/$defs/sources" }
  }
}
```

Errors: `not_found` for an unknown id; `invalid_input` for a page beyond `pages`.

### `search_speeches`

Search what was said in debates: the speaker turns that hold every word or "quoted phrase" of
the query, optionally by a party or a speaker, in a date range or in one debate's report. Each
result is one turn with a passage around the first match. The search runs in a time budget; when
it runs out, `searched` gives the days it covered, so the client can narrow the range and ask
again. Without `date_from` the range is the seven days up to `date_to` (default today).

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "anyOf": [{ "required": ["query"] }, { "required": ["report_id"] }],
  "properties": {
    "query":     { "$ref": "#/$defs/query", "description": "Words that must all occur in a turn; \"quoted words\" for a phrase" },
    "report_id": { "type": "string", "minLength": 1, "description": "Search one debate, from search_debates or a vote's debate" },
    "party":     { "type": "string", "minLength": 1, "description": "Abbreviation as list_parties gives it" },
    "speaker":   { "type": "string", "minLength": 2, "maxLength": 100, "description": "Part of the speaker's name" },
    "kind":      { "enum": ["plenary", "committee"] },
    "date_from": { "$ref": "#/$defs/date" },
    "date_to":   { "$ref": "#/$defs/date" },
    "chamber":   { "$ref": "#/$defs/chamber" },
    "limit":     { "$ref": "#/$defs/limit" },
    "offset":    { "$ref": "#/$defs/offset" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["results", "total", "next_offset", "searched", "sources"],
  "properties": {
    "results": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["report_id", "debate_id", "title", "kind", "date", "speaker", "party", "role", "passage", "status", "source"],
        "properties": {
          "report_id": { "type": ["string", "null"], "description": "Pass to get_report; null when the source names no meeting" },
          "debate_id": { "type": ["string", "null"], "description": "The debate in search_debates; null when the report does not name it" },
          "title":     { "type": "string" },
          "kind":      { "enum": ["plenary", "committee"] },
          "date":      { "$ref": "#/$defs/date" },
          "speaker":   { "type": "string" },
          "party":     { "type": ["string", "null"] },
          "role":      { "type": ["string", "null"], "description": "Such as chair or minister" },
          "passage":   { "type": "string", "description": "The words around the first match" },
          "status":    { "enum": ["draft", "final"], "description": "draft: the uncorrected report" },
          "source":    { "$ref": "#/$defs/source_ref" }
        }
      }
    },
    "total":       { "$ref": "#/$defs/total" },
    "next_offset": { "$ref": "#/$defs/next_offset" },
    "searched": {
      "type": "object",
      "additionalProperties": false,
      "required": ["date_from", "date_to"],
      "description": "The days the search covered; narrower than asked when the time ran out",
      "properties": {
        "date_from": { "$ref": "#/$defs/date" },
        "date_to":   { "$ref": "#/$defs/date" }
      }
    },
    "sources": { "$ref": "#/$defs/sources" }
  }
}
```

The chair's turns match only a `speaker` filter, since the chair speaks for the House.

Errors: `not_found` for an unknown `report_id`; `invalid_input` without `query` and `report_id`,
or for `date_from` after `date_to`.

### `search_decisions`

Search decisions a chamber took on a case: adopted, rejected, withdrawn, postponed and others.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "properties": {
    "query":       { "$ref": "#/$defs/query", "description": "Words in the title of the case" },
    "case_number": { "type": "string", "description": "Case number from a result, such as 2026Z26415; in the Senate the dossier, with the letter for a motion, such as 36938 or 36917-H; a Senate dossier also finds the votes on its motions" },
    "outcome":     { "$ref": "#/$defs/outcome" },
    "type":        { "enum": ["motion", "amendment", "bill"], "description": "Only cases of this type: a bill is a proposed law" },
    "date_from":   { "$ref": "#/$defs/date" },
    "date_to":     { "$ref": "#/$defs/date" },
    "chamber":     { "$ref": "#/$defs/chamber" },
    "limit":       { "$ref": "#/$defs/limit" },
    "offset":      { "$ref": "#/$defs/offset" }
  },
  "anyOf": [{ "required": ["query"] }, { "required": ["case_number"] }, { "required": ["date_from"] }]
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["results", "total", "next_offset", "sources"],
  "properties": {
    "results": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["decision_id", "date", "outcome", "outcome_text", "case", "vote_id", "source"],
        "properties": {
          "decision_id":  { "type": "string" },
          "date":         { "$ref": "#/$defs/date" },
          "outcome":      { "$ref": "#/$defs/outcome" },
          "outcome_text": { "type": "string", "description": "Decision as the source words it" },
          "case":         { "$ref": "#/$defs/case" },
          "vote_id":      { "type": ["string", "null"], "description": "Pass to get_vote when the decision was voted on" },
          "source":       { "$ref": "#/$defs/source_ref" }
        }
      }
    },
    "total":       { "$ref": "#/$defs/total" },
    "next_offset": { "$ref": "#/$defs/next_offset" },
    "note":        { "type": ["string", "null"], "description": "Why the results may be incomplete, such as a search that stopped before reading its whole range; absent or null when complete" },
    "sources":     { "$ref": "#/$defs/sources" }
  }
}
```

### `search_votes`

Search votes, optionally only those in which a given party voted a given way.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "properties": {
    "query":       { "$ref": "#/$defs/query", "description": "Words in the title of the case" },
    "case_number": { "type": "string", "description": "Case number from a result, such as 2026Z26415; in the Senate the dossier, with the letter for a motion, such as 36938 or 36917-H; a Senate dossier also finds the votes on its motions" },
    "party":       { "type": "string", "description": "party_id or abbreviation from list_parties" },
    "position":    { "$ref": "#/$defs/position", "description": "With party: only votes where the party took this position" },
    "outcome":     { "$ref": "#/$defs/outcome" },
    "type":        { "enum": ["motion", "amendment", "bill"], "description": "Only cases of this type: a bill is a proposed law" },
    "date_from":   { "$ref": "#/$defs/date" },
    "date_to":     { "$ref": "#/$defs/date" },
    "chamber":     { "$ref": "#/$defs/chamber" },
    "limit":       { "$ref": "#/$defs/limit" },
    "offset":      { "$ref": "#/$defs/offset" }
  },
  "anyOf": [{ "required": ["query"] }, { "required": ["case_number"] }, { "required": ["date_from"] }],
  "dependentRequired": { "position": ["party"] }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["results", "total", "next_offset", "sources"],
  "properties": {
    "results": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["vote_id", "date", "outcome", "method", "for", "against", "case", "debate", "source"],
        "properties": {
          "vote_id": { "type": "string" },
          "date":    { "$ref": "#/$defs/date" },
          "outcome": { "$ref": "#/$defs/outcome" },
          "method":  { "enum": ["by_party", "by_member"], "description": "Show of hands per party, or roll call per member" },
          "for":     { "type": ["integer", "null"], "minimum": 0, "description": "Seats or members for; null when the seats are unknown, see seats_note" },
          "against": { "type": ["integer", "null"], "minimum": 0 },
          "abstain": { "type": ["integer", "null"], "minimum": 0, "description": "Seats or members abstaining; only where the chamber records abstentions" },
          "seats_note": { "type": ["string", "null"], "description": "Why the seat counts are null: the seats per group are unknown, as after a group split since the election" },
          "case":    { "$ref": "#/$defs/case" },
          "debate":  { "$ref": "#/$defs/debate" },
          "source":  { "$ref": "#/$defs/source_ref" }
        }
      }
    },
    "total":       { "$ref": "#/$defs/total" },
    "next_offset": { "$ref": "#/$defs/next_offset" },
    "note":        { "type": ["string", "null"], "description": "Why the results may be incomplete, such as a search that stopped before reading its whole range; absent or null when complete" },
    "sources":     { "$ref": "#/$defs/sources" }
  }
}
```

Errors: `invalid_input` for a party that `list_parties` does not know.

### `get_vote`

One vote with the position of every party and, for a roll call, every member. The totals are
counted by the server in plain code from the positions it returns.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["vote_id"],
  "properties": { "vote_id": { "type": "string", "minLength": 1 } }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["vote_id", "date", "outcome", "outcome_text", "method", "case", "debate", "totals", "parties", "members", "source", "sources"],
  "properties": {
    "vote_id":      { "type": "string" },
    "date":         { "$ref": "#/$defs/date" },
    "outcome":      { "$ref": "#/$defs/outcome" },
    "outcome_text": { "type": "string" },
    "method":       { "enum": ["by_party", "by_member"] },
    "case":         { "$ref": "#/$defs/case" },
    "debate":       { "$ref": "#/$defs/debate" },
    "totals": {
      "type": "object",
      "additionalProperties": false,
      "required": ["for", "against", "not_participating"],
      "description": "Seats or members per position; null when the seats are unknown, see seats_note",
      "properties": {
        "for":               { "type": ["integer", "null"], "minimum": 0 },
        "against":           { "type": ["integer", "null"], "minimum": 0 },
        "abstain":           { "type": ["integer", "null"], "minimum": 0, "description": "Only where the chamber records abstentions" },
        "not_participating": { "type": ["integer", "null"], "minimum": 0 }
      }
    },
    "seats_note": { "type": ["string", "null"], "description": "Why the seat counts are null: the seats per group are unknown, as after a group split since the election" },
    "debate_note": { "type": ["string", "null"], "description": "Why debate is null although the vote may have had one: the lookup failed just now" },
    "parties": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["party", "seats", "position"],
        "properties": {
          "party":    { "type": "string", "description": "Abbreviation as list_parties gives it" },
          "seats":    { "type": ["integer", "null"], "minimum": 0 },
          "position": { "oneOf": [{ "$ref": "#/$defs/position" }, { "const": "split" }], "description": "split only for by_member votes" }
        }
      }
    },
    "members": {
      "type": "array",
      "description": "Empty for by_party votes",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["name", "party", "position"],
        "properties": {
          "name":     { "type": "string" },
          "party":    { "type": "string" },
          "position": { "$ref": "#/$defs/position" },
          "national_party": { "type": "string", "description": "The member's national party, where the chamber's members belong to one, such as in the European Parliament" }
        }
      }
    },
    "source":  { "$ref": "#/$defs/source_ref" },
    "sources": { "$ref": "#/$defs/sources" }
  }
}
```

For `by_party`, each total is the sum of `seats` per position; for `by_member`, the count of
members per position. When a pack cannot give the seats per party reliably, every total and every
party's `seats` is null and `seats_note` says why; a total is never estimated. Errors:
`not_found` for an unknown id.

### `list_parties`

The parties (parliamentary groups) seated on a date.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "properties": {
    "date":    { "$ref": "#/$defs/date", "description": "Default today" },
    "chamber": { "$ref": "#/$defs/chamber" }
  }
}
```

Output:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["parties", "sources"],
  "properties": {
    "parties": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["party_id", "abbreviation", "name", "seats", "seated_from", "seated_until", "source"],
        "properties": {
          "party_id":     { "type": "string" },
          "abbreviation": { "type": "string" },
          "name":         { "type": "string" },
          "seats":        { "type": ["integer", "null"], "minimum": 0, "description": "Seats of the group; null when they are unknown, see seats_note" },
          "seated_from":  { "$ref": "#/$defs/date" },
          "seated_until": { "type": ["string", "null"], "format": "date" },
          "source":       { "$ref": "#/$defs/source_ref" }
        }
      }
    },
    "seats_note": { "type": ["string", "null"], "description": "Why the seats are null: groups split off since the election, so its seats per list are no longer the group sizes" },
    "sources": { "$ref": "#/$defs/sources" }
  }
}
```

### `count_votes`

Counts how parties voted over many votes, in code, over the votes index (see "Votes index"). It
returns the figures of one view, the votes they were counted from and one source for the whole
count.

Input:

```json
{
  "type": "object",
  "additionalProperties": false,
  "properties": {
    "query":     { "$ref": "#/$defs/query", "description": "Words in the subject of the motion, amendment or bill (Dutch); every word must match" },
    "area":      { "type": "string", "minLength": 2, "maxLength": 100, "description": "Policy area: committee abbreviation or part of its name, such as KGG or Klimaat" },
    "type":      { "enum": ["motion", "amendment", "bill"] },
    "party":     { "type": "string", "minLength": 1, "description": "Abbreviation from list_parties; needed for view agreement" },
    "view":      { "enum": ["parties", "agreement", "over_time", "areas"], "default": "parties" },
    "date_from": { "$ref": "#/$defs/date", "description": "Default one year before date_to" },
    "date_to":   { "$ref": "#/$defs/date", "description": "Default today" },
    "chamber":   { "$ref": "#/$defs/chamber" }
  }
}
```

Output (one schema for every view; the arrays of the other views are empty):

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["view", "selection", "counted", "by_member", "data_until", "parties", "agreement",
               "periods", "areas", "changes", "source", "votes", "sources"],
  "properties": {
    "view":       { "enum": ["parties", "agreement", "over_time", "areas"] },
    "selection":  { "type": "object", "description": "The arguments as applied, defaults filled in" },
    "counted":    { "type": "integer", "minimum": 0, "description": "Votes counted" },
    "by_member":  { "type": "integer", "minimum": 0, "description": "Roll calls among them" },
    "data_until": { "$ref": "#/$defs/date", "description": "Date of the last index refresh" },
    "parties":    { "type": "array", "items": { "required": ["party", "party_id", "took_part", "for", "against", "split", "not_participating", "for_pct", "against_pct"] } },
    "agreement":  { "type": "array", "items": { "required": ["party", "party_id", "same", "both", "pct"] } },
    "periods":    { "type": "array", "items": { "required": ["period", "counted", "adopted", "adopted_pct", "for", "for_pct"] } },
    "areas":      { "type": "array", "items": { "required": ["area", "name", "counted", "adopted", "rejected"] } },
    "changes":    { "type": "array", "items": { "required": ["date", "party", "previous", "source"] } },
    "source":     { "$ref": "#/$defs/source_ref" },
    "votes":      { "type": "array", "items": { "required": ["vote_id", "date", "case_number", "title", "type", "outcome", "for", "against", "area", "url", "source"] } },
    "sources":    { "$ref": "#/$defs/sources" }
  }
}
```

The full field definitions are in `schemas/parliament.count_votes.output.json`. Counting rules:

- A vote is a decision with a voting method and at least one position, as in `search_votes`. Its
  date is the date of the voting session.
- Each vote counts once per party, whatever its seats. A party's position in a roll call is the
  side its members took; members who did not take part leave it as the others voted, and
  members on both sides make it `split`. `get_vote` gives each member's position.
- `parties`: `took_part` counts for, against and split; `for_pct` is for / `took_part` and
  `against_pct` against / `took_part`, each rounded on its own; sorted from most to least
  often for.
- `agreement` against `party`: of the votes in which both took a side (for or against), the share
  with the same side. A split party sits that vote out.
- `periods`: months for a span up to a year, quarters up to four years, years beyond, every period
  of the span listed, with the votes counted, those adopted and `adopted_pct`. With `party`,
  `counted` holds only the votes the party took part in, `for` those it voted for and `for_pct`
  their share; without it both are `null`. Each share has its own field, so a share for is never
  read as a share adopted.
- `areas`: per committee, the votes adopted and rejected; `area` `null` when no committee is
  known.
- Percentages are whole numbers, halves rounded up, and `null` where nothing was counted, so a
  quoted figure is one the result holds.
- A group that renames or merges continues as one line with the groups it follows when the
  counted votes hold both, under its name in the newest counted vote. The country pack lists
  these with a source; `changes` gives each one among the counted parties. Before a merger the
  merged groups can differ: that vote counts as split for the line.
- `party` matches an abbreviation or party id; every group with that name counts as one line.

`votes` lists the counted votes, newest first, up to 500; `counted` always gives the full number.
Each vote links its case page, which shows the result per party, and points to the aggregate
source: the chamber's results page for the period, with an identifier made of the selection, so
two selections get two footnotes. Its date is `data_until`. Errors: `invalid_input` for an
unknown area (the message lists the known ones) or party, for view `agreement` without `party` and
for `date_from` after `date_to`; `internal` when the pack has no votes index.

A pack without a source for votes over time returns `counted` 0 with its votes collection as
source.

## Country pack

A country pack is a folder under `countries/` with a configuration file, one adapter per server,
recorded fixtures and example calls.

```text
countries/nl/
  country.yaml
  __init__.py
  laws.py            LawsAdapter for nl
  laws_xml.py        parser for the law XML
  parliament.py      ParliamentAdapter for nl
  fixtures/          recorded upstream responses, named <host>/<sha1 of request>.http
  examples.yaml      example calls with expected results, used by the contract tests
```

Each pack has a companion `docs/sources-<code>.md` in the form of [sources-nl.md](sources-nl.md):
every endpoint with the request that verified it, its licence, and the public link for readers.

### `country.yaml`

```yaml
code: nl                      # ISO 3166-1 alpha-2, lower case; also the --country value
name: Nederland
languages: [nl, en]           # first one is the language of the sources
timezone: Europe/Amsterdam    # defines "today"
member_of: [eu]               # optional: packs of unions the country belongs to

laws:
  adapter: countries.nl.laws:Adapter
  publisher: Overheid.nl
  licence: CC0 1.0
  index:
    path: data/nl/laws.sqlite
    refresh_at: "05:00"       # local time, daily
  cache_ttl:                  # seconds, per source host
    zoekservice.overheid.nl: 3600
    repository.officiele-overheidspublicaties.nl: 2592000
  extra_tools: []             # optional: tools beyond this document's, such as search_transpositions

parliament:
  adapter: countries.nl.parliament:Adapter
  chambers:
    - code: tweede-kamer
      name: Tweede Kamer der Staten-Generaal
    - code: eerste-kamer
      name: Eerste Kamer der Staten-Generaal
  publisher: Tweede Kamer der Staten-Generaal
  licence: CC0 1.0
  cache_ttl:
    gegevensmagazijn.tweedekamer.nl: 600
    repository.overheid.nl: 3600
  files:                      # optional
    # Hosts get_document may read a document's file from, after redirects; a file
    # served from any other host is refused.
    hosts: [gegevensmagazijn.tweedekamer.nl, repository.overheid.nl]
  index:                      # optional; without it count_votes answers internal
    path: data/nl/votes.sqlite

links:
  # Hosts whose pages refuse automated requests: the contract tests check these
  # URLs against the pattern instead of fetching them. The wetten.overheid.nl
  # form is confirmed in a browser; automated fetches hit its bot check.
  # The path starts with the BWB id: BWBR for regulations, BWBV for treaties.
  pattern_only:
    wetten.overheid.nl: '^https://wetten\.overheid\.nl/BWB[RV]\d{7}/\d{4}-\d{2}-\d{2}(#.+)?$'
```

The core validates `country.yaml` at start-up and refuses to start on an unknown key or a missing
value. Source URLs live in the adapter code, next to the queries that use them.

`member_of` names the packs of unions the country belongs to, such as `eu`; each must be another
pack in `countries/`. The agent then connects to that pack's servers too (see "Flows: Agent").
A pack without the key gets its own two servers only. `laws.extra_tools` lists the tools of
"Tool contract: `laws`" that only some packs serve, such as `search_transpositions`.

The `eu` pack is such a union pack: its laws server serves EU law from CELLAR and
`search_transpositions`, its parliament server the plenary votes and decisions of the
European Parliament (see [sources-eu.md](sources-eu.md)). Its index refresh reads the national transposition measures of
every pack whose `member_of` names `eu` and that has a module `countries/<code>/eu.py` with
`AUTHORITY` (the country in the EU authority tables, `NLD`), `PUBLISHER`,
`publication(journal, number, date, title, kind)` (the publication id a measure names, or None),
`publication_title(id)`, `publication_url(id)` and `async laws(http, id, today)` (the laws in
force that the publication made or amended, as `{law_id, title}`).

### Adapter interface

Adapters implement these protocols from `govbot.core.adapters`. Each tool method takes the
validated input as a dict and returns a dict that matches the tool's output schema. The core adds
nothing to it except checking it.

```python
from datetime import date, datetime
from typing import Any, AsyncIterator, Protocol

from govbot.core.config import CountryConfig
from govbot.core.http import SourceClient   # rate-limited, cached, retrying httpx wrapper


class LawsAdapter(Protocol):
    def __init__(self, config: CountryConfig, http: SourceClient) -> None: ...

    async def search_laws(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_law(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_article(self, args: dict[str, Any]) -> dict[str, Any]: ...

    # only: index just these law ids, as the contract tests do for their sample index
    async def refresh_index(self, full: bool = False, only: list[str] | None = None) -> "IndexReport": ...


class ParliamentAdapter(Protocol):
    def __init__(self, config: CountryConfig, http: SourceClient) -> None: ...

    async def search_documents(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_document(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def search_debates(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def search_speeches(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_report(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def search_decisions(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def search_votes(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def get_vote(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def list_parties(self, args: dict[str, Any]) -> dict[str, Any]: ...
    async def count_votes(self, args: dict[str, Any]) -> dict[str, Any]: ...
    # a pack with a votes index also has
    #   async def refresh_index(self, full: bool = False) -> dict[str, Any]: ...

    def changes(self, cursor: str | None) -> AsyncIterator["Change"]: ...


# IndexReport: refreshed_at: datetime, laws_added, laws_updated, laws_removed: list[str] (law ids);
#   a refresh (full=False) also writes it to the index_reports table of the laws index
# Change: kind ("document" | "decision" | "vote" | "debate"), id: str, changed_at: datetime, cursor: str
```

- The core validates `args` against the input schema before the call, and the return value against
  the output schema and the source rules after it.
- Every source entry is built with `govbot.core.sources.make_source(...)`, which fills
  `retrieved_at` from the `SourceClient` response time.
- `changes` yields what changed at the source since `cursor`, oldest first. Without a cursor it
  starts at the end of the source's feed, so a first call yields only what changes after it.
  The facts agent finds new votes with `search_votes` instead, over MCP. `refresh_index` reports what changed in the laws
  index.

### `nl` mapping

Endpoints, as verified in [sources-nl.md](sources-nl.md):

| Use | Endpoint |
| --- | --- |
| BWB search (`x-connection=BWB`) | `https://zoekservice.overheid.nl/sru/Search` |
| BWB XML per law and version | `https://repository.officiele-overheidspublicaties.nl/bwb/BWBR0001840/` (form) |
| Law page for readers | `https://wetten.overheid.nl/BWBR0001840/2023-02-22#Hoofdstuk1_Artikel1` (form, confirmed in a browser) |
| Tweede Kamer open data | `https://gegevensmagazijn.tweedekamer.nl/OData/v4/2.0` |
| Tweede Kamer change feed | `https://gegevensmagazijn.tweedekamer.nl/SyncFeed/2.0/Feed` |
| Parliamentary papers and transcripts | `https://repository.overheid.nl/sru` |
| Paper or transcript page for readers | `https://zoek.officielebekendmakingen.nl/<identifier>.html` |
| Tweede Kamer pages for readers | `https://www.tweedekamer.nl`: forms in the table below |

| Tool | Source and entity | `url` in the source entry | `identifier` |
| --- | --- | --- | --- |
| `search_laws` | laws index | law page on `wetten.overheid.nl` with the article anchor | juriconnect reference |
| `get_law`, `get_article` | index for today; otherwise the BWB XML repository manifest and the version folder valid on `date` | law page on `wetten.overheid.nl` for the version date, with the article anchor | juriconnect reference |
| `search_documents`, `get_document` | Tweede Kamer OData `Document` (`get_document` looks a `DocumentNummer` such as `2026D55799` up to its guid first), expanded with `Zaak`, `DocumentActor` and `BijlageDocument` (the attachments); text from the officiële bekendmakingen SRU when the paper is published there, otherwise from the document's file at `Document(<guid>)/resource` (PDF through pypdf, Word through its `word/document.xml`) | `zoek.officielebekendmakingen.nl/<id>.html` when published; for a text read from the file, the file itself at `gegevensmagazijn.tweedekamer.nl/OData/v4/2.0/Document(<guid>)/resource`; otherwise `tweedekamer.nl/kamerstukken/detail?id=<DocumentNummer>&did=<DocumentNummer>` | `kst-…` id, or `Document(<guid>)` |
| `search_debates` | OData `Activiteit` (debates); `report_id` is `<Vergadering guid>:<Activiteit Nummer>` for the `Vergadering` on the debate's day with a `Verslag`: the plenary meeting, or the committee meeting with the debate's subject. For today, and on a day with more than one such meeting, the meeting whose newest `Verslag` holds the debate, or none | `tweedekamer.nl/debat_en_vergadering/plenaire_vergaderingen/details/activiteit?id=<Nummer>` for a plenary debate, `…/commissievergaderingen/details?id=<Nummer>` for a committee one | `Activiteit(<guid>)` |
| `get_report` | XML of the meeting's newest `Verslag` (final before draft; each draft holds the meeting so far), only the turns of the activity whose `parlisid` is that `Nummer` | for a past plenary meeting `tweedekamer.nl/kamerstukken/plenaire_verslagen/detail/<Vergaderjaar>/<VergaderingNummer>`; otherwise the debate's page as in `search_debates` (a committee report's page has a document number the `Verslag` does not give) | `Verslag(<guid>)` |
| `search_speeches` | Meetings of the last ten weeks (longer than the 52 to 61 days the Handelingen take) without a final report (every committee meeting, and plenary ones until their `Eindpublicatie`): the turns in the XML of the newest `Verslag`, searched by the server, newest meeting first; `status` from the `Verslag` as in `get_report`. Older plenary meetings: the Handelingen in the officiële bekendmakingen SRU (`w.publicatienaam==Handelingen`, creator Tweede Kamer, a `dt.date` range, and the query, party and speaker words as full-text terms), newest first, then the turns in each item's XML, `status` `final`. An item's meeting is the plenary `Vergadering` with its `vergaderjaar` and `publicatienummer`; its debate is the one plenary `Activiteit` of that day with the same subject (its kind and remarks in brackets left out) or with a dossier the item treats; without exactly one, `report_id` is the meeting's guid alone and `debate_id` is null. With `report_id`: the turns of that report as in `get_report`. Parsed reports are kept per `Verslag` id and `GewijzigdOp`; a call stops searching after 20 s; `searched.date_from` is then the oldest day both sources covered in full | draft: the report page as in `get_report`, its title ending in `(ongecorrigeerd verslag)`, so the footnote says so; final: `zoek.officielebekendmakingen.nl/h-tk-….html` | `Verslag(<guid>)` or the `h-tk-…` id |
| `search_decisions` | OData `Besluit` expanded with `Zaak` | paper of the `Zaak` on `zoek.officielebekendmakingen.nl`, otherwise the case page `tweedekamer.nl/kamerstukken/detail?id=<Zaak Nummer>&did=<DocumentNummer>` with the newest document of the `Zaak`; the OData record only for a `Zaak` without documents | `Besluit(<guid>)` |
| `search_votes`, `get_vote` | OData `Besluit` with a `StemmingsSoort`, expanded with `Stemming` and `Zaak`; `vote_id` is the `Besluit` id; `debate` is the earliest debate (an `Activiteit` of a plenary or committee kind) among the agenda items of the `Zaak`'s decisions, where the motion was submitted ("Moties ingediend tijdens het debat"), with its `report_id` as in `search_debates` | two entries: the motion or amendment on `zoek.officielebekendmakingen.nl`, and the case page as in `search_decisions`, which shows the result per party | `Besluit(<guid>)` |
| `list_parties` | OData `Fractie`; the party pages from the links on `tweedekamer.nl/kamerleden_en_commissies/fracties`, by `NaamNL` | the party's page, such as `…/fracties/partij_voor_de_vrijheid`; the parties page for a party without one (a former party) or when that page fails | `Fractie(<guid>)` |
| `changes` | Tweede Kamer SyncFeed, categories `Document`, `Besluit`, `Stemming`, `Activiteit`; consecutive `Stemming` rows of one `Besluit` give one `vote` change with the cursor of the last row | n/a | n/a |

Mapping of values:

- Law `type`: BWB `wet` → `act`; `AMvB` and `rijksKB` → `decree`; `ministeriele-regeling` →
  `ministerial_regulation`; `verdrag` → `treaty`; anything else → `other`.
- `outcome`: `BesluitSoort` "Stemmen - aangenomen" and "Stemmen - zonder stemming aannemen" (a
  hamerstuk) → `adopted`, "Stemmen - verworpen" →
  `rejected`, a text with "ingetrokken" → `withdrawn`, "aangehouden" or "uitgesteld" → `postponed`,
  anything else → `other`. `outcome_text` keeps the original.
- `method`: `StemmingsSoort` "Met handopsteken" → `by_party`, "Hoofdelijk" → `by_member`.
- `list_parties` `seats`: the `FractieZetel`s of the party with a `FractieZetelPersoon` seated on
  the date (`Van` up to and including `TotEnMet`), each seat counted once, so a hand-over day
  does not count the leaving and the arriving member twice.
- `position`: `Stemming.Soort` "Voor" → `for`, "Tegen" → `against`, "Niet deelgenomen" →
  `not_participating`. `seats` is `FractieGrootte`. `party` is the `Afkorting` of the
  `Stemming`'s `Fractie`, as `list_parties` gives it; `ActorFractie` can differ.
- `document_type`, from the start of `Soort` of a `Document` or `Zaak`, because the source
  appends variants such as "Motie (gewijzigd/nader)": `Wetsvoorstel`, `Voorstel van wet` and
  `Wetgeving` → `bill`, `Amendement` → `amendment`, `Motie` → `motion`, `Brief regering`,
  `Brief Kamer` and `Brief commissie` → `letter`, `Schriftelijke vragen` → `written_questions`,
  `Antwoord schriftelijke vragen` → `answers`, `Verslag` → `report`, anything else → `other`.
- OData queries skip records with `Verwijderd eq true`.
- Searches in OData use `contains(...)` on `Titel` and `Onderwerp`, sorted newest first.
- A query keeps its distinctive words: Dutch and English stopwords are dropped and at most six
  words remain, because the source refuses a filter over 100 nodes. A word of more than eight
  letters loses its last three, so `intrekking` also finds `intrekken`: `contains(...)` matches
  a substring and the source has no stemming. A word with a digit, such as a case number, stays
  whole. `search_decisions` and
  `search_votes` look the words up in `Zaak` first (the 100 most recently changed cases that
  hold every word), then filter `Besluit` by those case ids: a word search on `Besluit` takes
  15 to 30 s at the source for two words or more. With `date_from`, the `Zaak` search keeps only
  cases changed since that day, which spares the source a sort over every match. `type` filters
  `Besluit` on the start of `Soort` of its `Zaak`, as in `document_type`. An HTTP 400 from the source becomes
  `invalid_input` with the advice to search with fewer words.
- A search with no hits cites the tweedekamer.nl page of the collection: `kamerstukken`,
  `kamerstukken/stemmingsuitslagen`, `debat_en_vergadering` or `kamerleden_en_commissies/fracties`.
- The forms on `tweedekamer.nl` were each checked with a plain request (200, and 404 for a
  made-up number). Only the case page shows the vote result; `detail?id=<Zaak Nummer>` without
  `did` is 404, and a `did` from another case is 404 too.
- When the publications source (officiële bekendmakingen) fails, search results and `get_vote`
  cite the tweedekamer.nl page instead of the paper; `get_document` still fails, because its text comes
  from that source.
- Parliament searches return `total` as `null`: `$count` makes a `contains(...)` search exceed
  the request timeout. One extra row tells whether `next_offset` is set.

Publishers: law sources `Overheid.nl`; House sources `Tweede Kamer der Staten-Generaal`; licence
`CC0 1.0` for all.

**The Senate** (`chamber: eerste-kamer`, module `countries/nl/senate.py`) comes from open data
only: the officiële bekendmakingen SRU, creator `Eerste Kamer der Staten-Generaal`, and the
Kiesraad's election results for seats. Search tools take the Senate path on `chamber`, and
`search_votes` and `search_decisions` also on a `case_number` in dossier form (`36938`,
`36917-H`) when no `chamber` is given, as the Tweede Kamer never uses that form; an explicit
`chamber: tweede-kamer` stays with the House. Every vote and decision result has `chamber`.
`count_votes` counts House votes only and answers `invalid_input` for `chamber: eerste-kamer`.
`get_report`, and `search_speeches` with a `report_id`, take it on an id that starts with
`h-ek-`. `get_vote` takes the Senate path on an id that starts with `h-ek-` in any case (the paper part
too: `36917-h` or `36917 H`). `get_document` reads the SRU record of an id that starts with `kst-`:
a Senate paper (creator `Eerste Kamer der Staten-Generaal`) is served from its XML, a House paper
is the House `Document` with the same dossier, suffix and `Volgnummer` (`not_found` for a paper
older than the House open data, such as `kst-31015-1` of 2007).

| Senate id | Form | Example |
| --- | --- | --- |
| `vote_id`, `decision_id` | Handelingen item `:` paper | `h-ek-20262027-6-6:36917-H`, `h-ek-20262027-3-5:36920` |
| `case.number`, `case_number` | dossier, with the letter for a motion | `36938`, `36917-H`, `36800-XVII-G` |
| `document_id` | the SRU identifier | `kst-36947-K`, `kst-1284136` |
| `party_id` | the group's abbreviation | `BBB`, `PRO` |

| Tool | Senate source | `url` in the source entry | `identifier` |
| --- | --- | --- | --- |
| `search_documents`, `get_document` | Kamerstukken (`w.publicatienaam==Kamerstuk`, `dt.type==Kamerstuk`), filtered by `w.dossiernummer`, `w.subrubriek` (Motie → `motion`, Voorstel van wet → `bill`, Amendement → `amendment`, Brief → `letter`, Verslag → `report`, anything else → `other`) (`other` excludes the named ones with CQL's binary `NOT`: `… AND w.dossiernummer=="36947" NOT w.subrubriek=="Motie" NOT …`), `dt.date` and the query as full-text terms; `number` is `ondernummer`; text from the record's XML; `submitters` from `indiener` without party; a motion's `case` is the motion (`36947-K`), another paper's the dossier; `total` from the SRU; no attachments | `zoek.officielebekendmakingen.nl/<id>.html` | `kst-…` id |
| `search_votes`, `get_vote` | Handelingen items with `w.subrubriek==Stemmingen`, newest first, `w.behandeldDossier` for `case_number` (`36917;H` for a motion; a bare dossier also matches its motions' values, as `w.behandeldDossier=36917` matches words, so `36917` gives the bill's vote and those on its motions), `dt.date` and the query as full-text terms; each item's XML parsed into votes: each "In stemming komt …" with the chair's result sentence ("Ik constateer dat de leden van de fracties van … voor … hebben gestemd en … ertegen, zodat … is aanvaard"), the groups noted absent as `not_participating`, "met algemene stemmen" as every group for, a roll call ("Vóór stemmen de leden: …") as `by_member` with the members by name and `party` empty. `seats` per group from `countries/nl/senate_seats.yaml`, the Kiesraad's result of the election whose members sat on the vote's date; every total and party's `seats` is null and `seats_note` says why when a group the vote names is not on that election's lists (a group split off since) or the vote falls on or after the term's `first_split`, when no election is loaded for the date (before June 2015), or when the result sentence names no groups for or against in a form the parser reads. `party` filters on the abbreviation, after parsing. `debate` is null. A call stops after 20 s, checked before each item, and once it has the results asked for | the Handelingen item, `zoek.officielebekendmakingen.nl/h-ek-….html`, and the Kiesraad dataset on `data.overheid.nl` for the seats | `h-ek-…` id, `EK<year>` |
| `search_decisions` | as `search_votes`, plus items with `w.subrubriek==Hamerstukken`: each bill listed before "… zonder beraadslaging en zonder stemming aanvaard" is `adopted` with `vote_id` null | the Handelingen item | `h-ek-…` id |
| `list_parties` | the groups of the election whose members sat on `date`, with their seats, or with `seats` null and `seats_note` from the term's `first_split` on (the election's seats per list are then only in the Kiesraad source title); `seated_from` the day those members took their seats, `seated_until` the next such day | the Kiesraad dataset on `data.overheid.nl` | `EK<year>`, `EK<year>-lijsten` for the title with the seats per list |
| `search_debates` | Handelingen items with `w.subrubriek=="Plenair debat"`, newest first, each query word as `dt.title=<word>` (the subject), `dt.date`; `kind` `plenary`, `committee` null, `debate_id` and `report_id` the item; `kind: committee` gives an empty result, as the Senate's committees keep no verbatim report; `total` from the SRU | the Handelingen item, `zoek.officielebekendmakingen.nl/h-ek-….html` | `h-ek-…` id |
| `get_report` | the item's XML, turns read as for `h-tk-…` items; `status` `final` | the Handelingen item | `h-ek-…` id |
| `search_speeches` | Handelingen items of any rubric (a vote's explanations included) in `dt.date` (default the last 365 days), the query, party and speaker words as full-text terms, newest first; turns matched as for the House; `debate_id` the item when it is a plenary debate; with an `h-ek-…` `report_id`, that item's turns; `kind: committee` gives an empty result. A call stops after 20 s; `searched.date_from` is then the oldest day searched in full | the Handelingen item | `h-ek-…` id |
| `get_vote` `debate` | the last item with `w.subrubriek=="Plenair debat"` on the vote's dossier (a motion's without its letter, `w.behandeldDossier="36917"`) on or before the vote; null when the bill had no plenary debate; when the lookup fails, `debate` is null and `debate_note` says so, and the vote is still returned. `search_votes` leaves `debate` null | | |

The Handelingen reach the SRU 36 to 42 days after a meeting, so a Senate vote, debate or speech
of the last six weeks is not found yet; the uncorrected report that eerstekamer.nl publishes on
the day itself is not read. Withdrawn and held motions, and votes that are not on a paper, are left
out.

### Contract tests

`tests/contract/` runs the same tests against every pack in `countries/`. A country is ready when
they pass in both modes.

| Mode | When | Upstream |
| --- | --- | --- |
| Offline | Every pull request | Recorded fixtures; a request without a fixture fails the test |
| Live | Daily, and by hand | The real sources; failures open an issue labelled `source` |

Each pack must pass:

1. **Tools.** Each server lists exactly the tools of this document, plus the pack's
   `laws.extra_tools`, and each advertised input and output schema equals the file in `schemas/`.
2. **Examples.** Every call in `examples.yaml` succeeds and its result matches the output schema.
   An example names the expected id that must appear in the result, such as:

   ```yaml
   - server: laws
     tool: get_article
     args: { law_id: BWBR0001840, article: "1" }
     expect: { article: "1" }
   - server: parliament
     tool: search_votes
     args: { case_number: 2026Z26415 }
     expect_in_results: { case.number: 2026Z26415 }
   ```

   Each server has at least ten examples, with at least one per tool. For a tool the pack has
   no source for, the example carries `expect_error: not_found` instead, and the test checks that
   error.
3. **Sources.** Every success result has `sources` with at least one entry; each entry has all
   fields, an `https` URL, a UTC `retrieved_at`, and a non-empty licence; every `source` index
   points into `sources`.
4. **Links (live only).** Every source URL answers 200 to a GET after redirects, except URLs on a
   host in `links.pattern_only`, which must match that pattern.
5. **Errors.** A made-up id gives `isError: true` with `not_found` and the instruction text;
   arguments outside the schema give `invalid_input`; a fixture that answers 503 gives
   `source_unavailable` with `retryable: true`; an official-SDK client accepts each error result.
6. **Empty search.** A query with no hits succeeds with an empty `results` and at least one source.
7. **Vote totals.** For every `get_vote` result, `totals` equals the sum computed from `parties`
   or `members`, or every total and every party's `seats` is null and `seats_note` gives the
   reason. For every `list_parties` result, either every party has `seats` or none has and
   `seats_note` gives the reason.
8. **Vote figures.** For every `count_votes` result, each `parties` row has `took_part` equal to
   for, against and split together, at most `counted` votes in all, and `for_pct` and
   `against_pct` equal to the rounded shares; `counted` equals the number of `votes` below 500.
   Live, the first three counted votes agree with `get_vote`.

Commands, for one pack or all:

| Command | What it does |
| --- | --- |
| `pytest tests/contract --country xx` | Offline run against the fixtures |
| `pytest tests/contract --country xx --live` | Live run against the real sources |
| `pytest tests/contract --country xx --record` | Live run that writes every successful upstream response, and every 404, to `fixtures/`; a 5xx, 429 or timeout keeps the existing fixture and fails the run |

A failing test names the rule by its number above, the server, the tool, the arguments, and the
section of this document that defines the rule, so a person or a coding agent can fix it without
reading the test code.

### Adding a country with a coding agent

A pack is built so a coding agent, such as Claude Code, can add one from a prompt like "add a
country pack for Belgium". Everything the agent needs is in the repository:

- **`countries/AGENTS.md`** is the agent's brief. It names what to read (this document's Tool
  contract, Sources, Errors and Country pack sections, the `nl` pack as the worked example, and
  [sources-nl.md](sources-nl.md)), the steps below, and the rules.
- **`countries/_template/`** holds every file a pack needs, so the agent fills in code and never
  invents a layout.
- **The contract tests** are the definition of done, with failure messages that point to the rule.

The steps in `AGENTS.md`:

1. Copy `countries/_template/` to `countries/<code>/` and fill in `country.yaml`.
2. Find the country's official sources for laws and parliament. Verify each endpoint with a real
   request and write it down in `docs/sources-<code>.md`, with the request, the licence and the
   public link for readers.
3. Write `examples.yaml` first: ten or more calls per server with expected ids, taken from the
   live sources.
4. Implement the adapters until `pytest tests/contract --country <code> --record` passes, then
   commit the recorded fixtures.
5. Check that `pytest tests/contract --country <code>` passes offline.

The rules in `AGENTS.md`:

- Change only `countries/<code>/` and `docs/sources-<code>.md`. A pack never changes the core,
  the tools or the schemas; a need that does goes to an issue.
- Use only endpoints verified with a request, and record fixtures from the live source.
- A source that needs an account or a paid licence is listed in the sources document and left out
  of the adapter.
- A tool the country has no source for raises `NotFound` for ids and returns an empty result with
  the searched collection as source; `docs/sources-<code>.md` says which tools this applies to.

## Full-text index for laws

The BWB SRU searches titles and metadata only, so the `nl` laws adapter keeps its own SQLite FTS5
index over the versions in force today. `search_laws` reads only this index; `get_law` and
`get_article` read it for today and go to the XML repository for any other date, and for a law
the index does not hold.

### Schema

```sql
PRAGMA journal_mode = WAL;            -- the server reads while the refresher writes
PRAGMA foreign_keys = ON;             -- per connection: deleting a law deletes its articles

CREATE TABLE laws (
  law_id       TEXT PRIMARY KEY,      -- BWB id: BWBR for regulations, BWBV for treaties
  title        TEXT NOT NULL,
  short_title  TEXT,
  type         TEXT NOT NULL,         -- act | decree | ministerial_regulation | treaty | other
  version_date TEXT NOT NULL,         -- start of validity of the indexed version
  valid_until  TEXT,
  xml_url      TEXT NOT NULL,
  modified     TEXT NOT NULL          -- dcterms.modified of the indexed version
);

CREATE TABLE articles (
  id          INTEGER PRIMARY KEY,
  law_id      TEXT NOT NULL REFERENCES laws(law_id) ON DELETE CASCADE,
  label       TEXT,                   -- NULL for the row that holds the law title
  heading     TEXT,
  path        TEXT NOT NULL,          -- JSON array of enclosing labels
  anchor      TEXT NOT NULL,          -- such as Hoofdstuk1_Artikel1
  juriconnect TEXT NOT NULL,
  position    INTEGER NOT NULL        -- order in the law
);

-- A normal FTS5 table: it stores the text itself, so snippet() works, and any SQLite with FTS5
-- can create it. The article text lives here only.
CREATE VIRTUAL TABLE articles_fts USING fts5(
  law_title, heading, text,
  tokenize = 'unicode61 remove_diacritics 2'
);                                     -- rowid = articles.id

CREATE TRIGGER articles_ad AFTER DELETE ON articles BEGIN
  DELETE FROM articles_fts WHERE rowid = old.id;
END;

CREATE TABLE scheduled (               -- versions published with a future start date, and laws to retry
  law_id     TEXT NOT NULL,
  valid_from TEXT NOT NULL,
  xml_url    TEXT NOT NULL,
  PRIMARY KEY (law_id, valid_from)
);

CREATE TABLE index_reports (           -- one row per refresh run
  refreshed_at TEXT PRIMARY KEY,       -- UTC timestamp of the run
  report_json  TEXT NOT NULL           -- the IndexReport as JSON
);

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- keys: watermark (last dcterms.modified handled), refreshed_at
```

`get_article` for today reads the text from `articles_fts` by rowid.

### Search

- The query is split into words; each word becomes a quoted FTS5 term, so FTS5 operators in the
  input have no effect. Text in double quotes becomes one phrase. Terms are combined with OR, so
  a query with one word the law does not use still finds the article; bm25 ranks rows with more
  of the terms first.
- Ranking is `bm25(articles_fts, 10.0, 5.0, 1.0)`: a match in the law title weighs most, then
  the heading, then the text. The score of a row of an act (`type` = `act`) counts double, so a
  provision of the Grondwet or a code comes before a ministerial regulation with the same words.
- Words in a short Dutch stopword list (`de`, `op`, `wat`, ...) are left out unless they stand
  in a quoted phrase; a query of stopwords only is `invalid_input`. With OR, such a word matches
  nearly every article: `recht op bijstand` took 2.1 s on the full index and `wat zegt de wet
  over op` 4.2 s.
- Only the 1000 best matches by bm25 (within `type`, when given) are ranked, capped per law and
  counted, so `total` counts at most those. With the stopwords left out, every query above runs
  in under 0.6 s; an act just past the 1000 is not lifted by its boost.
- A query that holds the full title of a law (all its words, ignoring numbers, such as
  `Grondwet` or `Wegenverkeerswet 1994 alcohol`) puts that law's hits first on the first page:
  the article the query names (`artikel 10`, `art. 1.1`, `6:7`), then that law's three best
  matches among the 1000. An amending act shares the title words of the law it amends, and bm25
  ranked it above the law itself. On the law queries of the fixed question set, the expected
  article is in the first ten results for 18 of 20 questions with this step, against 15
  without, and first for 7 against 4.
- The ranking is chosen on the 20 laws questions of the fixed question set, replaying the
  agent's own queries against the full index and counting the questions whose expected article
  is in the first ten results. With the queries the agent sent while search used AND: AND
  without the boost 10 of 20, OR with the boost 13. With the queries of a later run: AND without
  the boost 6 of 20, OR with the boost 15, and 15 with the stopwords and the 1000 cap as well.
  Other weights (2/2/1, 5/3/1) and a boost of 3 moved this by at most two questions either way.
- At most three hits per law appear in the whole result, so one long law does not fill it. The
  cap applies before paging, and `total` counts the hits after the cap:

  ```sql
  SELECT * FROM (
    SELECT a.*, f.rank * CASE l.type WHEN 'act' THEN 2.0 ELSE 1.0 END AS rank,
           ROW_NUMBER() OVER (PARTITION BY a.law_id ORDER BY f.rank) AS n
    FROM (
      SELECT rowid, rank FROM articles_fts
      WHERE articles_fts MATCH :query
        AND (:type IS NULL OR rowid IN (SELECT a.id FROM articles AS a
          JOIN laws AS l ON l.law_id = a.law_id WHERE l.type = :type))
      ORDER BY rank LIMIT 1000
    ) AS f
    JOIN articles AS a ON a.id = f.rowid
    JOIN laws AS l ON l.law_id = a.law_id
  ) WHERE n <= 3
  ORDER BY rank
  LIMIT :limit OFFSET :offset;
  ```

  `rank` is set to the bm25 weights above with `INSERT INTO articles_fts(articles_fts, rank)
  VALUES ('rank', 'bm25(10.0, 5.0, 1.0)')`.
- Snippets come from a second query, only for the rows of the page:

  ```sql
  SELECT rowid, snippet(articles_fts, 2, '', '', '…', 30) AS snippet
  FROM articles_fts
  WHERE articles_fts MATCH :query AND rowid IN (:page_ids);
  ```
- Dutch stemming is absent: "huurder" does not match "huurders". Terms of four letters or more
  are also matched as a prefix (`"huurder"*`), which covers most plurals.

### Build and daily refresh

`govbot-laws-index --country nl build` creates the index once:

1. Page through the BWB SRU for every regulation in force today
   (`overheidbwb.geldigheidsdatum` = today).
2. For each law, fetch the XML of the version valid today from the `locatie_toestand` in its SRU
   record, parse it into articles and insert it in one transaction per law. The repository
   manifest stays in use for `get_law` and `get_article` with a `date`.
3. Set `watermark` to the highest `dcterms.modified` seen. A law that failed goes into `scheduled`
   with today's date, so the first refresh retries it.

Requests stay sequential per host, so a full build takes about 15 minutes; it runs once and after a schema
change.

`govbot-laws-index --country nl refresh` runs daily at `laws.index.refresh_at`:

1. Query the BWB SRU for records with `dcterms.modified` at or after the `watermark` date (the
   day itself included, because the index is by date).
2. For each changed law: if the new version is valid today, re-index it (delete and insert in one
   transaction); if it starts later, add it to `scheduled`; if the law is no longer in force,
   delete it.
3. Index every `scheduled` version whose `valid_from` is today or earlier, and delete it from
   `scheduled`.
4. For each law whose `valid_until` is before today, index the version in force today, or delete
   the law when none is in force. A build only schedules laws that failed, so this step also
   catches a next version published before the build.
5. Store the new `watermark` (the highest `dcterms.modified` seen) and `refreshed_at`, write the
   `IndexReport` to `index_reports`, and return it. Only a refresh writes a report; a build writes
   none.

A failed law is logged and added to `scheduled` with today's date, so the next run retries it and
the watermark never waits for it. When `refreshed_at` is older than two days, `search_laws` still answers and the server
logs a warning on each call. The empty-search source carries `refreshed_at` as its date.

## Votes index

`count_votes` counts over a SQLite index of every Tweede Kamer vote since 2008 (about 65,000
votes and a million positions). Live OData cannot count a year of votes within the tool's time
budget, so the `nl` pack keeps the votes locally, at `parliament.index.path`. The other
parliament tools stay live.

```sql
CREATE TABLE votes (
  id INTEGER PRIMARY KEY, vote_id TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
  case_number TEXT, subject TEXT NOT NULL, type TEXT NOT NULL, outcome TEXT NOT NULL,
  method TEXT NOT NULL, seats_for INTEGER NOT NULL, seats_against INTEGER NOT NULL,
  area TEXT, area_name TEXT, url TEXT NOT NULL, changed TEXT NOT NULL);
CREATE TABLE positions (                 -- one row per party, and per member for a roll call
  vote INTEGER NOT NULL REFERENCES votes(id) ON DELETE CASCADE,
  party_id TEXT NOT NULL, party TEXT NOT NULL, position TEXT NOT NULL,
  seats INTEGER NOT NULL, member TEXT);
CREATE TABLE parties (party_id TEXT NOT NULL, party TEXT NOT NULL,  -- each id with its abbreviations
  PRIMARY KEY (party_id, party));
CREATE VIRTUAL TABLE votes_fts USING fts5(subject, tokenize = 'unicode61 remove_diacritics 2');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);  -- watermark, refreshed_at, build_after, build_started
```

**Query words** match the case subject with the word rules of the laws index (stopwords out,
words of four letters or more also as prefix), every word required. The dossier title stays out:
it matches budget motions on other subjects.

**Policy area** is the committee of the debate in which the motion or amendment was submitted:
the debate's own committee, or for a plenary debate the lead committee (`Voortouwcommissie`), else
the following committee (`Volgcommissie`), among its actors. Without such a debate, the lead
committee of the case itself, else of the bill or budget case (`Wetgeving`, `Begroting`) in its
dossier. Otherwise none. Committees are those the source records, so a view across cabinets
breaks where a committee was renamed.

**Party lines** come from `countries/nl/party_lines.yaml`: per group, the groups it follows, the
date and a source.

`govbot-parliament-index --country nl build` pages through every `Besluit` with a voting method,
ordered by `Id`, with its positions, case, debates and dossier expanded, 250 per page and fewer
when a page passes the request timeout. Each page is stored in one transaction with the last `Id`
as `build_after`, so an interrupted build continues there. The first run stores its start as
`build_started`, and the run that completes the build sets the watermark from it, so the first
refresh fetches what changed while earlier runs were stored. A build takes about an hour.

`govbot-parliament-index --country nl refresh` runs hourly: it re-indexes the decisions with
`GewijzigdOp` at or after the `watermark`, and the votes of the `Stemming` rows changed since then,
and deletes the ones that lost their positions. The new watermark is the start of the run less two
hours. A change to a case subject or a debate's committee alone reaches the index at the next
build. `data_until`, the date of the last refresh, says how fresh a count is. Until the first
build completes and sets `refreshed_at`, `count_votes` answers `source_unavailable`: a build
in progress holds a random part of the votes.

**Counting** runs in SQL in a thread, off the server's event loop: per vote, the side of each
party line, then the counts per line. A count over every vote since 2008 reads only its result
rows into Python. The first count fills an empty `parties` table from `positions`, so an
index built without it needs no rebuild.

## Flows

### Agent

The agent answers a visitor's question in the website. It is a client of both MCP servers over
streamable HTTP, at their internal addresses (see "Public endpoints and self-hosting").

```mermaid
sequenceDiagram
  participant W as Website
  participant A as Agent
  participant M as Language model
  participant S as MCP servers
  W->>A: question, language
  loop at most 8 tool calls
    A->>M: system prompt, question, tool results so far
    M-->>A: tool call or final answer
    A->>S: call_tool
    S-->>A: result with sources, or error
  end
  A->>A: number sources, check citations
  A-->>W: answer stream with [n] markers, sources list
```

1. The system prompt (`prompts/agent.md`) tells the model to answer only from tool results, cite
   every fact, describe without opinion or voting advice, answer in the visitor's language, say
   when nothing was found, and on a failed tool call tell the visitor and not guess.
2. The agent lists the tools of its servers at start-up and offers them to the model. Tools of
   a pack in the country's `member_of` reach the model with the pack code as prefix
   (`eu_search_laws`) and the pack's name before their description ("Europese Unie: "); the
   agent strips the prefix on the call, so the country's own tools keep their names and each
   pack's tools stay apart. When such a tool takes `language` and the model leaves it out, the
   agent fills in the page language.
3. For each tool result, the agent gives every entry in `sources` a number for the whole answer
   (the same URL and identifier keep their number, so decisions that share a case page
   stay apart) and passes the result to the model with those numbers, so the
   model cites `[3]`.
4. A failed call (see Errors) goes to the model as the instruction text only.
   An argument the model sends empty is left out. A protocol error, a timeout and a success
   result without `sources` go to the model as a generic failure instruction in the same form. The model gets a result cut at 20,000 characters; the trace keeps it whole for scoring.
5. After the final answer, the agent checks it per paragraph; a list item and a table row each
   count as one. A paragraph that states something (four words or more, not a heading, lead-in
   or question) needs a marker; one without a marker, or with a marker that points to no
   source, is left out whole, so no claim reaches the visitor without its source. A marker
   covers what comes before it, so a claim after a paragraph's last marker goes. A sentence
   that links what a member said to a vote by itself ("wat de stem verklaart", "gaf daarmee
   aan", "stemde tegen omdat") goes too, unless it reports that nothing was found, and so does a
   sentence that gives a person a role (fractievoorzitter, minister) that none of the
   paragraph's sources holds. A paragraph
   with a number (a count, a date, an article label) that neither the visitor's messages nor
   the results its cited sources came with hold is left out too; a number a source writes as
   a word (`achttien jaar`) counts. A lead-in, heading or table header with nothing left under
   it goes as well. The remaining markers are renumbered in order of first citation. When an
   answer cites a file the server has not read (`text_status` `not_read`, from `get_document` or
   a `search_documents` result) and does not end with
   a question, the agent adds a fixed offer to read it. An answer with no marker left is replaced by a fixed
   message that no source was found. For voting advice, an opinion or an off-topic question the model
   answers with the single word `DECLINE`, which the agent replaces by a fixed message; that is
   the only answer without a source. The checked answer is then held against the page
   language (`govbot.agent.language`: Dutch and English function words, with quotes, markers and
   the cited titles left out). In the other language, the model is asked once, without tools,
   to give the same answer in the page language with every marker; the rewrite goes through the
   citation check again. When it is still in the other language, the first answer stays with a
   one-line note; on an English page it says the sources are in Dutch.
6. The website receives the answer as a stream of text pieces, then the sources in order of
   first citation. The agent asks the model for the whole answer and streams it after the
   citation check, because the check can replace the whole answer.

`govbot.agent.answer(messages, language)` is the interface: it takes the conversation (the last
message is the new question) and the page language (`nl` or `en`), and yields events: `step`
before each tool call (an `id` and a `label` in plain words from the tool and its arguments, such
as "Searches votes on “open data”", from `STEPS`; an id such as a `law_id` shows as the title an earlier result of the answer gave it, else the label leaves it out) and `step_done` after it (the `id` and an
`outcome`: a count from the result, "source not reachable", or empty), `text` pieces, one `sources` list with the
`votes` and the `counts` (`count_votes` results with their vote list, the model never saw it)
behind the cited sources, at most three of each, for the website's charts, and `done`
with a request id; or one `error` with a code (`model_unavailable`, `tools_unavailable`,
`internal`), a plain message in the page language and the request id. The server URLs come from
`GOVBOT_LAWS_URL` and `GOVBOT_PARLIAMENT_URL` (defaults `http://localhost:8001/mcp` and
`http://localhost:8002/mcp`), the servers of the country `GOVBOT_COUNTRY` (default `nl`). For
each pack in that country's `member_of` the agent adds `<pack>-laws` and `<pack>-parliament`
from `GOVBOT_<PACK>_LAWS_URL` and `GOVBOT_<PACK>_PARLIAMENT_URL` (defaults ports 8003 and 8004
for the first), and appends `prompts/agent-<pack>.md` to the system prompt when that file
exists. Markers in earlier answers of the conversation are removed before it
goes to the model, because their numbers belong to an earlier call.
The model also gets today's date in Europe/Amsterdam, so it can fill date filters for a
question such as "this week's votes". The MCP sessions live in a task of their own, so when the
website stops reading the stream (a visitor closes the tab during a tool call), the agent cancels
that task and the sessions close.

The fixed question set in `tests/questions/nl.yaml` is the gate for a change to the prompt, the
model or the search ranking: `govbot-eval` runs it against the configured model and scores each
question on the right answer (the expected article or vote is cited; for a why question, a
speaker of the party in the debate report is named and cited, and a draft report is said to be
one; for a file the server has not read, the file is cited with an offer to read it, and read
when the visitor asks in a later turn; or the fixed message), every
paragraph that states something cited, and nothing invented (a question with nothing to find
gets no made-up answer), with the paragraphs the check left out, tokens and cost per question.
`--rescore` scores a stored run again without calling the model, from its raw answers and tool
results. It finishes each answer with the agent's own `finish` (check, no-source message,
offer), the source texts and unread files the agent checked against and every user turn, so
it shows what the visitor saw.

The agent keeps no state between questions beyond the conversation the website sends with each
request.

### Website

- `govbot-web` serves server-rendered HTML in Dutch and English. The chat works as a plain form
  post and streams the answer over server-sent events when JavaScript runs.
- Each answer shows its footnotes with title, publisher, date and a link per source.
- Under an answer that cites a vote, a chart shows its outcome: for and against per political
  group (a roll call counted from the members' votes), with a text summary and a table of the
  same figures. A vote found only by `search_votes` shows its totals; `get_vote` adds the groups.
  A vote without seats per group (a Senate group that split off since the election) shows the
  groups on each side without bars. Every vote fact shows it compact, from the `vote` the facts
  agent stores in the fact: the outcome and the totals bar, with the groups behind one disclosure; a fact written before that has none and shows no chart.
- Under an answer that cites a `count_votes` result of at least one vote, a chart of its view
  (`_count.html`, from `govbot.web.counts`): per party the share for and against on one bar
  (`parties`), per party the share of votes the same as the chosen party (`agreement`), a column
  per month, quarter or year with ◆ on a period with a change of group (`over_time`), or adopted
  and rejected per committee (`areas`). The bars are hidden from screen readers; the caption, a
  text alternative built in code, the party-line notes and a table carry the figures. Under it,
  the counted votes (the newest 500) with a link to each case page. The hidden history keeps a
  chart's figures without its vote list, so a reload redraws earlier charts and the vote list
  comes with the newest answer only. Past the history's 200 KB cap the oldest answers lose their
  charts first, then the oldest turns go, so the conversation itself always fits.
- Conversations live in the visitor's browser and in the request; the server stores none. Logs
  hold a request id, tool names, durations and error codes, not the question.
- A per-visitor limit (hashed IP, in memory) caps questions per hour, with the visitor's IP taken
  as the Client rule under "Public endpoints and self-hosting" describes.
- Errors reach the visitor in plain language with the reference id.
- The home page section "Just found" shows the five newest facts; `/{lang}/facts` shows the facts
  per day, newest day first, seven days a page, with a link to earlier days. Each fact has its
  headline, its text with footnote markers, its sources with title and date, and an "Ask more"
  link to `/{lang}/chat?q=...`, which opens the chat with a question about the fact filled in;
  the visitor sends it. Both pages read `facts.sqlite` read-only and show an empty state while
  it holds no facts.

### Facts agent

`govbot-facts --country nl --every 3600` runs every hour; without `--every` it runs once. A run
that fails, such as one that starts before the servers listen, is tried again after 60 seconds,
then after twice as long each time, up to the hour; the log names the error inside it. Like
the agent, it is a client of the country's own two MCP servers over streamable HTTP
(`GOVBOT_LAWS_URL`, `GOVBOT_PARLIAMENT_URL`; never those of its `member_of` packs), so every figure and source comes from the same contract as a chat
answer.

`facts.sqlite` (`GOVBOT_FACTS_DB`, default `data/facts.sqlite`) keeps the agent's state next to
the facts: the last day the votes were scanned through, and the last `refreshed_at` of the laws
index it handled.

1. Find new votes with `search_votes` from two days before the stored day up to today, page by
   page, because the source publishes some votes a day or two after they were cast. A vote seen
   before is skipped by its id. Read every row of `index_reports` in the laws index (read-only,
   path from `country.yaml`) with a `refreshed_at` after the stored one.
2. Pick candidates by rule:
   - **a law that came into force**: a law in a report's `laws_added` whose `version_date` is on
     or after the day of the previous report (for the first report, its own day), so a metadata
     change on an old version stays out, and amendments to laws already in force
     (`laws_updated`) leave room for votes;
   - **a vote on a bill**: a vote on a case of type `bill`;
   - **a close vote**: a motion or amendment adopted or rejected by ten seats or fewer
     (`|for - against| <= 10`).

   A vote whose outcome contradicts its seats (adopted without more seats for than against,
   or rejected with more) is left out: the source holds a few of those.

   For each candidate, call `get_vote` or `get_law` and keep the result; a law's table of
   contents is left out.
3. Store each candidate in `facts.sqlite`, unpublished, with the day it belongs to (country time
   zone): today. A candidate whose tool call fails is not stored, and the stored values do not
   move past it, so the next run tries it again.
4. Rank the unpublished candidates of the day: new laws in force first, then votes by the
   smallest margin (seats for minus seats against, as an absolute number), then the newest.
5. While fewer than five facts are published for the day, take the best-ranked candidate and
   write its fact in Dutch and English.
   - **A vote** is written by code from the vote's own data: "De Tweede Kamer heeft op 8
     december 2026 de motie van Jansen over {subject} aangenomen, met 76 stemmen voor en 74
     tegen [1]." and the headline "Kamer nam motie-Jansen over {subject} aan" (in English
     likewise). The submitters come from the case title; a bill with a short title in
     brackets is named by it ("het wetsvoorstel Belastingplan 2027"). The language model
     writes only the subject, a short noun phrase in each language (`prompts/subject.md`),
     which is checked: two to twelve words, no finite verb, no figure, source number, causal
     link or advice the title does not hold, and in Dutch only words of the title. A subject
     that fails is replaced by the title's own part after "over" (quoted in English),
     without case references in brackets such as "(32852, nr. 372)", and cut to about 60
     characters in the headline. For a motion or amendment whose `case.appreciation` the
     source gives, a fixed sentence follows, cited to the vote: "Het kabinet had de motie
     ontraden." / "The cabinet had advised against the motion." (and so on for Oordeel
     Kamer, Ontijdig, Overbodig and Verzocht motie aan te houden; another value is quoted as
     the source gives it).
   - **A law or a speech** is written by the language model from its tool results only
     (`prompts/facts.md`), and checked with the agent's citation check: every sentence ends
     with a marker, every marker points to a source of those results, every number occurs in
     the cited results, no word links a vote to what was said ("omdat", "daarom", "because"),
     the Dutch text is in the past tense and holds no common English words or "adopteerde",
     names no submitter as "het Kostić-c.s." and says nothing about the cabinet's advice, and
     no one-member group is named as a party ("Lid Keijzer"). A fact that fails is set aside
     with its reason and never published.

   A vote on a motion by the same members about the same subject as a vote published that
   day (a shared word of the subject) is set aside. Once five are published, the run makes no
   more model calls that day; the other candidates stay stored and unpublished. A fact is never
   published without a source.
6. **A speech in the debate**, only with `GOVBOT_FACTS_SPEECHES` on (default off: in a review
   of the first written facts, the turns found were mostly questions to the minister, not
   positions): when a vote is published, the agent looks in the debate in which
   the motion was submitted (`get_vote` → `debate.report_id`) with `search_speeches`, once for
   each of the two longest words of what the motion is about (the title after "over"). A turn
   counts when its speaker is a member, not the chair or a minister, of a party that voted for
   or against, it was said on or before the day of the vote, and its passage holds one of those
   words without reading out the motion itself ("verzoekt de regering", "constaterende dat"). The first such turn becomes a candidate
   of its own for the same day, ranked with its vote's margin, right after it. Without such a
   turn there is no speech fact.

**First run.** With an empty database the run looks back over the last seven days: it scans the
votes and the index reports of those days, files each candidate under the day of its vote or
report, and publishes up to five facts for each of those days. Later runs file what they find
under today. Every run publishes for today and for each day of the last seven that still holds
unpublished candidates and fewer than five facts, so a look back whose publishing failed is
finished by a later run.

**Dry run.** `govbot-facts --country nl --dry-run --days 7` does the first run on an empty
database in memory and prints the candidates and the written facts as JSON, for a review before
anything is published.

### Other MCP clients

Any MCP client can use the servers. A person using their own AI assistant can connect to the
public endpoints; a product or service that builds the servers in hosts them itself.

- **Local, over stdio**, after `git clone https://github.com/felixfaassen/govbot` and `pip install -e ./govbot` in a
  virtual environment with Python 3.12 (a package on PyPI comes later), with that environment's
  `bin` folder on the `PATH`, or the full path to each command in `command`:

  ```json
  {
    "mcpServers": {
      "govbot-laws":          { "command": "govbot-laws",       "args": ["--country", "nl"] },
      "govbot-parliament":    { "command": "govbot-parliament", "args": ["--country", "nl"] },
      "govbot-eu-laws":       { "command": "govbot-laws",       "args": ["--country", "eu"] },
      "govbot-eu-parliament": { "command": "govbot-parliament", "args": ["--country", "eu"] }
    }
  }
  ```

  Each laws server needs a built index (`govbot-laws-index --country nl build` and
  `govbot-laws-index --country eu build`); without it, `search_laws` returns `internal` and the
  other laws tools keep working from their sources. The Dutch parliament server counts votes over
  its own index (`govbot-parliament-index --country nl build`, refreshed hourly).

- **Public, over streamable HTTP**: the paths `/mcp/laws` and `/mcp/parliament` on the Govbot
  website, without an account, within the limit below. These are the country's own servers; the
  servers of the packs in its `member_of` (the EU's) have no public path and run locally or
  self-hosted.

The developers page lists the servers of `agent.default_servers()`, and a test checks that each
has its description, command and client settings there in both languages.

#### Public endpoints and self-hosting

The public endpoints serve individual use by citizens and journalists. A product or service that
builds Govbot in runs its own copy.

**Deployment.** Each server runs as one process, on a port reachable only inside the host
network. The website (`govbot-web`) serves `/mcp/laws` and `/mcp/parliament`: it applies the limit
below and streams each request through to `GOVBOT_LAWS_URL` or `GOVBOT_PARLIAMENT_URL`, the same
addresses its agent uses, with the MCP headers (`Content-Type`, `Accept`, `Mcp-Session-Id`,
`Mcp-Protocol-Version`, `Last-Event-ID`) and nothing else, such as cookies. The agent in the website
and the facts agent call the servers directly, so their calls never count against a visitor's
limit. The public deployment on Sliplane is in [deploy.md](deploy.md).

**Client.** The client is the IP address in `X-Forwarded-For`, taken only when the request comes
from an address in `GOVBOT_TRUSTED_PROXIES` (the reverse proxy), and then the rightmost entry,
which that proxy added. From any other address, the socket's peer address counts and the header
is ignored.

**Limit.** Per client (hashed IP, in memory, in the website process) and per server, counted in
tool calls (JSON-RPC `tools/call`; each one in a batch counts).
The laws server and the parliament server each count on their own, so a client gets up to 60 calls
an hour on each:

| Setting | Default | Meaning |
| --- | --- | --- |
| `GOVBOT_PUBLIC_LIMIT_HOUR` | 60 | Tool calls per client per hour |
| `GOVBOT_PUBLIC_LIMIT_DAY` | 300 | Tool calls per client per day |

The limit applies only to the website's `/mcp/*` paths; a self-hosted server has no limit.
`tools/list`, `initialize` and other messages do not count.

**Over the limit** the HTTP layer answers before MCP handles the request:

```http
HTTP/1.1 429 Too Many Requests
Retry-After: <seconds until the hour or day window frees a call>
Content-Type: application/json

{"error": "rate_limited",
 "message": "The public Govbot endpoints are for individual use. To build Govbot into a product or service, host the servers yourself.",
 "self_hosting": "/developers/self-hosting"}
```

`self_hosting` is the path of the self-hosting guide on the For developers page of the website,
which repeats the steps below.

**Self-hosting.** An integrator runs the same servers, from either:

- a clone of the repository: `git clone https://github.com/felixfaassen/govbot` and
  `pip install -e ./govbot` in a virtual environment with Python 3.12 (a package on PyPI comes
  later), then `govbot-laws --country nl --http --port 8001`
  and `govbot-parliament --country nl --http --port 8002`;
- the container image `ghcr.io/felixfaassen/govbot`, with the command `govbot-laws` or
  `govbot-parliament` and the same arguments, and a volume on `/data` for the laws index.

Before the first start, build the laws index with `govbot-laws-index --country nl build`, and run
`govbot-laws-index --country nl refresh` daily (cron or a scheduled container). A self-hosted copy
reaches the sources directly, under the same cache and one-request-per-host rules.

The server `instructions` carry the citation rule, so a client that follows them cites the sources
the same way the website does.

## Language-model provider

Two components call a language model: the agent and the facts agent. Both use one client that
speaks the OpenAI-compatible chat completions API with tool calling, which most providers and local
runtimes offer. The provider is a setting, with one default for both and an optional override per
component:

| Setting | Meaning |
| --- | --- |
| `GOVBOT_LLM_BASE_URL` | Base URL of the provider's OpenAI-compatible endpoint |
| `GOVBOT_LLM_MODEL` | Model name at that provider |
| `GOVBOT_LLM_API_KEY` | API key; read from the environment only |
| `GOVBOT_LLM_TIMEOUT` | Seconds per model call, default 60 |
| `GOVBOT_AGENT_LLM_*` | The same four settings for the agent only |
| `GOVBOT_FACTS_LLM_*` | The same four settings for the facts agent only |

Each component reads its own setting first and falls back to the `GOVBOT_LLM_*` value, per
setting. This lets a deployment run the chat on a fast model and the facts on a cheaper one, or put
both on one provider with four settings.

The public deployment uses `mistral-medium-3.5-128b` on Scaleway Generative APIs
(`GOVBOT_LLM_BASE_URL=https://api.scaleway.ai/v1`), which supports tool calling, set in its
service settings ([deploy.md](deploy.md)).

Changing provider is a change of these settings. The fixed question set (`govbot-eval`) runs
against the configured provider, so a switch shows its effect on correctness and citation before
it goes live. It calls a paid model, so it runs by hand and not in CI; the scoring code has unit
tests that do.
