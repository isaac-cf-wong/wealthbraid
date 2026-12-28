//! The only way into a book: proposals, and the decisions on them.
//!
//! A proposal is tried on the book before it is stored, so that whoever proposes learns at once when
//! it cannot apply. Its changes are written only once a person approves it, or the book's settings let
//! it through. An approval is tried again on the book as it is then. The caller holds the write lock
//! throughout.

use std::collections::HashSet;

use crate::canonical::Value;
use crate::message::Message;
use crate::record::{Kind, Record};
use crate::references::{has_references, resolve_references};
use crate::schema::{check_change, check_data};
use crate::state::{
    Change, HUMAN_PREFIX, Operation, POLICY_ACTOR, State, Status, changes, is_sensitive, parse,
};
use crate::store::{self, Pending, Store};

/// Stands in for the person who may approve later while a proposal is tried.
const DRY_RUN_APPROVER: &str = "human:dry-run";

/// Why a proposal or a decision was refused.
#[derive(Debug)]
pub enum Error {
    /// The actor may not do this.
    Policy(Message),
    /// It is malformed, or cannot be applied to the book.
    Invalid(Message),
    /// There is no such operation.
    NotFound(Message),
    /// The operation is already decided.
    Conflict(Message),
    /// The book is damaged.
    Integrity(Message),
    /// Reading or writing failed.
    Store(store::Error),
}

impl std::fmt::Display for Error {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Policy(message)
            | Self::Invalid(message)
            | Self::NotFound(message)
            | Self::Conflict(message)
            | Self::Integrity(message) => message.fmt(formatter),
            Self::Store(error) => error.fmt(formatter),
        }
    }
}

impl std::error::Error for Error {}

impl From<store::Error> for Error {
    fn from(error: store::Error) -> Self {
        Self::Store(error)
    }
}

type Result<T> = std::result::Result<T, Error>;

/// Checks that an actor is `human:<name>` or `agent:<name>`.
///
/// # Errors
///
/// When it is anything else, such as a `system:` identity, which nobody may claim.
pub fn check_actor(actor: &str) -> Result<()> {
    let name = actor
        .strip_prefix(HUMAN_PREFIX)
        .or_else(|| actor.strip_prefix("agent:"))
        .unwrap_or_default();
    let allowed = |byte: u8| byte.is_ascii_alphanumeric() || b"._-".contains(&byte);
    if !name.is_empty() && name.bytes().all(allowed) {
        return Ok(());
    }
    Err(Error::Policy(
        Message::new("invalid actor ")
            .quoted(actor)
            .text("; use human:<name> or agent:<name>"),
    ))
}

fn check_decider(actor: &str) -> Result<()> {
    check_actor(actor)?;
    if actor.starts_with(HUMAN_PREFIX) {
        return Ok(());
    }
    let message = format!("{actor} cannot decide operations; only a human can");
    Err(Error::Policy(Message::new(message)))
}

/// Checks the payload of a proposal and of every change in it, and returns it as it is stored.
///
/// A change that refers to another one, whose identifier is not known yet, is checked when the
/// proposal is tried.
///
/// # Errors
///
/// When a field is wrong.
pub fn check_proposal(payload: &Value) -> Result<Value> {
    let Value::Object(members) = payload else {
        return Err(Error::Invalid(Message::new("a proposal is an object")));
    };
    let mut members = members.clone();
    for (name, value) in &mut members {
        if let ("changes", Value::Array(changes)) = (name.as_str(), value) {
            for (index, change) in changes.iter_mut().enumerate() {
                *change = check_proposed(index, change)?;
            }
        }
    }
    check_data(Kind::Operation, &Value::Object(members))
        .map_err(|message| Error::Invalid(Message::new("invalid operation: ").then(message)))
}

fn check_proposed(index: usize, change: &Value) -> Result<Value> {
    let change = check_change(change).map_err(|message| {
        Error::Invalid(Message::new(format!("change {index}: ")).then(message))
    })?;
    let Value::Object(mut members) = change else {
        return Ok(change);
    };
    let kind = members.iter().find(|(name, _)| name == "kind");
    let kind = kind.and_then(|(_, kind)| Kind::from_name(kind.as_text()?).ok());
    for (name, value) in &mut members {
        if let ("data", Some(kind)) = (name.as_str(), kind)
            && !has_references(value)
        {
            *value = parse(kind, value).map_err(Error::Invalid)?;
        }
    }
    Ok(Value::Object(members))
}

/// Reads a book that is about to be written to.
fn writable_state(store: &Store) -> Result<State> {
    let mut state = State::default();
    for record in store.records()? {
        state.apply(record?);
    }
    let mut damaged = state.issues.iter().filter(|issue| issue.integrity);
    let Some(first) = damaged.next() else {
        return Ok(state);
    };
    let count = damaged.count() + 1;
    let message = format!(
        "refusing to write: {count} record(s) fail integrity checks (first: {}: ",
        first.record
    );
    Err(Error::Integrity(
        Message::new(message)
            .then(first.message.clone())
            .text("); run `wealthbraid verify`"),
    ))
}

