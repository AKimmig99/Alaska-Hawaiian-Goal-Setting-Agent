# Auro AA port: token mapping and values with no Auro token

Auro level AA (design tokens, WCSS, Auro SVG icons). Alaska theme (`data-aag-theme="aag-theme-as"`), **light only**: Auro has no dark theme, so dark mode ("noir") was removed. Packages: `@aurodesignsystem/design-tokens` 9.4.3, `@aurodesignsystem/webcorestylesheets` 13.0.0, `@alaskaairux/icons` 5.32.0.

## 1. Our custom properties -> Auro tokens (ours are deleted)

| Was | Value | Now |
|---|---|---|
| `--navy-900`, `--header-bg` | #00243d | `--ds-basic-color-brand-primary-bold` (Midnight; brand element only: the header) |
| `--navy-700`, `--primary` | #00385f | `--ds-advanced-color-button-primary-background` (buttons), `--ds-advanced-color-button-secondary-text` (text), `--ds-advanced-color-button-primary-border` |
| `--primary-hover`, `--navy-600` | | `--ds-advanced-color-button-primary-background-hover` |
| `--on-primary` | #fff | `--ds-advanced-color-button-primary-text` |
| `--teal-500` | #00b3aa | focus rings: `--ds-advanced-color-state-focused`; accents/rules: `--ds-basic-color-brand-secondary` |
| `--teal-700`, `--accent-text` | #08827a | `--ds-advanced-color-hyperlink-text` |
| `--teal-50`, `--tint` | #eef8f7 | `--ds-basic-color-brand-primary-muted` |
| `--canvas` | #f6f9fa | `--ds-basic-color-surface-neutral-subtle` |
| `--surface` | #fff | `--ds-basic-color-surface-default` |
| `--surface-sunken` | #f1f5f7 | `--ds-basic-color-surface-neutral` |
| `--ink` | #12293a | `--ds-basic-color-texticon-default` |
| `--muted` | #5f7482 | `--ds-basic-color-texticon-muted` |
| `--line` | #dbe6ec | `--ds-basic-color-border-subtle` |
| `--line-strong` | #c3d3dc | `--ds-basic-color-border-default` |
| `--warn` | #9a5b00 | **fill only**: `--ds-basic-color-status-warning-subtle` background and a `--ds-basic-color-status-warning` left rule, with the default text colour on top (section 2) |
| `--danger` | #a4362c | `--ds-basic-color-status-error` |
| `--selection-bg/ink` | | `--ds-basic-color-brand-secondary-subtle` / `--ds-basic-color-texticon-default` |
| `--scrim` | | `--ds-advanced-color-shared-scrim` |
| `--heat-0..4` | teal ramp | `--ds-basic-color-surface-neutral`, `brand-secondary-muted`, `-subtle`, `brand-secondary`, `-bold` (ink contrast checked in `tests/heat-tokens.test.ts`) |
| `--font-display/-body/-mono` | Newsreader/Manrope/DM Mono | WCSS type classes and `--wcss-*` (family from Auro's token stack) |
| `--page-x` | clamp(20px,5vw,88px) | Sass `$page-x`, a composite of `--ds-size-*` |
| `--radius-s` | 6px | `vac.$ds-border-radius` (0.375rem, exact) |
| `--radius-m` / `-l` | 10px / 16px | `--ds-size-150` (12px) / `--ds-size-200` (16px) |
| `--shadow-card` / `--shadow-raised` | | `vac.$ds-elevation-100` / `vac.$ds-elevation-300` |
| `--dur-*`, `--ease-*` | | `vac.$ds-animation-default-duration` (0.3s) / `-timing` (ease-out) |

Notes: `color-ui-default` (named in Auro's colour rule) exists only in the legacy Auro Classic set, not in the Alaska theme; interactive colour uses the Alaska theme's button and hyperlink tokens. Spacing tokens `--ds-size-*` exist only in the legacy Auro Classic size file of the same design-tokens package (`dist/legacy/auro-classic/CSSSizeCustomProperties.css`, rem values, theme-independent); **Only token source available; deprecated upstream.** It is imported in exactly one file, `src/styles/main.scss`, together with the Classic Sass variables (radius, elevation, motion, breakpoints); not Classic's colours, and not WCSS utility classes.

## 2. Values with no Auro token (for a person to decide)

Each was snapped to the nearest token so the guard test passes. "Suggestion" is what is in the code now; change it, or ask Auro for a token.

### Colour
- Translucent white overlays on the dark header and the teal glows had no exact token. Nearest tokens:

| Was | Now |
|---|---|
| `#b4f1ec` | --ds-basic-color-brand-secondary-subtle |
| `#f3f7f9` | --ds-basic-color-texticon-inverse |
| `#ffffff` | --ds-basic-color-texticon-inverse |
| `rgba(0, 179, 170, 0.22)` | --ds-advanced-color-shared-background-inverse-hover |
| `rgba(0, 179, 170, 0.45)` | --ds-basic-color-brand-secondary |
| `rgba(0, 179, 170, 0.6)` | --ds-basic-color-brand-secondary |
| `rgba(0, 60, 64, 0.5)` | --ds-advanced-color-shared-background-inverse-hover |
| `rgba(214, 224, 231, 0.72)` | --ds-basic-color-texticon-inverse-muted |
| `rgba(214, 224, 231, 0.78)` | --ds-basic-color-texticon-inverse-muted |
| `rgba(233, 240, 245, 0.78)` | --ds-basic-color-texticon-inverse-muted |
| `rgba(233, 240, 245, 0.85)` | --ds-basic-color-texticon-inverse |
| `rgba(240, 245, 248, 0.94)` | --ds-basic-color-texticon-inverse |
| `rgba(255, 255, 255, 0.06)` | --ds-advanced-color-button-tertiary-background-inverse |
| `rgba(255, 255, 255, 0.08)` | --ds-advanced-color-button-tertiary-background-inverse |
| `rgba(255, 255, 255, 0.12)` | --ds-advanced-color-shared-background-inverse |
| `rgba(255, 255, 255, 0.14)` | --ds-advanced-color-shared-background-inverse |
| `rgba(255, 255, 255, 0.16)` | --ds-advanced-color-shared-background-inverse |
| `rgba(255, 255, 255, 0.2)` | --ds-advanced-color-shared-background-inverse-hover |
| `rgba(255, 255, 255, 0.24)` | --ds-advanced-color-shared-background-inverse-hover |

- Teal glow shadows (`0 10px 28px -14px rgba(teal)` on the active persona chip and focus cards) were dropped or replaced by Auro elevation tokens (chip: 2px inset ring only).
- Warning text (`--warn`): Auro has `status-warning` (#fac200) only as a fill; it fails AA contrast as text on white, so it is used **only as a fill** (chip and counter backgrounds `status-warning-subtle`, a bold left rule in `status-warning`), the text is `texticon-default`, and the meaning is in words ("Unsaved changes", "Revision · not in Career Runway", "· near the limit" / "· at the limit" beside counters), never colour alone. **Ask Auro for a warning text token.** The sweep puts both warning states on screen (counter near its limit, revision chip) so axe checks them.
- Danger text: `status-error` (#e31f26) is used for text; the axe sweep found no contrast failure on the screens it visits.

### Spacing and sizes (snapped; px of original -> now)
| Was | Now |
|---|---|
| `1.5px` | 2px (--ds-size-25) |
| `100px` | 80px (calc(--ds-size-1000 * 1)) |
| `10px` | 12px (--ds-size-150) |
| `11px` | 12px (--ds-size-150) |
| `120px` | 120px (calc(--ds-size-1000 * 1.5), exact) |
| `128px` | 120px (calc(--ds-size-1000 * 1.5)) |
| `1320px` | 1320px (calc(--ds-size-1000 * 16.5), exact) |
| `132px` | 120px (calc(--ds-size-1000 * 1.5)) |
| `13px` | 12px (--ds-size-150) |
| `140px` | 160px (calc(--ds-size-1000 * 2)) |
| `144px` | 160px (calc(--ds-size-1000 * 2)) |
| `14px` | 16px (--ds-size-200) |
| `150px` | 160px (calc(--ds-size-1000 * 2)) |
| `15px` | 16px (--ds-size-200) |
| `168px` | 160px (calc(--ds-size-1000 * 2)) |
| `170px` | 160px (calc(--ds-size-1000 * 2)) |
| `17px` | 16px (--ds-size-200) |
| `180px` | 160px (calc(--ds-size-1000 * 2)) |
| `18px` | 20px (--ds-size-250) |
| `190px` | 200px (calc(--ds-size-1000 * 2.5)) |
| `1px` | 2px (--ds-size-25) |
| `200px` | 200px (calc(--ds-size-1000 * 2.5), exact) |
| `22px` | 24px (--ds-size-300) |
| `26px` | 24px (--ds-size-300) |
| `288px` | 280px (calc(--ds-size-1000 * 3.5)) |
| `28px` | 32px (--ds-size-400) |
| `300px` | 320px (calc(--ds-size-1000 * 4)) |
| `30px` | 32px (--ds-size-400) |
| `330px` | 320px (calc(--ds-size-1000 * 4)) |
| `340px` | 320px (calc(--ds-size-1000 * 4)) |
| `34px` | 32px (--ds-size-400) |
| `360px` | 360px (calc(--ds-size-1000 * 4.5), exact) |
| `36px` | 40px (--ds-size-500) |
| `3px` | 4px (--ds-size-50) |
| `42px` | 40px (--ds-size-500) |
| `44px` | 48px (--ds-size-600) |
| `495px` | 480px (calc(--ds-size-1000 * 6)) |
| `52px` | 56px (--ds-size-700) |
| `544px` | 560px (calc(--ds-size-1000 * 7)) |
| `560px` | 560px (calc(--ds-size-1000 * 7), exact) |
| `5px` | 6px (--ds-size-75) |
| `600px` | 600px (calc(--ds-size-1000 * 7.5), exact) |
| `60px` | 64px (--ds-size-800) |
| `640px` | 640px (calc(--ds-size-1000 * 8), exact) |
| `720px` | 720px (calc(--ds-size-1000 * 9), exact) |
| `760px` | 760px (calc(--ds-size-1000 * 9.5), exact) |
| `76px` | 80px (--ds-size-1000) |
| `7px` | 8px (--ds-size-100) |
| `810px` | 800px (calc(--ds-size-1000 * 10)) |
| `820px` | 800px (calc(--ds-size-1000 * 10)) |
| `860px` | 880px (calc(--ds-size-1000 * 11)) |
| `96px` | 80px (calc(--ds-size-1000 * 1)) |
| `992px` | 1000px (calc(--ds-size-1000 * 12.5)) |
| `9px` | 8px (--ds-size-100) |

Widths above 80px are expressed as `calc(var(--ds-size-1000) * n)` (multiples of 40px): Auro has no layout or container-width tokens. Suggest Auro container/measure tokens, or `ch` measures.
Borders: `1px` -> `thin`, `3px` -> `medium` (CSS keywords; Auro has no border-width token), `1.5px`/`2px` -> `--ds-size-25`.

### Breakpoints (Auro: sm 576, md 768, lg 1024, xl 1232; ours merged into these)
| Was | Now |
|---|---|
| `1099px` | 1024px (vac.$ds-grid-breakpoint-lg - 1) |
| `1100px` | 1024px (vac.$ds-grid-breakpoint-lg) |
| `1180px` | 1232px (vac.$ds-grid-breakpoint-xl) |
| `400px` | 576px (vac.$ds-grid-breakpoint-sm) |
| `420px` | 576px (vac.$ds-grid-breakpoint-sm) |
| `480px` | 576px (vac.$ds-grid-breakpoint-sm) |
| `520px` | 576px (vac.$ds-grid-breakpoint-sm) |
| `560px` | 576px (vac.$ds-grid-breakpoint-sm) |
| `576px` | 576px (vac.$ds-grid-breakpoint-sm) |
| `640px` | 768px (vac.$ds-grid-breakpoint-md) |
| `720px` | 768px (vac.$ds-grid-breakpoint-md) |
| `760px` | 768px (vac.$ds-grid-breakpoint-md) |
| `860px` | 768px (vac.$ds-grid-breakpoint-md) |
| `861px` | 768px (vac.$ds-grid-breakpoint-md + 1) |

Several small-phone rules (400-560px) now apply up to 576px.

### Type
Component sizes snap to WCSS type classes (`@extend .body-sm` etc.; `--wcss-*` custom properties inside `@media`):

| Was | Now (WCSS class) |
|---|---|
| `10.5px` | body-2xs |
| `10px` | body-2xs |
| `11.5px` | body-xs |
| `11px` | body-xs |
| `12.5px` | body-xs |
| `12px` | body-xs |
| `13.5px` | body-sm |
| `13px` | body-xs |
| `14.5px` | body-sm |
| `14px` | body-sm |
| `15px` | body-sm |
| `16px` | body-default |
| `17px` | body-default |
| `18px` | body-lg |
| `19px` | body-lg |
| `20px` | heading-xs |
| `21px` | heading-xs |
| `22px` | heading-sm |
| `24px` | heading-sm |
| `26px` | heading-md |
| `9px` | body-2xs |
| `clamp(16px, 1.3vw, 18px)` | body-lg |
| `clamp(34px, 4.6vw, 52px)` | display-sm |

Line-heights (1 to 1.6), `letter-spacing` and the three font families were dropped in favour of what the class sets; tracked uppercase labels use `--ds-basic-type-letter-spacing-accent` (0.05em) or `-accent2` (0.1em). Font weights map to `--ds-basic-type-weight-*` (300/450/500/700; 600 -> 700). Visible effect: headings are Auro's light 300 sans, not Newsreader serif.

### Other
- Pill radius (`999px`): `100vmax` (no radius-pill token).
- `transform: scale(0.6)`, `opacity` values and `backdrop-filter: blur(3px)` (now blur of `--ds-size-50`) have no tokens.
- Motion: every literal duration (160-360ms, shine 0.7s, blink 1.1s, delays 0.16/0.32s) became Auro's `$ds-animation-default-duration` (0.3s) or a multiple/half of it (blink 4x, delays 0.5x/1x); custom cubic-beziers became `ease-out`. The guard now fails on any literal time in a CSS `animation`/`transition` (0 and the `0.01ms` reduced-motion idiom pass).

## 3. Icons (lucide -> `@alaskaairux/icons` .mjs)

| lucide | Auro icon | Fit |
|---|---|---|
| X | interface/x-lg | exact |
| Pencil, PenLine | interface/edit-stroke | exact / nearest (no line variant) |
| ChevronRight | interface/chevron-right | exact |
| Check | interface/checkmark-lg | exact (`check-lg` is deprecated) |
| ArrowLeft / ArrowRight | interface/arrow-left / arrow-right | exact |
| Plus | interface/plus-lg | exact |
| Info | alert/information-stroke | exact |
| Sparkles | interface/sparkle-stroke | exact |
| RotateCcw | terminal/round-trip-arrows | **gap**: only circular arrows in the set; propose dropping the icon on "Start over" |
| Shuffle | terminal/round-trip-arrows-horizontal | **gap**: propose dropping on "Try another angle" |
| SendHorizontal | interface/arrow-right | **gap**: no send icon; same as "Continue" |
| Save | interface/download | **gap**: no save icon; propose `checkmark-lg` or no icon (label says Save) |
| Trash2 | interface/minus-stroke | **gap**: no trash icon; label "Remove" carries the meaning |
| HeartHandshake | interface/heart-stroke | nearest (no handshake) |
| MessagesSquare | interface/chat-stroke | nearest (single bubble) |
| CopyPlus | interface/copy-paste-stroke | nearest (no plus) |
| Moon / Sun | none | removed with dark mode |

## 4. Fonts
No web font loads (Auro's stack falls back to system sans). AS Circular / Good OT are commercially licensed; the switch is `public/fonts/as-circular.css` (uncomment the `<link>` in `index.html`) plus `font-src 'self' https://resource.alaskaair.net` in `backend/app/security_headers.py` (not changed here: frontend-only PR). Switching is a licensing answer from Alaska as well as a technical one, and will shift layout (Circular's metrics differ).

## 5. Local test status
Firefox: the project is configured but Playwright's Firefox build (1572) does not launch on this machine (macOS 27.2.1: "Could not find profile folder"), so Firefox was not run. Chromium and WebKit pass with axe on every screen.

## 6. Focus visibility (keyboard pass)
axe does not judge focus indicators, so `e2e/focus.mjs` tabs through My goals, the coach dialog (open and at the draft), Team goals, a team member and Insights, and for every focus stop checks that the painted outline, box-shadow ring or border has at least 3:1 contrast with the background around it (WCAG 1.4.11). It found, and this PR fixes: focus rings in the navy header (now `state-focused-inverse`, white; the old `state-focused` measured 1.25:1) and in text fields (a cyan ring, now `state-focused`). Evidence: `docs/auro/after-fallback-font-focus-header.png`, `-focus-field.png`, `-focus-button.png`. One exception: when a date input's own calendar button holds focus, the browser paints that ring and it is not readable from computed style, so that stop is skipped.
