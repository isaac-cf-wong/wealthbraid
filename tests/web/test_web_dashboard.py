"""The overview's widgets, the page that arranges them, and the geometry of the charts."""

from __future__ import annotations

import datetime as dt
import itertools
import re
from decimal import Decimal
from html import unescape

import pytest
from conftest import HUMAN, client_for, entry, open_accounts

from wealthbraid.book.verify import verify_book
from wealthbraid.services.charts import OTHER, Chart, Link, Series
from wealthbraid.services.dashboard import DEFAULT, FILE_NAME, KINDS, Widget, read, write
from wealthbraid.web.app import create_app
from wealthbraid.web.charts import HEIGHT, draw, tick_labels, ticks

BASE = "http://127.0.0.1:8765"
ORIGIN = {"origin": BASE}


@pytest.fixture
def client(funded_book):
    return client_for(
        create_app(funded_book, port=8765), base_url=BASE, raise_server_exceptions=False, follow_redirects=False
    )


def _token(client):
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/dashboard").text).group(1)


def _form(client, widgets, action, **extra):
    return {
        "csrf": _token(client),
        "type": [widget.type for widget in widgets],
        "width": [widget.width for widget in widgets],
        "period": [widget.period if widget.kind.period else "" for widget in widgets],
        "account": [widget.account or "" for widget in widgets],
        "action": action,
        **extra,
    }


def _post(client, widgets, action, headers=ORIGIN, **extra):
    return client.post("/dashboard", data=_form(client, widgets, action, **extra), headers=headers)


def _types(html):
    return re.findall(r'name="type" value="([^"]+)"', html)


def test_the_overview_shows_the_default(client):
    html = client.get("/").text
    assert re.findall(r'<section class="[^"]*" aria-label="([^"]+)"', html) == [KINDS[w.type].title for w in DEFAULT]
    assert 'href="/dashboard"' in html


def test_every_widget_is_drawn_with_its_numbers(client, funded_book):
    widgets = [Widget(kind, account="Assets:Bank" if kind == "account-balance" else None) for kind in KINDS]
    write(funded_book.root, widgets)
    html = client.get("/").text
    assert html.count("<section") == len(KINDS)
    assert html.count('<details class="numbers">') == len(KINDS) - 2
    assert "Balance of an account: Assets:Bank" in html
    assert 'class="warning"' not in html


def test_an_empty_book_opens_with_every_widget(book):
    write(book.root, [Widget(kind) for kind in KINDS])
    response = client_for(create_app(book, port=8765), base_url=BASE).get("/")
    assert response.status_code == 200
    assert response.text.count("Nothing to show yet.") == len(KINDS) - 3
    assert "Choose an account for this chart." in response.text


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("[[widget", "dashboard.toml cannot be read"),
        ('[[widget]]\ntype = "pie"', "unknown type &#39;pie&#39;"),
        ('[[widget]]\ntype = "net-worth"\nperiod = "week"', "unknown period &#39;week&#39;"),
        ('[[widget]]\ntype = "account-balance"\naccount = "Assets:<b>"', "This book has no account Assets:&lt;b&gt;"),
        ('[[widget]]\ntype = "spending-trend"\naccount = "Assets:Bank"', "Assets:Bank is not below Expenses"),
    ],
)
def test_a_mistake_in_the_file_is_shown_and_the_file_is_left_alone(client, funded_book, text, said):
    path = funded_book.root / FILE_NAME
    path.write_text(text)
    for page in ("/", "/dashboard"):
        response = client.get(page)
        assert response.status_code == 200
        assert "<b>" not in response.text
    assert said in client.get("/").text
    assert _post(client, DEFAULT, "up:1").status_code == 200
    assert path.read_text() == text
    assert _post(client, DEFAULT, "save").status_code == 303
    assert read(funded_book.root) == (DEFAULT, [])


def test_saving_changes_neither_the_records_nor_the_audit(client, funded_book):
    def files():
        return {
            path: path.read_bytes() for path in funded_book.root.rglob("*") if path.is_file() and path.name != FILE_NAME
        }

    before, report = files(), verify_book(funded_book)
    response = _post(client, [Widget("assets")], "save")
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert files() == before
    assert verify_book(funded_book) == report
    assert report.ok
    assert read(funded_book.root) == ((Widget("assets"),), [])


