//! The state of a book, which follows from its records alone.
//!
//! A record that breaks a rule stays in the log but has no effect on the ledger, and is reported as an
//! [`Issue`]. A record whose content no longer matches its identifier, or that does not follow the
//! record before it, is left out entirely. So a damaged book still loads and can be examined, but its
//! numbers never rest on tampered records.

use std::collections::{BTreeMap, HashSet};

use crate::canonical::Value;
use crate::chain::integrity_problem;
use crate::decimal::{ArithmeticError, Decimal, ParseError};
use crate::engine::{self, Amount, Ledger};
use crate::message::Message;
use crate::ordered::OrderedMap;
use crate::record::{Kind, Record};
use crate::references::{is_reference, resolve_references};
use crate::schema::check_data;

/// How the names of people start who may decide.
pub const HUMAN_PREFIX: &str = "human:";
/// Who approves what a book's settings let through without a person.
pub const POLICY_ACTOR: &str = "system:policy";

/// Reports whether a kind of change needs a person's approval.
///
/// Documents and notes neither alter balances nor decide what enters the book. Statement lines do:
/// a line takes a fingerprint, which decides whether a row of the bank can ever be imported.
#[must_use]
pub fn is_sensitive(kind: Kind) -> bool {
    !matches!(kind, Kind::Evidence | Kind::Note)
}

/// A broken rule, and the record that broke it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Issue {
    /// The identifier that the record carries.
    pub record: String,
    /// What is wrong.
    pub message: Message,
    /// Whether the record itself was altered or is out of place.
    pub integrity: bool,
}

/// An account from its opening to its closing.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Account {
    /// The full name.
    pub name: String,
    /// The day of the opening, as `YYYY-MM-DD`.
    pub opened: String,
    /// The record that opens it now, after corrections.
    pub open_record: String,
    /// The commodities it accepts; all when empty.
    pub commodities: Vec<String>,
    /// What it is for.
    pub description: Option<String>,
    /// The day of the closing, if it is closed.
    pub closed: Option<String>,
    /// The record that closes it now.
    pub close_record: Option<String>,
}

/// A row of a bank statement.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Line {
    /// The payload as stored.
    pub data: Value,
    /// The account of the statement.
    pub account: String,
    /// The day, as `YYYY-MM-DD`.
    pub date: String,
    /// The amount.
    pub amount: Amount,
    /// What tells this row from every other.
    pub fingerprint: String,
}

/// One side of an entry.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Posting {
    /// The account.
    pub account: String,
    /// The amount.
    pub amount: Amount,
}

/// The current version of an entry, after corrections.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Entry {
    /// The entry or correction that holds this version.
    pub id: String,
    /// The first version.
    pub origin: String,
    /// The payload as stored.
    pub data: Value,
    /// The day, as `YYYY-MM-DD`.
    pub date: String,
    /// The postings.
    pub postings: Vec<Posting>,
    /// The statement lines that it accounts for.
    pub lines: Vec<String>,
    /// All versions, from the first to this one.
    pub history: Vec<String>,
}

/// A record that a proposal wants to add.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Change {
    /// The kind of record.
    pub kind: Kind,
    /// Its payload, in which `$0` may stand for the record of the first change.
    pub data: Value,
}

/// How far an operation has come.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Status {
    /// Nobody has decided yet.
    Pending,
    /// Turned down.
    Rejected,
    /// Approved, but its changes are missing.
    Approved,
    /// Approved, and its changes are in the book.
    Applied,
}

impl Status {
    /// The name shown to users.
    #[must_use]
    pub fn name(self) -> &'static str {
        match self {
            Self::Pending => "pending",
            Self::Rejected => "rejected",
            Self::Approved => "approved",
            Self::Applied => "applied",
        }
    }
}

/// A proposal, with what became of it. Records are given by their place in the log.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Operation {
    /// The record of the proposal.
    pub record: usize,
    /// The payload as stored.
    pub data: Value,
    /// The proposed changes.
    pub changes: Vec<Change>,
    /// The record of the decision.
    pub decision: Option<usize>,
    /// Whether that decision approves.
    pub approved: bool,
    /// The record that ends the changes.
    pub applied: Option<usize>,
}

