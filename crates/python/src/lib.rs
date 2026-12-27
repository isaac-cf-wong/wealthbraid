//! Python bindings for the wealthbraid ledger core, imported as `wealthbraid._core`.

use pyo3::exceptions::{PyRecursionError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use wealthbraid_core::Value;

/// Containers nested deeper than this are refused, and so are containers that hold themselves.
/// Without a limit they would overflow the stack and end the process. Python's own encoder goes
/// several times deeper; no record comes near either limit, and this one is safe on small stacks.
const MAX_DEPTH: usize = 900;

fn number(value: &Bound<'_, PyAny>) -> PyResult<String> {
    let py = value.py();
    if value.is_instance_of::<PyFloat>() {
        let float: f64 = value.extract()?;
        if float.is_nan() {
            return Ok("NaN".to_owned());
        }
        if float.is_infinite() {
            return Ok(if float > 0.0 { "Infinity" } else { "-Infinity" }.to_owned());
        }
        // Python's own text for the float: Rust writes some of them differently (1e-05, 1e+16).
        return py
            .get_type::<PyFloat>()
            .call_method1("__repr__", (value,))?
            .extract();
    }
    if let Ok(small) = value.extract::<i64>() {
        return Ok(small.to_string());
    }
    py.get_type::<PyInt>()
        .call_method1("__repr__", (value,))?
        .extract()
}

fn key(value: &Bound<'_, PyAny>) -> PyResult<String> {
    if let Ok(text) = value.cast::<PyString>() {
        return Ok(text.to_str()?.to_owned());
    }
    // The other keys that Python's json module accepts, spelt as it spells them.
    if value.is_none() {
        return Ok("null".to_owned());
    }
    if let Ok(flag) = value.cast::<PyBool>() {
        return Ok(if flag.is_true() { "true" } else { "false" }.to_owned());
    }
    if value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>() {
        return number(value);
    }
    Err(PyTypeError::new_err(format!(
        "keys must be str, int, float, bool or None, not {}",
        value.get_type().name()?
    )))
}

fn to_value(value: &Bound<'_, PyAny>, depth: usize) -> PyResult<Value> {
    if depth > MAX_DEPTH {
        return Err(PyRecursionError::new_err(
            "value is nested too deeply to serialise",
        ));
    }
    if value.is_none() {
        return Ok(Value::Null);
    }
    if let Ok(text) = value.cast::<PyString>() {
        return Ok(Value::String(text.to_str()?.to_owned()));
    }
    // A bool is an int in Python, so it is tested first.
    if let Ok(flag) = value.cast::<PyBool>() {
        return Ok(Value::Bool(flag.is_true()));
    }
    if value.is_instance_of::<PyInt>() || value.is_instance_of::<PyFloat>() {
        return Ok(Value::Number(number(value)?));
    }
    if value.is_instance_of::<PyDict>() {
        // As Python's json module does: ask the dict for its items, so that a subclass can answer
        // for itself, and sort by the keys as they are, before they become text.
        let items = value.call_method0("items")?.try_iter()?;
        let items: Vec<(Bound<'_, PyAny>, Bound<'_, PyAny>)> =
            items.map(|item| item?.extract()).collect::<PyResult<_>>()?;
        let all_text = items
            .iter()
            .all(|(name, _)| name.is_instance_of::<PyString>());
        if all_text {
            return items
                .iter()
                .map(|(name, item)| Ok((key(name)?, to_value(item, depth + 1)?)))
                .collect::<PyResult<_>>()
                .map(Value::object);
        }
        let sorted = PyList::new(value.py(), items)?;
        sorted.sort()?;
        return sorted
            .iter()
            .map(|item| {
                let (name, item) = item.extract::<(Bound<'_, PyAny>, Bound<'_, PyAny>)>()?;
                Ok((key(&name)?, to_value(&item, depth + 1)?))
            })
            .collect::<PyResult<_>>()
            .map(Value::Object);
    }
    if value.is_instance_of::<PyList>() || value.is_instance_of::<PyTuple>() {
        return value
            .try_iter()?
            .map(|item| to_value(&item?, depth + 1))
            .collect::<PyResult<_>>()
            .map(Value::Array);
    }
    Err(PyTypeError::new_err(format!(
        "Object of type {} is not JSON serializable",
        value.get_type().name()?
    )))
}

/// The compiled core of wealthbraid.
#[pymodule]
mod _core {
    use super::{Bound, PyAny, PyResult, pyfunction, to_value};

    /// Serialise a JSON-compatible value canonically.
    #[pyfunction]
    fn canonical_json(value: &Bound<'_, PyAny>) -> PyResult<String> {
        Ok(to_value(value, 0)?.to_canonical_json())
    }

    /// Derive a record identifier from its kind's prefix and its envelope body.
    #[pyfunction]
    fn record_id(prefix: &str, body: &Bound<'_, PyAny>) -> PyResult<String> {
        Ok(wealthbraid_core::record_id(prefix, &to_value(body, 0)?))
    }
}
