/**
 * ui-kit/command-palette.js — Ctrl+K command palette
 *
 * API:
 *   window.STRADA.cmdPalette.open()
 *   window.STRADA.cmdPalette.close()
 *   window.STRADA.cmdPalette.registerItems(items)
 *   openCmdPalette() / closeCmdPalette()   // backward compat
 *
 * Items format: [{ icon: '📁', label: 'Projects', url: '/projects/', hint: '' }]
 */
(function () {
    'use strict';

    var _items = [];
    var _initialized = false;

    function open() {
        var pal = document.getElementById('cmd-palette');
        if (!pal) return;
        pal.classList.remove('hidden');
        var input = document.getElementById('cmd-input');
        if (input) {
            input.value = '';
            input.focus();
        }
        if (!_initialized) {
            _loadDefaultItems();
            _initialized = true;
        }
        _filter('');
    }

    function close() {
        var pal = document.getElementById('cmd-palette');
        if (pal) pal.classList.add('hidden');
    }

    function registerItems(items) {
        _items = _items.concat(items);
    }

    function _loadDefaultItems() {
        // Static navigation items
        var defaults = [
            { icon: '📁', label: 'Projects', url: '/projects/', hint: '' },
            { icon: '🌳', label: 'DOM Taxonomy', url: '/taxonomy', hint: '' },
            { icon: '📖', label: 'Lexicon', url: '/admin/lexicon', hint: '' },
            { icon: '⚙', label: 'Settings', url: '/admin/settings', hint: '' },
        ];
        _items = defaults.concat(_items);

        // Project-scoped items from data attribute
        var pal = document.getElementById('cmd-palette');
        var projectId = pal ? pal.getAttribute('data-project-id') : null;
        if (projectId) {
            var p = '/projects/' + projectId;
            registerItems([
                { icon: '①', label: 'Business Targets', url: p + '/nodes/business_target', hint: 'Level 1' },
                { icon: '②', label: 'Critical Capabilities', url: p + '/nodes/critical_capability', hint: 'Level 2' },
                { icon: '③', label: 'Business Processes', url: p + '/nodes/business_process', hint: 'Level 3' },
                { icon: '④', label: 'Data Capabilities', url: p + '/capabilities', hint: 'Level 4' },
                { icon: '⑤', label: 'Realizations', url: p + '/nodes/realization', hint: 'Level 5' },
                { icon: '▦', label: 'Matrix BT→CC (IMP)', url: p + '/matrix/bt_cc', hint: 'Matrix' },
                { icon: '▦', label: 'Matrix CC→BP (ICT)', url: p + '/matrix/cc_bp', hint: 'Matrix' },
                { icon: '▦', label: 'Matrix BP→DC (ICT)', url: p + '/matrix/bp_dc', hint: 'Matrix' },
                { icon: '▦', label: 'Matrix DC→RE (IDF)', url: p + '/matrix/dc_re', hint: 'Matrix' },
                { icon: '📚', label: 'Documents', url: p + '/documents', hint: '' },
            ]);
        }
    }

    function _filter(query) {
        var results = document.getElementById('cmd-results');
        if (!results) return;
        var q = query.toLowerCase();
        var filtered = q ? _items.filter(function (i) {
            return i.label.toLowerCase().indexOf(q) >= 0;
        }) : _items;
        results.innerHTML = filtered.map(function (i) {
            return '<a class="cmd-item" href="' + i.url + '">' +
                '<span class="cmd-item-icon">' + i.icon + '</span>' +
                '<span class="cmd-item-label">' + i.label + '</span>' +
                (i.hint ? '<span class="cmd-item-hint">' + i.hint + '</span>' : '') +
                '</a>';
        }).join('');
    }

    // ── Event Bindings ──
    document.addEventListener('DOMContentLoaded', function () {
        var input = document.getElementById('cmd-input');
        if (input) {
            input.addEventListener('input', function () { _filter(this.value); });
        }
    });

    document.addEventListener('keydown', function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
            e.preventDefault();
            var pal = document.getElementById('cmd-palette');
            if (pal) {
                pal.classList.contains('hidden') ? open() : close();
            }
        }
        if (e.key === 'Escape') close();
    });

    // ── Namespace ──
    window.STRADA = window.STRADA || {};
    window.STRADA.cmdPalette = { open: open, close: close, registerItems: registerItems };

    // ── Backward compatibility ──
    window.openCmdPalette = open;
    window.closeCmdPalette = close;
    window.filterCmdResults = _filter;

})();