/// Stages a decision and, for an approval, the changes and the record that ends them.
struct Decision<'a> {
    operation: &'a str,
    /// Who proposed it; the changes are recorded under this name.
    proposer: &'a str,
    changes: &'a [Change],
    actor: &'a str,
    approve: bool,
    note: Option<&'a str>,
}

impl Decision<'_> {
    fn stage(&self, staged: &mut Pending) -> Result<Vec<Record>> {
        let text = |text: &str| Value::String(text.to_owned());
        let (actor, id) = (self.actor.to_owned(), self.operation.to_owned());
        let verdict = if self.approve { "approve" } else { "reject" };
        let mut members = vec![
            ("operation".to_owned(), text(self.operation)),
            ("verdict".to_owned(), text(verdict)),
        ];
        members.extend(self.note.map(|note| ("note".to_owned(), text(note))));
        let decision = Value::object(members);
        let mut records = vec![staged.add(Kind::Decision, actor.clone(), None, decision)?];
        if !self.approve {
            return Ok(records);
        }
        let mut produced = Vec::new();
        for change in self.changes {
            let data = resolve_references(&change.data, &produced).map_err(Error::Invalid)?;
            let proposer = self.proposer.to_owned();
            let record = staged.add(change.kind, proposer, Some(id.clone()), data)?;
            produced.push(record.id.clone());
            records.push(record);
        }
        let results = produced.into_iter().map(Value::String).collect();
        let applied = Value::object(vec![
            ("operation".to_owned(), text(self.operation)),
            ("results".to_owned(), Value::Array(results)),
        ]);
        records.push(staged.add(Kind::Applied, actor, None, applied)?);
        Ok(records)
    }
}

/// Tries records on the book.
fn check(state: &mut State, records: Vec<Record>, message: &str) -> Result<()> {
    let mut problems = Vec::new();
    for record in records {
        problems.extend(
            state
                .apply(record)
                .iter()
                .map(|issue| issue.message.clone()),
        );
    }
    let mut problems = problems.into_iter();
    let Some(first) = problems.next() else {
        return Ok(());
    };
    let first = Message::new(message).text(": ").then(first);
    Err(Error::Invalid(
        problems.fold(first, |all, problem| all.text("; ").then(problem)),
    ))
}

/// Something that an actor wants to add to a book.
#[derive(Clone, Copy, Debug)]
pub struct Proposal<'a> {
    /// Who proposes it.
    pub actor: &'a str,
    /// The payload of the operation, as [`check_proposal`] returned it.
    pub payload: &'a Value,
    /// Whether to approve it at once; only a person may.
    pub approve: bool,
    /// A note on that approval.
    pub note: Option<&'a str>,
}

impl Proposal<'_> {
    /// Checks that the actor may make this proposal.
    ///
    /// # Errors
    ///
    /// When the name is malformed, or an agent asks to approve.
    pub fn check_actor(&self) -> Result<()> {
        check_actor(self.actor)?;
        if self.approve && !self.actor.starts_with(HUMAN_PREFIX) {
            let message = format!("{} cannot approve operations; only a human can", self.actor);
            return Err(Error::Policy(Message::new(message)));
        }
        Ok(())
    }
}

/// Stores a proposal, applies it when that is allowed, and returns its identifier.
///
/// `auto_apply` lets changes through that alter neither balances nor accounts.
///
/// # Errors
///
/// When the actor may not do this, or the changes cannot be applied. Nothing is written then.
pub fn propose(
    store: &Store,
    recorded_at: &str,
    auto_apply: bool,
    proposal: &Proposal<'_>,
) -> Result<String> {
    proposal.check_actor()?;
    let actor = proposal.actor;
    let mut state = writable_state(store)?;
    let mut payload = proposal.payload.clone();
    if let Value::Object(members) = &mut payload {
        members.retain(|(name, _)| name != "base");
        let head = state.records.last();
        members.extend(head.map(|head| ("base".to_owned(), Value::String(head.id.clone()))));
        payload = Value::object(std::mem::take(members));
    }
    let changes = changes(&payload);
    let decider = if proposal.approve {
        Some(actor)
    } else if auto_apply && !changes.iter().any(|change| is_sensitive(change.kind)) {
        Some(POLICY_ACTOR)
    } else {
        None
    };
    let begin = || -> Result<(Pending, Record)> {
        let mut staged = store.begin(recorded_at.to_owned())?;
        let record = staged.add(Kind::Operation, actor.to_owned(), None, payload.clone())?;
        Ok((staged, record))
    };
    let (mut staged, operation) = begin()?;
    let id = operation.id.clone();
    let decision = Decision {
        operation: &id,
        proposer: actor,
        changes: &changes,
        actor: decider.unwrap_or(DRY_RUN_APPROVER),
        approve: true,
        note: proposal.note,
    };
    let mut records = vec![operation];
    records.extend(decision.stage(&mut staged)?);
    check(&mut state, records, "proposal cannot be applied")?;
    if decider.is_none() {
        // The decision was only a trial.
        staged = begin()?.0;
    }
    staged.commit()?;
    Ok(id)
}

