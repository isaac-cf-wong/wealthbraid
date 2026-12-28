//! Bindings for records and the record store.

use std::path::PathBuf;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use wealthbraid_core::record::SCHEMA_VERSION;
use wealthbraid_core::store::{Pending, Reader, Store, unreadable_head};
use wealthbraid_core::{Kind, Record, State, Value, json, verify, workflow};

use crate::errors::{convert, raise, refuse, render};
use crate::state::{BookState, Proposal};
use crate::{from_value, to_value};

/// The fields of a record, in the order of the Python class.
pub(crate) type Fields<'py> = (
    String,
    i64,
    Option<String>,
    &'static str,
    String,
    String,
    Option<String>,
    Bound<'py, PyAny>,
    i64,
);

pub(crate) fn fields(py: Python<'_>, record: Record) -> PyResult<Fields<'_>> {
    let data = from_value(py, &record.data)?;
    Ok(with_data(record, data))
}

fn with_data(record: Record, data: Bound<'_, PyAny>) -> Fields<'_> {
    (
        record.id,
        record.seq,
        record.prev,
        record.kind.name(),
        record.recorded_at,
        record.actor,
        record.operation,
        data,
        record.v,
    )
}

pub(crate) fn kind(name: &str) -> PyResult<Kind> {
    Kind::from_name(name).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// The letters that start the identifiers of a kind of record.
#[pyfunction]
pub fn kind_prefix(name: &str) -> PyResult<&'static str> {
    Ok(kind(name)?.prefix())
}

/// Converts the data of a new record to what a reader of its line gets back. Keys that are not text
/// become text first and are sorted after that; of two keys with the same text, the last one stays.
pub(crate) fn record_data(data: &Bound<'_, PyAny>) -> PyResult<Value> {
    // The data sits one level below the record.
    let text = to_value(data, 1)?.to_canonical_json();
    json::parse(&text).map_err(|error| PyValueError::new_err(error.to_string()))
}

/// Build a record and derive its identifier.
#[pyfunction]
#[pyo3(signature = (*, seq, prev, kind, recorded_at, actor, operation, data))]
#[expect(clippy::too_many_arguments, reason = "the fields of the envelope")]
pub fn create_record<'py>(
    py: Python<'py>,
    seq: i64,
    prev: Option<String>,
    kind: &str,
    recorded_at: String,
    actor: String,
    operation: Option<String>,
    data: &Bound<'py, PyAny>,
) -> PyResult<Fields<'py>> {
    let record = Record {
        id: String::new(),
        seq,
        prev,
        kind: self::kind(kind)?,
        recorded_at,
        actor,
        operation,
        data: record_data(data)?,
        v: SCHEMA_VERSION,
    };
    fields(py, record.with_derived_id())
}

/// Read a record from its decoded JSON object.
#[pyfunction]
pub fn parse_record<'py>(py: Python<'py>, raw: &Bound<'py, PyAny>) -> PyResult<Fields<'py>> {
    let record = Record::from_value(to_value(raw, 0)?)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    fields(py, record)
}

