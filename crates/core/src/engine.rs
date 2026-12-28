//! Double-entry accounting: names, amounts, balancing and exchange rates.

use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fmt;

use crate::decimal::{ArithmeticError, Decimal};
use crate::message::Message;
use crate::ordered::OrderedMap;

/// A quantity for each commodity code, in the order of the codes.
pub type Balances = BTreeMap<String, Decimal>;

/// A broken accounting rule.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Error {
    /// A commodity code does not follow the grammar.
    InvalidCommodity(Message),
    /// An account name does not follow the grammar.
    InvalidAccountName(Message),
    /// More than one posting leaves its amount out.
    AmbiguousBalance(Message),
    /// The amount that a posting leaves out cannot be inferred.
    UnresolvedElidedAmount(Message),
    /// The postings do not sum to zero.
    Unbalanced(Message),
    /// The account is not in the ledger.
    UndeclaredAccount(Message),
    /// The account is already in the ledger.
    DuplicateAccount(Message),
    /// A calculation has no result.
    Arithmetic(ArithmeticError),
}

impl Error {
    /// What to tell the user.
    #[must_use]
    pub fn message(self) -> Message {
        match self {
            Self::InvalidCommodity(message)
            | Self::InvalidAccountName(message)
            | Self::AmbiguousBalance(message)
            | Self::UnresolvedElidedAmount(message)
            | Self::Unbalanced(message)
            | Self::UndeclaredAccount(message)
            | Self::DuplicateAccount(message) => message,
            Self::Arithmetic(ArithmeticError::DivisionByZero) => Message::new("division by zero"),
            Self::Arithmetic(_) => Message::new("the amounts are too large to calculate with"),
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.clone().message().fmt(formatter)
    }
}

impl std::error::Error for Error {}

impl From<ArithmeticError> for Error {
    fn from(error: ArithmeticError) -> Self {
        Self::Arithmetic(error)
    }
}

type Result<T> = std::result::Result<T, Error>;

/// The five roots of the chart of accounts.
pub const ACCOUNT_ROOTS: [&str; 5] = ["Assets", "Liabilities", "Equity", "Income", "Expenses"];

/// Checks a commodity code: a capital letter, then letters, digits, `.`, `_`, `-` or `'`.
///
/// # Errors
///
/// When the code does not follow the grammar.
pub fn check_commodity(code: &str) -> Result<()> {
    let mut bytes = code.bytes();
    let valid = bytes.next().is_some_and(|first| first.is_ascii_uppercase())
        && bytes.all(|byte| byte.is_ascii_alphanumeric() || b"._'-".contains(&byte));
    if valid {
        return Ok(());
    }
    Err(Error::InvalidCommodity(
        Message::new("Invalid commodity code: ").quoted(code),
    ))
}

/// Checks an account name: one of the [`ACCOUNT_ROOTS`], then at least one component.
///
/// # Errors
///
/// When the name does not follow the grammar.
pub fn check_account_name(name: &str) -> Result<()> {
    let invalid = |message| Err(Error::InvalidAccountName(message));
    if name.is_empty() {
        return invalid(Message::new("Account name must not be empty"));
    }
    let mut components = name.split(':');
    let root = components.next().unwrap_or_default();
    if !ACCOUNT_ROOTS.contains(&root) {
        let roots = ACCOUNT_ROOTS.join(", ");
        let message = Message::new(format!("Account root must be one of: {roots}; got "));
        return invalid(message.quoted(root));
    }
    let mut count = 0;
    for component in components {
        let mut bytes = component.bytes();
        let valid = bytes
            .next()
            .is_some_and(|first| first.is_ascii_uppercase() || first.is_ascii_digit())
            && bytes.all(|byte| byte.is_ascii_alphanumeric() || b"_-".contains(&byte));
        if !valid {
            let message = Message::new("Invalid account component ").quoted(component);
            return invalid(message.text(" in ").quoted(name));
        }
        count += 1;
    }
    if count == 0 {
        let message = Message::new("Account ").quoted(name);
        return invalid(message.text(" needs at least one component below the root"));
    }
    Ok(())
}

/// A quantity of one commodity.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Amount {
    /// The signed quantity.
    pub quantity: Decimal,
    /// The commodity code.
    pub commodity: String,
}

