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

## What Govbot does with it

Govbot keeps the shared spirit: a calm light background, near-black type, pill labels, one
strong accent and a colour per kind of fact. The palette is its own: a deep teal accent in the
space between Waag's teal and PublicSpaces' green, an amber marker, and a warm paper background.
Both reference sites lead with red; Govbot uses no red at all.

| Token | Value | Role | Related to |
| --- | --- | --- | --- |
| `--gov-paper` | `#f5f3ee` | page background | PublicSpaces WildSand `#f4f4f4`, warmer |
| `--gov-ink` | `#15151b` | text | Waag dark `#121216` |
| `--gov-accent` | `#0b6e69` | buttons, links, "law" label, "for" in charts | Waag code `#2fb6bc`, PublicSpaces GreenHaze `#009261` |
| `--gov-highlight` | `#ffc94a` | logo marker, step numbers, call to action | Waag learn `#f6a500`, PublicSpaces `#fcb900` |
| `--gov-vote` | `#5b3a9e` | "vote" label | Waag life `#522e90` |
| `--gov-debate` | `#a8460a` | "debate" label, "against" in charts | own |

**Type.** Uncut Sans for text and Martian Mono for labels, dates and footnote numbers: the two
open-licence (SIL OFL) faces in the PublicSpaces stack. Geomanist, Maax and Waax are commercial and
are left out. The screens fall back to the system sans until milestone 5 self-hosts the two fonts.

**Contrast.** Every text colour pair passes WCAG 2.2 AA (4.5:1); white on each label colour and
on the accent passes as well. The "against" bars carry a stripe pattern so the chart does not
rely on colour alone.

## Chart example

The chat screen shows the answer to "How did the parties vote on the motion on open data?":
a summary sentence as the text alternative, the bar chart (hidden from screen readers), a data
table under "View the figures as a table", and the source footnote.

## Accessibility check

```sh
npx pa11y-ci --config design/.pa11yci.json
```

Runs WCAG2AA over all six screens from the repository root.
