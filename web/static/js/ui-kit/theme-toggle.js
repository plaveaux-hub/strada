/**
 * ui-kit/theme-toggle.js — Multi-theme switcher (5 themes)
 * Exposes: window.STRADA.theme.set(themeName)
 * Called by: base.html setTheme()
 */
(function() {
    'use strict';
    var VALID = ['dark','light','high-contrast','blue','green'];

    function set(theme) {
        if (VALID.indexOf(theme) === -1) theme = 'dark';
        document.documentElement.setAttribute('data-theme', theme);
        var sel = document.getElementById('theme-selector');
        if (sel) sel.value = theme;
        fetch('/api/theme', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({theme: theme})
        });
    }

    if (!window.STRADA) window.STRADA = {};
    window.STRADA.theme = { set: set };
})();
