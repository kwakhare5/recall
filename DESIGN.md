# Recall — Design System

Calm, editorial, high-trust UI. Minimal chrome, warm paper canvas, crisp white surfaces, ink typography, and amber reserved strictly for items that need human attention. All UI text is **lowercase by default** (proper nouns and acronyms stay natural).

---

## 1. Color Tokens

### Surfaces
| Token | Hex | Role |
|---|---|---|
| `--bg-canvas` | `#FAF9F5` | Page background |
| `--bg-surface` | `#FFFFFF` | Primary cards, inputs, modals |
| `--bg-subtle` | `#F4F2EC` | Icon wells, callouts, toggle track, hover states |
| `--bg-highlight` | `#FDF6E3` | Attention wash for review rows and text highlights |

### Borders & Lines
| Token | Hex | Role |
|---|---|---|
| `--border-subtle` | `#ECEAE3` | Row dividers, inner hairlines, timeline tracks |
| `--border-default` | `#DFDCD2` | Card outlines, inputs, secondary buttons, keycaps |
| `--border-inactive` | `#BDB8AC` | Superseded nodes and connector lines |

### Text & Ink
| Token | Hex | Role |
|---|---|---|
| `--text-primary` | `#161614` | Headings, active content, primary buttons, active nodes |
| `--text-secondary` | `#5C5A54` | Subtitles, descriptions, lane labels |
| `--text-muted` | `#8F8C83` | Inactive/superseded content, metadata, placeholders |
| `--text-on-dark` | `#FFFFFF` | Text on primary dark buttons |

### Semantic (Attention Only)
| Token | Hex | Role |
|---|---|---|
| `--amber-text` | `#8A5A12` | Text inside attention / conflict / replacement pills |
| `--amber-line` | `#C79A3F` | Conflict branches, junction dots, left accent bars |
| `--amber-bg` | `#FDF2D6` | Background for pills and inline source highlights |

*Color rule: no decorative green, blue, purple, or red. Active is **ink**, superseded is **muted grey**, needs-review is **amber**.*

---

## 2. Typography

**Font family:** `Figtree` via `next/font/google` (weights `400`, `500`, `600`, `700`).

```ts
import { Figtree } from "next/font/google";

const figtree = Figtree({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-figtree",
});
```

### Casing Rule
- Use **lowercase** for our own UI labels, navigation, buttons, section headers, lane labels, status pills, toggles, and copy.
- Keep **original capitalization** for proper nouns, product names, brands, people, and technical acronyms/terms (e.g., `GitHub`, `API`, `PR`, `URL`, `Slack`, `Postgres`, `Redis`, `JWT`).
- Never apply `text-transform: uppercase`.

### Type Scale
| Role | Size | Weight | Line Height | Tracking | Color |
|---|---|---|---|---|---|
| Brand mark | `15px` | `600` | `1.2` | `-0.01em` | `--text-primary` |
| Page / card title | `24px` | `600` | `1.25` | `-0.025em` | `--text-primary` |
| Primary item (active) | `15px` | `500` | `1.45` | `-0.01em` | `--text-primary` |
| Primary item (inactive) | `15px` | `400` | `1.45` | `-0.01em` | `--text-muted` + `line-through` |
| Body / raw source text | `15px` | `400` | `1.65` | `0` | `--text-primary` |
| Callout quote | `16px` | `600` | `1.4` | `-0.01em` | `--text-primary` |
| Metadata | `13px` | `400` | `1.4` | `0` | `--text-muted` |
| Section / lane label | `12px` | `500` | `1.2` | `0.01em` | `--text-muted` (lowercase) |
| Button / toggle / pill | `13px` | `500` | `1` | `0` | context |
| Footer note | `12.5px` | `400` | `1.4` | `0` | `--text-muted` |

---

## 3. Layout, Spacing & Shape

- **Container:** Single centered column. Main card `max-width: 720px`, search bar `max-width: 640px`, outer horizontal padding `24px`.
- **Top bar:** Full width, `64px` height, logo left, primary action right.
- **Spacing rhythm:** `48px` top bar to search → `24px` search to card → `28px 32px` card padding → `16px 0` row padding → `24px` section gap.
- **Border radius:**
  - Card: `16px`
  - Search / input: `12px`
  - Primary CTA & segmented toggle: `9999px`
  - Secondary buttons & icon wells (`32×32px`): `8px`
  - Status pills: `6px`
  - Text highlights: `4px`
- **Shadows (warm, low-contrast):**
  - Card: `0 1px 2px rgba(22, 22, 20, 0.04), 0 8px 24px rgba(22, 22, 20, 0.04)`
  - Search: `0 2px 10px rgba(22, 22, 20, 0.04)`
  - Active toggle item: `0 1px 2px rgba(22, 22, 20, 0.08)`

---

## 4. Core Primitives

- **Top bar:** Rounded-square logo mark (`24×24px`, radius `6px`, `#161614` with centered `6px` dot) + lowercase wordmark on left; single dark pill CTA on right.
- **Search input:** `52px` height, white surface, `1px` default border, leading search icon, lowercase placeholder, optional trailing keyboard hint keycap.
- **Segmented toggle:** Subtle track (`padding: 3px`, full pill), active segment white with soft shadow, inactive transparent muted text. Lowercase labels.
- **List row:** Optional `32×32px` icon well left, primary line + metadata line stacked, `1px` subtle bottom divider. Superseded rows use muted text + strikethrough.
- **Review row:** Default white surface with inline accept/edit actions. Items that affect existing state use `--bg-highlight` wash + `3px` left `--amber-line` bar + inline amber pill + keep-both action.
- **Source highlight:** Original text verbatim with exact supporting span wrapped in `--amber-bg` (`padding: 1px 4px`, radius `4px`).
- **Status pill:** `12px`–`13px`, medium weight, lowercase, `6px` radius. Neutral (`--bg-subtle` / `--text-secondary`) for active/count states; amber (`--amber-bg` / `--amber-text`) for conflicts and replacements.

---

## 5. Lineage Visualization Pattern

Clean horizontal swimlanes ordered by time—never a free-floating node graph.

- **Lanes:** One horizontal track per category, lowercase label left-aligned (`88px` width), hairline `#ECEAE3` extending right.
- **Time axis:** Bottom hairline with evenly spaced ticks and lowercase labels; node `x` maps proportionally to actual timestamp.
- **Nodes (`8px` circles):**
  - Active: solid `#161614`
  - Superseded: white fill, `1.5px solid #BDB8AC`
  - Branch/conflict junction: `5px` solid `#C79A3F`
- **Connectors:**
  - Supersede edge: `1.25px` curved `#BDB8AC` arc below the track with subtle arrowhead (`superseded → active`).
  - Conflict fork: `1.25px` `#C79A3F` bezier branches splitting to each competing active node, paired with a compact amber pill.
- **Interactions:** Click any node to open its source proof. Hover highlights the connected chain and dims unrelated lanes to `45%` opacity.

---

## 6. Tailwind v4 Theme

```css
@theme inline {
  --font-sans: var(--font-figtree), "Figtree", system-ui, sans-serif;

  --color-canvas: #faf9f5;
  --color-surface: #ffffff;
  --color-subtle: #f4f2ec;
  --color-highlight: #fdf6e3;

  --color-line-subtle: #eceae3;
  --color-line: #dfdcd2;
  --color-line-inactive: #bdb8ac;

  --color-ink: #161614;
  --color-ink-secondary: #5c5a54;
  --color-ink-muted: #8f8c83;

  --color-amber-text: #8a5a12;
  --color-amber-line: #c79a3f;
  --color-amber-bg: #fdf2d6;
}
```
