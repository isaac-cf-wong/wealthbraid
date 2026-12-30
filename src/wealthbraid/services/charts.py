"""The numbers behind the charts of the web UI's overview.

Each function returns a :class:`Chart`: exact decimals, with the name of every
row and series. How a chart is drawn is decided in :mod:`wealthbraid.web.charts`.

Charts of income and spending count the reporting currency only, like the cash
flow report. Charts of what you own convert with recorded prices, like the net
worth report. Either way, a chart names what it left out.
"""

from __future__ import annotations

import calendar
import datetime as dt
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import cached_property

from wealthbraid.book.state import BookState
from wealthbraid.engine.inventory import Inventory
from wealthbraid.engine.money import Amount, Commodity, rounded
from wealthbraid.engine.prices import PriceDB, value_amount
from wealthbraid.errors import NotFoundError, UsageError

PERIODS = {
    "3m": "Last 3 months",
    "6m": "Last 6 months",
    "12m": "Last 12 months",
    "ytd": "This year",
    "all": "Everything",
}
EXPENSES = "Expenses"
ASSETS = "Assets"
OTHER = "All other"
_MONTHS_BACK = {"3m": 3, "6m": 6, "12m": 12}
_MOST_ROWS = 8
_MOST_SERIES = 7
_MOST_COLUMNS = 24
_QUARTER, _YEAR = 3, 12
_ZERO = Decimal(0)
_CENT = Decimal("0.01")


@dataclass(frozen=True)
class Series:
    """One named sequence of values, with one value for each row of its chart.

    Attributes:
        name: What the values are.
        values: The values; ``None`` where there is none.

    """

    name: str
    values: tuple[Decimal | None, ...]


@dataclass(frozen=True)
class Link:
    """The entries of the period and the account of one row of a chart.

    Attributes:
        start: The first day.
        end: The last day.
        account: The account, with everything below it; ``None`` for all.
        exact: Whether the accounts below it are left out.

    """

    start: dt.date | None
    end: dt.date | None
    account: str | None = None
    exact: bool = False


@dataclass(frozen=True)
class Chart:
    """A chart's numbers.

    Attributes:
        form: ``line``, ``columns``, ``stack``, ``bars``, ``compare`` or ``split``.
        unit: What the values count: a commodity, or ``%``.
        rows: The name of each row: a period, an account, or a commodity.
        series: The series that are drawn.
        more: Series that are only listed with the numbers.
        links: Where each row leads.
        notes: What the reader must know, such as what was left out.
        ticks: Short names of the rows, for an axis.

    """

    form: str
    unit: str
    rows: tuple[str, ...] = ()
    series: tuple[Series, ...] = ()
    more: tuple[Series, ...] = ()
    links: tuple[Link | None, ...] = ()
    notes: tuple[str, ...] = ()
    ticks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Bucket:
    """One step of a time axis.

    Attributes:
        start: The first day.
        end: The last day.
        name: The name, such as ``2026-03``, ``2026 Q1`` or ``2026``.
        tick: The name for an axis.

    """

    start: dt.date
    end: dt.date
    name: str
    tick: str


@dataclass(frozen=True)
class Source:
    """What charts are drawn from.

    Attributes:
        state: The state of the book.
        currency: The reporting currency.
        today: The last day that charts show.

    """

    state: BookState
    currency: str
    today: dt.date

    @cached_property
    def target(self) -> Commodity:
        """The reporting currency as a commodity."""
        return Commodity(self.currency)

    @cached_property
    def first(self) -> dt.date | None:
        """The day of the first entry, or ``None`` if there is none up to today."""
        entries = self.state.sorted_entries()
        return entries[0].data.date if entries and entries[0].data.date <= self.today else None

    def balances(self, *, start: dt.date | None = None, end: dt.date) -> tuple[dict[str, Inventory], PriceDB]:
        """Return what each account changed by in a period, and the recorded prices."""
        ledger = self.state.ledger(start=start, end=end)
        return dict(ledger.account_balances()), ledger.price_db()


def _month(day: dt.date, shift: int = 0) -> dt.date:
    """The first day of a month, counted from the month of ``day``."""
    year, month = divmod(day.year * 12 + day.month - 1 + shift, 12)
    return dt.date(year, month + 1, 1)


