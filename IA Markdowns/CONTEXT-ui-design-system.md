# STRADA UI/UX Design System — AI Context Memory

> **Record of March 2026.** The principles still guide the pages; sizes, colours, fonts and the list of screens have moved on.
> In force: `web/static/css/style.css` and `CONTEXT-ui-kit.md`.

*Session: March 2026 — Pascal Laveaux*
*Scope: v0.19.5 refactoring + full wireframe session*

---

## 1. Design System — 3 Structural Principles

### P1 — Structural Stability
The sidebar and topbar are invariant chrome. They never move or resize during navigation.

| Element | Value |
|---|---|
| Sidebar open | `--sb-open: 200px` |
| Sidebar collapsed | `--sb-collapsed: 64px` |
| Transition | `0.22s cubic-bezier(.4,0,.2,1)` via `--sb-transition` |
| State persistence | `localStorage` key `strada_sb_state` |
| Default dense screens | collapsed (matrices, roadmap, citizenship, dc-matrix) |
| Default narrative screens | open |
| Toggle keyboard | `Ctrl+\` |
| Topbar height | `--topbar-h: 44px` |

### P2 — Contextual Chromatic Background
The `.main-content` background adapts to the current DOM object via a Jinja2 variable `data_context` passed by routes. CSS classes `.ctx-*` are available.

| Context | Token | Hex tint |
|---|---|---|
| Business Targets | `--ctx-bt` | rgba(59,111,232,.05) |
| Critical Capabilities | `--ctx-cc` | rgba(15,155,126,.05) |
| Business Processes | `--ctx-bp` | rgba(91,79,211,.05) |
| Data Capabilities | `--ctx-dc` | rgba(196,123,12,.05) |
| Realizations | `--ctx-re` | rgba(232,85,66,.05) |
| Evidences / Documents | `--ctx-ev` | rgba(46,134,171,.05) |
| Organisation | `--ctx-org` | rgba(123,94,167,.05) |
| Dashboard / Global | `--ctx-dash` | rgba(52,73,94,.04) |

> **Pending (v0.20):** Routes do not yet pass `data_context`. Must be added to each route's template context.

### P3 — Command Stability
The topbar has 7 fixed slots. Each can be active-primary / active-secondary / ghost / dim / invisible (`visibility:hidden`, space preserved).

| Slot | Label | Notes |
|---|---|---|
| 1 | + Add | primary when relevant |
| 2 | Edit | secondary |
| SEP | — | separator |
| 3 | Export | secondary / ghost |
| 4 | Filter | ghost |
| SEP | — | separator |
| 5 | Delete | ghost-red-attenuated or invisible |

---

## 2. Color Tokens

### DOM Level Colors — theme-invariant (defined in `:root`)
```css
--c-bt:  #3B6FE8   /* Business Targets   */
--c-cc:  #0F9B7E   /* Critical Capabilities */
--c-bp:  #5B4FD3   /* Business Processes */
--c-dc:  #C47B0C   /* Data Capabilities  */
--c-re:  #E85542   /* Realizations       */
```

### STRADA Accent
```css
--strada-accent:     #5B4FD3   /* indigo — invariant in light/dark */
--strada-accent-rgb: 91, 79, 211
```
> Blue theme overrides to `#0ea5e9` + rgb `14,165,233`. Green to `#22c55e` + rgb `34,197,94`.

### Text Scale
```css
--text1: #1a1c2e   /* primary */
--text2: #5a5f7a   /* secondary */
--text3: #9498ae   /* muted/tertiary */
```

### RACI Colors
```css
--raci-r: #0F9B7E   --raci-a: #E8920F
--raci-c: #818cf8   --raci-i: #d4538e
```

---

## 3. Liquid Glass Surfaces

### Standard surface (topbar, sidebar, cards)
```css
background: rgba(255,255,255,0.72);       /* var(--glass) light */
backdrop-filter: blur(20px) saturate(180%); /* var(--glass-blur) */
border: 0.5px solid rgba(255,255,255,0.75); /* var(--glass-border) */
```

### Modal surface (`.dialog`, `.dom-modal`, `.cmd-palette`)
```css
background: rgba(255,255,255,0.85);        /* var(--modal-bg) */
backdrop-filter: blur(28px) saturate(180%); /* var(--modal-blur) */
border: 1px solid rgba(255,255,255,0.90);   /* var(--modal-border) */
border-radius: 24px;                        /* var(--modal-radius) */
box-shadow: 0 32px 64px rgba(0,0,0,.18), 0 8px 24px rgba(0,0,0,.10),
            inset 0 1px 0 rgba(255,255,255,.9); /* var(--modal-shadow) */
```