impl Operation {
    /// How far it has come.
    #[must_use]
    pub fn status(&self) -> Status {
        match (self.decision, self.approved, self.applied) {
            (None, ..) => Status::Pending,
            (_, false, _) => Status::Rejected,
            (_, true, None) => Status::Approved,
            (_, true, Some(_)) => Status::Applied,
        }
    }

    /// Reports whether any of its changes needs a person's approval.
    #[must_use]
    pub fn is_sensitive(&self) -> bool {
        self.changes.iter().any(|change| is_sensitive(change.kind))
    }
}

/// Everything that follows from the records of a book.
#[derive(Clone, Debug, Default)]
pub struct State {
    /// All records, in the order of the log.
    pub records: Vec<Record>,
    /// The places of the intact records in the log.
    pub by_id: OrderedMap<usize>,
    /// The accounts by name.
    pub accounts: OrderedMap<Account>,
    /// The payloads of the documents, by record.
    pub evidence: OrderedMap<Value>,
    /// The first record of each document, by digest.
    pub evidence_by_sha: OrderedMap<String>,
    /// The current statement lines.
    pub lines: OrderedMap<Line>,
    /// The current statement line of each fingerprint.
    pub line_fingerprints: OrderedMap<String>,
    /// The entry that accounts for a statement line.
    pub line_matches: OrderedMap<String>,
    /// The current version of every entry.
    pub entries: OrderedMap<Entry>,
    /// The corrections that replaced a record.
    pub superseded: OrderedMap<String>,
    /// The corrections that voided a record.
    pub voided: OrderedMap<String>,
    /// The payloads of the exchange rates, with their records.
    pub prices: Vec<(String, Value)>,
    /// The payloads of the reconciliations, with their records.
    pub reconciliations: Vec<(String, Value)>,
    /// The notes on each record.
    pub notes: OrderedMap<Vec<String>>,
    /// All proposals.
    pub operations: OrderedMap<Operation>,
    /// The records that each operation has added.
    pub produced: OrderedMap<Vec<String>>,
    /// The account that a current opening or closing is about.
    pub account_records: OrderedMap<String>,
    /// All broken rules.
    pub issues: Vec<Issue>,
}

type Result<T> = std::result::Result<T, Message>;

fn fail<T>(message: impl Into<String>) -> Result<T> {
    Err(Message::new(message))
}

fn calculation(error: ArithmeticError) -> Message {
    engine::Error::from(error).message()
}

/// Checks a payload, and names its kind when it is wrong.
pub(crate) fn parse(kind: Kind, data: &Value) -> Result<Value> {
    check_data(kind, data)
        .map_err(|message| Message::new(format!("invalid {} data: ", kind.name())).then(message))
}

// The payloads below are checked, so that every required field is there and has the right type.

fn text(data: &Value, field: &str) -> String {
    optional_text(data, field).unwrap_or_default()
}

fn optional_text(data: &Value, field: &str) -> Option<String> {
    data.get(field)?.as_text().map(str::to_owned)
}

fn texts(data: &Value, field: &str) -> Vec<String> {
    items(data, field)
        .iter()
        .filter_map(|item| item.as_text().map(str::to_owned))
        .collect()
}

fn items<'a>(data: &'a Value, field: &str) -> &'a [Value] {
    match data.get(field) {
        Some(Value::Array(items)) => items,
        _ => &[],
    }
}

fn amount(data: &Value) -> Result<Amount> {
    let quantity = text(data, "amount");
    Ok(Amount {
        quantity: decimal(&quantity)?,
        commodity: text(data, "commodity"),
    })
}

fn decimal(text: &str) -> Result<Decimal> {
    Decimal::parse(text).map_err(|error| match error {
        ParseError::NotANumber => Message::new("not a decimal number: ").quoted(text),
        ParseError::NotFinite => Message::new("amount must be finite: ").quoted(text),
    })
}

impl Line {
    fn new(data: Value) -> Result<Self> {
        Ok(Self {
            account: text(&data, "account"),
            date: text(&data, "date"),
            amount: amount(&data)?,
            fingerprint: text(&data, "fingerprint"),
            data,
        })
    }
}