THREE = (Widget("figures", "full"), Widget("assets"), Widget("recent"))


@pytest.mark.parametrize(
    ("action", "after", "focus"),
    [
        ("up:2", ["figures", "recent", "assets"], "up:1"),
        ("up:1", ["assets", "figures", "recent"], "down:0"),
        ("down:0", ["assets", "figures", "recent"], "down:1"),
        ("down:1", ["figures", "recent", "assets"], "up:2"),
        ("remove:0", ["assets", "recent"], "remove:0"),
        ("remove:2", ["figures", "assets"], "remove:1"),
        ("add", ["figures", "assets", "recent", "holdings"], "up:3"),
        ("reset", [widget.type for widget in DEFAULT], "down:0"),
    ],
)
def test_a_step_returns_the_form_and_saves_nothing(client, funded_book, action, after, focus):
    response = _post(client, THREE, action, new="holdings")
    assert response.status_code == 200
    assert _types(response.text) == after
    assert re.findall(r'value="([^"]+)"[^>]* autofocus', response.text) == [focus]
    assert not (funded_book.root / FILE_NAME).exists()


def test_removing_the_last_widget_and_saving_gives_an_empty_overview(client, funded_book):
    response = _post(client, [Widget("assets")], "remove:0")
    assert _types(response.text) == []
    assert _post(client, [], "save").status_code == 303
    assert "Nothing is shown here yet" in client.get("/").text
    assert _types(_post(client, [], "add", new="assets").text) == ["assets"]


def test_what_was_chosen_survives_a_step(client):
    widgets = (Widget("account-balance", "full", "3m", "Assets:Gone"), Widget("account-balance", "half", "all"))
    html = _post(client, widgets, "down:0").text
    assert '<option selected value="Assets:Gone">Assets:Gone (not in this book)</option>' in html
    assert re.findall(r'<option value="(\w+)" selected>', html)[:2] == ["all", "3m"]


def test_only_an_account_that_is_missing_is_called_missing(client):
    widgets = [Widget("spending-trend", account="Expenses"), Widget("spending-trend", account="Expenses:Nope")]
    html = _post(client, widgets, "down:0").text
    assert re.findall(r">([^<>]+) \(not in this book\)", html) == ["Expenses:Nope"]


@pytest.mark.parametrize("amount", ["1e30", "1e400", "1e-400", "1e999998", "1e-999999"])
@pytest.mark.parametrize("commodity", ["EUR", "USD"])
def test_the_overview_opens_with_amounts_of_any_size(book, amount, commodity):
    open_accounts(book, "Assets:Bank", "Income:Salary", "Expenses:Food")
    changes = [
        {"kind": "price", "data": {"date": "2026-01-01", "base": "USD", "quote": "EUR", "rate": "0.9"}},
        {"kind": "entry", "data": entry("2026-02-01", ("Assets:Bank", amount), ("Income:Salary", f"-{amount}"))},
        {"kind": "entry", "data": entry("2026-03-01", ("Expenses:Food", amount), ("Assets:Bank", f"-{amount}"))},
        {"kind": "entry", "data": entry("2026-04-01", ("Assets:Bank", amount), ("Income:Salary", f"-{amount}"))},
        {"kind": "entry", "data": entry("2026-04-02", ("Assets:Bank", "0.01"), ("Income:Salary", "-0.01"))},
    ]
    for change in changes[1:]:
        for posting in change["data"]["postings"]:
            posting["commodity"] = commodity
    book.propose(actor=HUMAN, tool="t", summary="s", reasoning="r", confidence=1.0, approve=True, changes=changes)
    write(book.root, [Widget(kind, account="Assets" if kind == "account-balance" else None) for kind in KINDS])
    response = client_for(create_app(book, port=8765), base_url=BASE).get("/")
    assert response.status_code == 200
    assert response.text.count('<details class="numbers">') >= 4


