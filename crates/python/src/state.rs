//! Bindings for the state of a book, and for proposals.

use pyo3::exceptions::{PyKeyError, PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use wealthbraid_core::ordered::OrderedMap;
use wealthbraid_core::state::Operation;
use wealthbraid_core::{Record, State, Value, references, schema, workflow};

use crate::engine::Ledger;
use crate::errors::{raise, raise_engine, refuse, render};
use crate::from_value;
use crate::store::{Fields, fields, kind, record_data};

/// The fields of a record, as Python hands them over.
type RecordFields<'py> = (
    String,
    i64,
    Option<String>,
    String,
    String,
    String,
    Option<String>,
    Bound<'py, PyAny>,
    i64,
);
/// A record's identifier, what is wrong with it, and whether the record itself is damaged.
type Issue = (String, String, bool);
/// Name, day of opening and its record, commodities, description, day of closing and its record.
type Account = (
    String,
    String,
    String,
    Vec<String>,
    Option<String>,
    Option<String>,
    Option<String>,
);
/// First version, payload, and all versions.
type Entry<'py> = (String, Bound<'py, PyAny>, Vec<String>);
/// The places of the proposal, its decision and its end in the log, the payload, the status, and
/// whether it needs a person.
type OperationFields<'py> = (
    usize,
    Option<usize>,
    Option<usize>,
    Bound<'py, PyAny>,
    &'static str,
    bool,
);
/// A record and its payload.
type Listed<'py> = Vec<(String, Bound<'py, PyAny>)>;

/// Refuse an actor that is neither ``human:<name>`` nor ``agent:<name>``.
#[pyfunction]
pub fn check_actor(py: Python<'_>, actor: &str) -> PyResult<()> {
    workflow::check_actor(actor).map_err(|error| refuse(py, error))
}

/// Check the payload of a kind of record, and return it as it is stored.
#[pyfunction]
pub fn check_data<'py>(
    py: Python<'py>,
    name: &str,
    data: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    match schema::check_data(kind(name)?, &record_data(data)?) {
        Ok(data) => from_value(py, &data),
        Err(message) => {
            let message = format!("invalid {name} data: {}", render(py, &message));
            Err(raise(py, "ValidationError", &message))
        }
    }
}

/// Check a decimal number given as text or as an integer, and return its text.
#[pyfunction]
pub fn check_quantity(py: Python<'_>, value: &Bound<'_, PyAny>) -> PyResult<String> {
    schema::check_quantity(&record_data(value)?)
        .map_err(|message| PyValueError::new_err(render(py, &message)))
}

/// Tell whether a payload refers to a record that its proposal is still to produce.
#[pyfunction]
pub fn has_references(data: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(references::has_references(&record_data(data)?))
}

/// A proposal that is well formed. Whether it applies to a book shows when it is made.
#[pyclass(frozen)]
pub struct Proposal {
    actor: String,
    payload: Value,
    approve: bool,
    note: Option<String>,
}

impl Proposal {
    pub fn get(&self) -> workflow::Proposal<'_> {
        workflow::Proposal {
            actor: &self.actor,
            payload: &self.payload,
            approve: self.approve,
            note: self.note.as_deref(),
        }
    }
}

#[pymethods]
impl Proposal {
    #[new]
    fn new(
        py: Python<'_>,
        actor: String,
        payload: &Bound<'_, PyAny>,
        approve: bool,
        note: Option<String>,
    ) -> PyResult<Self> {
        let mut proposal = Self {
            actor,
            payload: Value::Null,
            approve,
            note,
        };
        let checked = proposal.get().check_actor();
        checked.map_err(|error| refuse(py, error))?;
        let payload = record_data(payload).map_err(|error| {
            // Such as an integer with more digits than Python writes, or a very deep list.
            if error.is_instance_of::<PyValueError>(py)
                || error.is_instance_of::<PyRecursionError>(py)
            {
                let message = format!("invalid operation: {}", error.value(py));
                raise(py, "ValidationError", &message)
            } else {
                error
            }
        })?;
        proposal.payload = workflow::check_proposal(&payload).map_err(|error| refuse(py, error))?;
        Ok(proposal)
    }
}

/// The state of a book, which follows from its records.
#[pyclass]
#[derive(Clone, Default)]
pub struct BookState(pub State);

fn unknown(id: &str) -> PyErr {
    PyKeyError::new_err(id.to_owned())
}

fn dict<'py, T: Clone + IntoPyObject<'py>>(
    py: Python<'py>,
    map: &OrderedMap<T>,
) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    for (key, item) in map.iter() {
        dict.set_item(key, item.clone())?;
    }
    Ok(dict)
}

fn listed<'py>(py: Python<'py>, items: &[(String, Value)]) -> PyResult<Listed<'py>> {
    let items = items.iter();
    items
        .map(|(id, data)| Ok((id.clone(), from_value(py, data)?)))
        .collect()
}

impl BookState {
    fn operation_of(&self, id: &str) -> PyResult<&Operation> {
        self.0.operations.get(id).ok_or_else(|| unknown(id))
    }
}

#[pymethods]
impl BookState {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    /// A state of its own that starts as this one.
    fn copy(&self) -> Self {
        self.clone()
    }

