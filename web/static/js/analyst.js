/* STRADA — the analyst's journey (REVIEW-analyst-journey-2026-12-14, R3 / R5).
 *
 * StradaArbitrate: post an arbitration (validate / reject / defer) without reloading the page, then show what it
 *   changed (levels, contradictions, ruptures, the units it informs), with links, an "open a decision case"
 *   button when it opened a contradiction or a rupture, and the run's closure report when it was the last one.
 * StradaInbox: keyboard triage of the analyst's inbox — J / K move, V validate, R reject, D defer, O open.
 * Text comes translated from the server (the JSON "labels"); nothing is written with innerHTML.
 */
(function () {
    'use strict';
    var ACTIONS = /\/documents\/signals\/(\d+)\/(validate|reject|defer|re-anchor)$/;

    function csrf() {
        var m = document.querySelector('meta[name="csrf-token"]');
        return m ? m.content : '';
    }

    function el(tag, attrs, text) {
        var e = document.createElement(tag);
        Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
        if (text) { e.textContent = text; }
        return e;
    }

    function post(url, body) {
        var fd = body instanceof FormData ? body : new FormData();
        if (!fd.has('_csrf_token')) { fd.append('_csrf_token', csrf()); }
        return fetch(url, {method: 'POST', body: fd, credentials: 'same-origin',
                           headers: {'X-Requested-With': 'XMLHttpRequest', 'X-CSRF-Token': csrf()}})
            .then(function (r) {
                return r.json().catch(function () { return {}; }).then(function (d) {
                    d._status = r.status;
                    return d;
                });
            });
    }

    function panel() {
        var p = document.getElementById('arb-consequences');
        if (!p) {
            p = el('aside', {id: 'arb-consequences', 'class': 'arb-panel', role: 'status', 'aria-live': 'polite'});
            document.body.appendChild(p);
        }
        p.replaceChildren();
        return p;
    }

    function showConsequences(d) {
        if (!d || !d.labels) { return; }
        var L = d.labels;
        var p = panel();
        var head = el('div', {'class': 'arb-head'});
        head.appendChild(el('strong', {}, L.title));
        var close = el('button', {type: 'button', 'class': 'arb-close', 'aria-label': L.close}, '×');
        close.addEventListener('click', function () { p.remove(); });
        head.appendChild(close);
        p.appendChild(head);
        var ul = el('ul', {'class': 'arb-lines'});
        (d.lines || []).forEach(function (x) {
            var li = el('li', {'class': 'arb-' + x.kind});
            if (x.url) { li.appendChild(el('a', {href: x.url}, x.text)); } else { li.textContent = x.text; }
            ul.appendChild(li);
        });
        if (!(d.lines || []).length) { ul.appendChild(el('li', {'class': 'arb-none'}, L.nothing)); }
        p.appendChild(ul);
        var actions = el('div', {'class': 'arb-actions'});
        if (d.case && d.case.url) {
            var b = el('button', {type: 'button', 'class': 'btn btn-primary btn-sm'}, L.case);
            b.addEventListener('click', function () {
                b.disabled = true;
                post(d.case.url).then(function (r) {
                    if (r.case_id) {
                        window.location.href = d.case.url.split('/documents/')[0] + '/decisions/' + r.case_id;
                    } else { b.disabled = false; }
                });
            });
            actions.appendChild(b);
        }
        if (d.run && d.run.closed && d.run.closure_url) {
            actions.appendChild(el('a', {href: d.run.closure_url, 'class': 'btn btn-secondary btn-sm'}, L.closed));
        }
        if (actions.childNodes.length) { p.appendChild(actions); }
        if (!d.case && !(d.run && d.run.closed)) {
            setTimeout(function () { if (p.isConnected && !p.matches(':hover')) { p.remove(); } }, 9000);
        }
    }

    /* Review page: the row forms (validate / reject / defer) are posted without reloading. A signal without a
       date falls back to the classic post, which brings the analyst to the dating field. */
    function interceptForms(root) {
        root.addEventListener('submit', function (ev) {
            var f = ev.target;
            var m = f && f.getAttribute('action') && f.getAttribute('action').match(ACTIONS);
            if (!m) { return; }
            ev.preventDefault();
            post(f.getAttribute('action'), new FormData(f)).then(function (d) {
                if (d.undated || d._status >= 400 || !d.ok) { f.submit(); return; }
                if (m[2] !== 're-anchor' && typeof window._markSignalDone === 'function') {
                    window._markSignalDone(m[1], d.status);
                }
                var row = f.closest('[data-row]');
                if (row) { row.classList.add('ib-done'); }
                showConsequences(d);
            }).catch(function () { f.submit(); });
        });
    }

    window.StradaArbitrate = {post: post, showConsequences: showConsequences, interceptForms: interceptForms};

    /* Inbox: keyboard triage on the proposed signals. */
    function initInbox(root) {
        var rows = function () { return Array.prototype.slice.call(root.querySelectorAll('.ib-row[data-sig]')); };
        var cur = 0;
        function focus(i) {
            var r = rows();
            if (!r.length) { return; }
            cur = Math.max(0, Math.min(i, r.length - 1));
            r.forEach(function (x, j) { x.classList.toggle('ib-current', j === cur); });
            r[cur].focus({preventScroll: false});
        }
        function act(action) {
            var r = rows()[cur];
            if (!r) { return; }
            var base = root.getAttribute('data-base');
            var fd = new FormData();
            if (action === 'reject') {
                var reason = r.querySelector('.ib-reason');
                if (reason && reason.value) { fd.append('rejection_reason', reason.value); }
            }
            r.classList.add('ib-busy');
            post(base + '/documents/signals/' + r.getAttribute('data-sig') + '/' + action, fd).then(function (d) {
                r.classList.remove('ib-busy');
                if (d.undated) {
                    window.location.href = r.getAttribute('data-review');
                    return;
                }
                if (!d.ok) { return; }
                r.classList.add('ib-done');
                r.removeAttribute('data-sig');
                var n = root.querySelector('[data-ib-count]');
                if (n) { n.textContent = String(rows().length); }
                showConsequences(d);
                focus(cur);
            });
        }
        root.addEventListener('click', function (ev) {
            var b = ev.target.closest('[data-ib-act]');
            if (!b) { return; }
            var r = b.closest('.ib-row');
            cur = rows().indexOf(r);
            act(b.getAttribute('data-ib-act'));
        });
        document.addEventListener('keydown', function (ev) {
            if (ev.ctrlKey || ev.metaKey || ev.altKey) { return; }
            var t = ev.target;
            if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) {
                return;
            }
            var k = ev.key.toLowerCase();
            var map = {j: function () { focus(cur + 1); }, k: function () { focus(cur - 1); },
                       v: function () { act('validate'); }, r: function () { act('reject'); },
                       d: function () { act('defer'); },
                       o: function () { var r = rows()[cur]; if (r) { window.location.href = r.getAttribute('data-review'); } }};
            if (map[k] && rows().length) { ev.preventDefault(); map[k](); }
        });
        focus(0);
    }

    window.StradaInbox = {init: initInbox};

    document.addEventListener('DOMContentLoaded', function () {
        var review = document.querySelector('[data-arbitration-root]');
        if (review) { interceptForms(review); }
        var inbox = document.querySelector('[data-inbox-root]');
        if (inbox) { initInbox(inbox); }
    });
})();
