# Adding or changing a country pack

You are adding or changing a country pack: a folder under `countries/` that connects Govbot's
`laws` and `parliament` servers, and optionally its `council` server, to one country's official
sources.

## Read first

- [docs/architecture.md](../docs/architecture.md): the sections Tool contract, Sources, Errors and
  Country pack.
- The `nl` pack in `countries/nl/`, the worked example.
- [docs/sources-nl.md](../docs/sources-nl.md), the form your sources document follows.

`src/govbot/core/adapters.py` holds the `LawsAdapter`, `ParliamentAdapter` and `CouncilAdapter`
protocols; `countries/nl/laws.py`, `countries/nl/parliament.py` and `countries/nl/council.py`
implement them.

## Files of a pack

- `country.yaml`: configuration; the core refuses to start on an unknown key or a missing value.
  The optional keys are `member_of` (the union packs the country belongs to, such as `eu`),
  `laws.extra_tools` (such as `search_transpositions`), `parliament.skip_tools` (tools without
  data yet), `parliament.files.hosts`,
  `parliament.index.path` (a votes index for `count_votes`), `council` (the section of a council
  server, for municipalities, provinces and water boards) and `links.pattern_only`.
- `__init__.py`, and `laws.py` and `parliament.py`, each with a class `Adapter(config, http)`:
  every request goes through `http.get(...)` (the core's `SourceClient`), every source entry through
  `govbot.core.sources.make_source(...)`, and every failure is one of the exceptions in
  `govbot.core.errors`.
  A laws `Adapter` may set `descriptions`, a dict of tool name to text, to word a tool for its own
  sources.
- `council.py`, only with a `council` section: a class `Adapter(config, http)` for the tools of
  "Tool contract: `council`", under the same rules as `laws.py` and `parliament.py`. The
  `council` server kind is the one core change made for local government (issue #15); a pack
  adds its council adapter within its own folder.
- `eu.py`, only for a member of the EU (`member_of: [eu]`): what the `eu` pack needs to resolve
  the country's transposition measures; see the end of "`country.yaml`" in the architecture
  document and `countries/nl/eu.py`.
- `examples.yaml`: a list of calls, each with `server`, `tool`, `args` and either `expect` (fields
  of the result, dotted paths allowed) or `expect_in_results` (fields of at least one item in
  `results`). The law ids the examples name are the laws of the test index for `search_laws`.
  A dotted path can index a list, such as `parties.0.abbreviation`.
  For a tool the country has no source for, an example carries `expect_error: not_found` in place
  of `expect`.
- `fixtures/`: recorded responses, `<host>/<sha1 of "GET <url>">.http`, and `today.txt`, the day
  of the recording, which offline runs use as today so the request URLs match.

## Steps

1. Copy `countries/_template/` to `countries/<code>/` and fill in `country.yaml`.
2. Find the country's official sources for laws and parliament. Verify each endpoint with a real
   request and write it down in `docs/sources-<code>.md`, with the request, the licence and the
   public link for readers.
3. Write `examples.yaml` first: ten or more calls per server with expected ids, taken from the
   live sources.
4. Implement the adapters until `pytest tests/contract --country <code> --record` passes, then
   commit the recorded fixtures.
5. Check that `pytest tests/contract --country <code>` passes offline.

The contract tests are the definition of done. A failing test names the rule and the section of
the architecture document that defines it.

## Rules

- Change only `countries/<code>/` and `docs/sources-<code>.md`. A pack never changes the core,
  the tools or the schemas; a need that does goes to an issue.
- Use only endpoints verified with a request, and record fixtures from the live source.
- A source that needs an account or a paid licence is listed in the sources document and left out
  of the adapter.
- A tool the country has no source for raises `NotFound` for ids and returns an empty result with
  the searched collection as source; `docs/sources-<code>.md` says which tools this applies to.