def _last_day(day: dt.date) -> dt.date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _start(source: Source, period: str, *, before_this_month: bool = False) -> dt.date | None:
    """The first day of a period, but no earlier than the month of the first entry."""
    if period not in PERIODS:
        raise UsageError(f"unknown period {period!r}")
    if source.first is None:
        return None
    if period in _MONTHS_BACK:
        start = _month(source.today, (0 if before_this_month else 1) - _MONTHS_BACK[period])
    else:
        start = source.today.replace(month=1, day=1) if period == "ytd" else source.first
    return max(start, _month(source.first))


def buckets(start: dt.date, end: dt.date) -> list[Bucket]:
    """Divide a period into months, or into quarters or years when there would be too many.

    Args:
        start: The first day.
        end: The last day.

    Returns:
        The steps, in order. The first and the last are cut at the ends of the period.

    """
    count = (end.year - start.year) * 12 + end.month - start.month + 1
    size = 1 if count <= _MOST_COLUMNS else _QUARTER if count <= _MOST_COLUMNS * _QUARTER else _YEAR
    steps = []
    first = dt.date(start.year, (start.month - 1) // size * size + 1, 1)
    while first <= end:
        number = (first.month - 1) // size + 1
        name, tick = {
            1: (f"{first:%Y-%m}", f"{calendar.month_abbr[first.month]} {first:%y}"),
            _QUARTER: (f"{first.year} Q{number}", f"Q{number} {first:%y}"),
            _YEAR: (str(first.year), str(first.year)),
        }[size]
        following = _month(first, size)
        steps.append(Bucket(max(first, start), min(following - dt.timedelta(days=1), end), name, tick))
        first = following
    return steps


def _over_time(source: Source, period: str) -> list[Bucket]:
    start = _start(source, period)
    return [] if start is None else buckets(start, source.today)


def _within(name: str, account: str) -> bool:
    return name == account or name.startswith(account + ":")


def _check_account(source: Source, account: str, root: str | None = None) -> None:
    if root and not _within(account, root):
        raise UsageError(f"{account} is not below {root}")
    if account != root and not any(_within(name, account) for name in source.state.accounts):
        raise NotFoundError(f"this book has no account {account}")


def _uncounted(source: Source, inventories: Iterable[Inventory]) -> set[str]:
    return {
        amount.commodity.code
        for inventory in inventories
        for amount in inventory.amounts()
        if amount.commodity != source.target
    }


def _not_counted(source: Source, codes: set[str]) -> tuple[str, ...]:
    if not codes:
        return ()
    return (f"Left out: amounts in {', '.join(sorted(codes))}. Only {source.currency} is counted.",)


def _without_price(source: Source, codes: set[str]) -> tuple[str, ...]:
    if not codes:
        return ()
    return (f"Left out where no price in {source.currency} is recorded: {', '.join(sorted(codes))}.",)


def _value(source: Source, inventory: Inventory, prices: PriceDB, on: dt.date) -> tuple[Decimal, set[str]]:
    """Value an inventory, and name the commodities that have no price."""
    total, missing = _ZERO, set()
    for amount in inventory.amounts():
        valued = _value_of(source, amount, prices, on)
        if valued is None:
            missing.add(amount.commodity.code)
        else:
            total += valued
    return total, missing


def _value_of(source: Source, amount: Amount, prices: PriceDB, on: dt.date) -> Decimal | None:
    if amount.commodity == source.target:
        return amount.quantity
    valued = value_amount(amount, source.target, prices, on)
    return None if valued is None else rounded(valued.quantity, _CENT)


def _balance_over_time(source: Source, period: str, name: str, belongs: Callable[[str], bool]) -> Chart:
    steps, values, missing = _over_time(source, period), [], set()
    for step in steps:
        accounts, prices = source.balances(end=step.end)
        total = _ZERO
        for account, inventory in accounts.items():
            if belongs(account):
                value, unknown = _value(source, inventory, prices, step.end)
                total += value
                missing |= unknown
        values.append(total)
    return Chart(
        form="line",
        unit=source.currency,
        rows=tuple(step.name for step in steps),
        ticks=tuple(step.tick for step in steps),
        series=(Series(name, tuple(values)),),
        links=tuple(Link(step.start, step.end) for step in steps),
        notes=_without_price(source, missing),
    )


def net_worth_over_time(source: Source, *, period: str) -> Chart:
    """Return assets less liabilities at the end of each month.

    Args:
        source: The book.
        period: A key of :data:`PERIODS`.

    Returns:
        A line. Its last point is today's net worth.

    """
    return _balance_over_time(
        source, period, "Net worth", lambda name: _within(name, ASSETS) or _within(name, "Liabilities")
    )


def account_balance(source: Source, *, period: str, account: str | None) -> Chart:
    """Return the balance of an account and everything below it at the end of each month.

    Args:
        source: The book.
        period: A key of :data:`PERIODS`.
        account: The account.

    Returns:
        A line. Balances have the sign that the ledger gives them, so a debt is negative.

    Raises:
        UsageError: If no account is given.
        NotFoundError: If the book has no such account.

    """
    if not account:
        raise UsageError("choose an account for this chart")
    _check_account(source, account)
    chart = _balance_over_time(source, period, "Balance", lambda name: _within(name, account))
    return replace(chart, links=tuple(replace(link, account=account) for link in chart.links if link))


def _income_and_spending(
    source: Source, period: str
) -> tuple[list[Bucket], list[Decimal], list[Decimal], tuple[str, ...]]:
    steps = _over_time(source, period)
    income, spending, seen = [], [], []
    for step in steps:
        accounts, _ = source.balances(start=step.start, end=step.end)
        earned = [inventory for name, inventory in accounts.items() if _within(name, "Income")]
        spent = [inventory for name, inventory in accounts.items() if _within(name, EXPENSES)]
        income.append(-sum((inventory.get(source.target) for inventory in earned), _ZERO) + _ZERO)
        spending.append(sum((inventory.get(source.target) for inventory in spent), _ZERO))
        seen += earned + spent
    return steps, income, spending, _not_counted(source, _uncounted(source, seen))


def income_and_spending(source: Source, *, period: str) -> Chart:
    """Return income and spending of each month.

    Args:
        source: The book.
        period: A key of :data:`PERIODS`.

    Returns:
        Two columns per month; what was saved is listed with the numbers.

    """
    steps, income, spending, notes = _income_and_spending(source, period)
    saved = tuple(earned - spent for earned, spent in zip(income, spending, strict=True))
    return Chart(
        form="columns",
        unit=source.currency,
        rows=tuple(step.name for step in steps),
        ticks=tuple(step.tick for step in steps),
        series=(Series("Income", tuple(income)), Series("Spending", tuple(spending))),
        more=(Series("Saved", saved),),
        links=tuple(Link(step.start, step.end) for step in steps),
        notes=notes,
    )


def savings_rate(source: Source, *, period: str) -> Chart:
    """Return the share of each month's income that was not spent.

    Args:
        source: The book.
        period: A key of :data:`PERIODS`.

    Returns:
        A line in percent, with a gap in a month without income.

    """
    steps, income, spending, notes = _income_and_spending(source, period)
    rates = tuple(
        rounded((earned - spent) / earned * 100, Decimal("0.1")) if earned > 0 else None
        for earned, spent in zip(income, spending, strict=True)
    )
    if None in rates:
        notes += ("No rate is shown for a period without income.",)
    return Chart(
        form="line",
        unit="%",
        rows=tuple(step.name for step in steps),
        ticks=tuple(step.tick for step in steps),
        series=(Series("Savings rate", rates),),
        links=tuple(Link(step.start, step.end) for step in steps),
        notes=notes,
    )


def _spending(source: Source, account: str, start: dt.date, end: dt.date) -> tuple[dict[str, Decimal], set[str]]:
    """Add up spending for each account directly below ``account``, and name the commodities not counted."""
    accounts, _ = source.balances(start=start, end=end)
    inside = {name: inventory for name, inventory in accounts.items() if _within(name, account)}
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for name, inventory in inside.items():
        rest = name[len(account) + 1 :]
        totals[f"{account}:{rest.partition(':')[0]}" if rest else account] += inventory.get(source.target)
    return {name: total for name, total in totals.items() if total}, _uncounted(source, inside.values())


def _largest(sizes: Mapping[str, Decimal], most: int) -> tuple[list[str], list[str]]:
    """Name the largest, by size, and the rest, which is empty or holds at least two."""
    ranked = sorted(sizes, key=lambda name: (-sizes[name], name))
    return (ranked, []) if len(ranked) <= most else (ranked[: most - 1], ranked[most - 1 :])


def _label(name: str, account: str) -> str:
    """The name of a category below ``account``; what is booked on the account itself says so."""
    return f"{name.rpartition(':')[2]} (itself)" if name == account else name[len(account) + 1 :]


def _ranked(
    source: Source, sizes: Mapping[str, Decimal], account: str, start: dt.date | None, *, exact: bool = False
) -> Chart:
    """Draw one bar per account; ``exact`` says that no bar includes the accounts below its own."""
    shown, rest = _largest(sizes, _MOST_ROWS)
    values = [sizes[name] for name in shown]
    links: list[Link | None] = [Link(start, source.today, name, exact or name == account) for name in shown]
    rows = [_label(name, account) for name in shown]
    if rest:
        rows.append(OTHER)
        values.append(sum((sizes[name] for name in rest), _ZERO))
        links.append(None)
    return Chart(
        form="bars",
        unit=source.currency,
        rows=tuple(rows),
        series=(Series("Amount", tuple(values)),),
        links=tuple(links),
    )


def spending_by_category(source: Source, *, period: str, account: str | None = None) -> Chart:
    """Return what was spent in each category, largest first.

    Args:
        source: The book.
        period: A key of :data:`PERIODS`.
        account: Divide this expense account instead of all of them.

    Returns:
        One bar per account directly below ``account``; the smallest are added up when there are many.

    Raises:
        UsageError: If the account is not an expense account.
        NotFoundError: If the book has no such account.

    """
    account = account or EXPENSES
    _check_account(source, account, EXPENSES)
    start = _start(source, period)
    if start is None:
        return Chart(form="bars", unit=source.currency)
    sizes, uncounted = _spending(source, account, start, source.today)
    return replace(_ranked(source, sizes, account, start), notes=_not_counted(source, uncounted))


def spending_trend(source: Source, *, period: str, account: str | None = None) -> Chart:
    """Return what was spent in each category in each month.

    Args:
        source: The book.
        period: A key of :data:`PERIODS`.
        account: Divide this expense account instead of all of them.

    Returns:
        One stack per month. Categories are in the order of their names, so that a
        category keeps its colour when only the amounts change.

    Raises:
        UsageError: If the account is not an expense account.
        NotFoundError: If the book has no such account.

    """
    account = account or EXPENSES
    _check_account(source, account, EXPENSES)
    steps = _over_time(source, period)
    months: list[dict[str, Decimal]] = []
    uncounted: set[str] = set()
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for step in steps:
        month, left_out = _spending(source, account, step.start, step.end)
        months.append(month)
        uncounted |= left_out
        for name, value in month.items():
            totals[name] += value
    shown, rest = _largest(totals, _MOST_SERIES)
    series = [
        Series(_label(name, account), tuple(month.get(name, _ZERO) for month in months)) for name in sorted(shown)
    ]
    if rest:
        series.append(Series(OTHER, tuple(sum((month.get(name, _ZERO) for name in rest), _ZERO) for month in months)))
    total = Series("Total", tuple(sum(month.values(), _ZERO) for month in months))
    return Chart(
        form="stack",
        unit=source.currency,
        rows=tuple(step.name for step in steps),
        ticks=tuple(step.tick for step in steps),
        series=tuple(series),
        more=(total,),
        links=tuple(Link(step.start, step.end, account) for step in steps),
        notes=_not_counted(source, uncounted),
    )


def month_against_average(source: Source, *, period: str, account: str | None = None) -> Chart:
    """Compare this month's spending in each category with an average month.

    Args:
        source: The book.
        period: The months to average, all before this one: a key of :data:`PERIODS`.
        account: Divide this expense account instead of all of them.

    Returns:
        One bar per category, with the average to compare it with.

    Raises:
        UsageError: If the account is not an expense account.
        NotFoundError: If the book has no such account.

    """
    account = account or EXPENSES
    _check_account(source, account, EXPENSES)
    start = _start(source, period, before_this_month=True)
    if start is None:
        return Chart(form="compare", unit=source.currency)
    this_month = _month(source.today)
    now, uncounted = _spending(source, account, this_month, source.today)
    count = (this_month.year - start.year) * 12 + this_month.month - start.month
    before: dict[str, Decimal] = {}
    if count > 0:
        before, earlier = _spending(source, account, start, this_month - dt.timedelta(days=1))
        uncounted |= earlier
        notes = (f"The average is over {count} month{'s' if count > 1 else ''} before this one.",)
    else:
        notes = ("There is no earlier month to compare with.",)
    if source.today != _last_day(source.today):
        notes += (f"This month is counted up to {source.today}.",)
    larger = {name: max(now.get(name, _ZERO), before.get(name, _ZERO) / max(count, 1)) for name in {*now, *before}}
    shown, rest = _largest(larger, _MOST_ROWS)
    groups = [[name] for name in shown] + ([rest] if rest else [])

    def add(amounts: Mapping[str, Decimal], names: list[str]) -> Decimal:
        return sum((amounts.get(name, _ZERO) for name in names), _ZERO)

    return Chart(
        form="compare",
        unit=source.currency,
        rows=tuple([_label(name, account) for name in shown] + ([OTHER] if rest else [])),
        series=(
            Series("This month", tuple(add(now, names) for names in groups)),
            Series(
                "Average",
                tuple(rounded(add(before, names) / count, _CENT) if count > 0 else None for names in groups),
            ),
        ),
        links=tuple(
            [Link(this_month, source.today, name, name == account) for name in shown] + ([None] if rest else [])
        ),
        notes=notes + _not_counted(source, uncounted),
    )


def assets_by_account(source: Source) -> Chart:
    """Return what each asset account holds today, largest first.

    Args:
        source: The book.

    Returns:
        One bar per account; the smallest are added up when there are many.

    """
    accounts, prices = source.balances(end=source.today)
    sizes, missing = {}, set()
    for name, inventory in accounts.items():
        if _within(name, ASSETS):
            value, unknown = _value(source, inventory, prices, source.today)
            missing |= unknown
            if value:
                sizes[name] = value
    return replace(_ranked(source, sizes, ASSETS, None, exact=True), notes=_without_price(source, missing))


def holdings_by_commodity(source: Source) -> Chart:
    """Return how today's assets divide among currencies and other commodities.

    Args:
        source: The book.

    Returns:
        One bar that is split, with the share of each part. A commodity of which
        less than nothing is held has no share and is named instead.

    """
    accounts, prices = source.balances(end=source.today)
    sizes: dict[str, Decimal] = defaultdict(Decimal)
    missing = set()
    for name, inventory in accounts.items():
        if not _within(name, ASSETS):
            continue
        for amount in inventory.amounts():
            value = _value_of(source, amount, prices, source.today)
            if value is None:
                missing.add(amount.commodity.code)
            else:
                sizes[amount.commodity.code] += value
    notes = _without_price(source, missing)
    if below := sorted(code for code, value in sizes.items() if value < 0):
        notes += (f"Left out, because the balance is below zero: {', '.join(below)}.",)
    sizes = {code: value for code, value in sizes.items() if value > 0}
    shown, rest = _largest(sizes, _MOST_SERIES)
    values = [sizes[code] for code in shown] + ([sum((sizes[code] for code in rest), _ZERO)] if rest else [])
    total = sum(values, _ZERO)
    return Chart(
        form="split",
        unit=source.currency,
        rows=tuple(shown + ([OTHER] if rest else [])),
        series=(Series("Value", tuple(values)),),
        more=(Series("Share in %", tuple((value / total * 100).quantize(Decimal("0.1")) for value in values)),),
        links=(None,) * len(values),
        notes=notes,
    )
