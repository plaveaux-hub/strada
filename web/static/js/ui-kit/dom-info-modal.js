/**
 * ui-kit/dom-info-modal.js — DOM Capability Info Modal
 *
 * API:
 *   window.STRADA.domInfo.open(nodeId, event)
 *   window.STRADA.domInfo.close()
 *   window.STRADA.domInfo.print()
 *   openDomInfo(nodeId, event)   // backward compat
 *   closeDomInfo()               // backward compat
 */
(function () {
    'use strict';

    var _cache = {};

    function escHtml(str) {
        var d = document.createElement('div');
        d.textContent = str;
        return d.innerHTML;
    }

    async function open(nodeId, evt) {
        if (evt) evt.stopPropagation();

        var modal = document.getElementById('dom-info-modal');
        if (!modal) return;

        modal.classList.remove('hidden');
        document.getElementById('dmi-id').textContent = nodeId;
        document.getElementById('dmi-label').textContent = 'Loading…';
        document.getElementById('dmi-def').textContent = '';
        document.getElementById('dmi-focus').textContent = '';
        document.getElementById('dmi-chapter').textContent = '';
        document.getElementById('dmi-macro').textContent = '';
        document.getElementById('dmi-parent').textContent = '';
        document.getElementById('dmi-sections').innerHTML = '';
        document.getElementById('dmi-stats').textContent = '';

        if (_cache[nodeId]) {
            _render(_cache[nodeId]);
            return;
        }

        try {
            var resp = await fetch('/api/dom-info/' + encodeURIComponent(nodeId));
            var data = await resp.json();
            _cache[nodeId] = data;
            _render(data);
        } catch (e) {
            document.getElementById('dmi-label').textContent = 'Error loading data';
        }
    }

    function _render(data) {
        var node = data.node;
        document.getElementById('dmi-id').textContent = node.id;
        document.getElementById('dmi-label').textContent = node.label_en;
        document.getElementById('dmi-def').textContent = node.definition_en || '';
        document.getElementById('dmi-focus').textContent = node.primary_focus ? 'Focus: ' + node.primary_focus : '';
        document.getElementById('dmi-chapter').textContent = node.book_chapter ? 'Book: ' + node.book_chapter : '';
        document.getElementById('dmi-macro').textContent = data.macro_label || '';
        document.getElementById('dmi-parent').textContent = data.parent_label || '';

        var grid = document.getElementById('dmi-sections');
        var html = '';
        var populated = 0;

        for (var i = 0; i < data.sections.length; i++) {
            var sec = data.sections[i];
            var hasItems = sec.items && sec.items.length > 0;
            if (hasItems) populated++;

            html += '<div class="dom-section' + (hasItems ? '' : '') + '">';
            html += '<div class="dom-section-head" data-on-click="' + dataOn([["up", "parent", null, [["cls", null, "toggle", "open"]]]]) + '">';
            html += '<span>';
            html += '<span style="font-family:Consolas,monospace;font-size:0.75rem;color:var(--text-faint);margin-right:6px;">S' + sec.number + '</span>';
            html += escHtml(sec.label);
            if (sec.category) html += ' <span style="font-size:0.75rem;color:var(--text-faint);">(' + escHtml(sec.category) + ')</span>';
            if (hasItems) html += ' <span style="font-size:0.75rem;color:var(--accent);">[' + sec.items.length + ']</span>';
            html += '</span>';
            html += '<span class="dom-section-arrow">›</span></div>';

            if (hasItems) {
                html += '<div class="dom-section-body"><ul style="padding-left:1.2rem;margin:0;">';
                for (var j = 0; j < sec.items.length; j++) {
                    var item = sec.items[j];
                    html += '<li style="margin-bottom:0.3rem;">' + escHtml(item.text);
                    if (item.tool_example) {
                        html += ' <span style="font-size:0.75rem;color:var(--accent);">[' + escHtml(item.tool_example) + ']</span>';
                    }
                    html += '</li>';
                }
                html += '</ul></div>';
            }
            html += '</div>';
        }

        grid.innerHTML = html;
        document.getElementById('dmi-stats').textContent = populated + ' of 15 sections populated';

        // Re-apply lexicon highlighting if available
        if (window._lexHighlightNode && window._lexRe && window._lexLookup) {
            window._lexHighlightNode(grid, window._lexRe, window._lexLookup);
        }
    }

    function close() {
        var modal = document.getElementById('dom-info-modal');
        if (modal) modal.classList.add('hidden');
    }

    function printInfo() {
        var nodeId = document.getElementById('dmi-id').textContent;
        var data = _cache[nodeId];
        if (!data) return;

        var w = window.open('', '_blank');
        var html = '<html><head><title>' + escHtml(data.node.label_en) + '</title>';
        html += '<style>body{font-family:Inter,Arial,sans-serif;padding:2rem;font-size:13px;color:#222;} ';
        html += 'h1{font-size:18px;} .sec{margin:10px 0;border:1px solid #ddd;border-radius:4px;padding:8px 12px;} ';
        html += '.sec h3{font-size:13px;margin:0 0 6px;} ul{margin:4px 0;padding-left:18px;} li{margin:3px 0;}</style></head><body>';
        html += '<h1>' + escHtml(data.node.label_en) + '</h1>';
        html += '<p style="color:#666;">' + escHtml(data.node.id) + '</p>';
        if (data.node.definition_en) html += '<p>' + escHtml(data.node.definition_en) + '</p>';

        for (var i = 0; i < data.sections.length; i++) {
            var sec = data.sections[i];
            if (!sec.items || !sec.items.length) continue;
            html += '<div class="sec"><h3>S' + sec.number + ' ' + escHtml(sec.label) + '</h3><ul>';
            for (var j = 0; j < sec.items.length; j++) {
                html += '<li>' + escHtml(sec.items[j].text) + '</li>';
            }
            html += '</ul></div>';
        }

        html += '</body></html>';
        w.document.write(html);
        w.document.close();
        w.print();
    }

    // ── Overlay click-to-close ──
    document.addEventListener('DOMContentLoaded', function () {
        var modal = document.getElementById('dom-info-modal');
        if (modal) {
            modal.addEventListener('click', function (e) {
                if (e.target === modal) close();
            });
        }
    });

    // ── Namespace ──
    window.STRADA = window.STRADA || {};
    window.STRADA.domInfo = { open: open, close: close, print: printInfo };

    // ── Backward compatibility ──
    window.openDomInfo = open;
    window.closeDomInfo = close;
    window.printDomInfo = printInfo;

})();