impl Entry {
    fn new(id: &str, data: Value) -> Result<Self> {
        let postings = items(&data, "postings").iter().map(|posting| {
            Ok(Posting {
                account: text(posting, "account"),
                amount: amount(posting)?,
            })
        });
        Ok(Self {
            id: id.to_owned(),
            origin: id.to_owned(),
            date: text(&data, "date"),
            postings: postings.collect::<Result<_>>()?,
            lines: texts(&data, "lines"),
            history: vec![id.to_owned()],
            data,
        })
    }

    fn posts_to(&self, account: &str) -> bool {
        self.postings
            .iter()
            .any(|posting| posting.account == account)
    }
}

/// The changes in the payload of a proposal.
pub(crate) fn changes(data: &Value) -> Vec<Change> {
    items(data, "changes")
        .iter()
        .filter_map(|change| {
            Some(Change {
                kind: Kind::from_name(change.get("kind")?.as_text()?).ok()?,
                data: change.get("data")?.clone(),
            })
        })
        .collect()
}

/// Shows a list as Python does: `['a', 'b']`.
fn list(items: &[String]) -> Message {
    let mut message = Message::new("[");
    for (index, item) in items.iter().enumerate() {
        message = message
            .text(if index == 0 { "" } else { ", " })
            .quoted(item);
    }
    message.text("]")
}

/// Adds one record after another.
impl State {
    /// Adds the next record of the log, and returns the issues that it raised.
    pub fn apply(&mut self, record: Record) -> &[Issue] {
        let before = self.issues.len();
        let broken = integrity_problem(&record, self.records.last());
        let id = record.id.clone();
        self.records.push(record);
        let outcome = match broken {
            Some(problem) => Err((Message::new(problem), true)),
            None => self.apply_intact(&id).map_err(|message| (message, false)),
        };
        if let Err((message, integrity)) = outcome {
            self.issues.push(Issue {
                record: id,
                message,
                integrity,
            });
        }
        &self.issues[before..]
    }

    fn apply_intact(&mut self, id: &str) -> Result<()> {
        let place = self.records.len() - 1;
        self.by_id.insert(id, place);
        let record = &self.records[place];
        let kind = record.kind;
        let data = parse(kind, &record.data)?;
        self.check_provenance(record)?;
        if let Some(operation) = record.operation.clone() {
            self.produced.entry(&operation).push(id.to_owned());
        }
        match kind {
            Kind::AccountOpen => self.open_account(id, &data),
            Kind::AccountClose => self.close_account(id, &data),
            Kind::Evidence => {
                let digest = text(&data, "sha256");
                if !self.evidence_by_sha.contains(&digest) {
                    self.evidence_by_sha.insert(&digest, id.to_owned());
                }
                self.evidence.insert(id, data);
                Ok(())
            }
            Kind::Line => self.add_line(id, data),
            Kind::Entry => self.add_entry(id, data),
            Kind::Correction => self.correct(id, &data),
            Kind::Price => self.add_price(id, data),
            Kind::Reconciliation => self.reconcile(id, data),
            Kind::Note => self.add_note(id, &data),
            Kind::Operation => self.add_operation(id, place, data),
            Kind::Decision => self.decide(place, &data),
            Kind::Applied => self.finish(place, &data),
        }
    }

    /// Everything in the ledger must come from an operation that was approved.
    fn check_provenance(&self, record: &Record) -> Result<()> {
        if matches!(
            record.kind,
            Kind::Operation | Kind::Decision | Kind::Applied
        ) {
            return Ok(());
        }
        let Some(id) = &record.operation else {
            return fail("record has no originating operation");
        };
        match self.operations.get(id).map(Operation::status) {
            None => fail(format!("unknown operation {id}")),
            Some(Status::Pending | Status::Rejected) => {
                fail(format!("operation {id} was not approved"))
            }
            Some(Status::Applied) => fail(format!("operation {id} was already applied")),
            Some(Status::Approved) => Ok(()),
        }
    }

