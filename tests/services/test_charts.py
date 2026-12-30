"""The numbers behind the charts, against values worked out by hand."""

from __future__ import annotations

import datetime as dt
import itertools
from decimal import Decimal

import pytest
from conftest import HUMAN, entry, open_accounts

from wealthbraid.errors import NotFoundError, UsageError
from wealthbraid.services import charts
from wealthbraid.services.reports import cashflow, net_worth

TODAY = dt.date(2026, 4, 10)
CHECKING, BROKER = "Assets:Bank:Checking", "Assets:Broker"


def _d(*values):
    return tuple(None if value is None else Decimal(str(value)) for value in values)


def _post(book, *changes):
    book.propose(actor=HUMAN, tool="t", summary="s", reasoning="r", confidence=1.0, approve=True, changes=list(changes))


def _entry(date, *postings, **extra):
    return {"kind": "entry", "data": entry(date, *postings, **extra)}


@pytest.fixture
def source(book):
    """January to April, with 100 USD bought in February that get a price in March, and one unpriced XYZ.

    Checking: 1000 + 2000 - 500 = 2500; + 2000 - 800 - 90 = 3610; - 400 = 3210; + 2000 - 100 = 5110.
    """
    open_accounts(
        book,
        CHECKING,
        BROKER,
        "Liabilities:Card",
        "Income:Salary",
        "Expenses:Food",
        "Expenses:Food:Eating-Out",
        "Expenses:Rent",
        "Equity:Opening",
    )
    _post(
        book,
        _entry("2026-01-05", (CHECKING, "1000"), ("Equity:Opening", "-1000")),
        _entry("2026-01-25", (CHECKING, "2000"), ("Income:Salary", "-2000")),
        _entry("2026-01-26", ("Expenses:Rent", "500"), (CHECKING, "-500")),
        _entry("2026-02-25", (CHECKING, "2000"), ("Income:Salary", "-2000")),
        _entry("2026-02-26", ("Expenses:Rent", "500"), ("Expenses:Food", "300"), (CHECKING, "-800")),
        _entry("2026-02-27", ("Equity:Opening", "90"), (CHECKING, "-90")),
        _entry("2026-02-27", (BROKER, "100"), ("Equity:Opening", "-100"), commodity="USD"),
        _entry("2026-03-10", ("Expenses:Food:Eating-Out", "400"), (CHECKING, "-400")),
        _entry("2026-03-11", ("Expenses:Food", "7"), (BROKER, "-7"), commodity="USD"),
        {"kind": "price", "data": {"date": "2026-03-01", "base": "USD", "quote": "EUR", "rate": "0.90"}},
        _entry("2026-04-02", (CHECKING, "2000"), ("Income:Salary", "-2000")),
        _entry("2026-04-03", ("Expenses:Food", "100"), (CHECKING, "-100")),
        _entry("2026-04-04", (BROKER, "1"), ("Equity:Opening", "-1"), commodity="XYZ"),
        _entry("2026-04-05", ("Equity:Opening", "250"), ("Liabilities:Card", "-250")),
        # After today: no chart may count it.
        _entry("2026-04-20", ("Expenses:Rent", "9999"), (CHECKING, "-9999")),
    )
    return charts.Source(book.state(), "EUR", TODAY)


def _values(chart):
    return {series.name: series.values for series in (*chart.series, *chart.more)}


def test_net_worth_over_time(source):
    """March: 3210 + 93 USD at 0.90 = 3293.70. April: 5110 + 83.70 - 250 = 4943.70."""
    chart = charts.net_worth_over_time(source, period="12m")
    assert chart.rows == ("2026-01", "2026-02", "2026-03", "2026-04")
    assert _values(chart) == {"Net worth": _d(2500, 3610, "3293.70", "4943.70")}
    assert chart.notes == ("Left out where no price in EUR is recorded: USD, XYZ.",)
    assert chart.links[0] == charts.Link(dt.date(2026, 1, 1), dt.date(2026, 1, 31))
    assert chart.links[-1] == charts.Link(dt.date(2026, 4, 1), TODAY)
    assert net_worth(source.state, as_of=TODAY, currency="EUR")["net_worth"] == "4943.70"


def test_income_and_spending(source):
    chart = charts.income_and_spending(source, period="all")
    assert _values(chart) == {
        "Income": _d(2000, 2000, 0, 2000),
        "Spending": _d(500, 800, 400, 100),
        "Saved": _d(1500, 1200, -400, 1900),
    }
    assert chart.notes == ("Left out: amounts in USD. Only EUR is counted.",)
    report = cashflow(source.state, start=dt.date(2026, 1, 1), end=TODAY, currency="EUR")
    assert [Decimal(month["savings"]) for month in report["months"]] == list(_d(1500, 1200, -400, 1900))