/// The number of records, the newest record, and the check, record and message of each problem.
type Report = (
    usize,
    Option<String>,
    Vec<(&'static str, Option<String>, String)>,
);

/// The files of one book.
#[pyclass(frozen)]
pub struct RecordStore(Store);

#[pymethods]
impl RecordStore {
    #[new]
    fn new(root: PathBuf) -> Self {
        Self(Store::new(root))
    }

    fn records_dir(&self) -> PathBuf {
        self.0.records_dir()
    }

    fn evidence_dir(&self) -> PathBuf {
        self.0.evidence_dir()
    }

    fn anchor_path(&self) -> PathBuf {
        self.0.anchor_path()
    }

    fn evidence_path(&self, sha256: &str) -> PathBuf {
        self.0.evidence_path(sha256)
    }

    fn segments(&self, py: Python<'_>) -> PyResult<Vec<PathBuf>> {
        self.0.segments().map_err(|error| convert(py, error))
    }

    fn stray_files(&self, py: Python<'_>) -> PyResult<Vec<PathBuf>> {
        self.0.stray_files().map_err(|error| convert(py, error))
    }

    fn read_anchor(&self, py: Python<'_>) -> PyResult<Option<(i64, String)>> {
        let anchor = self.0.read_anchor().map_err(|error| convert(py, error))?;
        Ok(anchor.map(|anchor| (anchor.seq, anchor.id)))
    }

    fn records(&self, py: Python<'_>) -> PyResult<RecordReader> {
        let reader = self.0.records().map_err(|error| convert(py, error))?;
        Ok(RecordReader(reader))
    }

    fn head<'py>(&self, py: Python<'py>) -> PyResult<Option<Fields<'py>>> {
        let head = self.0.located_head().map_err(|error| convert(py, error))?;
        let Some((place, record)) = head else {
            return Ok(None);
        };
        // Python refuses integers of thousands of digits.
        fields(py, record)
            .map(Some)
            .map_err(|error| convert(py, unreadable_head(&place, error.value(py))))
    }

    fn lock(&self, py: Python<'_>) -> PyResult<()> {
        self.0.lock().map_err(|error| convert(py, error))
    }

    fn unlock(&self, py: Python<'_>) -> PyResult<()> {
        self.0.unlock().map_err(|error| convert(py, error))
    }

    fn begin(&self, py: Python<'_>, recorded_at: String) -> PyResult<PendingAppend> {
        // Nothing may follow a record that Python cannot read.
        self.head(py)?;
        let pending = self
            .0
            .begin(recorded_at)
            .map_err(|error| convert(py, error))?;
        Ok(PendingAppend(pending))
    }

    fn put_evidence(&self, py: Python<'_>, content: &[u8]) -> PyResult<String> {
        self.0
            .put_evidence(content)
            .map_err(|error| convert(py, error))
    }

    fn read_evidence<'py>(&self, py: Python<'py>, sha256: &str) -> PyResult<Bound<'py, PyBytes>> {
        let content = self
            .0
            .read_evidence(sha256)
            .map_err(|error| convert(py, error))?;
        Ok(PyBytes::new(py, &content))
    }

    /// Replay the log, up to a record if one is given.
    #[pyo3(signature = (at=None))]
    fn state(&self, py: Python<'_>, at: Option<&str>) -> PyResult<BookState> {
        let replay = || {
            let mut state = State::default();
            for record in self.0.records()? {
                let record = record?;
                let last = at == Some(record.id.as_str());
                state.apply(record);
                if last {
                    return Ok(Some(state));
                }
            }
            Ok(at.is_none().then_some(state))
        };
        let state = py.detach(replay).map_err(|error| convert(py, error))?;
        state.map(BookState).ok_or_else(|| {
            let message = format!("record not found: {}", at.unwrap_or_default());
            raise(py, "NotFoundError", &message)
        })
    }

    /// Audit the book. Returns the number of records, the newest one, and each problem.
    fn verify(&self, py: Python<'_>) -> PyResult<Report> {
        let report = py
            .detach(|| verify::verify(&self.0))
            .map_err(|error| convert(py, error))?;
        let problems = report.problems.into_iter();
        let problems = problems.map(|problem| {
            let message = render(py, &problem.message);
            (problem.check, problem.record, message)
        });
        Ok((report.records, report.head, problems.collect()))
    }

    // The caller holds the lock for all of the following.

    fn propose(
        &self,
        py: Python<'_>,
        proposal: &Proposal,
        recorded_at: &str,
        auto_apply: bool,
    ) -> PyResult<String> {
        py.detach(|| workflow::propose(&self.0, recorded_at, auto_apply, &proposal.get()))
            .map_err(|error| refuse(py, error))
    }

    fn decide(
        &self,
        py: Python<'_>,
        operation: &str,
        recorded_at: &str,
        actor: &str,
        verdict: &str,
        note: Option<&str>,
    ) -> PyResult<()> {
        py.detach(|| workflow::decide(&self.0, recorded_at, operation, actor, verdict, note))
            .map_err(|error| refuse(py, error))
    }

    #[expect(clippy::needless_pass_by_value, reason = "Python hands over a list")]
    fn approve_many(
        &self,
        py: Python<'_>,
        operations: Vec<String>,
        recorded_at: &str,
        actor: &str,
        note: Option<&str>,
    ) -> PyResult<Vec<String>> {
        py.detach(|| workflow::approve_many(&self.0, recorded_at, &operations, actor, note))
            .map_err(|error| refuse(py, error))
    }

    fn reject_obsolete(
        &self,
        py: Python<'_>,
        recorded_at: &str,
        actor: &str,
        note: Option<&str>,
    ) -> PyResult<Vec<String>> {
        py.detach(|| workflow::reject_obsolete(&self.0, recorded_at, actor, note))
            .map_err(|error| refuse(py, error))
    }
}

/// Iterates over the records of a log.
#[pyclass]
pub struct RecordReader(Reader);

#[pymethods]
impl RecordReader {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Fields<'py>>> {
        let Some(record) = self.0.next() else {
            return Ok(None);
        };
        let record = record.map_err(|error| convert(py, error))?;
        // Python refuses integers of thousands of digits.
        fields(py, record).map(Some).map_err(|error| {
            let message = format!("{}: {}", self.0.location(), error.value(py));
            raise(py, "IntegrityError", &message)
        })
    }
}

/// Records staged for one append to the log.
#[pyclass]
pub struct PendingAppend(Pending);

#[pymethods]
impl PendingAppend {
    #[pyo3(signature = (kind, data, *, actor, operation))]
    fn add<'py>(
        &mut self,
        py: Python<'py>,
        kind: &str,
        data: &Bound<'py, PyAny>,
        actor: String,
        operation: Option<String>,
    ) -> PyResult<Fields<'py>> {
        let (kind, data) = (self::kind(kind)?, record_data(data)?);
        // Converted first: nothing may stay staged when this fails.
        let python_data = from_value(py, &data)?;
        let record = self
            .0
            .add(kind, actor, operation, data)
            .map_err(|error| convert(py, error))?;
        Ok(with_data(record, python_data))
    }

    fn commit(&self, py: Python<'_>) -> PyResult<()> {
        self.0.commit().map_err(|error| convert(py, error))
    }
}
