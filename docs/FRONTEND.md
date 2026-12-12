# Web console: design and UX

The console (`frontend/`, React 18 + TypeScript + Vite) is served by nginx on port 3000 and talks to the API through the same origin (`/api/`). This document covers how it looks and behaves; the module structure is in [ARCHITECTURE.md](ARCHITECTURE.md#frontend-modules-frontendsrc).

## Design system

All visual decisions are CSS custom properties in `src/styles/tokens.css`, with a light set and a `[data-theme="dark"]` set. Components never use raw colours.

| Concern | Decision |
|---|---|
| Typography | **One typeface everywhere: Inter Variable**, bundled with the app (`@fontsource-variable/inter`), so every OS renders the same font and metrics. Numbers use tabular figures so columns of sizes, counts and durations align. |
| Scale | 12 / 13 / 14 (body) / 16 / 20 / 24 / 30 px type; 4 px spacing grid; 6–12 px radii. |
| Theme | Light and dark. The default follows the OS (`prefers-color-scheme`); the toggle is remembered. `public/theme-init.js` applies it before first paint, so there is no flash. |
| Components | `src/shared/ui/`: one `Button` (primary / secondary / ghost / danger; sm / md / lg; loading state), one `Field` wrapper for every input (label, hint, error, ids wired for screen readers), `Input`, `Select`, `Textarea`, `Checkbox`, `ChoiceGroup`, `Segmented`, `Tabs`, `Card`, `Stat`, `Progress`, `Dialog`, `Drawer`, `ConfirmDialog`, `Toast`, `Tooltip`, `InfoTip`, `EmptyState`, `Skeleton`, `Identifier`. Pages compose these; they do not style their own controls. |

## Colour-blind safety

Status colours come from the **Okabe–Ito palette** (distinguishable with protanopia, deuteranopia and tritanopia): green `#009E73` success, orange `#E69F00` warning, vermilion `#D55E00` danger, blue `#0072B2` info.

Colour is never the only signal. Every status is rendered by one component (`StatusBadge`) from one table (`shared/ui/Status.tsx`) as **icon + text label + colour**: for example a check mark and "Completed", or a triangle and "Failed". Lineage graph nodes are distinguished by **border style** as well as colour: ancestors dashed, the focus asset bold, descendants solid. The legend says so.

Measured WCAG 2.1 contrast (AA requires 4.5:1 for normal text):

| Text | Light | Dark |
|---|---|---|
| Body text on surface | 17.75 | 15.66 |
| Secondary text | 7.69 | 9.26 |
| Tertiary (least prominent) text | 5.79 | 6.64 |
| Status text on its tinted badge (lowest of the four) | 5.56 | 7.52 |
| Primary button label | 6.40 | 5.49 |

## Telling the user what is happening

- **Toasts** for every action that finishes or fails: upload started, finished or failed (with "Completed parts are kept, so you can resume"), processing complete or failed (with the run name and output count), workspace throttled, and so on. A toast can carry one action, such as "View details".
- **Activity centre** (bell in the top bar, with a count badge): every upload in progress with bytes, speed and time left (pause, resume, cancel), and recent processing runs. An upload settles to *Completed* only when its processing run finishes: the upload manager follows the same live event stream as the Processing page.
- **Live indicator**: the top bar shows whether the server-sent event stream is connected or reconnecting. Pages that show live data (overview, processing) update without a refresh.
- **Uploads keep running while you navigate**, and survive a reload: interrupted uploads are listed and can be resumed from the parts already stored.
- **Destructive actions** (delete an asset, cancel a run, throttle or suspend a workspace) go through a confirmation dialog that names the target. Enforcement actions also require a reason, which is written to the audit log.

## Never browse by guessing

- Every list says how much it shows: "Showing 60 of 66 assets", filter chips with a clear-all, and counts on tabs and in the processing status filter.
- Every page has a header with a one-line purpose. Longer explanations sit behind an **info icon** (`InfoTip`, works with mouse, touch and keyboard) so screens stay uncluttered.
- **Command palette (⌘K / Ctrl K)**: jump to any page or action, search assets by name (typo-tolerant and prefix matching, so "thumb" finds `thumbnail.webp`), or paste an asset UUID to open it.
- Deep links: `#/assets/<uuid>`, `#/lineage/<uuid>`, `#/pipelines/<uuid>` can be shared and survive reloads.
- Identifiers are shortened for display, with a copy button for the full value.
- Empty states say what to do next, and errors say what happened in plain words (for example "Network error: the server could not be reached").

## Responsive layout

One layout, three navigation modes, the same on every OS and browser:

| Width | Navigation | Notes |
|---|---|---|
| ≥ 1100 px | full sidebar | 4-column stat grid, master–detail views side by side |
| 768–1099 px | icon rail with tooltips | 2-column stat grid |
| < 768 px | drawer behind a menu button | stats in 2 compact columns; tables become labelled cards; run details stack; the closed drawer is hidden from keyboard and screen readers |

Checked by hand at 375 × 812 (phone), 768 × 1024 (tablet), 1280 × 800 and 1440 × 900 (laptop/desktop) on every page.

## Accessibility

Keyboard-reachable everything (visible focus ring only for keyboard focus), focus trapped in dialogs and drawers and returned afterwards, Escape closes overlays, `aria-live` toasts, labelled icon buttons, tooltips on focus, a skip link, and `prefers-reduced-motion` respected. The lineage graph supports keyboard pan and zoom and has a story view as a non-graphical alternative.

## Resilience and security in the browser

- Each page renders inside an error boundary: a failing view shows a "Try again" card instead of a blank console.
- The access token lives in `sessionStorage` (cleared with the tab). An ESLint rule blocks `localStorage` except for UI preferences.
- Strict Content-Security-Policy: scripts and styles from this origin only (no `unsafe-inline`), media only from this origin and the object store, `frame-ancestors 'none'`. Plus cross-origin isolation headers (COOP, COEP `credentialless`, CORP). Source maps are not shipped.
