# DC Table Horizontal Design

> STRADA design specification — v0.46 · 2026-04-11
> Reference implementation: `ExCom Dashboard → Tab 3: Budget & Risk`

---

## 1. Purpose

Defines the canonical way to render the full DOM Data Capability hierarchy
(L0 macro / L1 capability / L2 sub-capability) as a horizontal table in STRADA.
This spec is reusable for any screen that needs to display DCs with associated
data columns — replacing one-off per-screen implementations.

---

## 2. Column Structure

The table uses **8 fixed columns** via `table-layout:fixed` + `<colgroup>`.

| # | Role | Width | Notes |
|---|---|---|---|
| 1 | Toggle `+`/`−` | `36px` fixed | L0 and L1 rows only. Empty `<td>` on L2. |
| 2 | DC label | `max 40%` | Indented by level. See §4. |
| 3 | `?` info button | `32px` fixed | Every row. Calls `openDomInfo(node_id)`. |
| 4 | Budget | flexible | Active: value. Inactive: part of N/A colspan. |
| 5 | Allocated (k€) | flexible | |
| 6 | Maturity | flexible | |
| 7 | Risk score | flexible | |
| 8 | DO Cycle | flexible | |

**Inactive DC rows** (not in `DOMActivation`): columns 4–8 replaced by a single
`<td colspan="5">N/A</td>` styled `color:var(--text-faint)`.

---

## 3. Row Types

### L0 — Macro Process (`macro_process`)

```html
<tr class="cap-row-l0 ex-l0-row" data-macro="{node_id}">
  <td style="text-align:center;">
    <button class="mx-hdr-btn mx-hdr-toggle"
            data-macro="{node_id}" data-tree="{prefix}-macro"
            onclick="exToggleMacro(this)">−</button>
  </td>
  <td><span class="cap-l0-name">{LABEL UPPERCASE}</span></td>
  <td style="text-align:center;">
    <button class="mx-hdr-btn mx-hdr-info"
            onclick="openDomInfo('{node_id}', event)">?</button>
  </td>
  <td colspan="5"></td>
</tr>
```

- Toggle starts at `−` (expanded by default)
- Label: `font-weight:700`, no `padding-left`, `.cap-l0-name` applies `text-transform:uppercase`
- Data columns: empty `colspan=5`

### L1 — L2 Capability (`l2_capability`)

```html
<tr class="ex-l1-row ex-macro-{macro_id_underscored}"
    data-l1="{node_id}" data-macro="{macro_node_id}">
  <td style="text-align:center;">
    <button class="mx-hdr-btn mx-hdr-toggle"
            data-l1="{node_id}" data-tree="{prefix}"
            onclick="exToggleL2(this)">+</button>
  </td>
  <td style="padding-left:2.5rem; font-weight:600;
             {# if inactive: #} font-style:italic; color:var(--text-muted);">
    {dc_name}
  </td>
  <td style="text-align:center;">
    <button class="mx-hdr-btn mx-hdr-info"
            onclick="openDomInfo('{node_id}', event)">?</button>
  </td>
  {# active: 5 data cells | inactive: <td colspan="5">N/A</td> #}
</tr>
```

- Toggle starts at `+` (L2 hidden by default)
- Label: `padding-left: 2.5rem`, `font-weight:600`
- Inactive: add `font-style:italic; color:var(--text-muted)` to label `<td>`

### L2 — L3 Sub-Capability (`l3_sub_capability`)

```html
<tr class="cap-row-l2 ex-l2-row ex-macro-{macro_id_underscored}"
    data-l1="{parent_l1_id}" data-macro="{macro_node_id}"
    style="display:none;">
  <td></td>   <!-- col 1: empty, no toggle -->
  <td style="padding-left:5rem;
             {# if inactive: #} font-style:italic; color:var(--text-muted);">
    {dc_name}
  </td>
  <td style="text-align:center;">
    <button class="mx-hdr-btn mx-hdr-info"
            onclick="openDomInfo('{node_id}', event)">?</button>
  </td>
  {# active: 5 data cells | inactive: <td colspan="5">N/A</td> #}
</tr>
```

- **No toggle** in col 1 (empty `<td>`)
- Label: `padding-left: 5rem`, normal weight
- Hidden by default: `style="display:none;"` — shown via `exToggleL2()`

---

## 4. Label Indentation Rules

| Level | `padding-left` | `font-weight` | Style when inactive |
|---|---|---|---|
| L0 (macro) | `0` | `700` | — (macros are always "structural") |
| L1 (capability) | `2.5rem` | `600` | `italic` + `color:var(--text-muted)` |
| L2 (sub-capability) | `5rem` | `400` | `italic` + `color:var(--text-muted)` |

**Critical rule**: the toggle button (col 1) is **never indented**. It is always
anchored to the left edge of its column. Only the label (col 2) carries indentation.

---

## 5. Table CSS

The table must use `border-collapse:separate` to support `border-radius` on the container.

```css
.ex-data-table {
  border-collapse: separate;
  border-spacing: 0;
  width: 100%;
  border: 1px solid var(--border);
  border-radius: 8px;
  overflow: hidden;
  table-layout: fixed;
}
.ex-data-table th {
  background: var(--nav-bg);   /* #0e1018 light / #1e2434 dark */
  color: #fff;
  font-size: 0.74rem;
  font-weight: 600;
  padding: 0.6rem 1rem;
  text-align: left;
  white-space: nowrap;
}
.ex-data-table th:first-child { border-radius: 8px 0 0 0; }
.ex-data-table th:last-child  { border-radius: 0 8px 0 0; }
.ex-data-table td {
  padding: 0.5rem 1rem;
  border-bottom: 1px solid var(--border);
  font-size: 0.83rem;
  vertical-align: middle;
}
.ex-data-table tbody tr:last-child td { border-bottom: none; }

/* L0 row */
.ex-l0-row td {
  background: var(--surface-2);
  border-bottom: 2px solid var(--border);
  font-size: 0.72rem;
  letter-spacing: 0.08em;
}

/* L2 rows: hidden by default */
.ex-l2-row { display: none; }
.ex-l2-row.visible { display: table-row; }
.ex-l2-row td { background: var(--surface); color: var(--text-muted); }

/* Toggle button: larger than default mx-hdr-btn for visibility */
.ex-data-table .mx-hdr-toggle {
  width: 20px; height: 20px;
  font-size: 0.75rem; font-weight: 700;
  border: 1.5px solid var(--text-muted);
  border-radius: 4px;
}
```