/// Adds an amount to the balance of its commodity.
///
/// # Errors
///
/// When the sum is too large.
pub fn accumulate(balances: &mut Balances, amount: &Amount) -> Result<()> {
    let sum = match balances.get(&amount.commodity) {
        Some(balance) => balance.add(&amount.quantity)?,
        // Adding to zero is not a copy: it rounds, and writes 1E+3 out as 1000.
        None => Decimal::zero().add(&amount.quantity)?,
    };
    balances.insert(amount.commodity.clone(), sum);
    Ok(())
}

/// Infers for each commodity how far from zero its postings may sum.
///
/// That is `multiplier` times the last decimal place of the most precise amount, or zero when all
/// amounts are whole.
///
/// # Errors
///
/// When a tolerance is out of range.
pub fn tolerances<'a>(
    amounts: impl IntoIterator<Item = &'a Amount>,
    multiplier: &Decimal,
) -> Result<Balances> {
    let mut places: BTreeMap<&str, i64> = BTreeMap::new();
    for amount in amounts {
        let place = places.entry(&amount.commodity).or_default();
        *place = (*place).min(amount.quantity.exponent());
    }
    places
        .into_iter()
        .map(|(commodity, place)| {
            let tolerance = if place == 0 {
                Decimal::zero()
            } else {
                multiplier.mul(&Decimal::power_of_ten(place)?)?
            };
            Ok((commodity.to_owned(), tolerance))
        })
        .collect()
}

/// Checks that a transaction's postings sum to zero in every commodity, within [`tolerances`].
///
/// One posting may leave its amount out (`None`). Returns the amount inferred for it.
///
/// # Errors
///
/// When the postings do not balance, or the missing amount cannot be inferred.
pub fn balance(amounts: &[Option<Amount>], multiplier: &Decimal) -> Result<Option<Amount>> {
    let elided = amounts.iter().filter(|amount| amount.is_none()).count();
    if elided > 1 {
        return Err(Error::AmbiguousBalance(Message::new(format!(
            "Transaction has {elided} postings without an amount; at most one is allowed"
        ))));
    }
    let tolerances = tolerances(amounts.iter().flatten(), multiplier)?;
    let mut totals = Balances::new();
    for amount in amounts.iter().flatten() {
        accumulate(&mut totals, amount)?;
    }
    let mut inferred = None;
    if elided == 1 {
        totals.retain(|_, total| !total.is_zero());
        if totals.len() > 1 {
            return Err(unresolved("spans multiple commodities"));
        }
        let (commodity, total) = totals.pop_first().ok_or_else(|| unresolved("is empty"))?;
        inferred = Some(Amount {
            quantity: total.neg()?,
            commodity,
        });
    }
    let mut residual = Vec::new();
    for (commodity, total) in &totals {
        if total.abs()? > tolerances[commodity] {
            residual.push(format!("{total} {commodity}"));
        }
    }
    if residual.is_empty() {
        return Ok(inferred);
    }
    let residual = residual.join(", ");
    Err(Error::Unbalanced(Message::new(format!(
        "Transaction does not balance; residual: {residual}"
    ))))
}

fn unresolved(reason: &str) -> Error {
    Error::UnresolvedElidedAmount(Message::new(format!(
        "Cannot infer an elided posting amount: the residual {reason}"
    )))
}

/// An exchange rate: from `date` on, one unit of `base` is worth `rate`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Price<D> {
    /// The day from which the rate applies.
    pub date: D,
    /// The commodity that is priced.
    pub base: String,
    /// The value of one unit.
    pub rate: Amount,
}

/// One step of a conversion.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Step {
    /// The factor to multiply by: the price's rate, or one divided by it.
    pub rate: Decimal,
    /// The index of the price that the step relies on.
    pub price: usize,
}

impl<D> Price<D> {
    fn pair(&self) -> (&str, &str) {
        (&self.base, &self.rate.commodity)
    }
}

