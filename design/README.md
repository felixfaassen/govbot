# Govbot visual design

Static screens for milestone 5 (website with chat) and the chart example for milestone 7.
Plain HTML and CSS; open any file in a browser.

| Screen | Dutch | English |
| --- | --- | --- |
| Home | [nl/home.html](nl/home.html) | [en/home.html](en/home.html) |
| Chat, with source footnotes and the votes-per-party chart | [nl/chat.html](nl/chat.html) | [en/chat.html](en/chat.html) |
| Facts | [nl/facts.html](nl/facts.html) | [en/facts.html](en/facts.html) |
| Sponsors (sponsored by, powered by, supported by) | [nl/sponsors.html](nl/sponsors.html) | [en/sponsors.html](en/sponsors.html) |

Screenshots at 1440 px (desktop) and 390 px (mobile) are in [screenshots/](screenshots/).
Design tokens are in [tokens.css](tokens.css); components in [style.css](style.css).

All figures, facts and the motion are sample data, except the two law references in the chat
(Grondwet article 10, BWBR0001840; Uitvoeringswet AVG, BWBR0040940).

## What came from the reference sites

Fetched on 9 December 2026 with `curl` from the home pages and their linked stylesheets.

**publicspaces.net** (`wp-content/themes/tailpress/css/publicspaces.css`, which imports
`cdn.publicspaces.net/web/theme/latest/style.css`, plus a `:root` block in the HTML):

- Colours: `--publicspaces: #E1231E` (red, the site's foreground), `--WildSand: #F4F4F4`
  (background), `--MineShaft: #3C3C3C`, `--GreenHaze: #009261`, `--BondiBlue: #0091B9`;
  amber `#fcb900` among the block colours.
- Type: Geomanist (headings and body, light 300 and regular 400), Uncut Sans, Martian Mono.
- Form: black and white base, a single strong accent, pill-shaped tags, large light headings.

**waag.org** (`_next/static/chunks/196uwt5t3j6u7.css`):

- Colours: black `#000` and white `#fff` as base, dark mode `#121216`, light grey `#e6e6e6`,
  and four theme accents: code `#2fb6bc` (teal), learn `#f6a500` (amber), life `#522e90`
  (purple), make `#da0812` (red).
- Type: Maax and Waax (both commercial).
- Form: colour per theme, strong black type, cards with a label.

**decidim.org** (`vendor/tailwind.css`):

- Colours: white, light grey bands (`#f4f4f4`, gray-300), black type, one signal red
  `#e52d2e`.
- Type: Barlow (SIL OFL), bold headings and light large subheadings.
- Form: abstract geometric artwork beside the heading (hatched circles, dot grids, line
  grids, flat colour shapes), heavy 8 px side rules, outlined buttons with an arrow.

## The design

Friendly to use, with the taste of a modern-art museum.

- **Base.** Warm paper background, white rounded cards, pill-shaped buttons, inputs and filters,
  sentence-case headings. From the friendly side: amber step numbers and an amber call to
  action.
- **Type.** Barlow for all text, Barlow Condensed for the step numbers.
- **Signal colour.** Ultramarine `#1f36d6`. All three reference sites lead with red; Govbot
  leaves red out, so it reads as related and never as a copy. Black never touches blue.
- **Artwork.** The hero shows the Govbot avatar in Decidim's geometric style (hatched circle,
  dot grid, line triangle): a blue head with a white face, amber antenna and ears, a body that
  is a document, and a speech bubble holding footnote 1. A caption reads like a museum wall
  label.
- **Logo.** The avatar's head is the logo mark beside the wordmark gov**bot**. It is one file,
  [favicon.svg](favicon.svg): the favicon, the logo in header and footer (an `img` with empty
  alt; the link text "govbot" names it) and Govbot's avatar in the chat. It stays legible at
  16 to 32 px.
- **Home.** Room numbers per section (01, 02), the three ways to use Govbot (follow politics,
  find the source of laws and decisions, connect the MCP servers to your own AI model), and a
  shape per kind of fact in a mono label (■ law, ● vote, ▲ debate), so the kind never depends on
  colour alone.
- **Chat.** A conversation: Govbot on the left with its avatar in a white bubble, you on the
  right with your avatar ([img/avatar-you.svg](img/avatar-you.svg), an ink person on amber) in a
  soft amber bubble. The avatars are decorative; the "Govbot" and "You" labels carry the names.
  Each answer has numbered footnotes and a "view the source" button per source.
- **Sponsors.** A page in three parts: sponsored and hosted by Rebrave, powered by open data
  (the three Dutch sources), and supported by, with an open slot and a "become a sponsor"
  button. Every page closes with a compact Rebrave line on the grey band: "Sponsored and hosted
  by" and the official Rebrave wordmark SVG, unchanged, in Rebrave Dark Blue `#303841`, linking
  to the sponsors page. On the sponsors page that band is the sponsor section itself, so the
  page has no closing line.

| Token | Value | Role | Related to |
| --- | --- | --- | --- |
| `--gov-paper` | `#f7f5f0` | page, chart background | PublicSpaces WildSand `#f4f4f4`, warmer |
| `--gov-surface` | `#ffffff` | cards, Govbot's answers | Decidim and Waag white |
| `--gov-band` | `#eeebe3` | steps, composer and Rebrave bands, bar track | Decidim's grey hero, warmer |
| `--gov-ink` | `#111114` | text, CTA band, active filter | Waag dark `#121216` |
| `--gov-ink-soft` | `#52525b` | secondary text | |
| `--gov-accent` | `#1f36d6` | buttons, links, focus, "for" bars, art | own |
| `--gov-accent-ink` | `#1a2db3` | link text | own |
| `--gov-highlight` | `#ffc94a` | logo, heading marker, step numbers, call to action, your avatar | Waag learn `#f6a500`, PublicSpaces `#fcb900` |
| `--gov-question` | `#ffeab0` | your chat bubble | the amber, softened |
| `--gov-question-line` | `#f2cf6b` | its border | |
| `--gov-against` | `#b45309` | "against" bars in charts | burnt version of the amber |

**Type.** Barlow (400, 500, 700) and Barlow Condensed 600, both SIL OFL and self-hosted in
`fonts/` with their licence. Geomanist, Maax and Waax are commercial and are left out. Mono text
uses the system monospace.

**Contrast.** Every text colour pair passes WCAG 2.2 AA (4.5:1). Measured:

| Pair | Ratio |
| --- | --- |
| "for" bar `#1f36d6` on bar track `#eeebe3` / chart background `#f7f5f0` (1.4.11, 3:1) | 6.89 / 7.54 |
| "against" bar `#b45309` on bar track / chart background (1.4.11, 3:1) | 4.22 / 4.61 |
| Seat count, ink on chart background | 17.3 |
| Your bubble: ink text / "You" label `#52525b` on `#ffeab0` | 15.8 / 6.5 |
| Rebrave line on `#eeebe3`: ink text / wordmark / secondary text | 15.8 / 9.97 / 6.49 |

## Chart example

The chat screen shows the answer to "How did the parties vote on the motion on open data?":
a summary sentence as the text alternative, the bar chart (hidden from screen readers), a data
table under "View the figures as a table", and the source footnote. The bars are grouped under
"for · 99 seats" and "against · 51 seats", the "against" bars carry dark stripes, and each
seat count sits in ink after its bar, so the bar length is exact and the vote reads without
colour.

## Accessibility check

```sh
npx pa11y-ci --config design/.pa11yci.json
```

Run it from the repository root: the config lists the screens as paths relative to it. It
checks all eight screens against WCAG2AA.
