# Govbot visual design

Static screens for milestone 5 (website with chat) and the chart example for milestone 7.
Plain HTML and CSS; open any file in a browser.

| Screen | Dutch | English |
| --- | --- | --- |
| Home | [nl/home.html](nl/home.html) | [en/home.html](en/home.html) |
| Chat, with source footnotes and the votes-per-party chart | [nl/chat.html](nl/chat.html) | [en/chat.html](en/chat.html) |
| Facts | [nl/facts.html](nl/facts.html) | [en/facts.html](en/facts.html) |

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

**decidim.org** (`vendor/tailwind.css`, added after the first review round asked for this style):

- Colours: white, light grey bands (`#f4f4f4`, gray-300), black type, one signal red
  `#e52d2e`.
- Type: Barlow (SIL OFL), bold headings and light large subheadings.
- Form: abstract geometric artwork beside the heading (hatched circles, dot grids, line
  grids, flat colour shapes), heavy 8 px side rules, outlined buttons with an arrow.

## What Govbot does with it

The first review round asked for a modern, clean design with museum and modern-art vibes in the
style of Decidim, keeping the structure and features. Govbot now works like a gallery: white
walls, black type and hairlines, one signal colour, and an abstract artwork with a wall label.

- **Signal colour.** Ultramarine `#1f36d6`, a nod to modern-art blue. All three reference sites
  lead with red; Govbot leaves red out, so it reads as related and never as a copy.
- **Wall labels.** Fact cards are museum labels: a black top rule, a mono caption with a shape
  per kind (■ law, ● vote, ▲ debate), the headline and a link. The shape carries the meaning,
  so colour alone never does.
- **Rooms.** Home sections carry room numbers (01, 02) in mono, as in an exhibition.
- **Artwork.** The hero holds an SVG composition in Decidim's spirit (hatched circle, dot grid,
  line triangle, blue disc, a black document) with a caption like a museum label.
- **Rules.** Thick 8 px rules mark the answer (blue) and the steps (black), after Decidim.

| Token | Value | Role | Related to |
| --- | --- | --- | --- |
| `--gov-paper` | `#ffffff` | page | Decidim and Waag white |
| `--gov-band` | `#f2f1ee` | hero, steps and composer bands | Decidim hero grey, PublicSpaces WildSand `#f4f4f4` |
| `--gov-ink` | `#0d0d0d` | text, rules, "against" bars | Waag black, Decidim black |
| `--gov-ink-soft` | `#545454` | secondary text | |
| `--gov-accent` | `#1f36d6` | buttons, links, focus, "for" bars, art | own |
| `--gov-accent-ink` | `#1a2db3` | link text | own |

**Type.** Barlow for text and Barlow Condensed 600 in capitals for display headings, both SIL
OFL and self-hosted in `fonts/` with their licence. Geomanist, Maax and Waax are commercial and
are left out. Mono text uses the system monospace.

**Contrast.** Every text colour pair passes WCAG 2.2 AA (4.5:1); the lowest is 6.7:1. The
"against" bars carry a stripe pattern so the chart does not rely on colour alone.

## Chart example

The chat screen shows the answer to "How did the parties vote on the motion on open data?":
a summary sentence as the text alternative, the bar chart (hidden from screen readers), a data
table under "View the figures as a table", and the source footnote.

## Accessibility check

```sh
npx pa11y-ci --config design/.pa11yci.json
```

Runs WCAG2AA over all six screens from the repository root.