@pytest.mark.parametrize(
    "changes",
    [
        # The sum, the product with a price, and the ratio are not decimals.
        [("Assets:Bank", "Income:Salary", "9e999999", "EUR")] * 2,
        [("Assets:Bank", "Income:Salary", "1e999998", "USD")],
        [("Assets:Bank", "Income:Salary", "1e-999999", "EUR"), ("Expenses:Food", "Assets:Bank", "1", "EUR")],
    ],
)
def test_what_cannot_be_calculated_is_said_and_the_rest_is_shown(book, changes):
    open_accounts(book, "Assets:Bank", "Income:Salary", "Expenses:Food")
    today = dt.datetime.now().astimezone().date().isoformat()
    data = [entry(today, (to, amount), (of, f"-{amount}"), commodity=code) for to, of, amount, code in changes]
    price = {"kind": "price", "data": {"date": today, "base": "USD", "quote": "EUR", "rate": "100"}}
    book.propose(
        actor=HUMAN,
        tool="t",
        summary="s",
        reasoning="r",
        confidence=1.0,
        approve=True,
        changes=[price, *({"kind": "entry", "data": item} for item in data)],
    )
    write(book.root, [Widget(kind, account="Assets" if kind == "account-balance" else None) for kind in KINDS])
    client = client_for(create_app(book, port=8765), base_url=BASE, raise_server_exceptions=False)
    response = client.get("/")
    assert response.status_code == 200
    assert "Net worth, this month saved" in response.text
    assert "too large, or too far apart in size, to calculate with." in response.text
    assert "Proposals awaiting you" in response.text
    assert "Recent activity" in response.text
    assert response.text.count("<section") == len(KINDS)
    for page in ("/review", "/lines", "/reconciliations", "/entries", "/operations", "/verify"):
        assert client.get(page).status_code == 200, page
    for page in ("/reports", "/reports?account=Assets:Bank"):
        assert client.get(page).status_code in (200, 422), page


@pytest.mark.parametrize("action", ["up:3", "up:-1", "up:", "up:x", "up:²", "fly:0", "", "add"])
def test_a_step_that_does_not_exist_is_refused(client, action):
    assert _post(client, THREE, action, new="pie").status_code == 422


@pytest.mark.parametrize(
    "changed", [{"type": ["pie"] * 3}, {"width": ["wide"] * 3}, {"period": ["week"] * 3}, {"account": ["x"]}]
)
def test_a_form_with_wrong_fields_is_refused(client, funded_book, changed):
    assert _post(client, THREE, "save", **changed).status_code == 422
    assert not (funded_book.root / FILE_NAME).exists()


def test_the_layout_changes_only_with_the_token_and_from_this_server(client, funded_book):
    assert _post(client, THREE, "save", csrf="bad").status_code == 403
    assert _post(client, THREE, "save", headers={}).status_code == 403
    assert _post(client, THREE, "save", headers={"origin": "http://evil.example"}).status_code == 403
    assert not (funded_book.root / FILE_NAME).exists()


def test_the_ledger_can_be_limited_to_the_days_a_chart_links_to(client):
    def dates(query):
        return re.findall(r'<td class="small nowrap">([\d-]+)</td>', client.get(f"/entries?{query}").text)

    both = dates("")
    assert len(both) == 2
    assert dates("start=2026-01-31&end=2026-01-31") == ["2026-01-31"]
    assert dates("start=2026-02-01") == [day for day in both if day >= "2026-02-01"]
    assert dates("end=2026-01-01") == []
    assert client.get("/entries?start=soon").status_code == 400


def test_a_link_leads_to_the_entries_that_its_row_counts(book):
    """Money can be booked on an account that has others below it; those have rows of their own."""
    open_accounts(book, "Assets:Bank", "Assets:Bank:Savings", "Expenses:Food", "Expenses:Food:Out")
    today = dt.datetime.now().astimezone().date().isoformat()
    changes = [
        entry(today, ("Expenses:Food", "1"), ("Assets:Bank", "-1"), payee="parents"),
        entry(today, ("Expenses:Food:Out", "2"), ("Assets:Bank:Savings", "-2"), payee="children"),
    ]
    changes = [{"kind": "entry", "data": data} for data in changes]
    book.propose(actor=HUMAN, tool="t", summary="s", reasoning="r", confidence=1.0, approve=True, changes=changes)
    client = client_for(create_app(book, port=8765), base_url=BASE)

    def behind(widget):
        write(book.root, [widget])
        rows = re.findall(r'<a class="bar-name" href="([^"]+)" title="([^"]+)"', client.get("/").text)
        return {
            name: re.findall("parents|children", client.get(unescape(href)).text.partition("<tbody>")[2])
            for href, name in rows
        }

    for kind in ("spending-category", "month-average"):
        assert behind(Widget(kind)) == {"Food": ["children", "parents"]}
        assert behind(Widget(kind, account="Expenses:Food")) == {"Food (itself)": ["parents"], "Out": ["children"]}
    assert behind(Widget("assets")) == {"Bank": ["parents"], "Bank:Savings": ["children"]}
    assert '<option value="1" selected>left out' in client.get("/entries?account=Assets:Bank&exact=1").text
    assert '<option value="1" selected>left out' not in client.get("/entries?account=Assets:Bank").text


