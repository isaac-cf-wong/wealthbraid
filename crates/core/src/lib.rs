//! The wealthbraid ledger core.
//!
//! This crate knows nothing about Python. The `wealthbraid-python` crate exposes it to the Python
//! package, which is the API that users import.

pub mod canonical;
pub mod chain;
pub mod decimal;
pub mod engine;
pub mod json;
mod lock;
pub mod message;
pub mod ordered;
pub mod record;
pub mod references;
pub mod schema;
pub mod state;
pub mod store;
pub mod verify;
pub mod workflow;

pub use canonical::{MAX_DEPTH, Value, record_id};
pub use decimal::Decimal;
pub use record::{Kind, Record};
pub use state::State;
pub use store::Store;