    fn open_account(&mut self, id: &str, data: &Value) -> Result<()> {
        let name = text(data, "account");
        if self.accounts.contains(&name) {
            return fail(format!("account already opened: {name}"));
        }
        let account = Account {
            name: name.clone(),
            opened: text(data, "date"),
            open_record: id.to_owned(),
            commodities: texts(data, "commodities"),
            description: optional_text(data, "description"),
            closed: None,
            close_record: None,
        };
        self.accounts.insert(&name, account);
        self.account_records.insert(id, name);
        Ok(())
    }

    fn close_account(&mut self, id: &str, data: &Value) -> Result<()> {
        let (name, day) = (text(data, "account"), text(data, "date"));
        let account = self.account(&name)?;
        if account.closed.is_some() {
            return fail(format!("account already closed: {name}"));
        }
        self.check_close(account, &day)?;
        self.set_close(&name, Some((day, id)));
        self.account_records.insert(id, name);
        Ok(())
    }

    fn set_close(&mut self, name: &str, close: Option<(String, &str)>) {
        if let Some(account) = self.accounts.get_mut(name) {
            let (date, record) = close.unzip();
            account.closed = date;
            account.close_record = record.map(str::to_owned);
        }
    }

    fn check_close(&self, account: &Account, date: &str) -> Result<()> {
        let name = &account.name;
        if *date < *account.opened {
            let opened = &account.opened;
            return fail(format!(
                "cannot close {name} before it was opened ({opened})"
            ));
        }
        let later = self.entries_of(name, |entry| *entry.date > *date);
        if later.is_empty() {
            return Ok(());
        }
        fail(format!("{name} has entries after {date}: {later}"))
    }

    /// Lists the entries that post to an account and meet a condition.
    fn entries_of(&self, account: &str, condition: impl Fn(&Entry) -> bool) -> String {
        let entries = self.entries.values();
        let mut found: Vec<&str> = entries
            .filter(|entry| entry.posts_to(account) && condition(entry))
            .map(|entry| entry.id.as_str())
            .collect();
        found.sort_unstable();
        found.join(", ")
    }

    fn add_line(&mut self, id: &str, data: Value) -> Result<()> {
        let line = Line::new(data)?;
        self.check_line(&line)?;
        self.check_fingerprint(&line.fingerprint)?;
        self.line_fingerprints
            .insert(&line.fingerprint, id.to_owned());
        self.lines.insert(id, line);
        Ok(())
    }

    fn check_line(&self, line: &Line) -> Result<()> {
        self.require_evidence(&text(&line.data, "evidence"))?;
        self.account(&line.account).map(drop)
    }

    fn check_fingerprint(&self, fingerprint: &str) -> Result<()> {
        match self.line_fingerprints.get(fingerprint) {
            Some(same) => fail(format!("duplicate statement line (same as {same})")),
            None => Ok(()),
        }
    }

    fn add_entry(&mut self, id: &str, data: Value) -> Result<()> {
        let entry = Entry::new(id, data)?;
        self.check_entry(&entry, &[])?;
        self.keep_entry(entry);
        Ok(())
    }

    fn keep_entry(&mut self, entry: Entry) {
        for line in &entry.lines {
            self.line_matches.insert(line, entry.id.clone());
        }
        let id = entry.id.clone();
        self.entries.insert(&id, entry);
    }

    fn drop_entry(&mut self, id: &str) {
        for line in self.entries.remove(id).into_iter().flat_map(|e| e.lines) {
            if self
                .line_matches
                .get(&line)
                .is_some_and(|owner| owner == id)
            {
                self.line_matches.remove(&line);
            }
        }
    }

    /// Checks an entry against the book. `released` are the lines of the version that it replaces.
    fn check_entry(&self, entry: &Entry, released: &[String]) -> Result<()> {
        let date = &entry.date;
        for posting in &entry.postings {
            let (name, commodity) = (&posting.account, &posting.amount.commodity);
            let account = self.account(name)?;
            if *date < account.opened {
                let opened = &account.opened;
                return fail(format!("{name} is not open on {date} (opened {opened})"));
            }
            if let Some(closed) = account.closed.as_ref().filter(|closed| date > closed) {
                return fail(format!("{name} was closed on {closed}"));
            }
            if !account.commodities.is_empty() && !account.commodities.contains(commodity) {
                return fail(format!("{name} does not accept {commodity}"));
            }
        }
        for evidence in texts(&entry.data, "evidence") {
            self.require_evidence(&evidence)?;
        }
        self.check_cited_lines(entry, released)?;
        let amounts = entry.postings.iter();
        let amounts: Vec<_> = amounts.map(|p| Some(p.amount.clone())).collect();
        // Any multiplier below one asks for an exact balance.
        let half = Decimal::parse("0.5").map_err(|_| Message::default())?;
        engine::balance(&amounts, &half).map_err(engine::Error::message)?;
        Ok(())
    }