### Backdrop (modal overlay)
```css
background: rgba(14,16,30,0.35);
backdrop-filter: blur(8px);
```

### Open animation (all modals)
```css
animation: modalIn 0.22s cubic-bezier(.4,0,.2,1);
/* from: opacity:0 scale(.97) translateY(8px) → to: opacity:1 scale(1) translateY(0) */
```

### Close triggers (all modals)
- ✕ button
- Click backdrop
- `Escape` key

---

## 4. Typography
```
Font stack: -apple-system, 'SF Pro Display', 'Inter', sans-serif
```

| Role | Size | Weight |
|---|---|---|
| Display | 40px | 700 |
| H1 | 28px | 700 |
| H2 | 20px | 600 |
| H3 | 15px | 600 |
| Body | 13px | 400 |
| Label (UPPERCASE) | 11px | 600 |
| Caption / badge | 9px | 700 |
| Monospace | 12px | 400 |
| KPI numerics | 36px | 800, tracking -.02em |

---

## 5. Components

### STRADA SVG Logo
Defined once in `base.html` as `<symbol id="strada-logo">`. Referenced everywhere via:
```html
<svg width="16" height="16" viewBox="0 0 100 80" style="color:#fff;display:block;">
    <use href="#strada-logo"/>
</svg>
```
The logo consists of: left human profile silhouette + right circuit-brain hemisphere with white circuit lines.

### STRADA AI Button — 3 variants
**All AI-triggering buttons in the app must use one of these variants. No emoji (🔍 🤖 🌐) in AI buttons.**

```html
<!-- Icon only — compact toolbars -->
<button class="ai-btn-sm" onclick="..." title="..." aria-label="...">
    <svg width="14" height="14" viewBox="0 0 100 80" style="color:var(--strada-accent);display:block;flex-shrink:0">
        <use href="#strada-logo"/>
    </svg>
</button>

<!-- Icon + label — standard toolbars -->
<button class="ai-btn" onclick="..." title="..." aria-label="...">
    <svg width="14" height="14" viewBox="0 0 100 80" style="color:var(--strada-accent);display:block;flex-shrink:0">
        <use href="#strada-logo"/>
    </svg>
    Label text
</button>

<!-- Large — primary CTA (Documents page) -->
<button class="ai-btn-lg" onclick="..." title="..." aria-label="...">
    <svg width="18" height="18" viewBox="0 0 100 80" style="color:var(--strada-accent);display:block;flex-shrink:0">
        <use href="#strada-logo"/>
    </svg>
    Label text
</button>
```

**CSS:** `background: rgba(var(--strada-accent-rgb),.08)`, `border: 0.5px solid rgba(var(--strada-accent-rgb),.25)`, `color: var(--strada-accent)`.

**Where used:**
- `nodes/list.html` — Discover from documents
- `nodes/roadmap.html` — Discover from documents
- `projects/citizenship.html` — Discover stakeholders
- `org_units/index.html` — Discover from documents
- `matrix/view.html` — Apply AI Score
- `glossary/list.html` — Detect Relations, Translate
- `glossary/term_form.html` — Wikipedia
- `glossary/term_detail.html` — Wikipedia, Auto-translate, Detect Relations
- `dc_matrix/index.html` — AI Extract edges (JS label)

### Fold Toggle Icon
**Single icon replacing all "Expand All / Collapse All" button pairs.**

```html
<button class="fold-toggle-btn" id="...-fold-toggle" onclick="...ToggleFold()"
        title="Expand / Collapse all" aria-label="Toggle">
    <svg id="...-fold-icon" width="14" height="14" viewBox="0 0 14 14"
         fill="none" stroke="currentColor" stroke-width="1.6"
         stroke-linecap="round" stroke-linejoin="round">
        <path d="M2 4.5l5 5 5-5"/>  <!-- rotates to M2 9.5l5-5 5 5 when collapsed -->
    </svg>
</button>
```

