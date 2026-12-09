# Schemas

The normative JSON Schemas of the tool contract, one file per tool and direction:
`<server>.<tool>.input.json` and `<server>.<tool>.output.json`, such as `laws.get_article.input.json`.
The servers advertise exactly these schemas, and the contract tests check that they do. The tools
are defined in [docs/architecture.md](../docs/architecture.md).
