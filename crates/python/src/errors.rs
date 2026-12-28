//! Errors of the core as exceptions of the Python package.

use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;
use wealthbraid_core::message::Message;
use wealthbraid_core::store::Error;
use wealthbraid_core::{engine, workflow};

/// Writes a message with its quoted parts as this Python's `repr` shows them.
pub fn render(py: Python<'_>, message: &Message) -> String {
    message.render(|text| {
        PyString::new(py, text)
            .repr()
            .map_or_else(|_| format!("'{text}'"), |quoted| quoted.to_string())
    })
}

/// Raises one of the exceptions that the Python package defines.
pub fn raise(py: Python<'_>, class: &str, message: &str) -> PyErr {
    py.import("wealthbraid.errors")
        .and_then(|errors| errors.getattr(class)?.call1((message,)))
        .map_or_else(|error| error, PyErr::from_value)
}

pub fn convert(py: Python<'_>, error: Error) -> PyErr {
    match error {
        Error::Integrity(message) => raise(py, "IntegrityError", &message),
        Error::Conflict(message) => raise(py, "ConflictError", &message),
        Error::NotFound(message) => raise(py, "NotFoundError", &message),
        Error::Invalid(message) => PyValueError::new_err(message),
        Error::Io(path, error) => {
            // From the number, Python picks the exception class, as it does for its own calls.
            let Some(code) = error.raw_os_error() else {
                return error.into();
            };
            // Python spells the bytes of a path that are not UTF-8 in its own way.
            let path = path.into_os_string();
            if cfg!(windows) {
                PyOSError::new_err((0, error.to_string(), path, code))
            } else {
                match py
                    .import("os")
                    .and_then(|os| os.call_method1("strerror", (code,))?.extract::<String>())
                {
                    Ok(message) => PyOSError::new_err((code, message, path)),
                    Err(error) => error,
                }
            }
        }
    }
}

/// Raises what refused a proposal or a decision.
pub fn refuse(py: Python<'_>, error: workflow::Error) -> PyErr {
    let (class, message) = match error {
        workflow::Error::Policy(message) => ("PolicyError", message),
        workflow::Error::Invalid(message) => ("ValidationError", message),
        workflow::Error::NotFound(message) => ("NotFoundError", message),
        workflow::Error::Conflict(message) => ("ConflictError", message),
        workflow::Error::Integrity(message) => ("IntegrityError", message),
        workflow::Error::Store(error) => return convert(py, error),
    };
    raise(py, class, &render(py, &message))
}

/// Raises an error of the accounting engine.
pub fn raise_engine(py: Python<'_>, error: engine::Error) -> PyErr {
    let class = match error {
        engine::Error::InvalidCommodity(_) => "InvalidCommodityError",
        engine::Error::InvalidAccountName(_) => "InvalidAccountNameError",
        engine::Error::AmbiguousBalance(_) => "AmbiguousBalanceError",
        engine::Error::UnresolvedElidedAmount(_) => "UnresolvedElidedAmountError",
        engine::Error::Unbalanced(_) => "BalanceError",
        engine::Error::UndeclaredAccount(_) => "UndeclaredAccountError",
        engine::Error::DuplicateAccount(_) => "DuplicateAccountError",
        engine::Error::Arithmetic(_) => "InvalidAmountError",
    };
    let message = render(py, &error.message());
    py.import("wealthbraid.engine.errors")
        .and_then(|errors| errors.getattr(class)?.call1((message,)))
        .map_or_else(|error| error, PyErr::from_value)
}
