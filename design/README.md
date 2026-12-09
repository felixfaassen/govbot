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

**decidim.org** (`vendor/tailwind.css`, added after the first review round asked for this style):

- Colours: white, light grey bands (`#f4f4f4`, gray-300), black type, one signal red
  `#e52d2e`.
- Type: Barlow (SIL OFL), bold headings and light large subheadings.
- Form: abstract geometric artwork beside the heading (hatched circles, dot grids, line
  grids, flat colour shapes), heavy 8 px side rules, outlined buttons with an arrow.

## What Govbot does with it

Eleven review rounds shaped the design. Round 1 was warm and friendly (paper background, rounded
cards, pill buttons, amber accents). Round 2 went to a museum and modern-art style after Decidim
(gallery white, ultramarine, an abstract artwork, wall labels). Round 3, this version, mixes the
two: friendly to use, with taste.

From round 1:

- Warm paper background with white rounded cards and pill-shaped buttons, inputs and filters.
- Sentence-case headings, a chat with question bubbles, amber step numbers and an amber call to
  action.

From round 2:

- Barlow for all text, with Barlow Condensed for the step numbers.
- Ultramarine `#1f36d6` as the signal colour. All three reference sites lead with red; Govbot
  leaves red out, so it reads as related and never as a copy.
- The hero artwork in Decidim's spirit (hatched circle, dot grid, line triangle, blue disc, a
  document, an amber disc) with a caption like a museum wall label.
- Room numbers per home section (01, 02), and a shape per kind of fact in a mono label
  (■ law, ● vote, ▲ debate), so the kind never depends on colour alone.

Round 4, from the third review:

- The hero shows a Govbot avatar in the same geometric style: a blue head with an amber
  antenna and ears, a body that is a document, and a speech bubble holding footnote 1. A small
  version of the head marks each answer in the chat.
- The home page names all that Govbot covers (decisions, debates, who said what, votes per
  party) and gets a section on the three ways to use it: follow politics, find the source of
  laws and decisions, and connect the MCP servers to your own AI model.

Round 5, asked by the user through the coordinator:

- **Logo.** The avatar's head is the logo mark, set beside the wordmark gov**bot** in the
  header of every screen and in the footer. The mark is [favicon.svg](favicon.svg), inlined in
  the pages as a decorative image (`aria-hidden`); the link text "govbot" is its text
  alternative. The same file is the favicon and the small avatar by each chat answer, so the
  logo, the favicon, the chat and the hero avatar form one identity. It stays legible at 16 to
  32 px: a blue head, two white eyes, an amber antenna.

Round 6, after "black and blue do not work well for contrast":

- Black never touches blue. The avatar and logo mark have a white face with blue eyes and
  smile, and no black outline. The wordmark "govbot" is one colour (ink).
- The "against" bars are burnt amber `#b45309` with dark stripes; the "for" bars stay blue. The
  bars are grouped under "for · 99 seats" and "against · 51 seats", so the vote reads without
  colour, next to the stripes, the summary sentence and the data table.

Measured contrast of the chart (WCAG 1.4.11 asks 3:1 for graphics, 1.4.3 asks 4.5:1 for text):

| Pair | Ratio |
| --- | --- |
| "for" bar `#1f36d6` on bar track `#eeebe3` / chart background `#f7f5f0` | 6.89 / 7.54 |
| "against" bar `#b45309` on bar track / chart background | 4.22 / 4.61 |
| White seat count on "for" / "against" bar | 8.21 / 5.02 |

Round 7, after round 6 asked for a sponsors page in the style of omarchy.org:

- A sponsors page in three parts: sponsored and hosted by Rebrave, powered by open data (the three Dutch
  sources), and supported by, with an open slot and a "become a sponsor" button.
- Round 9 (after round 8's large teal band read as too much) closes every page with a compact
  Rebrave line on the grey band `#eeebe3`: "Sponsored and hosted by" in black ink and the official Rebrave
  wordmark SVG, unchanged, in Rebrave Dark Blue `#303841`. It links to the sponsors page; on the
  sponsors page the same band is the sponsor section. No payoff, no lockup, no teal. Round 10 renamed "incubated by" to "sponsored by": Rebrave sponsors and hosts Govbot.
- Round 11 made the chat a conversation: each message sits in a row with an avatar, Govbot
  (the logo mark) on the left and you on the right ([img/avatar-you.svg](img/avatar-you.svg), an
  ink person on amber). Round 12 swapped your black bubble for soft amber `#ffeab0` with ink text
  (15.8:1), so your side matches your avatar and nothing black remains in the conversation). The avatars are decorative; the "Govbot" and "You" labels in the
  bubbles carry the names.
- Contrast on the grey band: ink text 15.8:1, wordmark 9.97:1, secondary text 6.49:1.

| Token | Value | Role | Related to |
| --- | --- | --- | --- |
| `--gov-paper` | `#f7f5f0` | page | PublicSpaces WildSand `#f4f4f4`, warmer |
| `--gov-surface` | `#ffffff` | cards, answers | Decidim and Waag white |
| `--gov-band` | `#eeebe3` | steps and composer bands | Decidim's grey hero, warmer |
| `--gov-ink` | `#111114` | text, question bubbles, "against" bars | Waag dark `#121216` |
| `--gov-ink-soft` | `#52525b` | secondary text | |
| `--gov-accent` | `#1f36d6` | buttons, links, focus, "for" bars, art | own |
| `--gov-accent-ink` | `#1a2db3` | link text | own |
| `--gov-highlight` | `#ffc94a` | logo, heading marker, step numbers, call to action | Waag learn `#f6a500`, PublicSpaces `#fcb900` |
| `--gov-against` | `#b45309` | "against" bars in charts | burnt version of the amber |

**Type.** Barlow (400, 500, 700) and Barlow Condensed 600, both SIL OFL and self-hosted in
`fonts/` with their licence. Geomanist, Maax and Waax are commercial and are left out. Mono text
uses the system monospace.

**Contrast.** Every text colour pair passes WCAG 2.2 AA (4.5:1). The "against" bars carry a
stripe pattern so the chart does not rely on colour alone.

## Chart example

The chat screen shows the answer to "How did the parties vote on the motion on open data?":
a summary sentence as the text alternative, the bar chart (hidden from screen readers), a data
table under "View the figures as a table", and the source footnote.

## Accessibility check

```sh
npx pa11y-ci --config design/.pa11yci.json
```

Runs WCAG2AA over all eight screens from the repository root.
