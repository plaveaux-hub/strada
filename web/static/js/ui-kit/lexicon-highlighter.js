/**
 * ui-kit/lexicon-highlighter.js — Lexicon term auto-highlighter
 *
 * Auto-initializes on load. Fetches /api/lexicon, builds a regex,
 * and highlights matching terms inside .main-content with tooltips.
 *
 * Exposes highlighting function for re-application after dynamic content:
 *   window.STRADA.lexicon.highlight(rootElement)
 *   window._lexHighlightNode(root, re, lookup)   // backward compat
 */
(function () {
    'use strict';

    var _re = null;
    var _lookup = {};
    var _tip = null;

    function escHtml(str) {
        var d = document.createElement('div');
        d.textContent = str;
        return d.innerHTML;
    }

    function _createTooltip() {
        _tip = document.createElement('div');
        _tip.id = 'lex-tooltip';
        _tip.className = 'lex-tooltip';
        _tip.innerHTML = '<div class="lex-tip-header"></div><div class="lex-tip-body"></div>';
        _tip.style.display = 'none';
        _tip.style.position = 'absolute';
        _tip.style.zIndex = '600';
        document.body.appendChild(_tip);

        document.addEventListener('click', function (e) {
            if (!e.target.closest('.lex-highlight') && !e.target.closest('#lex-tooltip')) {
                _tip.style.display = 'none';
            }
        });
    }

    function highlightNode(root, re, lookup) {
        var EXCLUDE_TAGS = ['SCRIPT', 'STYLE', 'TEXTAREA', 'INPUT', 'SELECT', 'OPTION', 'CODE', 'PRE', 'BUTTON', 'A', 'LABEL'];
        var EXCLUDE_SELECTORS = [
            'nav', 'footer', '.dialog', '.sidebar', '.modal', '.btn', 'button',
            '.page-header', '.breadcrumb', '.term-header', '.letter-header',
            '.filter-bar', '.glossary-header',
            '.form-group label', '.mapping-row label', '.default-row label',
            '[class*="-title"]', '[class*="-header"]',
            // an HTML span inside SVG <text> is not rendered: the whole label vanished
            'svg', '[data-no-lexicon]'
        ];

        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
            acceptNode: function (node) {
                var p = node.parentElement;
                if (!p) return NodeFilter.FILTER_REJECT;
                if (EXCLUDE_TAGS.indexOf(p.tagName) >= 0) return NodeFilter.FILTER_REJECT;
                if (/^H[1-6]$/.test(p.tagName)) return NodeFilter.FILTER_REJECT;
                if (p.classList.contains('lex-highlight') || p.closest('.lex-highlight')) return NodeFilter.FILTER_REJECT;
                for (var i = 0; i < EXCLUDE_SELECTORS.length; i++) {
                    if (p.closest(EXCLUDE_SELECTORS[i])) return NodeFilter.FILTER_REJECT;
                }
                return NodeFilter.FILTER_ACCEPT;
            }
        });

        var nodes = [];
        while (walker.nextNode()) nodes.push(walker.currentNode);

        nodes.forEach(function (tn) {
            var text = tn.textContent;
            re.lastIndex = 0;
            if (!re.test(text)) return;

            var frag = document.createDocumentFragment();
            var lastIdx = 0;
            var matches = Array.from(text.matchAll(new RegExp(re.source, re.flags)));
            if (!matches.length) return;

            matches.forEach(function (m) {
                if (m.index > lastIdx) {
                    frag.appendChild(document.createTextNode(text.slice(lastIdx, m.index)));
                }
                var span = document.createElement('span');
                span.className = 'lex-highlight';
                span.textContent = m[0];
                span.dataset.term = m[0].toLowerCase();
                span.addEventListener('click', function (ev) {
                    ev.stopPropagation();
                    _showTip(this, lookup);
                });
                frag.appendChild(span);
                lastIdx = m.index + m[0].length;
            });

            if (lastIdx < text.length) {
                frag.appendChild(document.createTextNode(text.slice(lastIdx)));
            }
            tn.parentNode.replaceChild(frag, tn);
        });
    }

    function _showTip(el, lookup) {
        if (!_tip) return;
        var entry = lookup[el.dataset.term];
        if (!entry) return;

        var header = _tip.querySelector('.lex-tip-header');
        var body = _tip.querySelector('.lex-tip-body');

        if (entry.type === 'vocabulary') {
            header.textContent = entry.term;
            var h = '';
            if (entry.business_definition) {
                h += '<div><strong style="font-size:0.75rem;color:var(--text-faint);">BIZ:</strong> ' + escHtml(entry.business_definition) + '</div>';
            }
            if (entry.it_definition) {
                h += '<div style="margin-top:4px;"><strong style="font-size:0.75rem;color:var(--text-faint);">IT:</strong> ' + escHtml(entry.it_definition) + '</div>';
            }
            body.innerHTML = h || '<em>No definition.</em>';
        } else {
            header.textContent = entry.abbreviation || entry.term;
            body.innerHTML = '<div>' + escHtml(entry.full_form) + '</div>';
        }

        _tip.style.display = 'block';
        var rect = el.getBoundingClientRect();
        var left = rect.left + window.scrollX;
        var top = rect.bottom + window.scrollY + 6;
        if (left + 300 > window.innerWidth) left = window.innerWidth - 310;
        if (left < 8) left = 8;
        _tip.style.left = left + 'px';
        _tip.style.top = top + 'px';
    }

    /**
     * Public: re-highlight a container (used after dynamic content loads).
     */
    function highlight(root) {
        if (_re && _lookup) {
            highlightNode(root || document.querySelector('.main-content'), _re, _lookup);
        }
    }

    // ── Auto-initialize ──
    function _init() {
        // Skip on lexicon admin page
        if (window.location.pathname.indexOf('/admin/lexicon') === 0) return;

        _createTooltip();

        fetch('/api/lexicon')
            .then(function (r) { return r.json(); })
            .then(function (entries) {
                if (!entries || !entries.length) return;

                entries.forEach(function (e) {
                    _lookup[e.term.toLowerCase()] = e;
                });

                var terms = entries.map(function (e) { return e.term; })
                    .sort(function (a, b) { return b.length - a.length; });
                var escaped = terms.map(function (t) {
                    return t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
                });
                _re = new RegExp('\\b(' + escaped.join('|') + ')\\b', 'gi');

                var container = document.querySelector('.main-content');
                if (container) highlightNode(container, _re, _lookup);

                // Expose for other components (DOM info modal, etc.)
                window._lexHighlightNode = highlightNode;
                window._lexRe = _re;
                window._lexLookup = _lookup;
            })
            .catch(function () { /* silent — lexicon not available */ });
    }

    // Run after DOM ready
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', _init);
    } else {
        _init();
    }

    // ── Namespace ──
    window.STRADA = window.STRADA || {};
    window.STRADA.lexicon = { highlight: highlight };

})();