/// The places of the newest price of each pair of commodities up to a day, in the order in which the
/// pairs first appear. Of several on the same day, the first counts.
pub fn latest<D: Ord>(prices: &[Price<D>], on: &D) -> Vec<usize> {
    let mut places: BTreeMap<(&str, &str), usize> = BTreeMap::new();
    let mut found: Vec<usize> = Vec::new();
    for (index, price) in prices.iter().enumerate() {
        if price.date > *on {
            continue;
        }
        let place = *places.entry(price.pair()).or_insert(found.len());
        match found.get_mut(place) {
            None => found.push(index),
            Some(best) if price.date > prices[*best].date => *best = index,
            Some(_) => {}
        }
    }
    found
}

/// Finds the shortest chain of prices that converts `base` into `quote` on a day.
///
/// For each pair of commodities the latest price up to that day counts, and among several with the
/// same date the first. A price is used in reverse only where the other direction has none. Of chains
/// that are equally short, the one whose codes sort first is taken. Returns `None` without a chain.
///
/// # Errors
///
/// When the reverse of a rate is too large.
pub fn conversion<D: Ord>(
    prices: &[Price<D>],
    base: &str,
    quote: &str,
    on: &D,
) -> Result<Option<Vec<Step>>> {
    if base == quote {
        return Ok(Some(Vec::new()));
    }
    let latest: BTreeMap<(&str, &str), usize> = (latest(prices, on).into_iter())
        .map(|index| (prices[index].pair(), index))
        .collect();
    let mut graph: BTreeMap<&str, BTreeMap<&str, Step>> = BTreeMap::new();
    for (&(from, to), &price) in &latest {
        let rate = &prices[price].rate.quantity;
        let direct = Step {
            rate: rate.clone(),
            price,
        };
        graph.entry(from).or_default().insert(to, direct);
        if !rate.is_zero() && !latest.contains_key(&(to, from)) {
            let rate = Decimal::one().div(rate)?;
            graph
                .entry(to)
                .or_default()
                .insert(from, Step { rate, price });
        }
    }
    let mut visited = BTreeSet::from([base]);
    let mut queue = VecDeque::from([(base, Vec::new())]);
    while let Some((commodity, steps)) = queue.pop_front() {
        if commodity == quote {
            return Ok(Some(steps));
        }
        for (&next, step) in graph.get(commodity).into_iter().flatten() {
            if visited.insert(next) {
                let mut steps = steps.clone();
                steps.push(step.clone());
                queue.push_back((next, steps));
            }
        }
    }
    Ok(None)
}

/// The balances of a set of accounts, to which balanced transactions are added.
#[derive(Clone, Debug, Default)]
pub struct Ledger(OrderedMap<Balances>);

impl Ledger {
    /// Adds an account.
    ///
    /// # Errors
    ///
    /// When the ledger has it already.
    pub fn declare(&mut self, account: &str) -> Result<()> {
        if self.0.contains(account) {
            let message = format!("Account already declared: {account}");
            return Err(Error::DuplicateAccount(Message::new(message)));
        }
        self.0.insert(account, Balances::new());
        Ok(())
    }

    /// Adds a transaction, given as accounts with their amounts, of which one may be missing.
    /// Returns that one.
    ///
    /// # Errors
    ///
    /// When an account is unknown or the transaction does not balance. Nothing is added then.
    pub fn add(
        &mut self,
        accounts: &[String],
        amounts: &[Option<Amount>],
        multiplier: &Decimal,
    ) -> Result<Option<Amount>> {
        if let Some(unknown) = accounts.iter().find(|account| !self.0.contains(account)) {
            let message = format!("Account not declared: {unknown}");
            return Err(Error::UndeclaredAccount(Message::new(message)));
        }
        let inferred = balance(amounts, multiplier)?;
        // Worked out first, so that a failure changes nothing.
        let mut updated: BTreeMap<&str, Balances> = BTreeMap::new();
        for (account, amount) in accounts.iter().zip(amounts) {
            if let Some(amount) = amount.as_ref().or(inferred.as_ref()) {
                let known = self.0.get(account);
                let balances = updated.entry(account);
                let balances = balances.or_insert_with(|| known.cloned().unwrap_or_default());
                accumulate(balances, amount)?;
            }
        }
        for (account, balances) in updated {
            self.0.insert(account, balances);
        }
        Ok(inferred)
    }

