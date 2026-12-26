# CONTEXT — Building a page

> v0.75 · December 2026

## Layout

Pages extend `web/templates/base.html`: top bar, project menu (six groups that follow the work), command palette, task panel,
breadcrumb, content. `ui-kit/` holds what pages share: `_annotation_drawer.html`, `_command-palette.html`,
`_dom-info-modal.html`, `_lexicon-highlighter.html`, `_task_panel.html`, `_toast.html`. (`_sidebar.html` and `_topnav.html` are
older versions that no page includes: change `base.html`.)

```python
return request.app.state.templates.TemplateResponse(request, "folder/page.html", ctx)
```

A project page starts its context with `get_sidebar_context_for_user(db, project_id, user.id, user=user)`: project, counts,
unread notifications, `user_project_role`, `is_writer`.

## What each role sees

- Hide what a person cannot do: `{% if is_writer %}` around forms and action buttons. The server refuses the write anyway.
- Say whose turn it is and what comes next; one main action per page.
- Every text goes through `_()`.

## Style

`web/static/css/style.css` only. Use the tokens: `--surface`, `--border`, `--text`, `--text-muted`, `--strada-accent`,
`--success`, `--warning`, `--danger`, and one colour per level of the chain (`--c-bt`, `--c-cc`, `--c-bp`, `--c-dc`, `--c-re`).
Check the five themes. A canvas cannot read a CSS variable: resolve it first (`ink()` in `projects/sdri.html`).

## Scripts

- Every `<script>` carries `nonce="{{ csp_nonce() }}"`. The browser refuses the others.
- No Jinja control tag inside a script; pass data with `{{ value|tojson }}`.
- No `onclick=` and no `javascript:` address. Use `data-on-<event>`, bound by `web/static/js/actions.js`, whose header lists
  the operations:

```html
<button data-on-click='[["call","openX",[{{ row.id|tojson }},{"$":"el"}],0]]'>…</button>
```

  From a script: `` `<button data-on-click="${dataOn([["call","openX",[id]]])}">` ``. The function called must be global.
- Escape what you insert with `innerHTML`.
- `apiFetch()` for every JSON call; `showToast()` for the result.
- Libraries are served from `web/static/vendor` (Chart.js, D3, Quill, Inter): nothing comes from another host.

Tests: `tests/test_inline_handler_ratchet.py`, `test_template_regression.py`, `test_template_xss_lint.py`,
`test_no_cdn_dependency.py`.