    /// An entry must post what its statement lines say to the account of the statement.
    fn check_cited_lines(&self, entry: &Entry, released: &[String]) -> Result<()> {
        let distinct: HashSet<&String> = entry.lines.iter().collect();
        if distinct.len() != entry.lines.len() {
            return fail("an entry cites the same statement line more than once");
        }
        let mut cited: Vec<(&str, &str, Decimal)> = Vec::new();
        for id in &entry.lines {
            let Some(line) = self.lines.get(id) else {
                return fail(format!("unknown statement line {id}"));
            };
            let owner = self.line_matches.get(id);
            if let Some(owner) = owner.filter(|_| !released.contains(id)) {
                return fail(format!("statement line {id} is already matched by {owner}"));
            }
            let (account, amount) = (&line.account, &line.amount);
            let known = cited.iter().position(|(name, commodity, _)| {
                (*name, *commodity) == (account.as_str(), amount.commodity.as_str())
            });
            let place = known.unwrap_or_else(|| {
                cited.push((account, &amount.commodity, Decimal::zero()));
                cited.len() - 1
            });
            let total = &mut cited[place].2;
            *total = total.add(&amount.quantity).map_err(calculation)?;
        }
        for (account, commodity, total) in cited {
            let mut posted = Decimal::zero();
            for posting in &entry.postings {
                if posting.account == account && posting.amount.commodity == commodity {
                    posted = posted.add(&posting.amount.quantity).map_err(calculation)?;
                }
            }
            if posted != total {
                return fail(format!(
                    "entry posts {posted} {commodity} to {account} but its statement lines total {total}"
                ));
            }
        }
        Ok(())
    }

    fn correct(&mut self, id: &str, data: &Value) -> Result<()> {
        let target = text(data, "target");
        let replacement = data.get("replacement");
        if self.entries.contains(&target) {
            self.correct_entry(id, &target, replacement)?;
        } else if self.lines.contains(&target) {
            self.correct_line(id, &target, replacement)?;
        } else if self.account_records.contains(&target) {
            self.correct_account(id, &target, replacement)?;
        } else {
            return fail(self.not_current(&target));
        }
        let kept = if replacement.is_some() {
            &mut self.superseded
        } else {
            &mut self.voided
        };
        kept.insert(&target, id.to_owned());
        Ok(())
    }

    fn is_current(&self, id: &str) -> bool {
        self.entries.contains(id) || self.lines.contains(id) || self.account_records.contains(id)
    }

    fn not_current(&self, id: &str) -> String {
        if let Some(by) = self.superseded.get(id) {
            return format!("stale correction: {id} was already superseded by {by}");
        }
        if let Some(by) = self.voided.get(id) {
            return format!("cannot correct {id}: voided by {by}");
        }
        format!("no current entry, statement line, or account record {id}")
    }

    fn correct_entry(&mut self, id: &str, target: &str, replacement: Option<&Value>) -> Result<()> {
        let mut corrected = None;
        if let (Some(data), Some(current)) = (replacement, self.entries.get(target)) {
            let mut entry = Entry::new(id, parse(Kind::Entry, data)?)?;
            self.check_entry(&entry, &current.lines)?;
            entry.origin.clone_from(&current.origin);
            entry.history.splice(..0, current.history.iter().cloned());
            corrected = Some(entry);
        }
        self.drop_entry(target);
        if let Some(entry) = corrected {
            self.keep_entry(entry);
        }
        Ok(())
    }