    /// Adds one posting of a transaction that is known to balance.
    pub(crate) fn post(&mut self, account: &str, amount: &Amount) -> Result<()> {
        accumulate(self.0.entry(account), amount)
    }

    /// The accounts with their balances, in the order in which they were added.
    pub fn balances(&self) -> impl Iterator<Item = (&str, &Balances)> {
        self.0.iter()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn amount(quantity: &str, commodity: &str) -> Amount {
        Amount {
            quantity: Decimal::parse(quantity).expect("a number"),
            commodity: commodity.to_owned(),
        }
    }

    fn balanced(amounts: &[Option<Amount>]) -> Result<Option<Amount>> {
        balance(amounts, &Decimal::parse("0.5").expect("a number"))
    }

    #[test]
    fn names_follow_the_grammar() {
        for name in ["Assets:Bank", "Income:1a:B_c-9"] {
            assert_eq!(check_account_name(name), Ok(()));
        }
        for (name, message) in [
            ("", "Account name must not be empty"),
            (
                "Assets",
                "Account 'Assets' needs at least one component below the root",
            ),
            (
                "Assets:bank",
                "Invalid account component 'bank' in 'Assets:bank'",
            ),
            (
                "Cash:Bank",
                "Account root must be one of: Assets, Liabilities, Equity, Income, Expenses; got 'Cash'",
            ),
        ] {
            assert_eq!(
                check_account_name(name).expect_err(name).to_string(),
                message
            );
        }
        assert_eq!(check_commodity("A.b_-'9"), Ok(()));
        for code in ["", "usd", "US D", "US\n"] {
            assert!(check_commodity(code).is_err(), "{code}");
        }
    }

    #[test]
    fn a_missing_amount_takes_the_residual() {
        let inferred = balanced(&[Some(amount("1.50", "USD")), Some(amount("2", "USD")), None]);
        let inferred = inferred.expect("balances").expect("an amount");
        assert_eq!(inferred.quantity.to_string(), "-3.50");
        for (amounts, message) in [
            (
                vec![None, None],
                "Transaction has 2 postings without an amount; at most one is allowed",
            ),
            (
                vec![None],
                "Cannot infer an elided posting amount: the residual is empty",
            ),
            (
                vec![Some(amount("1", "USD")), Some(amount("1", "EUR")), None],
                "Cannot infer an elided posting amount: the residual spans multiple commodities",
            ),
        ] {
            assert_eq!(balanced(&amounts).expect_err(message).to_string(), message);
        }
    }

    #[test]
    fn every_commodity_balances_on_its_own() {
        let pair = |left, right| [Some(left), Some(right)];
        assert_eq!(
            balanced(&pair(amount("1.0", "USD"), amount("-1.00", "USD"))),
            Ok(None)
        );
        let error = balanced(&pair(amount("1.00", "USD"), amount("-1", "EUR")));
        assert_eq!(
            error.expect_err("two commodities").to_string(),
            "Transaction does not balance; residual: -1 EUR, 1.00 USD"
        );
    }

    #[test]
    fn prices_chain_and_reverse() {
        let price = |date, base: &str, rate| Price {
            date,
            base: base.to_owned(),
            rate,
        };
        let prices = [
            price(1, "FUND", amount("10", "EUR")),
            price(1, "USD", amount("0.5", "EUR")),
            price(3, "FUND", amount("20", "EUR")),
        ];
        let rates = |base, quote, on| {
            let steps = conversion(&prices, base, quote, &on).expect("in range")?;
            Some(
                steps
                    .iter()
                    .map(|step| (step.rate.to_string(), step.price))
                    .collect::<Vec<_>>(),
            )
        };
        let step = |rate: &str, price| (rate.to_owned(), price);
        assert_eq!(
            rates("FUND", "USD", 2),
            Some(vec![step("10", 0), step("2", 1)])
        );
        assert_eq!(rates("FUND", "EUR", 3), Some(vec![step("20", 2)]));
        assert_eq!(rates("FUND", "EUR", 0), None);
        assert_eq!(rates("EUR", "EUR", 0), Some(Vec::new()));
    }
}