    /// Add the next record, and return the issues that it raises.
    fn apply(&mut self, py: Python<'_>, record: RecordFields<'_>) -> PyResult<Vec<Issue>> {
        let (id, seq, prev, kind, recorded_at, actor, operation, data, v) = record;
        let record = Record {
            id,
            seq,
            prev,
            kind: self::kind(&kind)?,
            recorded_at,
            actor,
            operation,
            data: record_data(&data)?,
            v,
        };
        let issues = self.0.apply(record).iter();
        Ok(issues
            .map(|issue| {
                let message = render(py, &issue.message);
                (issue.record.clone(), message, issue.integrity)
            })
            .collect())
    }

    fn issues(&self, py: Python<'_>) -> Vec<Issue> {
        let issues = self.0.issues.iter();
        issues
            .map(|issue| {
                let message = render(py, &issue.message);
                (issue.record.clone(), message, issue.integrity)
            })
            .collect()
    }

    fn count(&self) -> usize {
        self.0.records.len()
    }

    /// The record at a place in the log.
    fn record<'py>(&self, py: Python<'py>, place: usize) -> PyResult<Fields<'py>> {
        let record = self.0.records.get(place);
        let record = record.ok_or_else(|| unknown(&place.to_string()))?;
        fields(py, record.clone())
    }

    /// The places of the intact records in the log.
    fn places<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.by_id)
    }

    fn accounts(&self) -> Vec<Account> {
        let accounts = self.0.accounts.values().cloned();
        accounts
            .map(|account| {
                (
                    account.name,
                    account.opened,
                    account.open_record,
                    account.commodities,
                    account.description,
                    account.closed,
                    account.close_record,
                )
            })
            .collect()
    }

    fn evidence_ids(&self) -> Vec<&str> {
        self.0.evidence.keys().collect()
    }

    fn evidence<'py>(&self, py: Python<'py>, id: &str) -> PyResult<Bound<'py, PyAny>> {
        from_value(py, self.0.evidence.get(id).ok_or_else(|| unknown(id))?)
    }

    fn line_ids(&self) -> Vec<&str> {
        self.0.lines.keys().collect()
    }

    fn line<'py>(&self, py: Python<'py>, id: &str) -> PyResult<Bound<'py, PyAny>> {
        from_value(py, &self.0.lines.get(id).ok_or_else(|| unknown(id))?.data)
    }

    fn entry_ids(&self) -> Vec<&str> {
        self.0.entries.keys().collect()
    }

    fn entry<'py>(&self, py: Python<'py>, id: &str) -> PyResult<Entry<'py>> {
        let entry = self.0.entries.get(id).ok_or_else(|| unknown(id))?;
        let data = from_value(py, &entry.data)?;
        Ok((entry.origin.clone(), data, entry.history.clone()))
    }

    fn operation_ids(&self) -> Vec<&str> {
        self.0.operations.keys().collect()
    }

    fn operation<'py>(&self, py: Python<'py>, id: &str) -> PyResult<OperationFields<'py>> {
        let operation = self.operation_of(id)?;
        Ok((
            operation.record,
            operation.decision,
            operation.applied,
            from_value(py, &operation.data)?,
            operation.status().name(),
            operation.is_sensitive(),
        ))
    }

    fn evidence_by_sha<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.evidence_by_sha)
    }

    fn line_fingerprints<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.line_fingerprints)
    }

    fn line_matches<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.line_matches)
    }

    fn superseded<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.superseded)
    }

    fn voided<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.voided)
    }

    fn account_records<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.account_records)
    }

    fn notes<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.notes)
    }

    fn produced<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.produced)
    }

    fn prices<'py>(&self, py: Python<'py>) -> PyResult<Listed<'py>> {
        listed(py, &self.0.prices)
    }

    fn reconciliations<'py>(&self, py: Python<'py>) -> PyResult<Listed<'py>> {
        listed(py, &self.0.reconciliations)
    }

    fn current_version<'a>(&'a self, id: &'a str) -> Option<&'a str> {
        self.0.current_version(id)
    }

    fn unmatched_lines(&self) -> Vec<&str> {
        self.0.unmatched_lines()
    }

    fn changed_since(&self, operation: &str) -> PyResult<Vec<&str>> {
        let operation = self.operation_of(operation)?;
        Ok(self.0.changed_since(operation).collect())
    }

    fn obsolete_reasons(&self, operation: &str) -> PyResult<Vec<String>> {
        Ok(self.0.obsolete_reasons(self.operation_of(operation)?))
    }

    fn pending_line_proposals<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        dict(py, &self.0.pending_line_proposals())
    }

    fn sorted_entries(&self) -> Vec<&str> {
        let entries = self.0.sorted_entries().into_iter();
        entries.map(|entry| entry.id.as_str()).collect()
    }

    /// The balances from the entries between two days, given as ``YYYY-MM-DD``.
    fn ledger(&self, py: Python<'_>, start: Option<&str>, end: Option<&str>) -> PyResult<Ledger> {
        let ledger = self.0.ledger(start, end);
        ledger.map(Ledger).map_err(|error| raise_engine(py, error))
    }
}