def test_savings_rate_has_a_gap_without_income(source):
    chart = charts.savings_rate(source, period="ytd")
    assert _values(chart) == {"Savings rate": _d(75, 60, None, 95)}
    assert chart.unit == "%"
    assert "No rate is shown for a period without income." in chart.notes


def test_spending_by_category(source):
    chart = charts.spending_by_category(source, period="3m")
    assert dict(zip(chart.rows, chart.series[0].values, strict=True)) == {
        "Food": Decimal(800),
        "Rent": Decimal(500),
    }
    assert chart.rows == ("Food", "Rent")
    assert chart.links[0] == charts.Link(dt.date(2026, 2, 1), TODAY, "Expenses:Food")


def test_spending_within_a_category_separates_what_is_booked_on_it(source):
    chart = charts.spending_by_category(source, period="all", account="Expenses:Food")
    assert dict(zip(chart.rows, chart.series[0].values, strict=True)) == {
        "Eating-Out": Decimal(400),
        "Food (itself)": Decimal(400),
    }
    assert {link.account: link.exact for link in chart.links} == {
        "Expenses:Food": True,
        "Expenses:Food:Eating-Out": False,
    }


def test_spending_trend(source):
    chart = charts.spending_trend(source, period="all")
    assert _values(chart) == {"Food": _d(0, 300, 400, 100), "Rent": _d(500, 500, 0, 0), "Total": _d(500, 800, 400, 100)}
    assert chart.notes == ("Left out: amounts in USD. Only EUR is counted.",)


def test_month_against_average(source):
    """Food: (0 + 300 + 400) / 3 = 233.33. Rent: 1000 / 3 = 333.33, and nothing this month."""
    chart = charts.month_against_average(source, period="3m")
    assert chart.rows == ("Rent", "Food")
    assert _values(chart) == {"This month": _d(0, 100), "Average": _d("333.33", "233.33")}
    assert "The average is over 3 months before this one." in chart.notes
    assert "This month is counted up to 2026-04-10." in chart.notes


def test_the_first_month_has_nothing_to_compare_with(source):
    chart = charts.month_against_average(charts.Source(source.state, "EUR", dt.date(2026, 1, 31)), period="12m")
    assert _values(chart) == {"This month": _d(500), "Average": _d(None)}
    assert chart.notes == ("There is no earlier month to compare with.",)


def test_assets_by_account(source):
    chart = charts.assets_by_account(source)
    assert chart.rows == ("Bank:Checking", "Broker")
    assert _values(chart) == {"Amount": _d(5110, "83.70")}
    assert chart.notes == ("Left out where no price in EUR is recorded: XYZ.",)


def test_holdings_by_commodity(source):
    """83.70 of 5193.70 is 1.6%."""
    chart = charts.holdings_by_commodity(source)
    assert chart.rows == ("EUR", "USD")
    assert _values(chart) == {"Value": _d(5110, "83.70"), "Share in %": _d("98.4", "1.6")}
    assert chart.notes == ("Left out where no price in EUR is recorded: XYZ.",)


def test_an_overdraft_has_no_share_of_the_holdings(book):
    open_accounts(book, CHECKING, BROKER, "Equity:Opening")
    _post(
        book,
        _entry("2026-01-05", (CHECKING, "-10"), ("Equity:Opening", "10")),
        _entry("2026-01-05", (BROKER, "10"), ("Equity:Opening", "-10"), commodity="USD"),
        {"kind": "price", "data": {"date": "2026-01-01", "base": "USD", "quote": "EUR", "rate": "2"}},
    )
    chart = charts.holdings_by_commodity(charts.Source(book.state(), "EUR", TODAY))
    assert (chart.rows, _values(chart)["Value"]) == (("USD",), _d(20))
    assert chart.notes == ("Left out, because the balance is below zero: EUR.",)


def test_account_balance_includes_what_is_below(source):
    chart = charts.account_balance(source, period="all", account="Assets")
    assert _values(chart) == {"Balance": _d(2500, 3610, "3293.70", "5193.70")}
    assert chart.links[1].account == "Assets"
    debt = charts.account_balance(source, period="3m", account="Liabilities:Card")
    assert _values(debt) == {"Balance": _d(0, 0, -250)}


@pytest.mark.parametrize("account", ["Assets:Nope", "Assets:Bank:Check", "Nope"])
def test_an_unknown_account_is_named(source, account):
    with pytest.raises(NotFoundError, match=f"no account {account}"):
        charts.account_balance(source, period="all", account=account)


