# Web console: design and UX

The console (`frontend/`, React 18 + TypeScript + Vite) is served by nginx on port 3000 and talks to the API through the same origin (`/api/`). This document covers how it looks and behaves, and how that is tested; the module structure is in [ARCHITECTURE.md](ARCHITECTURE.md#frontend-modules-frontendsrc).

Everything the console shows comes from the API. There is no mock or sample data in the shipped bundle: an empty workspace shows empty states, not placeholders.

## Design system

All visual decisions are CSS custom properties in `src/styles/tokens.css`, with a light set and a `[data-theme="dark"]` set. Components never use raw colours.

The look follows the product's Figma design (four desktop frames: overview, asset browser, lineage graph, pipeline and upload console).

| Concern | Decision |
|---|---|
| Palette (light, the default) | navy sidebar `#0F1A2B` beside a light grey-green canvas `#F4F6F5`, white cards with `#E1E6E3` borders, text `#0F1A2B`, deep-green primary `#0E5E3E` (hover `#0B5135`), soft green `#E2F2EA`; the active nav icon is `#3DD68C` |
| Palette (dark) | the same identity on navy: canvas `#0B111C`, surface `#111927`, raised `#172133`, border `#233044`, primary `#157A4F`, green text `#6EDBA4` |
| Typography | **Verdana** everywhere, data values included. It is a system font on macOS, Windows and iOS, so the app ships no font files and makes no font requests; Linux and Android fall back to DejaVu Sans, then the system sans-serif. Verdana has two weights, so text is either regular or bold. Numbers use tabular figures where the font supports them. |
| Spacing and shape | 8 px grid (`--space-2` = 8 px) with a 4 px half-step for dense UI; radii 6 / 8 / 10 / 14 px; flat surfaces (1 px borders, almost no shadow) |
| Theme | Light by default, matching the design. Dark is a toggle (top bar, user menu, command palette) and is remembered; "system" is honoured if stored. `public/theme-init.js` applies the theme before first paint, so there is no flash. |
| Deliberate differences from the mock-up | The mock-up's figures ("3,840 RPS", "99.94% SLA", "124,840 assets") are illustrative. The console shows only real API data, so the top bar has the live-connection pill and search, not invented throughput or SLA pills. The product name is unchanged. |
| Components | `src/shared/ui/`: `Button`, `IconButton`, `Field` (label, hint, error, ids wired for screen readers), `Input`, `Select`, `Checkbox`, `ChoiceGroup`, `Segmented`, `Tabs`, `Card`, `Stat`, `Meter`, `Progress`, `Dialog`, `Drawer`, `ConfirmDialog`, `Toast`, `Tooltip`, `InfoTip`, `EmptyState`, `Skeleton`, `StatusBadge`, `Identifier`, `ErrorBoundary`, charts. Pages compose these; they do not style their own controls. |

### Status colours and contrast

Status colours are green (healthy, available), amber (warning, near a limit), red (failed, over a limit), blue (in progress) and lavender (upstream lineage). Colour is never the only signal: `StatusBadge` always renders **icon + text + colour** from one table (`shared/ui/Status.tsx`), and lineage nodes also differ by border style (ancestors dashed, focus bold, descendants solid).

Contrast computed from the tokens (WCAG; AA needs 4.5:1 for normal text):

| Text | Light | Dark |
|---|---|---|
| Body text on surface / canvas | 17.46 / 16.08 | 15.66 / 16.80 |
| Secondary text on surface | 9.00 | 10.66 |
| Muted (tertiary) text on surface / canvas | 5.84 / 5.38 | 6.65 / 7.14 |
| Link and primary text on surface | 7.30 | 10.34 |
| Status text on its tinted badge (success / warning / danger / info / lavender) | 6.06 / 6.37 / 5.59 / 5.61 / 5.45 | 8.99 / 9.49 / 7.71 / 7.53 / 8.67 |
| White label on primary button | 7.81 | 5.35 |
| Muted sidebar text on navy | 5.88 | 6.41 |

## Shell

- **Sidebar** in sections (Workspace, Platform, Account). It collapses to an icon rail with tooltips (the choice is remembered) and becomes a drawer below 768 px. The nav landmark is labelled "Main".
- **Breadcrumbs**: an ordered list ("Workspace › Assets › Asset 3f2a…"); the middle crumb links back to the list.
- **Command palette** (⌘K / Ctrl K): jump to any page or action, search assets by name (typo-tolerant prefix search), or paste a UUID to open it. The trigger's accessible name is its visible text, and the shortcut is announced via `aria-keyshortcuts`.
- **Activity centre** (bell with count): uploads in flight with speed and time left (pause, resume, cancel), and recent processing runs.
- **Live indicator**: a pill showing whether the event stream is connected (green), reconnecting (amber) or offline (grey); the colour is never the only signal, the label says it.
- **User menu**: a WAI-ARIA menu button (arrow keys, Home/End, Escape), with Account & security, the theme, sign out and sign out everywhere.
- Every page is a lazily loaded chunk (2.6–10.2 KB gzipped), rendered inside an error boundary with a skeleton while it loads.

## Pages

| Page | What it offers |
|---|---|
| **Overview** | KPIs from the API (assets, storage used, processing now, completed in the last hour), assets by status, the workspace's quota meters and enforcement state, recent runs. No invented numbers: a metric the API does not report is not shown. |
| **Assets** | Grid or list (virtualised), search with field filters (`robot:arm-01`), type and status filters, and server-side **sort** (newest, oldest, largest, smallest, name A–Z / Z–A) that survives paging. Checkbox selection with a **bulk bar**: process, copy IDs, export CSV (RFC 4180, guarded against spreadsheet formula injection) and delete with confirmation. Failed items stay selected so they can be retried. A details drawer is deep-linkable (`#/assets/<id>`). |
| **Upload** | Guided multi-file flow (up to 50 files, 10 GiB each). Files are grouped by kind (video, image, other), and each group shows the processing profiles that make sense for it, as cards. Optional batch tags sit behind a collapsed **Add tags to this batch** toggle in the Files step, so the flow is two steps (files, then processing). The toggle shows how many tags are set. It stays open while a tag is invalid, so nothing that blocks the upload is ever hidden. Tags can also be edited per asset later. Two files transfer at once, each in parallel parts; the rest wait in line, visibly. Uploads keep running while you navigate and survive a reload. An upload that finished elsewhere (another tab, or a lost response) is adopted instead of re-sent. An expired or closed upload says so and offers **Start again**, instead of a Resume that cannot work. |
| **Processing** | Master–detail: runs with status filters on the left; the selected run's stages, logs, outputs and actions (cancel, retry) on the right. Everything updates live from the event stream, without polling or reloads. |
| **Lineage** | Three views of one asset's lineage: **Story** (plain-language chain), **Tree** (two accessible trees, "Made from" and "Produced from it", searchable, with a live match count), and **Graph** (zoom, pan, fit, keyboard-operable). In the tree, an asset reachable by two paths appears under each parent, because each path is real lineage. |
| **Architecture** | Three tabs: platform map, request flows, scale & resilience. What was measured is kept apart from what is a target. |
| **Account & security** | Profile, password change (validated as the API validates it), the list of signed-in devices, signing out one other device, and signing out everywhere. |
| **Administration** (platform admins only) | Workspaces with quotas and enforcement (throttle, suspend, restore, each with a reason for the audit log), and a **Users** drawer per workspace to disable or re-enable users. You cannot disable yourself. |

## Telling the user what is happening

- **Toasts** for every action that finishes or fails, with one action where useful ("Watch processing", "Open asset").
- **Destructive actions** go through a confirmation dialog that names the target and the count ("Delete 3 assets?").
- Every list says how much it shows ("Showing 60 of 66 assets"). Empty states say what to do next. Errors say what happened in plain words: problem details from the API, or "Network error: the server could not be reached".
- Identifiers are shortened for display, with a copy button for the full value.

## Responsive layout

| Width | Navigation | Notes |
|---|---|---|
| ≥ 1100 px | full sidebar (collapsible to a rail) | 4-column KPIs, master–detail side by side |
| 768–1099 px | icon rail with tooltips | 2-column KPIs |
| < 768 px | drawer behind a menu button | tables become labelled cards; details stack; the closed drawer is hidden from keyboard and screen readers |

Checked at 375 × 812, 768 × 1024, 1280 × 800 and 1440 × 900.

## Accessibility (WCAG 2.2 AA)

- **Automated:** the end-to-end suite runs axe-core with the WCAG 2.0/2.1/2.2 A and AA rules on every page in both themes (14 scans) and on the sign-in screen. Any violation fails the run. The first run found two real defects, both fixed:
  - the search trigger's accessible name did not contain its visible text (2.5.3 Label in Name);
  - the asset list's `role="list"` sat on a wrapper whose children were not list items.
- **Keyboard:** everything is reachable. The focus ring shows only for keyboard focus. Focus is trapped in dialogs and drawers and returned on close. Escape closes overlays, and the skip link moves focus to the main region. The lineage tree implements the WAI-ARIA tree pattern (roving tabindex, arrow keys, Home/End, `*` to expand siblings, Enter to open). The graph supports keyboard pan and zoom.
- **Screen readers:** labelled landmarks, `aria-live` toasts and match counts, labelled icon buttons, and `aria-current` on the selected item.
- **Notifications never hide a control** (2.4.11 Focus Not Obscured): the notification stack publishes its height, the page reserves that much room at its end, and `scroll-padding` scrolls a focused control above the stack and below the sticky top bar. The empty space around notifications does not catch clicks. The end-to-end processing test focuses a button that sat under an open notification and checks nothing covers it.
- `prefers-reduced-motion` is respected.
- Automated rules catch only part of what matters. A manual screen-reader audit (VoiceOver / NVDA) has **not** been done.

## Resilience and security in the browser

- The access token (15 min) lives in memory and `sessionStorage`. The refresh token is an `HttpOnly; Secure; SameSite=Strict` cookie that page scripts cannot read; a reload or new tab signs in silently through it. ESLint allows `localStorage` only in the preferences module.
- Strict Content-Security-Policy: scripts and styles from this origin only (no `unsafe-inline`), media only from this origin and the object store, `frame-ancestors 'none'`. Plus COOP, COEP `credentialless` and CORP. Source maps are not shipped.

## Tests

| Layer | Count | What |
|---|---|---|
| Unit and component (Vitest, jsdom, Testing Library) | **71 tests in 17 files** | API client retry and problem details; SSE parsing; multipart engine (resume, retries, pause); upload planning (limits, dedupe, profiles per kind); lineage model and tree model; batch runner and CSV; shell (navigation, sidebar rail, search palette, theme, breadcrumbs); assets (filters, sort, selection, bulk actions, empty and error states); upload page; notifications reserving room for focused controls; lineage tree keyboard; processing (live updates, empty state); account (sessions, password validation, sign out); admin users drawer |
| End-to-end (Playwright, Chromium, real stack) | see [TESTING.md](TESTING.md#end-to-end-playwright) | sign-in and sessions, assets, multipart upload edge cases, processing with live events, lineage, accessibility |

```bash
cd frontend && npm test      # Vitest
make frontend-check          # tsc, ESLint (0 warnings), Vitest, production build (in Docker)
make e2e                     # Playwright against the running stack
```

Module rules are enforced by ESLint: features import only from `entities/` and `shared/`, never from each other.

## Limitations

- Bulk actions run in the browser, three requests at a time, one API call per asset. There is no bulk endpoint, so a very large selection is slow; a server-side bulk endpoint is the natural next API addition.
- Uploads resume after a reload or a network drop, but not after the server has expired them (24 h): those must start again from the first byte.
- No offline mode.