# -- geometry -------------------------------------------------------------


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        ("0", "0", "0 0.25 0.5 0.75 1"),
        ("0", "100", "0 25 50 75 100"),
        ("0", "3100", "0 1000 2000 3000 4000"),
        ("-400", "2000", "-1000 0 1000 2000"),
        ("9800", "10100", "9800 9900 10000 10100"),
        ("0.1", "0.3", "0.1 0.15 0.2 0.25 0.3"),
        # A balance that hardly changes is a flat line in the middle, not one far above zero.
        ("50", "50", "49.6 49.8 50 50.2 50.4"),
        ("-50", "-50", "-50.4 -50.2 -50 -49.8 -49.6"),
        ("5000000", "5000001", "4960000 4980000 5000000 5020000 5040000"),
    ],
)
def test_axis_numbers_are_round_and_enclose_the_values(low, high, expected):
    assert ticks(Decimal(low), Decimal(high)) == [Decimal(number) for number in expected.split()]


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("other", ["0", "0.98", "0.995", "1"])
def test_axis_numbers_at_every_size(sign, other):
    exponents = [*range(-15, 19), -999_999, -400, 400, 999_998]
    for exponent, digits in itertools.product(exponents, ("1", "1.01", "2.49", "3.3", "5", "7.77", "9.99")):
        value = sign * Decimal(digits).scaleb(exponent)
        plot = draw(_chart("line", [value, value * Decimal(other)]), "half")["plot"]
        assert 3 <= len(plot["axis"]) <= 7
        labels = [tick["label"] for tick in plot["axis"]]
        assert plot["margin"] >= max(44, 7 * max(map(len, labels)))
        assert len(set(labels)) == len(labels)
        assert max(map(len, labels)) <= (11 if abs(exponent) < 20 else 16)
        assert all(0 <= mark["y"] <= HEIGHT for mark in (*plot["axis"], *plot["ends"]))


@pytest.mark.parametrize(
    ("values", "unit", "expected"),
    [
        ("0 2500 5000", "EUR", "0 2,500 5,000"),
        ("0 5000 10000", "EUR", "0 5K 10K"),
        ("-2500 0 12500", "EUR", "-2.5K 0 12.5K"),
        ("0 10000000", "EUR", "0 10M"),
        ("0 2E+10", "EUR", "0 20B"),
        ("0 2.5E+400", "EUR", "0 2.5e400"),
        ("0 1E-7 2E-7", "EUR", "0 1e-7 2e-7"),
        ("-50 0 100", "%", "-50% 0% 100%"),
        ("-2E+7 0", "%", "-20M% 0%"),
    ],
)
def test_axis_labels(values, unit, expected):
    assert tick_labels([Decimal(value) for value in values.split()], unit) == expected.split()


def _chart(form, *series, unit="EUR"):
    rows = tuple(f"r{at}" for at in range(len(series[0])))
    named = tuple(
        Series(f"s{at}", tuple(None if value is None else Decimal(value) for value in values))
        for at, values in enumerate(series)
    )
    return Chart(form, unit, rows, named, links=(Link(None, dt.date(2026, 1, 1)),) * len(rows), ticks=rows)


def test_columns_stand_on_zero_and_have_heights_in_proportion():
    plot = draw(_chart("columns", [100, 50], [0, -100]), "half")["plot"]
    tall, short = plot["above"]
    # 4 pixels run past the zero line, where they are cut off.
    assert tall["y"] + tall["height"] - 4 == pytest.approx(plot["zero"])
    assert tall["height"] - 4 == pytest.approx(2 * (short["height"] - 4))
    (down,) = plot["below"]
    assert (down["y"], down["height"]) == (-4, tall["height"])
    assert (tall["slot"], down["slot"]) == (1, 2)


