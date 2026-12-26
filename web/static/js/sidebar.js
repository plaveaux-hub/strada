/**
 * STRADA Sidebar — always open (v0.44-revised), folding groups (UX-NAV-1).
 *
 * The sidebar itself never collapses. Its navigation groups (<details
 * class="sidebar-group">) fold and unfold:
 *   - every page load starts with all groups folded, except the group
 *     holding the current page (opened inline right after the sidebar);
 *   - a double-click on a group title folds every other group;
 *   - a folded group shows how many entries it holds;
 *   - in icon-only widths every group is shown open (titles become
 *     separators).
 */

(function () {
  'use strict';

  const LEGACY_KEY = 'strada_sb_state';
  const OLD_GROUPS_PREFIX = 'strada_sb_groups_';
  const ICON_ONLY = '(max-width: 1200px)';

  function initGroups(sidebar) {
    const groups = Array.prototype.slice.call(sidebar.querySelectorAll('details.sidebar-group'));
    if (!groups.length) return;
    const iconOnly = window.matchMedia ? window.matchMedia(ICON_ONLY) : null;

    // Folded state is no longer remembered: drop what earlier versions stored.
    try {
      Object.keys(localStorage).forEach(function (k) {
        if (k.indexOf(OLD_GROUPS_PREFIX) === 0) localStorage.removeItem(k);
      });
    } catch (e) {}

    function holdsActive(g) { return !!g.querySelector('a.active'); }
    function foldedState() {
      groups.forEach(function (g) { g.open = holdsActive(g); });
    }

    groups.forEach(function (g) {
      const count = g.querySelectorAll(':scope > a').length;
      const badge = g.querySelector('.sidebar-group-count');
      if (badge) badge.textContent = count;
      const label = g.querySelector('.sidebar-group-label');
      const summary = g.querySelector('summary');
      if (summary && label) summary.title = label.textContent.trim() + ' (' + count + ')';
      if (holdsActive(g)) g.classList.add('sidebar-group-current');
      if (summary) {
        summary.addEventListener('dblclick', function (ev) {
          ev.preventDefault();
          groups.forEach(function (other) { other.open = (other === g); });
        });
      }
    });

    if (iconOnly && iconOnly.matches) groups.forEach(function (g) { g.open = true; });
    else foldedState();
    if (iconOnly && iconOnly.addEventListener) iconOnly.addEventListener('change', function () {
      if (iconOnly.matches) groups.forEach(function (g) { g.open = true; });
      else foldedState();
    });

    const current = sidebar.querySelector('a.active');
    if (current && current.scrollIntoView) current.scrollIntoView({ block: 'nearest' });
  }

  function init() {
    const sidebar = document.getElementById('project-sidebar');
    if (!sidebar) return;

    // Clear any persisted collapsed state from previous sessions
    try { localStorage.removeItem(LEGACY_KEY); } catch (e) {}

    sidebar.classList.remove('collapsed');
    document.body.classList.remove('sidebar-collapsed');

    const toggleIcon = document.getElementById('sidebar-toggle-icon');
    if (toggleIcon) toggleIcon.style.transform = 'rotate(0deg)';
    const toggleBtn = document.getElementById('sidebar-toggle');
    if (toggleBtn) toggleBtn.setAttribute('aria-expanded', 'true');

    initGroups(sidebar);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
