//! The wealthbraid ledger core.
//!
//! This crate knows nothing about Python. The `wealthbraid-python` crate exposes it to the Python
//! package, which is the API that users import.

pub mod canonical;

pub use canonical::{Value, record_id};
