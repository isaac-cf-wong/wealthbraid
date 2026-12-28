"""The state of a book: what follows from its records.

The compiled core folds the record log into accounts, the current version of
every entry (following corrections), statement lines and their matches, prices,
reconciliations, notes, and the status of every operation. A record that
violates an invariant, including one whose content no longer matches its id or
whose chain link is broken, is kept in the log but excluded from the ledger and
reported as an :class:`Issue`, so a damaged book still loads and can be
diagnosed without serving tampered numbers.

:class:`BookState` gives Python access to the result. It creates Python objects
only for what is asked for.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Any, overload

from wealthbraid import _core
from wealthbraid.book.schema import EntryData, EvidenceData, LineData, OperationData, PriceData, ReconciliationData
from wealthbraid.engine.ledger import Ledger
from wealthbraid.engine.money import Amount, Commodity
from wealthbraid.engine.prices import Price
from wealthbraid.engine.transaction import Posting, Transaction
from wealthbraid.store.records import Record

POLICY_ACTOR = "system:policy"


@dataclass(frozen=True)
class Issue:
    """An invariant violation attributed to a record.

    Attributes:
        record: The offending record id.
        message: What is wrong.

    """

    record: str
    message: str


@dataclass
class AccountState:
    """The lifecycle of one account."""

    name: str
    opened: dt.date
    open_record: str
    commodities: tuple[str, ...] = ()
    description: str | None = None
    closed: dt.date | None = None
    close_record: str | None = None


@dataclass
class EntryVersion:
    """The current version of an entry after applying corrections.

    Attributes:
        id: The record id providing this version (an entry or correction).
        origin: The id of the original entry record.
        data: The entry payload.
        history: Every version id from the original entry to this one.

    """

    id: str
    origin: str
    data: EntryData
    history: list[str]

    @cached_property
    def transaction(self) -> Transaction:
        """Return the entry as a balanced engine transaction.

        Returns:
            The :class:`~wealthbraid.engine.transaction.Transaction`.

        """
        return to_transaction(self.id, self.data)


@dataclass
class OperationState:
    """An operation and its derived approval status.

    Attributes:
        record: The operation record.
        data: The operation payload.
        decision: The decision record, if one was made.
        applied: The record that ends the operation's changes, if they were applied.
        status: ``pending``, ``rejected``, ``approved`` (not yet applied), or ``applied``.
        sensitive: Whether a change could alter balances or accounts, and so needs explicit approval.

    """

    record: Record
    data: OperationData
    decision: Record | None
    applied: Record | None
    status: str
    sensitive: bool

    @property
    def id(self) -> str:
        """Return the operation id.

        Returns:
            The operation record id.

        """
        return self.record.id

    @property
    def results(self) -> list[str]:
        """Return the ids of records produced by applying the operation.

        Returns:
            The result ids (empty unless applied).

        """
        return list(self.applied.data.get("results", [])) if self.applied else []


class _Records(Sequence[Record]):
    """The records of the log, each created when it is first used."""

    def __init__(self, count: int, load: Callable[[int], Record]) -> None:
        self._items: list[Record | None] = [None] * count
        self._load = load

    def __len__(self) -> int:
        return len(self._items)

    @overload
    def __getitem__(self, index: int) -> Record: ...
    @overload
    def __getitem__(self, index: slice) -> list[Record]: ...
    def __getitem__(self, index: int | slice) -> Record | list[Record]:
        if isinstance(index, slice):
            return [self[place] for place in range(*index.indices(len(self)))]
        record = self._items[index]
        if record is None:
            place = range(len(self))[index]
            record = self._items[place] = self._load(place)
        return record

    def __eq__(self, other: object) -> bool:
        return list(self) == list(other) if isinstance(other, _Records | list) else NotImplemented

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return repr(list(self))

    def __reduce__(self) -> tuple[Any, ...]:
        return list, (list(self),)


class _View[T](Mapping[str, T]):
    """Items by record id, each created when it is first used."""

    def __init__(self, keys: Iterable[str], load: Callable[[str], T]) -> None:
        self._items: dict[str, T | None] = dict.fromkeys(keys)
        self._load = load

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __contains__(self, key: object) -> bool:
        return key in self._items

    def __getitem__(self, key: str) -> T:
        item = self._items[key]
        if item is None:
            item = self._items[key] = self._load(key)
        return item

    def __repr__(self) -> str:
        return repr(dict(self))

    def __reduce__(self) -> tuple[Any, ...]:
        return dict, (dict(self),)


class BookState:
    """Everything derivable from a record log.

    The mappings, lists and ledgers show the state as it was when they were
    asked for; after :meth:`apply`, ask for them again.
    """

    def __init__(self, core: _core.BookState | None = None) -> None:
        """Wrap a state of the compiled core.

        Args:
            core: The core's state; that of an empty book when omitted.

        """
        self._core = _core.BookState() if core is None else core
        self._cache: dict[str, Any] = {}

    def __reduce__(self) -> tuple[Any, ...]:
        """Pickle and copy a state as its records, from which all of it follows."""
        return BookState.from_records, (list(self.records),)

    def __eq__(self, other: object) -> bool:
        """Compare the records, from which all of a state follows."""
        return self.records == other.records if isinstance(other, BookState) else NotImplemented

    __hash__ = None  # type: ignore[assignment]  # a state changes with apply()

    def _cached[T](self, name: str, build: Callable[[], T]) -> T:
        if name not in self._cache:
            self._cache[name] = build()
        return self._cache[name]

    # -- construction -------------------------------------------------------

    @classmethod
    def from_records(cls, records: Iterable[Record]) -> BookState:
        """Fold records, in order, into a new state.

        Args:
            records: The record log in chain order.

        Returns:
            The resulting :class:`BookState`.

        """
        state = cls()
        for record in records:
            state.apply(record)
        return state

    def apply(self, record: Record) -> list[Issue]:
        """Fold one record into the state.

        Args:
            record: The next record in chain order.

        Returns:
            The issues this record raised (also appended to :attr:`issues`).

        """
        if self._cache:
            # What was handed out still reads from the core that it was made from.
            self._core = self._core.copy()
            self._cache = {}
        return [Issue(record_id, message) for record_id, message, _ in self._core.apply(record.to_core())]

    # -- contents -----------------------------------------------------------

    @property
    def records(self) -> Sequence[Record]:
        """All records, in log order."""
        core = self._core
        return self._cached(
            "records", lambda: _Records(core.count(), lambda place: Record.from_core(core.record(place)))
        )

    @property
    def head(self) -> Record | None:
        """The last record folded in, or ``None`` for an empty book."""
        return self.records[-1] if self.records else None

    @property
    def by_id(self) -> Mapping[str, Record]:
        """The records that pass the integrity checks."""

        def build() -> _View[Record]:
            places, records = self._core.places(), self.records
            return _View(places, lambda record_id: records[places[record_id]])

        return self._cached("by_id", build)

    @property
    def accounts(self) -> Mapping[str, AccountState]:
        """The accounts by name."""

        def build() -> dict[str, AccountState]:
            return {
                name: AccountState(
                    name=name,
                    opened=dt.date.fromisoformat(opened),
                    open_record=open_record,
                    commodities=tuple(commodities),
                    description=description,
                    closed=dt.date.fromisoformat(closed) if closed else None,
                    close_record=close_record,
                )
                for name, opened, open_record, commodities, description, closed, close_record in self._core.accounts()
            }

        return self._cached("accounts", build)

    @property
    def evidence(self) -> Mapping[str, EvidenceData]:
        """The recorded documents, by record id."""
        core = self._core
        return self._cached(
            "evidence",
            lambda: _View(core.evidence_ids(), lambda key: EvidenceData.model_validate(core.evidence(key))),
        )

    @property
    def lines(self) -> Mapping[str, LineData]:
        """The current statement lines."""
        core = self._core
        return self._cached(
            "lines",
            lambda: _View(core.line_ids(), lambda key: LineData.model_validate(core.line(key))),
        )

    @property
    def entries(self) -> Mapping[str, EntryVersion]:
        """The current version of every entry."""
        core = self._core

        def load(entry_id: str) -> EntryVersion:
            origin, data, history = core.entry(entry_id)
            return EntryVersion(entry_id, origin, EntryData.model_validate(data), history)

        return self._cached("entries", lambda: _View(core.entry_ids(), load))

    @property
    def operations(self) -> Mapping[str, OperationState]:
        """All operations."""
        core, records = self._core, self.records

        def load(operation_id: str) -> OperationState:
            record, decision, applied, data, status, sensitive = core.operation(operation_id)
            return OperationState(
                record=records[record],
                data=OperationData.model_validate(data),
                decision=None if decision is None else records[decision],
                applied=None if applied is None else records[applied],
                status=status,
                sensitive=sensitive,
            )

        return self._cached("operations", lambda: _View(core.operation_ids(), load))

    @property
    def evidence_by_sha(self) -> Mapping[str, str]:
        """The first record of each document, by digest."""
        return self._cached("evidence_by_sha", self._core.evidence_by_sha)

    @property
    def line_fingerprints(self) -> Mapping[str, str]:
        """The current statement line of each fingerprint."""
        return self._cached("line_fingerprints", self._core.line_fingerprints)

    @property
    def line_matches(self) -> Mapping[str, str]:
        """The entry version that accounts for a statement line."""
        return self._cached("line_matches", self._core.line_matches)

    @property
    def superseded(self) -> Mapping[str, str]:
        """The correction that replaced a record."""
        return self._cached("superseded", self._core.superseded)

    @property
    def voided(self) -> Mapping[str, str]:
        """The correction that voided a record."""
        return self._cached("voided", self._core.voided)

    @property
    def account_records(self) -> Mapping[str, str]:
        """The account that a current opening or closing record is about."""
        return self._cached("account_records", self._core.account_records)

    @property
    def notes(self) -> Mapping[str, list[str]]:
        """The notes about each record; empty for a record without any."""
        return self._cached("notes", lambda: defaultdict(list, self._core.notes()))

    @property
    def produced(self) -> Mapping[str, list[str]]:
        """The records that each operation added; empty for one that added none."""
        return self._cached("produced", lambda: defaultdict(list, self._core.produced()))

    @property
    def prices(self) -> Sequence[tuple[str, PriceData]]:
        """The exchange rates with their record ids."""
        return self._cached(
            "prices", lambda: [(key, PriceData.model_validate(data)) for key, data in self._core.prices()]
        )

    @property
    def reconciliations(self) -> Sequence[tuple[str, ReconciliationData]]:
        """The reconciliations with their record ids."""
        return self._cached(
            "reconciliations",
            lambda: [(key, ReconciliationData.model_validate(data)) for key, data in self._core.reconciliations()],
        )

    @property
    def issues(self) -> Sequence[Issue]:
        """Every invariant violation."""
        return self._cached("issues", lambda: [Issue(key, message) for key, message, _ in self._core.issues()])

    @property
    def integrity_issues(self) -> Sequence[Issue]:
        """The violations by records that were altered or are out of place."""
        return self._cached(
            "integrity_issues",
            lambda: [Issue(key, message) for key, message, integrity in self._core.issues() if integrity],
        )

    # -- queries ------------------------------------------------------------

    def current_version(self, record_id: str) -> str | None:
        """Follow corrections from any version id to the current one.

        Args:
            record_id: An entry, statement line, account record, or correction id.

        Returns:
            The current version id, or ``None`` if the record was voided or is unknown.

        """
        return self._core.current_version(record_id)

    def unmatched_lines(self) -> list[str]:
        """Return statement line ids not accounted for by any current entry.

        Returns:
            Line ids sorted by date then id.

        """
        return self._core.unmatched_lines()

    def changed_since(self, operation: OperationState) -> list[str]:
        """Return ids of records that changed the book after an operation was proposed.

        Proposals, decisions, and applied markers do not change balances by
        themselves; the records an applied operation produced do.

        Args:
            operation: The operation.

        Returns:
            Ids of later content records (empty if the book is as it was).

        """
        return self._core.changed_since(operation.id)

    def obsolete_reasons(self, operation: OperationState) -> list[str]:
        """Return why an operation can no longer apply, found without applying it.

        Only correction targets are checked: a correction whose target was
        already voided, superseded, or never existed cannot apply whatever else
        the book holds, so approving it can only fail. An empty list is not a
        promise that approval succeeds; approval still re-checks every change.

        Args:
            operation: The operation.

        Returns:
            One reason per correction whose target is not a current record.

        """
        return self._core.obsolete_reasons(operation.id)

    def pending_line_proposals(self) -> dict[str, list[str]]:
        """Map statement line ids to the pending operations proposing entries for them.

        Returns:
            Line id to the ids of pending operations whose entry changes cite it.

        """
        return self._core.pending_line_proposals()

    def sorted_entries(self) -> list[EntryVersion]:
        """Return current entry versions in date order (ties by log order).

        Returns:
            The entry versions.

        """
        return [self.entries[entry_id] for entry_id in self._core.sorted_entries()]

    def ledger(self, *, start: dt.date | None = None, end: dt.date | None = None) -> Ledger:
        """Build an engine ledger from current entries within a date range.

        Args:
            start: Include entries on or after this date, if given.
            end: Include entries on or before this date, if given.

        Returns:
            A populated :class:`~wealthbraid.engine.ledger.Ledger` with every
            account declared and every price recorded.

        """
        core = self._core.ledger(start and start.isoformat(), end and end.isoformat())
        order, entries = self._core.sorted_entries, self.entries

        def transactions() -> list[Transaction]:
            return [
                version.transaction
                for version in map(entries.__getitem__, order())
                if (start is None or version.data.date >= start) and (end is None or version.data.date <= end)
            ]

        prices = [Price(p.date, Commodity(p.base), Amount.of(p.rate, p.quote)) for _, p in self.prices]
        return Ledger.from_core(core, transactions=transactions, prices=prices)

    def issues_for(self, record_ids: Iterable[str]) -> list[Issue]:
        """Return the issues raised by specific records.

        Args:
            record_ids: The record ids of interest.

        Returns:
            The matching issues.

        """
        wanted = set(record_ids)
        return [issue for issue in self.issues if issue.record in wanted]


def to_transaction(record_id: str, data: EntryData) -> Transaction:
    """Convert an entry payload to an engine transaction.

    Args:
        record_id: The version id to carry as the transaction id.
        data: The entry payload.

    Returns:
        The unbalanced engine :class:`Transaction`.

    """
    return Transaction(
        date=data.date,
        postings=tuple(Posting(p.account, Amount.of(p.amount, p.commodity)) for p in data.postings),
        payee=data.payee,
        description=data.narration,
        tags=frozenset(data.tags),
        metadata=dict(data.metadata),
        id=record_id,
    )