@pytest.mark.parametrize("chart", [charts.spending_by_category, charts.spending_trend, charts.month_against_average])
def test_spending_charts_take_expense_accounts_only(source, chart):
    with pytest.raises(UsageError, match="Assets:Broker is not below Expenses"):
        chart(source, period="all", account=BROKER)
    with pytest.raises(NotFoundError, match="no account Expenses:Nope"):
        chart(source, period="all", account="Expenses:Nope")


def test_an_account_and_a_period_are_required(source):
    with pytest.raises(UsageError, match="choose an account"):
        charts.account_balance(source, period="all", account=None)
    with pytest.raises(UsageError, match="unknown period 'week'"):
        charts.net_worth_over_time(source, period="week")


ALL = [
    lambda source: charts.net_worth_over_time(source, period="12m"),
    lambda source: charts.income_and_spending(source, period="12m"),
    lambda source: charts.savings_rate(source, period="12m"),
    lambda source: charts.spending_by_category(source, period="12m"),
    lambda source: charts.spending_trend(source, period="12m"),
    lambda source: charts.month_against_average(source, period="12m"),
    lambda source: charts.account_balance(source, period="12m", account=CHECKING),
    charts.assets_by_account,
    charts.holdings_by_commodity,
]


@pytest.mark.parametrize("draw", ALL)
def test_a_book_without_entries_up_to_today_gives_empty_charts(book, draw):
    open_accounts(book, CHECKING, "Expenses:Food", date="2026-04-01")
    assert draw(charts.Source(book.state(), "EUR", TODAY)).rows == ()
    _post(book, _entry("2026-05-01", ("Expenses:Food", "1"), (CHECKING, "-1")))
    assert draw(charts.Source(book.state(), "EUR", TODAY)).rows == ()


@pytest.mark.parametrize(
    ("today", "period", "first"),
    [
        (dt.date(2026, 3, 31), "3m", "2026-01"),
        (dt.date(2026, 1, 31), "3m", "2025-11"),
        (dt.date(2026, 12, 1), "12m", "2026-01"),
        (dt.date(2026, 5, 31), "6m", "2025-12"),
        (dt.date(2026, 5, 31), "ytd", "2026-01"),
        (dt.date(2026, 5, 31), "all", "2025-10"),
        (dt.date(2026, 5, 31), "12m", "2025-10"),
    ],
)
def test_periods_count_this_month_and_start_no_earlier_than_the_book(book, today, period, first):
    open_accounts(book, CHECKING, "Expenses:Food", date="2025-01-01")
    _post(book, _entry("2025-10-15", ("Expenses:Food", "1"), (CHECKING, "-1")))
    rows = charts.income_and_spending(charts.Source(book.state(), "EUR", today), period=period).rows
    assert (rows[0], rows[-1]) == (first, f"{today:%Y-%m}")


@pytest.mark.parametrize(
    ("start", "end", "names"),
    [
        (dt.date(2025, 1, 5), dt.date(2026, 12, 3), 24),
        (dt.date(2024, 12, 5), dt.date(2026, 12, 3), ["2024 Q4", "2025 Q1", "2026 Q4"]),
        (dt.date(2020, 12, 31), dt.date(2026, 12, 3), ["2020", "2021", "2026"]),
    ],
)
def test_long_periods_are_divided_into_quarters_or_years(start, end, names):
    steps = charts.buckets(start, end)
    assert (steps[0].start, steps[-1].end) == (start, end)
    for before, after in itertools.pairwise(steps):
        assert after.start == before.end + dt.timedelta(days=1)
    if isinstance(names, int):
        assert len(steps) == names
    else:
        assert [steps[0].name, steps[1].name, steps[-1].name] == names


@pytest.mark.parametrize(("count", "shown", "rest"), [(7, 7, None), (8, 8, None), (9, 7, 1 + 2)])
def test_many_categories_are_added_up(book, count, shown, rest):
    """Category n costs n; the smallest are 1 and 2."""
    names = [f"Expenses:C{number}" for number in range(1, count + 1)]
    open_accounts(book, CHECKING, *names)
    _post(
        book,
        *(_entry("2026-04-01", (name, str(at)), (CHECKING, str(-at))) for at, name in enumerate(names, start=1)),
    )
    source = charts.Source(book.state(), "EUR", TODAY)
    ranked = charts.spending_by_category(source, period="3m")
    assert ranked.rows[0] == f"C{count}"
    assert len(ranked.rows) == shown + (rest is not None)
    assert (ranked.rows[-1] == charts.OTHER) == (rest is not None)
    assert rest is None or (ranked.series[0].values[-1], ranked.links[-1]) == (Decimal(rest), None)
    trend = charts.spending_trend(source, period="3m")
    assert len(trend.series) == 7
    assert (trend.series[-1].name == charts.OTHER) == (count > 7)
    assert sum(series.values[0] for series in trend.series) == sum(range(count + 1))
