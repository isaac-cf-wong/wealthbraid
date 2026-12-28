"""Transaction balancing: the central accounting invariant.

A transaction must sum to zero **within each commodity independently**. This
module infers per-commodity tolerances from the precision of the amounts
involved, fills in at most one elided posting amount, and verifies that every
commodity nets to zero within tolerance.

With the default multiplier, balancing is **exact**. The inferred tolerance is
half of the last decimal place (``0.5 * 10**-d`` for a commodity whose most
precise amount has ``d`` fractional digits), but every amount is a multiple of
``10**-d``, so any non-zero residual is at least ``10**-d`` and always exceeds it.
Callers that want real slack (for example when importing rounded foreign
amounts) can pass a larger ``multiplier``.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

from wealthbraid import _core
from wealthbraid.engine.errors import (
    AmbiguousBalanceError,
    BalanceError,
    UnresolvedElidedAmountError,
)
from wealthbraid.engine.money import Amount, Commodity
from wealthbraid.engine.transaction import Posting, Transaction

DEFAULT_TOLERANCE_MULTIPLIER = Decimal("0.5")


def quantities(postings: Iterable[Posting]) -> list[tuple[str, str] | None]:
    """Return the postings' amounts in the form that the compiled core takes.

    Args:
        postings: The postings.

    Returns:
        A quantity and a commodity code per posting, or ``None`` where the amount is elided.

    """
    amounts = (posting.amount for posting in postings)
    return [None if amount is None else (str(amount.quantity), amount.commodity.code) for amount in amounts]


def with_inferred(transaction: Transaction, inferred: tuple[str, str] | None) -> Transaction:
    """Fill in the amount that the compiled core inferred.

    Args:
        transaction: A transaction that balances.
        inferred: The quantity and commodity code of its elided amount, if it has one.

    Returns:
        The transaction with an amount on every posting.

    """
    if inferred is None:
        return transaction
    amount = Amount.of(*inferred)
    return transaction.with_postings(
        tuple(
            posting if posting.amount is not None else posting.with_amount(amount) for posting in transaction.postings
        )
    )


def infer_tolerances(
    postings: Iterable[Posting],
    *,
    multiplier: Decimal = DEFAULT_TOLERANCE_MULTIPLIER,
) -> dict[Commodity, Decimal]:
    """Infer a per-commodity balancing tolerance from posting precision.

    Args:
        postings: The postings to inspect (elided postings are ignored).
        multiplier: Fraction of the last significant place to allow; defaults to
            one half.

    Returns:
        A mapping of commodity to tolerance. Commodities whose amounts are all
        integers map to a tolerance of exactly zero.

    """
    amounts = quantities(postings)
    return _by_commodity(amounts, _core.tolerances(amounts, str(multiplier)))


def residual(postings: Iterable[Posting]) -> dict[Commodity, Decimal]:
    """Sum the explicit posting amounts per commodity.

    Args:
        postings: The postings to sum (elided postings are ignored).

    Returns:
        A mapping of commodity to net quantity across the explicit postings.

    """
    amounts = quantities(postings)
    return _by_commodity(amounts, _core.residual(amounts))


def _by_commodity(amounts: list[tuple[str, str] | None], values: dict[str, str]) -> dict[Commodity, Decimal]:
    """Key values by commodity, in the order in which the commodities first appear."""
    codes = dict.fromkeys(amount[1] for amount in amounts if amount is not None)
    return {Commodity(code): Decimal(values[code]) for code in codes}


def balance_transaction(
    transaction: Transaction,
    *,
    multiplier: Decimal = DEFAULT_TOLERANCE_MULTIPLIER,
) -> Transaction:
    """Return a balanced copy of ``transaction``, inferring any elided amount.

    At most one posting may leave its amount elided; that posting absorbs the
    single-commodity residual so the transaction nets to zero. After filling,
    every commodity is verified to balance within the inferred tolerance.

    Args:
        transaction: The transaction to balance.
        multiplier: Tolerance multiplier passed to :func:`infer_tolerances`.

    Returns:
        A new :class:`Transaction` whose postings all carry concrete amounts and
        sum to zero within tolerance.

    Raises:
        AmbiguousBalanceError: If more than one posting has an elided amount.
        UnresolvedElidedAmountError: If an elided amount cannot be inferred
            because the residual is empty or spans multiple commodities.
        BalanceError: If the transaction does not balance within tolerance.

    """
    inferred = _core.balance(quantities(transaction.postings), str(multiplier))
    return with_inferred(transaction, inferred)


def is_balanced(transaction: Transaction, *, multiplier: Decimal = DEFAULT_TOLERANCE_MULTIPLIER) -> bool:
    """Report whether a transaction balances (allowing elided inference).

    Args:
        transaction: The transaction to check.
        multiplier: Tolerance multiplier passed to :func:`infer_tolerances`.

    Returns:
        ``True`` if :func:`balance_transaction` would succeed.

    """
    try:
        balance_transaction(transaction, multiplier=multiplier)
    except (AmbiguousBalanceError, UnresolvedElidedAmountError, BalanceError):
        return False
    return True
