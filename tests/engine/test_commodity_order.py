"""Results by commodity come in the order in which the commodities first appear."""

from __future__ import annotations

from wealthbraid.engine.balancing import infer_tolerances, residual
from wealthbraid.engine.money import Amount, Commodity
from wealthbraid.engine.transaction import Posting


def test_commodities_keep_the_order_of_the_postings():
    postings = [Posting("Assets:Cash", Amount.of("1.00", code)) for code in ("USD", "EUR", "CHF", "EUR")]
    postings.insert(1, Posting("Assets:Bank"))
    order = [Commodity("USD"), Commodity("EUR"), Commodity("CHF")]
    assert list(residual(postings)) == order
    assert list(infer_tolerances(postings)) == order
