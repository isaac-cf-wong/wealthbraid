"""Where the marks of a chart go.

A plot is as wide as its place on the page, so horizontal positions are
percentages; vertical ones are pixels. The templates turn both into SVG.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from decimal import MAX_EMAX, MIN_EMIN, ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from typing import Any
from urllib.parse import urlencode

from wealthbraid.services.charts import OTHER, Chart, Link, Series

HEIGHT = 200
_ZERO = Decimal(0)
_TOP = 8
_MOST_TICKS = 6
# Pixels for the labels of the vertical axis: at least, and for each letter.
_MARGIN, _LETTER = 44, 7
_GAP = 2
_ROUND = 4
_COMPACT_FROM = 10_000
_COMPACT = ((Decimal(10**9), "B"), (Decimal(10**6), "M"), (Decimal(10**3), "K"))
# Other sizes are written with an exponent.
_PLAIN_FROM, _PLAIN_BELOW = Decimal("0.001"), Decimal(10**13)
_MOST_DIGITS = 30
_STEPS = tuple(map(Decimal, ("1", "2", "2.5", "5", "10")))
# How wide a column may get, in percent of the plot: about 24 pixels on a wide screen.
_WIDEST = {"half": 5.0, "full": 2.4}


def ticks(low: Decimal, high: Decimal) -> list[Decimal]:
    """Choose round numbers for an axis.

    Args:
        low: The smallest value.
        high: The largest value.

    Returns:
        Three to seven evenly spaced numbers that enclose both values.

    """
    largest = max(abs(low), abs(high))
    if not largest:
        high = Decimal(1)
    elif high - low < largest / 100:
        # Without this, a balance that changes by a cent would look like one that soars.
        middle = (low + high) / 2
        low, high = middle - largest / 200, middle + largest / 200
    rough = (high - low) / 4
    unit = Decimal(1).scaleb(rough.adjusted())
    step = next(size * unit for size in _STEPS if size * unit >= rough)
    first, last = (low / step).to_integral_value(ROUND_FLOOR), (high / step).to_integral_value(ROUND_CEILING)
    return [number * step for number in range(int(first), int(last) + 1)]


def tick_labels(values: Sequence[Decimal], unit: str) -> list[str]:
    """Write the numbers of an axis, all in the same style and short enough for its margin.

    Args:
        values: The numbers.
        unit: The unit; only ``%`` is written.

    Returns:
        One label for each number.

    """
    largest = max(abs(value) for value in values)
    percent = "%" if unit == "%" else ""
    if not _PLAIN_FROM <= largest < _PLAIN_BELOW:
        return [(f"{value.normalize():e}".replace("e+", "e") if value else "0") + percent for value in values]
    size, letter = Decimal(1), ""
    if largest >= _COMPACT_FROM:
        size, letter = next(pair for pair in _COMPACT if largest >= pair[0] * 10)
    return [f"{(value / size).normalize():,f}{letter if value else ''}{percent}" for value in values]


def _href(link: Link | None) -> str | None:
    if link is None:
        return None
    fields: dict[str, Any] = {"account": link.account, "start": link.start, "end": link.end}
    fields["exact"] = "1" if link.exact else None
    return "/entries?" + urlencode({key: str(value) for key, value in fields.items() if value})


def _slots(chart: Chart) -> list[int]:
    """The colour of each series, or of each row of a split bar; 0 is grey, for the rest."""
    names = chart.rows if chart.form == "split" else [series.name for series in chart.series]
    return [0 if name == OTHER and number == len(names) else number for number, name in enumerate(names, start=1)]


def _written(series: Series) -> list[str]:
    """Write exact values, all with as many decimals as the one that has most, or with exponents if that is long."""
    known = [value for value in series.values if value is not None]
    places = max((-int(value.as_tuple().exponent) for value in known), default=0)
    if places > _MOST_DIGITS or any(value.adjusted() > _MOST_DIGITS for value in known):
        return ["—" if value is None else str(value) for value in series.values]
    return ["—" if value is None else f"{value:.{max(places, 0)}f}" for value in series.values]


def _table(chart: Chart) -> dict[str, Any]:
    columns = [*chart.series, *chart.more]
    written = [_written(series) for series in columns]
    colours = [] if chart.form in ("split", "bars") else _slots(chart)
    return {
        "columns": [
            {"name": series.name, "slot": colours[at] if at < len(colours) else None}
            for at, series in enumerate(columns)
        ],
        "rows": [
            {
                "name": name,
                "href": _href(chart.links[at]),
                "values": [values[at] for values in written],
            }
            for at, name in enumerate(chart.rows)
        ],
    }


def _plot(chart: Chart, width: str) -> dict[str, Any]:
    """Place lines, columns or stacks over a time axis."""
    count = len(chart.rows)
    values = [series.values for series in chart.series]
    known = [value for series in values for value in series if value is not None]
    if chart.form == "stack":
        by_row = list(zip(*values, strict=True)) or [(_ZERO,)] * count
        known = [sum((v for v in row if v and v > 0), _ZERO) for row in by_row]
        known += [sum((v for v in row if v and v < 0), _ZERO) for row in by_row]
    if chart.form != "line" or chart.unit == "%":
        known.append(_ZERO)
    scale = ticks(min(known), max(known)) if known else ticks(_ZERO, _ZERO)
    low, high = scale[0], scale[-1]

    def y(value: Decimal) -> float:
        return round(_TOP + float((high - value) / (high - low)) * (HEIGHT - _TOP), 2)

    band = 100 / count
    centres = [round(band * (at + 0.5), 3) for at in range(count)]
    slots = _slots(chart)
    # A label under every column would overlap on a phone.
    every = math.ceil(count / _MOST_TICKS)
    zero = y(_ZERO) if low <= 0 <= high else HEIGHT
    labels = tick_labels(scale, chart.unit)
    plot: dict[str, Any] = {
        "height": HEIGHT,
        "margin": max(_MARGIN, _LETTER * max(map(len, labels))),
        "zero": zero,
        "axis": [{"y": y(value), "label": label} for value, label in zip(scale, labels, strict=True)],
        "bands": [
            {"x": round(band * at, 3), "width": round(band, 3), "centre": centres[at], "dots": []}
            for at in range(count)
        ],
        "labels": [{"x": centres[at], "text": chart.ticks[at]} for at in range(count - 1, -1, -every)],
        "lines": [],
        "ends": [],
        "above": [],
        "below": [],
    }
    if chart.form == "line":
        _lines(plot, values, slots, y)
    else:
        thick = min(band * 0.7 / (len(values) if chart.form == "columns" else 1), _WIDEST[width])
        for at, row in enumerate(zip(*values, strict=True)):
            marks = [(slot, value or _ZERO) for slot, value in zip(slots, row, strict=True)]
            if chart.form == "stack":
                _stack(plot, marks, centres[at] - thick / 2, thick, y)
            else:
                _columns(plot, marks, centres[at] - thick * len(marks) / 2, thick, y)
    return plot


def _lines(
    plot: dict[str, Any],
    values: Sequence[Sequence[Decimal | None]],
    slots: list[int],
    y: Callable[[Decimal], float],
) -> None:
    """Add a line for each series, broken where a value is missing, and a dot at each end that needs one."""
    for slot, series in zip(slots, values, strict=True):
        points = [
            None if value is None else (band["centre"], y(value))
            for band, value in zip(plot["bands"], series, strict=True)
        ]
        path = ""
        last = max((at for at, point in enumerate(points) if point), default=None)
        for at, point in enumerate(points):
            if point is None:
                continue
            before = at > 0 and points[at - 1] is not None
            after = at + 1 < len(points) and points[at + 1] is not None
            path += f"{'L' if before else 'M'}{point[0]} {point[1]}"
            plot["bands"][at]["dots"].append({"y": point[1], "slot": slot})
            if at == last or not (before or after):
                plot["ends"].append({"x": point[0], "y": point[1], "slot": slot})
        plot["lines"].append({"slot": slot, "path": path})


def _columns(
    plot: dict[str, Any], marks: list[tuple[int, Decimal]], left: float, thick: float, y: Callable[[Decimal], float]
) -> None:
    """Add the columns of one period side by side.

    Only the far end is rounded: the other one runs past the zero line, where it is cut off.
    """
    for number, (slot, value) in enumerate(marks):
        if value:
            top = y(value) if value > 0 else -_ROUND
            _add(
                plot,
                value,
                (left + thick * number, thick * 0.92, top, abs(y(value) - y(_ZERO)) + _ROUND),
                slot,
                _ROUND - 1,
            )


def _stack(
    plot: dict[str, Any], marks: list[tuple[int, Decimal]], left: float, thick: float, y: Callable[[Decimal], float]
) -> None:
    """Add the parts of one period on top of each other, those below zero downwards."""
    level = {True: _ZERO, False: _ZERO}
    for slot, value in marks:
        if not value:
            continue
        near, far = y(level[value > 0]), y(level[value > 0] + value)
        level[value > 0] += value
        # The gap keeps neighbours apart. A sliver keeps its height, or it would vanish.
        gap = _GAP if abs(near - far) > _GAP * 2 else 0
        top = far if value > 0 else near + gap - plot["zero"]
        _add(plot, value, (left, thick, top + (gap if value > 0 else 0), abs(near - far) - gap), slot, 0)


def _add(
    plot: dict[str, Any], value: Decimal, place: tuple[float, float, float, float], slot: int, rounding: int
) -> None:
    left, wide, top, tall = place
    plot["above" if value > 0 else "below"].append(
        {
            "x": round(left, 3),
            "width": round(wide, 3),
            "y": round(top, 2),
            "height": round(tall, 2),
            "round": rounding,
            "slot": slot,
        }
    )


def _bars(chart: Chart) -> list[dict[str, Any]]:
    """Place horizontal bars, and on each the mark of the value it is compared with."""
    main = [value or _ZERO for value in chart.series[0].values]
    marks = chart.series[1].values if len(chart.series) > 1 else (None,) * len(main)
    known = [*main, *(mark for mark in marks if mark is not None), _ZERO]
    low, high = min(known), max(known)
    span = (high - low) or Decimal(1)

    def x(value: Decimal) -> float:
        return round(float((value - low) / span) * 100, 3)

    return [
        {
            "x": min(x(_ZERO), x(value)),
            "width": round(abs(x(value) - x(_ZERO)), 3),
            "mark": None if mark is None else x(mark),
        }
        for value, mark in zip(main, marks, strict=True)
    ]


def _split(chart: Chart) -> list[dict[str, Any]]:
    values = [value or _ZERO for value in chart.series[0].values]
    total, at, parts = sum(values, _ZERO), 0.0, []
    for value, slot in zip(values, _slots(chart), strict=True):
        share = float(value / total) * 100
        parts.append({"x": round(at, 3), "width": round(share, 3), "slot": slot})
        at += share
    return parts


def draw(chart: Chart, width: str) -> dict[str, Any]:
    """Prepare a chart for the template.

    Args:
        chart: The numbers.
        width: ``half`` or ``full``, the width of its place on the overview.

    Returns:
        The form, the marks, the legend, the notes, and all numbers as a table.

    """
    view: dict[str, Any] = {"form": chart.form, "unit": chart.unit, "notes": chart.notes, "empty": not chart.rows}
    if not chart.rows:
        return view
    view["table"] = _table(chart)
    view["legend"] = (
        [{"name": series.name, "slot": slot} for series, slot in zip(chart.series, _slots(chart), strict=True)]
        if chart.form in ("columns", "stack")
        else []
    )
    # A book may hold any finite amount, so what is computed from one needs a wider range.
    with localcontext(Emax=MAX_EMAX, Emin=MIN_EMIN):
        if chart.form in ("bars", "compare"):
            view["bars"] = _bars(chart)
        elif chart.form == "split":
            view["parts"] = _split(chart)
        else:
            view["plot"] = _plot(chart, width)
    if chart.form == "line":
        latest = [row["values"][0] for row in view["table"]["rows"] if row["values"][0] != "—"]
        view["latest"] = latest[-1] + ("%" if chart.unit == "%" else "") if latest else None
    return view
