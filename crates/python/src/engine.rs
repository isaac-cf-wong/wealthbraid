//! Bindings for the accounting engine. Quantities cross as text, so that no digit is lost.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use wealthbraid_core::Decimal;
use wealthbraid_core::engine::{self, Amount, Balances};

use crate::errors::raise_engine;

/// A quantity and its commodity.
type Quantity = (String, String);

fn decimal(text: &str) -> PyResult<Decimal> {
    Decimal::parse(text).map_err(|_| PyValueError::new_err(format!("not a number: {text}")))
}

fn amount((quantity, commodity): Quantity) -> PyResult<Amount> {
    let quantity = decimal(&quantity)?;
    Ok(Amount {
        quantity,
        commodity,
    })
}

fn amounts(quantities: Vec<Option<Quantity>>) -> PyResult<Vec<Option<Amount>>> {
    quantities
        .into_iter()
        .map(|quantity| quantity.map(amount).transpose())
        .collect()
}

fn balances<'py>(py: Python<'py>, balances: &Balances) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    for (commodity, quantity) in balances {
        dict.set_item(commodity, quantity.to_string())?;
    }
    Ok(dict)
}

fn quantity(amount: Option<Amount>) -> Option<Quantity> {
    amount.map(|amount| (amount.quantity.to_string(), amount.commodity))
}

/// Refuse a malformed commodity code.
#[pyfunction]
pub fn check_commodity(py: Python<'_>, code: &str) -> PyResult<()> {
    engine::check_commodity(code).map_err(|error| raise_engine(py, error))
}

/// Refuse a malformed account name.
#[pyfunction]
pub fn check_account_name(py: Python<'_>, name: &str) -> PyResult<()> {
    engine::check_account_name(name).map_err(|error| raise_engine(py, error))
}

/// The slack that each commodity gets, from the most decimals among its amounts.
#[pyfunction]
pub fn tolerances<'py>(
    py: Python<'py>,
    quantities: Vec<Option<Quantity>>,
    multiplier: &str,
) -> PyResult<Bound<'py, PyDict>> {
    let amounts = amounts(quantities)?;
    let tolerances = engine::tolerances(amounts.iter().flatten(), &decimal(multiplier)?);
    balances(py, &tolerances.map_err(|error| raise_engine(py, error))?)
}

/// The sum of each commodity.
#[pyfunction]
pub fn residual(py: Python<'_>, quantities: Vec<Option<Quantity>>) -> PyResult<Bound<'_, PyDict>> {
    let mut totals = Balances::new();
    for amount in amounts(quantities)?.iter().flatten() {
        engine::accumulate(&mut totals, amount).map_err(|error| raise_engine(py, error))?;
    }
    balances(py, &totals)
}

/// Check that a transaction balances, and return the amount that one posting may leave out.
#[pyfunction]
pub fn balance(
    py: Python<'_>,
    quantities: Vec<Option<Quantity>>,
    multiplier: &str,
) -> PyResult<Option<Quantity>> {
    engine::balance(&amounts(quantities)?, &decimal(multiplier)?)
        .map(quantity)
        .map_err(|error| raise_engine(py, error))
}

/// Exchange rates by day.
#[pyclass]
#[derive(Default)]
pub struct Prices(Vec<engine::Price<String>>);

#[pymethods]
impl Prices {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    /// Add a rate that holds from a day, given as ``YYYY-MM-DD``.
    fn add(&mut self, date: String, base: String, rate: Quantity) -> PyResult<()> {
        let rate = amount(rate)?;
        self.0.push(engine::Price { date, base, rate });
        Ok(())
    }

    /// The places of the newest rate of each pair of commodities on a day.
    #[expect(
        clippy::needless_pass_by_value,
        reason = "compared with the stored days"
    )]
    fn latest(&self, on: String) -> Vec<usize> {
        engine::latest(&self.0, &on)
    }

    /// The steps that convert one commodity to another: a rate, and the place of its price.
    #[expect(
        clippy::needless_pass_by_value,
        reason = "compared with the stored days"
    )]
    fn path(
        &self,
        py: Python<'_>,
        base: &str,
        quote: &str,
        on: String,
    ) -> PyResult<Option<Vec<(String, usize)>>> {
        let steps = engine::conversion(&self.0, base, quote, &on);
        let steps = steps.map_err(|error| raise_engine(py, error))?;
        Ok(steps.map(|steps| {
            let steps = steps.into_iter();
            steps
                .map(|step| (step.rate.to_string(), step.price))
                .collect()
        }))
    }
}

/// The balances of a set of accounts.
#[pyclass]
#[derive(Default)]
pub struct Ledger(pub engine::Ledger);

#[pymethods]
impl Ledger {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn declare(&mut self, py: Python<'_>, account: &str) -> PyResult<()> {
        self.0
            .declare(account)
            .map_err(|error| raise_engine(py, error))
    }

    #[expect(clippy::needless_pass_by_value, reason = "Python hands over a list")]
    fn add(
        &mut self,
        py: Python<'_>,
        accounts: Vec<String>,
        quantities: Vec<Option<Quantity>>,
        multiplier: &str,
    ) -> PyResult<Option<Quantity>> {
        self.0
            .add(&accounts, &amounts(quantities)?, &decimal(multiplier)?)
            .map(quantity)
            .map_err(|error| raise_engine(py, error))
    }

    /// Each account with the sum of each commodity.
    fn balances<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let dict = PyDict::new(py);
        for (account, sums) in self.0.balances() {
            dict.set_item(account, balances(py, sums)?)?;
        }
        Ok(dict)
    }
}