    fn correct_line(&mut self, id: &str, target: &str, replacement: Option<&Value>) -> Result<()> {
        if let Some(owner) = self.line_matches.get(target) {
            return fail(format!(
                "statement line {target} is matched by {owner}; correct or void that entry first"
            ));
        }
        let current = self.lines.get(target);
        let fingerprint = current.map_or_else(String::new, |line| line.fingerprint.clone());
        let mut corrected = None;
        if let Some(data) = replacement {
            let line = Line::new(parse(Kind::Line, data)?)?;
            self.check_line(&line)?;
            if line.fingerprint != fingerprint {
                self.check_fingerprint(&line.fingerprint)?;
            }
            corrected = Some(line);
        }
        self.lines.remove(target);
        self.line_fingerprints.remove(&fingerprint);
        if let Some(line) = corrected {
            self.line_fingerprints
                .insert(&line.fingerprint, id.to_owned());
            self.lines.insert(id, line);
        }
        Ok(())
    }

    fn correct_account(
        &mut self,
        id: &str,
        target: &str,
        replacement: Option<&Value>,
    ) -> Result<()> {
        let name = self.account_records.get(target).cloned();
        let name = name.unwrap_or_default();
        let account = self.account(&name)?;
        if account.open_record == target {
            self.correct_open(id, &name, replacement)?;
        } else if account.close_record.as_deref() == Some(target) {
            self.correct_close(id, &name, replacement)?;
        } else {
            return fail(format!(
                "{target} is not the current open or close record of {name}"
            ));
        }
        self.account_records.remove(target);
        if replacement.is_some() {
            self.account_records.insert(id, name);
        }
        Ok(())
    }

    fn correct_open(&mut self, id: &str, name: &str, replacement: Option<&Value>) -> Result<()> {
        let Some(replacement) = replacement else {
            let used = self.entries.values().any(|entry| entry.posts_to(name))
                || self.lines.values().any(|line| line.account == name);
            if used {
                return fail(format!(
                    "cannot void the opening of {name}: entries or statement lines use it"
                ));
            }
            self.accounts.remove(name);
            return Ok(());
        };
        let data = parse(Kind::AccountOpen, replacement)?;
        same_account(&data, name)?;
        let (day, commodities) = (text(&data, "date"), texts(&data, "commodities"));
        let stranded = self.entries_of(name, |entry| entry.date < day);
        if !stranded.is_empty() {
            return fail(format!("{name} has entries before {day}: {stranded}"));
        }
        let closed = self.account(name)?.closed.as_ref();
        if let Some(closed) = closed.filter(|closed| **closed < day) {
            return fail(format!("{name} was closed on {closed}, before {day}"));
        }
        if !commodities.is_empty() {
            for entry in self.entries.values() {
                for posting in entry.postings.iter().filter(|p| p.account == name) {
                    let commodity = &posting.amount.commodity;
                    if !commodities.contains(commodity) {
                        return fail(format!("{} posts {commodity} to {name}", entry.id));
                    }
                }
            }
        }
        if let Some(account) = self.accounts.get_mut(name) {
            account.opened = day;
            account.commodities = commodities;
            account.description = optional_text(&data, "description");
            id.clone_into(&mut account.open_record);
        }
        Ok(())
    }

    fn correct_close(&mut self, id: &str, name: &str, replacement: Option<&Value>) -> Result<()> {
        let Some(replacement) = replacement else {
            self.set_close(name, None);
            return Ok(());
        };
        let data = parse(Kind::AccountClose, replacement)?;
        same_account(&data, name)?;
        let day = text(&data, "date");
        self.check_close(self.account(name)?, &day)?;
        self.set_close(name, Some((day, id)));
        Ok(())
    }

    fn add_price(&mut self, id: &str, data: Value) -> Result<()> {
        if decimal(&text(&data, "rate"))? <= Decimal::zero() {
            return fail("price rate must be positive");
        }
        if text(&data, "base") == text(&data, "quote") {
            return fail("price base and quote must differ");
        }
        self.prices.push((id.to_owned(), data));
        Ok(())
    }