/// Finds an operation that is waiting for a decision.
fn pending<'a>(state: &'a State, id: &str) -> Result<&'a Operation> {
    let Some(operation) = state.operations.get(id) else {
        let message = format!("operation not found: {id}");
        return Err(Error::NotFound(Message::new(message)));
    };
    match operation.status() {
        Status::Pending => Ok(operation),
        status => {
            let message = format!("operation {id} is already {}", status.name());
            Err(Error::Conflict(Message::new(message)))
        }
    }
}

/// Approves or rejects a pending operation.
///
/// # Errors
///
/// When the actor is no person, the operation is not pending, or its changes no longer apply. Nothing
/// is written then.
pub fn decide(
    store: &Store,
    recorded_at: &str,
    operation: &str,
    actor: &str,
    verdict: &str,
    note: Option<&str>,
) -> Result<()> {
    check_decider(actor)?;
    let approve = match verdict {
        "approve" => true,
        "reject" => false,
        other => {
            let message = Message::new("verdict must be 'approve' or 'reject', not ");
            return Err(Error::Invalid(message.quoted(other)));
        }
    };
    let mut state = writable_state(store)?;
    let found = pending(&state, operation)?;
    let mut staged = store.begin(recorded_at.to_owned())?;
    let records = Decision {
        operation,
        proposer: &state.records[found.record].actor,
        changes: &found.changes,
        actor,
        approve,
        note,
    }
    .stage(&mut staged)?;
    let message = "cannot approve: the changes no longer apply";
    check(&mut state, records, message)?;
    Ok(staged.commit()?)
}

/// Approves several pending operations together, or none, and returns them in the order in which they
/// were proposed.
///
/// Each is tried on the book as the ones before it leave it, so that two proposals of the same change
/// cannot both pass.
///
/// # Errors
///
/// When the actor is no person, an operation is not pending, or its changes do not apply. Nothing is
/// written then.
pub fn approve_many(
    store: &Store,
    recorded_at: &str,
    operations: &[String],
    actor: &str,
    note: Option<&str>,
) -> Result<Vec<String>> {
    check_decider(actor)?;
    let mut state = writable_state(store)?;
    let mut seen = HashSet::new();
    let mut found = Vec::new();
    for id in operations.iter().filter(|id| seen.insert(*id)) {
        found.push((pending(&state, id)?.clone(), id));
    }
    if found.is_empty() {
        return Ok(Vec::new());
    }
    found.sort_by_key(|(operation, _)| operation.record);
    let mut staged = store.begin(recorded_at.to_owned())?;
    for (operation, id) in &found {
        let records = Decision {
            operation: id,
            proposer: &state.records[operation.record].actor,
            changes: &operation.changes,
            actor,
            approve: true,
            note,
        }
        .stage(&mut staged)?;
        let summary = operation.data.get("summary").and_then(Value::as_text);
        let summary = summary.unwrap_or_default();
        let message = format!("cannot approve {id} ({summary}); nothing was approved");
        check(&mut state, records, &message)?;
    }
    staged.commit()?;
    Ok(found.into_iter().map(|(_, id)| id.clone()).collect())
}

/// Rejects every pending operation that can no longer apply, with the reasons in the note, and returns
/// them in the order in which they were proposed.
///
/// # Errors
///
/// When the actor is no person, or writing fails.
pub fn reject_obsolete(
    store: &Store,
    recorded_at: &str,
    actor: &str,
    note: Option<&str>,
) -> Result<Vec<String>> {
    check_decider(actor)?;
    let mut state = writable_state(store)?;
    let mut obsolete: Vec<(usize, String, String)> = Vec::new();
    for (id, operation) in state.operations.iter() {
        if operation.status() != Status::Pending {
            continue;
        }
        let reasons = state.obsolete_reasons(operation);
        if !reasons.is_empty() {
            let reason = format!("obsolete: {}", reasons.join("; "));
            let note = match note {
                Some(note) if !note.is_empty() => format!("{note} ({reason})"),
                _ => reason,
            };
            obsolete.push((operation.record, id.to_owned(), note));
        }
    }
    if obsolete.is_empty() {
        return Ok(Vec::new());
    }
    obsolete.sort_unstable();
    let mut staged = store.begin(recorded_at.to_owned())?;
    let mut records = Vec::new();
    for (place, id, note) in &obsolete {
        let decision = Decision {
            operation: id,
            proposer: &state.records[*place].actor,
            changes: &[],
            actor,
            approve: false,
            note: Some(note),
        };
        records.extend(decision.stage(&mut staged)?);
    }
    check(&mut state, records, "cannot reject obsolete operations")?;
    staged.commit()?;
    Ok(obsolete.into_iter().map(|(_, id, _)| id).collect())
}
