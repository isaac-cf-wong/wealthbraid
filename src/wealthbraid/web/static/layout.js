// A browser heeds "autofocus" only once per page, but every step replaces the form.
document.addEventListener('htmx:afterSettle', function () {
    const next = document.querySelector('#layout [autofocus]')
    if (next) next.focus()
})