    fn reconcile(&mut self, id: &str, data: Value) -> Result<()> {
        let account = text(&data, "account");
        let below = format!("{account}:");
        let mut names = self.accounts.keys();
        if !names.any(|name| name == account || name.starts_with(&below)) {
            return fail(format!("no account {account} or sub-account is open"));
        }
        for evidence in texts(&data, "evidence") {
            self.require_evidence(&evidence)?;
        }
        self.reconciliations.push((id.to_owned(), data));
        Ok(())
    }

    fn add_note(&mut self, id: &str, data: &Value) -> Result<()> {
        let subjects = texts(data, "subjects");
        if let Some(subject) = subjects
            .iter()
            .find(|subject| !self.by_id.contains(subject))
        {
            return fail(format!("note subject not found: {subject}"));
        }
        for subject in subjects {
            self.notes.entry(&subject).push(id.to_owned());
        }
        Ok(())
    }

    fn add_operation(&mut self, id: &str, record: usize, data: Value) -> Result<()> {
        for evidence in texts(&data, "evidence") {
            self.require_evidence(&evidence)?;
        }
        let operation = Operation {
            record,
            changes: changes(&data),
            data,
            decision: None,
            approved: false,
            applied: None,
        };
        self.operations.insert(id, operation);
        Ok(())
    }

    fn operation(&mut self, id: &str) -> Result<&mut Operation> {
        self.operations
            .get_mut(id)
            .ok_or_else(|| Message::new(format!("unknown operation {id}")))
    }

    fn decide(&mut self, place: usize, data: &Value) -> Result<()> {
        let id = text(data, "operation");
        let decided = self.operation(&id)?.decision;
        if let Some(earlier) = decided {
            let by = &self.records[earlier].id;
            return fail(format!("operation {id} was already decided by {by}"));
        }
        let approved = text(data, "verdict") == "approve";
        let actor = self.records[place].actor.clone();
        let operation = self.operation(&id)?;
        if actor == POLICY_ACTOR {
            if !approved || operation.is_sensitive() {
                return fail("policy may only auto-approve operations without sensitive changes");
            }
        } else if !actor.starts_with(HUMAN_PREFIX) {
            return fail(format!("only a human may decide an operation, not {actor}"));
        }
        operation.decision = Some(place);
        operation.approved = approved;
        Ok(())
    }

    /// Checks that an operation added exactly what was proposed.
    fn finish(&mut self, place: usize, data: &Value) -> Result<()> {
        let id = text(data, "operation");
        let operation = self.operation(&id)?;
        let status = operation.status();
        if status != Status::Approved {
            let status = status.name();
            return fail(format!("operation {id} is {status}, not approved"));
        }
        let changes = &self
            .operations
            .get(&id)
            .ok_or_else(Message::default)?
            .changes;
        let produced = self.produced.get(&id).map_or(&[][..], Vec::as_slice);
        let results = texts(data, "results");
        if produced != results {
            return Err(Message::new("applied results ")
                .then(list(&results))
                .text(" do not match produced records ")
                .then(list(produced)));
        }
        if produced.len() != changes.len() {
            return fail(format!(
                "operation proposed {} changes but produced {}",
                changes.len(),
                produced.len()
            ));
        }
        for (index, (change, result)) in changes.iter().zip(produced).enumerate() {
            let expected = resolve_references(&change.data, &produced[..index])?;
            let record = self.record(result).ok_or_else(Message::default)?;
            if change.kind != record.kind || expected != record.data {
                return fail(format!(
                    "record {result} does not match proposed change {index}"
                ));
            }
        }
        self.operation(&id)?.applied = Some(place);
        Ok(())
    }

    fn account(&self, name: &str) -> Result<&Account> {
        self.accounts
            .get(name)
            .ok_or_else(|| Message::new(format!("account not opened: {name}")))
    }

    fn require_evidence(&self, id: &str) -> Result<()> {
        if self.evidence.contains(id) {
            return Ok(());
        }
        fail(format!("unknown evidence {id}"))
    }
}

fn same_account(data: &Value, name: &str) -> Result<()> {
    if text(data, "account") == name {
        return Ok(());
    }
    fail(format!(
        "an account correction must keep the same account ({name})"
    ))
}

/// Answers questions about the book.
impl State {
    /// An intact record.
    #[must_use]
    pub fn record(&self, id: &str) -> Option<&Record> {
        self.by_id.get(id).map(|place| &self.records[*place])
    }