def test_stacks_add_up_and_a_refund_goes_below_zero():
    plot = draw(_chart("stack", [100], [100], [-50]), "half")["plot"]
    lower, upper = plot["above"]
    assert upper["y"] + upper["height"] + 2 == pytest.approx(lower["y"])
    assert lower["y"] + lower["height"] == pytest.approx(plot["zero"])
    (refund,) = plot["below"]
    assert refund["y"] == pytest.approx(2)
    assert refund["height"] + 2 == pytest.approx((lower["height"] + 2) / 2)


def test_a_line_breaks_at_a_gap_and_a_lone_point_gets_a_dot():
    plot = draw(_chart("line", [1, 2, None, 3, None], unit="%"), "half")["plot"]
    (line,) = plot["lines"]
    assert re.sub(r"[\d. ]+", "", line["path"]) == "MLM"
    assert [end["x"] for end in plot["ends"]] == [70]
    assert [len(band["dots"]) for band in plot["bands"]] == [1, 1, 0, 1, 0]


@pytest.mark.parametrize("form", ["line", "columns", "stack"])
@pytest.mark.parametrize(
    "values", [[0], [None], [0, 0], [None, None], ["0.01"], [-5, 5], ["99999999999.99"], ["1e400", "-1e-400"]]
)
def test_plots_stay_inside_their_frame(form, values):
    if form != "line" and None in values:
        values = [0 for _ in values]
    plot = draw(_chart(form, values), "full")["plot"]
    assert 0 <= plot["zero"] <= HEIGHT
    assert all(0 <= tick["y"] <= HEIGHT for tick in plot["axis"])
    assert all(0 <= dot["y"] <= HEIGHT for band in plot["bands"] for dot in band["dots"])
    assert all(bar["x"] >= 0 and bar["x"] + bar["width"] <= 100 for bar in plot["above"] + plot["below"])


@pytest.mark.parametrize("count", range(1, 25))
def test_a_time_axis_has_at_most_six_labels_and_always_the_last(count):
    labels = draw(_chart("line", list(range(count))), "half")["plot"]["labels"]
    assert 1 <= len(labels) <= 6
    assert labels[0]["text"] == f"r{count - 1}"


def test_bars_share_one_scale_with_negative_values_and_marks():
    bars = draw(_chart("compare", [100, -100], [50, None]), "half")["bars"]
    assert bars == [{"x": 50, "width": 50, "mark": 75}, {"x": 0, "width": 50, "mark": None}]
    assert draw(_chart("bars", [0]), "half")["bars"] == [{"x": 0, "width": 0, "mark": None}]


def test_values_are_exact_and_have_the_same_number_of_decimals():
    view = draw(_chart("line", ["1E+3", "0.10", None, "-2.125"]), "half")
    assert [row["values"] for row in view["table"]["rows"]] == [["1000.000"], ["0.100"], ["—"], ["-2.125"]]
    assert view["latest"] == "-2.125"
    assert draw(_chart("line", [None, "5"], unit="%"), "half")["latest"] == "5%"
    # The heading says "now", so an earlier value will not do.
    assert draw(_chart("line", ["5", None], unit="%"), "half")["latest"] is None
    assert draw(_chart("line", [None]), "half")["latest"] is None
    # Hundreds of digits help nobody.
    huge = draw(_chart("line", ["1.25E+400", "3"]), "half")["table"]["rows"]
    assert [row["values"] for row in huge] == [["1.25E+400"], ["3"]]
    assert draw(_chart("line", ["1E-400"]), "half")["latest"] == "1E-400"


def test_a_split_of_tiny_amounts_keeps_its_proportions():
    chart = Chart(
        "split", "EUR", ("A", "B"), (Series("Value", (Decimal("3E-400"), Decimal("1E-400"))),), links=(None, None)
    )
    assert [part["width"] for part in draw(chart, "half")["parts"]] == [75, 25]


def test_the_rest_is_grey():
    chart = Chart("split", "EUR", ("EUR", OTHER), (Series("Value", (Decimal(3), Decimal(1))),), links=(None, None))
    assert draw(chart, "half")["parts"] == [{"x": 0, "width": 75, "slot": 1}, {"x": 75, "width": 25, "slot": 0}]