**JS toggle pattern:**
```javascript
function mxToggleFold() {
    const icon = document.getElementById('mx-fold-icon');
    const isCollapsed = icon.querySelector('path').getAttribute('d').includes('9.5');
    if (isCollapsed) { mxExpandAll(); icon.querySelector('path').setAttribute('d','M2 4.5l5 5 5-5'); }
    else             { mxCollapseAll(); icon.querySelector('path').setAttribute('d','M2 9.5l5-5 5 5'); }
}
```

**Applied in:** `matrix/view.html` (`mxToggleFold`), `projects/citizenship.html` (`mxToggleFold`), `nodes/roadmap.html` (`rmToggleFold`), `taxonomy/browse.html` (pattern, not yet implemented).

### DC Hierarchy Pattern
Used in all screens where the DOM DC taxonomy appears (Matrices, Data Citizenship, DC Capabilities, DC→DC).

- L1 groups: collapsible with `+/−` toggle in group header
- Every L2/L3 column header has a `?` info button (`.info-btn-circle`) opening the DOM Info Modal
- Global fold: single fold toggle icon near the matrix
- `?` button: 14–18px circle, `bg: rgba(var(--strada-accent-rgb),.08)`, hover: `bg: var(--strada-accent), color: #fff`

### Modal Liquid Glass — canonical component
```html
<div class="dialog-overlay" onclick="if(event.target===this) closeModal()">
    <div class="dialog">
        <div class="dialog-header">
            <!-- icon 36x36 rounded + titles + close button -->
        </div>
        <div class="dialog-body"> <!-- scrollable --> </div>
        <div class="dialog-footer"> <!-- ghost + primary buttons --> </div>
    </div>
</div>
```

### Sidebar Home Icon
Left-aligned (`justify-content: flex-start`, `padding: 0 10px`). **Not centered.**

---

## 6. Wireframes Inventory (25 validated screens)

| # | Screen | Template | Context | Notes |
|---|---|---|---|---|
| 01 | Login | `auth/login.html` | Global | Standalone Liquid Glass card |
| 02 | Project List | `projects/list.html` | Global | Card grid, 3 KPIs per card |
| 03 | New Project | `projects/new.html` | Global | 2-section form |
| 04 | Project Dashboard | `projects/dashboard.html` | Project | KPI bar + pipeline + matrix cards |
| 05 | Node List + Detail | `nodes/list.html` + `detail.html` | Project | Split view 35/65, drag handle, 3 tabs |
| 06 | Impact Matrices (4) | `matrix/view.html` | Project | DC hierarchy, ICT 3-field, IDF 2-field |
| 07 | DC→DC Anchor | `dc_matrix/index.html` | Project | Free graph, 4 node types |
| 08 | Glossary List | `glossary/list.html` | Global | Alpha A-Z, dimension filters |
| 09 | Glossary Term Detail | `glossary/term_detail.html` | Global | Lang tabs, SKOS relations, 15 sections |
| 10 | Glossary Term Form | `glossary/term_form.html` | Global | 2-section form + semantic relations |
| 11 | SDRI | (new — no v0.19 template) | Project | 3 tabs: Score/Alerts/History — **build from scratch** |
| 12 | Documents Library | `documents/library.html` | Project | Upload, AI analysis config |
| 13 | Signal Review | `documents/review.html` | Project | Split list/detail, 8-field signal model |
| 14 | Roadmap | `nodes/roadmap.html` | Project | Gantt, zoom picklist, fold icon |
| 15 | Email Inbox | `email_ingestion/project_inbox.html` | Project | 5 KPIs, filterable log |
| 16 | Data Citizenship | `projects/citizenship.html` | Project | RACI matrix, DC hierarchy |
| 17 | Organisation | `org_units/index.html` | Project | 3 tabs: Tree/RACI/Log |
| 18 | DC Capabilities | `taxonomy/capabilities.html` | Project | Checkboxes per L2 |
| 19 | Audit Log | `auth/audit.html` | Project | Filters, capacity bar |
| 20 | DOM Taxonomy | `taxonomy/browse.html` | Global | L0/L1/L2, fold icon, ? per node |
| 21 | Settings (Project) | `projects/settings.html` | Project | 6 sub-sections, save bar |
| 22 | Import Wizard | `import/wizard.html` | Project | 4 steps |
| 23 | User Profile | `auth/profile.html` | Global | 4 cards |
| 24 | Email Settings | `email_ingestion/project_settings.html` | Project | Pending |
| 25 | Admin Settings | `auth/settings.html` | Global | Low priority |

---

## 7. Gap Analysis — Open Items (v0.20+)

