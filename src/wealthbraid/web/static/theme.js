// Loaded before the page is drawn, so that a remembered theme does not flash.
;(function () {
    'use strict'
    const key = 'wealthbraid-theme'
    const root = document.documentElement

    // Storage can be blocked by the browser; the page then follows the system.
    function remembered() {
        try {
            return localStorage.getItem(key)
        } catch {
            return null
        }
    }

    const saved = remembered()
    if (saved === 'light' || saved === 'dark') root.dataset.theme = saved

    document.addEventListener('DOMContentLoaded', function () {
        const button = document.getElementById('theme-switch')
        button.hidden = false
        button.addEventListener('click', function () {
            const system = matchMedia('(prefers-color-scheme: dark)').matches
                ? 'dark'
                : 'light'
            const next =
                (root.dataset.theme || system) === 'dark' ? 'light' : 'dark'
            root.dataset.theme = next
            try {
                localStorage.setItem(key, next)
            } catch {
                // The choice then lasts until the page is left.
            }
        })
    })
})()