    /// Follows corrections from any version to the current one; `None` when it was voided.
    #[must_use]
    pub fn current_version<'a>(&'a self, id: &'a str) -> Option<&'a str> {
        let mut seen = HashSet::new();
        let mut current = id;
        while let Some(next) = self.superseded.get(current) {
            if !seen.insert(current) {
                break;
            }
            current = next;
        }
        self.is_current(current).then_some(current)
    }

    /// The statement lines that no entry accounts for, by day.
    #[must_use]
    pub fn unmatched_lines(&self) -> Vec<&str> {
        let mut unmatched: Vec<(&str, &str)> = self
            .lines
            .iter()
            .filter(|(id, _)| !self.line_matches.contains(id))
            .map(|(id, line)| (line.date.as_str(), id))
            .collect();
        unmatched.sort_unstable();
        unmatched.into_iter().map(|(_, id)| id).collect()
    }

    /// The records that changed the book after an operation was proposed, going by its sequence number.
    pub fn changed_since(&self, operation: &Operation) -> impl Iterator<Item = &str> {
        let workflow = |kind| matches!(kind, Kind::Operation | Kind::Decision | Kind::Applied);
        let next = usize::try_from(self.records[operation.record].seq).unwrap_or(0);
        (self.records.get(next..).unwrap_or_default().iter())
            .filter(move |record| !workflow(record.kind))
            .map(|record| record.id.as_str())
    }

    /// Why an operation can no longer be applied: the targets of its corrections that are gone.
    ///
    /// An empty list does not promise that it can be applied; approval checks every change.
    #[must_use]
    pub fn obsolete_reasons(&self, operation: &Operation) -> Vec<String> {
        operation
            .changes
            .iter()
            .filter(|change| change.kind == Kind::Correction)
            .filter_map(|change| change.data.get("target")?.as_text())
            .filter(|target| !is_reference(target) && !self.is_current(target))
            .map(|target| self.not_current(target))
            .collect()
    }

    /// The pending operations that propose an entry for each statement line.
    #[must_use]
    pub fn pending_line_proposals(&self) -> OrderedMap<Vec<String>> {
        let mut claims = OrderedMap::<Vec<String>>::default();
        for (id, operation) in self.operations.iter() {
            if operation.status() != Status::Pending {
                continue;
            }
            for change in &operation.changes {
                let entry = match change.kind {
                    Kind::Entry => Some(&change.data),
                    Kind::Correction => change.data.get("replacement"),
                    _ => None,
                };
                for line in entry.map_or_else(Vec::new, |entry| texts(entry, "lines")) {
                    let claimed = claims.entry(&line);
                    if !claimed.iter().any(|known| known == id) {
                        claimed.push(id.to_owned());
                    }
                }
            }
        }
        claims
    }

    /// The balances of all accounts from the current entries between two days, each inclusive.
    ///
    /// # Errors
    ///
    /// When a balance is too large to calculate with.
    pub fn ledger(
        &self,
        start: Option<&str>,
        end: Option<&str>,
    ) -> std::result::Result<Ledger, engine::Error> {
        let mut names: Vec<&str> = self.accounts.keys().collect();
        names.sort_unstable();
        let mut ledger = Ledger::default();
        for name in names {
            ledger.declare(name)?;
        }
        for entry in self.sorted_entries() {
            let date = entry.date.as_str();
            if start.is_none_or(|start| start <= date) && end.is_none_or(|end| date <= end) {
                for posting in &entry.postings {
                    ledger.post(&posting.account, &posting.amount)?;
                }
            }
        }
        Ok(ledger)
    }

    /// The current entries by day, and in the order of the log within a day.
    #[must_use]
    pub fn sorted_entries(&self) -> Vec<&Entry> {
        let places: BTreeMap<&str, usize> = (self.records.iter().enumerate())
            .map(|(place, record)| (record.id.as_str(), place))
            .collect();
        let mut entries: Vec<&Entry> = self.entries.values().collect();
        entries.sort_by_key(|entry| (&entry.date, places.get(entry.origin.as_str())));
        entries
    }
}