### Critical (business impact)
| Item | Status |
|---|---|
| Matrix ICT 3-field scoring (impact/current/target on CC→BP, BP→DC) | Specs show 1 score — incorrect |
| Matrix IDF 2-field scoring (impact/fulfillment on DC→RE) | Same |
| Split view list+detail (HTMX partial) | Currently 2 separate pages |
| `data_context` variable — no route passes it yet | CSS classes ready, activation pending |

### Screens to build (no v0.19 template)
- **SDRI** — Strategic Data Risk Index: 3 tabs (Score/Alerts/History), speedometer gauge, dimension bars, history chart

### UI Kit to reskin (CSS-only, no JS change)
| Component | File | Status |
|---|---|---|
| Command palette (Ctrl+K) | `ui-kit/_command-palette.html` | ✅ Done in v0.19.5 |
| DOM Info Modal (15 sections) | `ui-kit/_dom-info-modal.html` | ✅ Done in v0.19.5 |
| Toast notifications | `ui-kit/_toast.html` | ✅ Done in v0.19.5 |
| Lexicon tooltip | `ui-kit/_lexicon-highlighter.html` | Pending — needs Liquid Glass hover card |

### Low priority screens (not wireframed)
- Admin Settings (`auth/settings.html` 665 lines)
- User Management (`auth/users.html`)
- Email ingestion project settings (`email_ingestion/project_settings.html`)
- Glossary import flows (import.html, import_owl.html, resolve_conflict.html)

---

## 8. Implementation Rules

### Language
**English only, everywhere, always.** All UI labels, tooltips, placeholders, status messages, column headers, buttons. No `{{ _("...") }}` wrappers in new templates.

### No emoji in UI
Do not use emoji as UI elements. Use SVG icons. Exception: DOM info modal section icons (S1–S15) which are data, not UI.

### Token hierarchy
1. Always use CSS custom properties — never hardcode hex colors
2. Use `--c-bt/cc/bp/dc/re` for DOM level colors (theme-invariant)
3. Use `--strada-accent` for primary accent (not `--primary-light`)
4. Use `--glass` / `--modal-bg` for surfaces (not `var(--surface)`)
5. Use `--text1/2/3` for text (not `var(--text)` / `var(--text-muted)`)

### Sidebar items
- Icon: always 20×20px area, left-aligned (`justify-content: flex-start`)
- Label: wrapped in `<span class="sidebar-label">` for fade-out on collapse
- Active: `.active` class applied by Jinja2 condition
- Tooltip: `title="..."` attribute — displayed by CSS tooltip on collapsed state

### Breaking change notice (v0.19 → v0.19.5)
- `--sidebar-w` removed → use `--sb-open` / `--sb-collapsed`
- Topbar height 48px → 44px (use `var(--topbar-h)`)
- `var(--accent)` in dark theme now resolves to `#5B4FD3` (indigo) instead of `#f97316` (orange)
- All AI buttons must use `.ai-btn` / `.ai-btn-sm` / `.ai-btn-lg` with STRADA SVG logo

---

## 9. File Map — What Was Changed in v0.19.5

```
packages/core/__init__.py              version: "0.19.5"
shared/design-tokens/colors.css        Full rewrite — Liquid Glass tokens
shared/design-tokens/semantic.css      DOM colors aligned to new tokens
web/static/css/style.css               Chrome refactor + 10 utility classes + fixes
web/static/js/sidebar.js               NEW — collapsible sidebar controller
web/templates/base.html                SVG logo, collapsible sidebar, sidebar-toggle
web/templates/auth/login.html          Liquid Glass card
web/templates/matrix/view.html         Fold icon + mxToggleFold + AI btn
web/templates/nodes/roadmap.html       Fold icon + rmToggleFold + AI btn
web/templates/projects/citizenship.html Fold icon + mxToggleFold + AI btn
web/templates/org_units/index.html     AI btn
web/templates/nodes/list.html          AI btn
web/templates/glossary/list.html       AI btns (Detect Relations, Translate)
web/templates/glossary/term_form.html  AI btn (Wikipedia)
web/templates/glossary/term_detail.html AI btns (Wikipedia, Auto-translate, Detect)
web/templates/dc_matrix/index.html     AI btn JS label
IA Markdowns/CHANGELOG.md              v0.19.5 + v0.19.5-patch entries
IA Markdowns/CONTEXT-ui-design-system.md THIS FILE
```
