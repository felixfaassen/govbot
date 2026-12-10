# Security policy

## Report a vulnerability

Report a vulnerability through GitHub private vulnerability reporting: open the
[Security tab](https://github.com/felixfaassen/govbot/security) and choose **Report a
vulnerability**. Never report it in a public issue, pull request or discussion.

Include:

- what the problem is and what an attacker could do with it;
- where it is: the page or URL, the MCP server and tool, or the file and line;
- the steps to reproduce it, or a proof of concept;
- the version or commit you tested.

## What to expect

- An acknowledgement within a few working days.
- An assessment and, if the report holds, a plan for the fix.
- A fix in a release, with credit in the advisory unless you prefer otherwise.

## Supported versions

The latest release and `main`. Older releases get no fixes.

## Scope

- the website at [gov-bot.org](https://gov-bot.org);
- the MCP servers `laws` and `parliament`, public or self-hosted;
- the container image `ghcr.io/felixfaassen/govbot`.

The official sources Govbot reads, and the language model provider, are out of scope: report a
problem there to their owners.
