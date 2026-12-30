// Shows the numbers of a chart under the pointer or the keyboard focus. They are
// read from the table that every chart has, so the charts also work without this.
;(function () {
    'use strict'

    function element(name, className, text) {
        const node = document.createElement(name)
        node.className = className
        node.textContent = text
        return node
    }

    function fill(tip, table, at) {
        const heads = [...table.tHead.rows[0].cells].slice(1)
        const cells = [...table.tBodies[0].rows[at].cells]
        tip.replaceChildren(element('div', 'tip-title', cells[0].textContent))
        heads.forEach(function (head, column) {
            const row = element('div', 'tip-row', '')
            const slot = head.dataset.slot
            row.append(
                element('span', slot ? 'tip-key k' + slot : 'tip-key', ''),
                element('strong', '', cells[column + 1].textContent),
                element('span', 'muted', head.textContent)
            )
            tip.append(row)
        })
    }

    document.querySelectorAll('.plot').forEach(function (plot) {
        const table = plot.closest('.widget').querySelector('.numbers table')
        const bands = [...plot.querySelectorAll('.band')]
        const tip = element('div', 'tip', '')
        tip.hidden = true
        tip.setAttribute('aria-hidden', 'true')
        plot.append(tip)

        function show(band) {
            fill(tip, table, Number(band.dataset.row))
            tip.hidden = false
            const frame = plot.getBoundingClientRect()
            const place = band.getBoundingClientRect()
            const middle = place.left - frame.left + place.width / 2
            const beside = place.width / 2 + 8
            const fits = middle + beside + tip.offsetWidth <= frame.width
            const left = fits
                ? middle + beside
                : middle - beside - tip.offsetWidth
            tip.style.left = Math.max(0, left) + 'px'
        }

        // One stop for the Tab key per chart; the arrow keys go from one period to the next.
        function enter(band) {
            bands.forEach((other) =>
                other.setAttribute('tabindex', other === band ? '0' : '-1')
            )
        }
        enter(bands[bands.length - 1])

        bands.forEach(function (band, at) {
            band.addEventListener('pointerenter', () => show(band))
            band.addEventListener('focus', function () {
                enter(band)
                show(band)
            })
            band.addEventListener('blur', () => (tip.hidden = true))
            band.addEventListener('keydown', function (event) {
                const to = {
                    ArrowLeft: at - 1,
                    ArrowRight: at + 1,
                    Home: 0,
                    End: bands.length - 1,
                }[event.key]
                if (event.key === 'Escape') tip.hidden = true
                if (to === undefined) return
                event.preventDefault()
                if (bands[to]) bands[to].focus()
            })
        })
        plot.addEventListener('pointerleave', () => (tip.hidden = true))
    })
})()