> **Jinja2 inheritance rule**: the `<style>` block MUST be placed inside
> `{% block extra_css %}{% endblock %}`. Content placed outside any block
> in a child template that uses `{% extends %}` is silently ignored by Jinja2.

---

## 6. JavaScript

Three functions govern interactivity. All use `data-*` attributes — no DOM
traversal, no class guessing.

```javascript
// Fold/unfold all L1 (and their L2) under a macro
function exToggleMacro(btn) {
    const macroId   = btn.dataset.macro;
    const expanding = btn.textContent.trim() === '+';
    btn.textContent = expanding ? '−' : '+';
    document.querySelectorAll(`tr.ex-l1-row[data-macro="${macroId}"]`).forEach(r => {
        r.style.display = expanding ? '' : 'none';
        if (!expanding) {
            // Collapse L2s and reset L1 toggles
            const l1Id = r.dataset.l1;
            const l1Btn = r.querySelector('.mx-hdr-toggle[data-l1]');
            if (l1Btn) l1Btn.textContent = '+';
            document.querySelectorAll(`tr.ex-l2-row[data-l1="${l1Id}"]`).forEach(l2r => {
                l2r.classList.remove('visible');
                l2r.style.display = 'none';
            });
        }
    });
}

// Fold/unfold L2 rows under a L1
function exToggleL2(btn) {
    const l1Id      = btn.dataset.l1;
    const expanding = btn.textContent.trim() === '+';
    btn.textContent = expanding ? '−' : '+';
    document.querySelectorAll(`tr.ex-l2-row[data-l1="${l1Id}"]`).forEach(r => {
        r.classList.toggle('visible', expanding);
        r.style.display = expanding ? '' : 'none';
    });
}

// DC Anchor / DC Native mode switch
function exSetMode(prefix, btn) {
    // Update active button
    document.getElementById(`${prefix}-mode-toggle`)
        .querySelectorAll('.dc-tree-mode-btn')
        .forEach(b => b.classList.toggle('active', b === btn));

    const mode = btn.textContent.trim() === 'DC Native' ? 'native' : 'anchor';
    if (mode === 'native') {
        document.querySelectorAll('tr.ex-l1-row, tr.ex-l2-row')
            .forEach(r => r.style.display = '');
        document.querySelectorAll(`.mx-hdr-toggle[data-tree="${prefix}"]`)
            .forEach(b => b.textContent = '−');
    } else {
        document.querySelectorAll('tr.ex-l2-row').forEach(r => {
            r.classList.remove('visible'); r.style.display = 'none';
        });
        document.querySelectorAll(`.mx-hdr-toggle[data-tree="${prefix}"]`)
            .forEach(b => b.textContent = '+');
        document.querySelectorAll(`.mx-hdr-toggle[data-tree="${prefix}-macro"]`)
            .forEach(b => b.textContent = '−');
        document.querySelectorAll('tr.ex-l1-row').forEach(r => r.style.display = '');
    }
}
```

---

## 7. Data Source Requirements

The backend function powering this table must return nodes in **depth-first
hierarchical order** — not sorted by `sort_order` alone (which is a flat global
index, not a hierarchical one).

```python
# Correct traversal — produces L0 → L1s → L2s → next L0 …
all_dom: list = []
for macro in macros:           # sorted by sort_order
    all_dom.append(macro)
    for l1 in children.get(macro.id, []):   # sorted by sort_order
        all_dom.append(l1)
        for l2 in children.get(l1.id, []):  # sorted by sort_order
            all_dom.append(l2)
```

Each node dict must carry:

| Field | Type | Description |
|---|---|---|
| `dc_id` | `str` | `DOMNode.id` |
| `dc_name` | `str` | `DOMNode.label_en` |
| `dc_level` | `str` | `"macro_process"` / `"l2_capability"` / `"l3_sub_capability"` |
| `parent_id` | `str` | `DOMNode.parent_id` |
| `active` | `bool` | From `DOMActivation` for this project |
| data fields | various | Only populated when `active=True`; `None` otherwise |

The template renders each node by branching on `dc_level`:
```jinja
{% if _level == 'macro_process' %} ... L0 row ...
{% elif _level == 'l2_capability' %} ... L1 row ...
{% elif _level == 'l3_sub_capability' %} ... L2 row ...
{% endif %}
```

---

## 8. Reuse Checklist

When applying this spec to a new screen:

- [ ] Adapt `data-tree` prefix (e.g. `"bud"`, `"road"`, `"tif"`) to avoid JS collisions
- [ ] Add `{% block extra_css %}` with the CSS block — never outside a block
- [ ] Ensure the backend returns nodes in depth-first order (see §7)
- [ ] Pass `ex_dc_to_l1` and `ex_dc_to_macro_id` from the route for L2 parent lookups
- [ ] Adjust cols 4–8 to the screen's specific data dimensions
- [ ] Update `exSetMode(prefix, btn)` calls in DC Anchor / DC Native toggle buttons
