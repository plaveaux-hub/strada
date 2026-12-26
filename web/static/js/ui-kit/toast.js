/**
 * ui-kit/toast.js — Toast notification system
 *
 * API:
 *   window.STRADA.toast.show(message, type?, duration?)
 *   showToast(message, type?, duration?)   // backward compat
 *
 * Types: 'success' | 'error' | 'warning' | 'info'
 *
 * Emits CustomEvent 'strada:toast' on document for logging/testing.
 */
(function () {
    'use strict';

    var ICONS = { success: '✓', error: '✗', warning: '⚠', info: 'ℹ' };
    var DEFAULT_DURATION = 3500;

    function show(message, type, duration) {
        type = type || 'info';
        duration = duration || DEFAULT_DURATION;

        var container = document.getElementById('toast-container');
        if (!container) return;

        var toast = document.createElement('div');
        toast.className = 'toast toast-' + type;
        toast.innerHTML =
            '<span class="toast-icon">' + (ICONS[type] || '') + '</span>' +
            '<span>' + message + '</span>' +
            '<button class="toast-close" aria-label="Close">&times;</button>';

        toast.querySelector('.toast-close').addEventListener('click', function () {
            toast.remove();
        });

        container.appendChild(toast);

        setTimeout(function () {
            toast.style.animation = 'toastOut 0.3s forwards';
            setTimeout(function () { toast.remove(); }, 300);
        }, duration);

        // Emit event for testability
        document.dispatchEvent(new CustomEvent('strada:toast', {
            detail: { message: message, type: type }
        }));
    }

    // ── Namespace ──
    window.STRADA = window.STRADA || {};
    window.STRADA.toast = { show: show };

    // ── Backward compatibility ──
    window.showToast = show;

})();
