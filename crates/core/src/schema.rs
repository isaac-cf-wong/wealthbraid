//! The payload of every kind of record: its fields, and what each may hold.
//!
//! Version 0.2.0 checked payloads with Pydantic, whose messages reach the user and whose conversions
//! decide which books load. Both are kept here: `"5"` is a valid integer, a day may be written as a
//! timestamp, and a wrong value is reported in Pydantic's words.

use std::fmt::Write as _;

use speedate::{Date, DateTime, DateTimeConfig, MicrosecondsPrecisionOverflowBehavior, TimeConfig};
use strum::EnumMessage as _;

use crate::canonical::Value;
use crate::decimal::{Decimal, ParseError};
use crate::engine::{self, check_account_name, check_commodity};
use crate::message::Message;
use crate::record::Kind;

/// Python refuses to read whole numbers with more digits than this from text.
const MAX_INTEGER_DIGITS: usize = 4300;

/// What a field may hold.
enum Type {
    Text,
    NotEmpty,
    /// Text that starts with a record identifier's prefix.
    Id(&'static str),
    Digest,
    Account,
    Commodity,
    /// A decimal number as text, so that it is never rounded.
    Quantity,
    Date,
    /// A whole number, not below the given one.
    Integer(u8),
    /// A number from 0 to 1.
    Share,
    Choice(&'static [&'static str]),
    /// A list with at least the given number of items.
    List(&'static Type, usize),
    /// An object whose values are texts.
    Texts,
    /// An object with any content.
    Anything,
    Model(&'static Model),
    Optional(&'static Type),
}

/// What a field holds when a payload leaves it out.
enum Default {
    Required,
    Null,
    Text(&'static str),
    EmptyList,
    EmptyObject,
}

impl Default {
    fn is(&self, value: &Value) -> bool {
        match (self, value) {
            (Self::Null, Value::Null) => true,
            (Self::Text(default), Value::String(text)) => default == text,
            (Self::EmptyList, Value::Array(items)) => items.is_empty(),
            (Self::EmptyObject, Value::Object(members)) => members.is_empty(),
            _ => false,
        }
    }
}

struct Model {
    /// The name that messages give it.
    name: &'static str,
    fields: &'static [(&'static str, Type, Default)],
}

macro_rules! model {
    ($constant:ident, $name:literal, $($field:literal: $type:expr => $default:expr),+ $(,)?) => {
        static $constant: Model = Model { name: $name, fields: &[$(($field, $type, $default)),+] };
    };
}

const TEXTS: Type = Type::List(&Type::Text, 0);
const OPTIONAL_TEXT: Type = Type::Optional(&Type::Text);

model!(ACCOUNT_OPEN, "AccountOpenData",
    "account": Type::Account => Default::Required,
    "date": Type::Date => Default::Required,
    "commodities": Type::List(&Type::Commodity, 0) => Default::EmptyList,
    "description": OPTIONAL_TEXT => Default::Null,
);
model!(ACCOUNT_CLOSE, "AccountCloseData",
    "account": Type::Account => Default::Required,
    "date": Type::Date => Default::Required,
);
model!(EVIDENCE, "EvidenceData",
    "sha256": Type::Digest => Default::Required,
    "filename": Type::Text => Default::Required,
    "media_type": Type::Text => Default::Text("application/octet-stream"),
    "size": Type::Integer(0) => Default::Required,
    "source": OPTIONAL_TEXT => Default::Null,
    "description": OPTIONAL_TEXT => Default::Null,
);
model!(LINE, "LineData",
    "evidence": Type::Id("evd_") => Default::Required,
    "account": Type::Account => Default::Required,
    "date": Type::Date => Default::Required,
    "amount": Type::Quantity => Default::Required,
    "commodity": Type::Commodity => Default::Required,
    "description": Type::Text => Default::Text(""),
    "payee": OPTIONAL_TEXT => Default::Null,
    "external_id": OPTIONAL_TEXT => Default::Null,
    "fingerprint": Type::Text => Default::Required,
    "row": Type::Integer(1) => Default::Required,
);
model!(POSTING, "PostingData",
    "account": Type::Account => Default::Required,
    "amount": Type::Quantity => Default::Required,
    "commodity": Type::Commodity => Default::Required,
);
model!(ENTRY, "EntryData",
    "date": Type::Date => Default::Required,
    "payee": OPTIONAL_TEXT => Default::Null,
    "narration": OPTIONAL_TEXT => Default::Null,
    "postings": Type::List(&Type::Model(&POSTING), 2) => Default::Required,
    "tags": TEXTS => Default::EmptyList,
    "lines": TEXTS => Default::EmptyList,
    "evidence": TEXTS => Default::EmptyList,
    "metadata": Type::Texts => Default::EmptyObject,
);
model!(CORRECTION, "CorrectionData",
    "target": Type::Text => Default::Required,
    "replacement": Type::Optional(&Type::Anything) => Default::Null,
    "reason": Type::NotEmpty => Default::Required,
);
model!(PRICE, "PriceData",
    "date": Type::Date => Default::Required,
    "base": Type::Commodity => Default::Required,
    "quote": Type::Commodity => Default::Required,
    "rate": Type::Quantity => Default::Required,
    "source": OPTIONAL_TEXT => Default::Null,
);
model!(RECONCILIATION, "ReconciliationData",
    "account": Type::Account => Default::Required,
    "date": Type::Date => Default::Required,
    "commodity": Type::Commodity => Default::Required,
    "statement_balance": Type::Quantity => Default::Required,
    "ledger_balance": Type::Quantity => Default::Required,
    "difference": Type::Quantity => Default::Required,
    "unmatched_lines": TEXTS => Default::EmptyList,
    "evidence": TEXTS => Default::EmptyList,
    "note": OPTIONAL_TEXT => Default::Null,
);
model!(NOTE, "NoteData",
    "subjects": Type::List(&Type::Text, 1) => Default::Required,
    "text": Type::NotEmpty => Default::Required,
    "confidence": Type::Optional(&Type::Share) => Default::Null,
);
model!(CHANGE, "ChangeData",
    "kind": Type::Choice(&[
        "account.open", "account.close", "evidence", "line", "entry", "correction", "price",
        "reconciliation", "note",
    ]) => Default::Required,
    "data": Type::Anything => Default::Required,
    "rationale": OPTIONAL_TEXT => Default::Null,
);
model!(OPERATION, "OperationData",
    "tool": Type::NotEmpty => Default::Required,
    "summary": Type::NotEmpty => Default::Required,
    "inputs": Type::Anything => Default::EmptyObject,
    "evidence": TEXTS => Default::EmptyList,
    "reasoning": Type::NotEmpty => Default::Required,
    "confidence": Type::Share => Default::Required,
    "changes": Type::List(&Type::Model(&CHANGE), 1) => Default::Required,
    "base": OPTIONAL_TEXT => Default::Null,
);
model!(DECISION, "DecisionData",
    "operation": Type::Id("opr_") => Default::Required,
    "verdict": Type::Choice(&["approve", "reject"]) => Default::Required,
    "note": OPTIONAL_TEXT => Default::Null,
);
model!(APPLIED, "AppliedData",
    "operation": Type::Id("opr_") => Default::Required,
    "results": TEXTS => Default::Required,
);

/// Checks the payload of a record, and returns it in the form in which it is stored: converted, and
/// without the fields that hold their default.
///
/// # Errors
///
/// With a message that names every wrong field.
pub fn check_data(kind: Kind, data: &Value) -> Result<Value, Message> {
    let model = match kind {
        Kind::AccountOpen => &ACCOUNT_OPEN,
        Kind::AccountClose => &ACCOUNT_CLOSE,
        Kind::Evidence => &EVIDENCE,
        Kind::Line => &LINE,
        Kind::Entry => &ENTRY,
        Kind::Correction => &CORRECTION,
        Kind::Price => &PRICE,
        Kind::Reconciliation => &RECONCILIATION,
        Kind::Note => &NOTE,
        Kind::Operation => &OPERATION,
        Kind::Decision => &DECISION,
        Kind::Applied => &APPLIED,
    };
    check(model, data)
}

/// Checks one change of a proposal, but not yet the payload in it.
///
/// # Errors
///
/// With a message that names every wrong field.
pub fn check_change(change: &Value) -> Result<Value, Message> {
    check(&CHANGE, change)
}

fn check(model: &Model, data: &Value) -> Result<Value, Message> {
    let mut checker = Checker::default();
    if let Some(checked) = checker.model(model, data) {
        return Ok(checked);
    }
    let mut problems = checker.problems.into_iter();
    let first = problems.next().unwrap_or_default();
    Err(problems.fold(first, |all, problem| all.text("; ").then(problem)))
}

/// Checks values, and collects every problem with the place where it is.
///
/// Its methods return the converted value, or `None` after they noted a problem.
#[derive(Default)]
struct Checker {
    place: Vec<String>,
    problems: Vec<Message>,
}

impl Checker {
    fn problem<T>(&mut self, message: Message) -> Option<T> {
        let place = if self.place.is_empty() {
            "<root>".to_owned()
        } else {
            self.place.join(".")
        };
        self.problems
            .push(Message::new(place).text(": ").then(message));
        None
    }

    fn wrong<T>(&mut self, message: &str) -> Option<T> {
        self.problem(Message::new(message))
    }

    /// Runs a check on a part of the value.
    fn at<T>(&mut self, place: impl Into<String>, check: impl FnOnce(&mut Self) -> T) -> T {
        self.place.push(place.into());
        let result = check(self);
        self.place.pop();
        result
    }

    fn model(&mut self, model: &Model, value: &Value) -> Option<Value> {
        let Value::Object(members) = value else {
            let name = model.name;
            return self.wrong(&format!(
                "Input should be a valid dictionary or instance of {name}"
            ));
        };
        let before = self.problems.len();
        let mut checked = Vec::new();
        for (field, kind, default) in model.fields {
            let value = members.iter().find(|(name, _)| name == field);
            match (value, default) {
                (Some((_, value)), _) => {
                    if let Some(value) = self.at(*field, |checker| checker.value(kind, value))
                        && !default.is(&value)
                    {
                        checked.push(((*field).to_owned(), value));
                    }
                }
                (None, Default::Required) => {
                    self.at(*field, |checker| checker.wrong::<()>("Field required"));
                }
                (None, _) => {}
            }
        }
        for (name, _) in members {
            if !model.fields.iter().any(|(field, ..)| field == name) {
                self.at(name, |checker| {
                    checker.wrong::<()>("Extra inputs are not permitted")
                });
            }
        }
        (self.problems.len() == before).then(|| Value::object(checked))
    }

    fn value(&mut self, kind: &Type, value: &Value) -> Option<Value> {
        match kind {
            Type::Optional(_) if *value == Value::Null => Some(Value::Null),
            Type::Optional(kind) => self.value(kind, value),
            Type::Model(model) => self.model(model, value),
            Type::List(item, minimum) => self.list(item, *minimum, value),
            Type::Texts | Type::Anything => {
                let Value::Object(members) = value else {
                    return self.wrong("Input should be a valid dictionary");
                };
                if matches!(kind, Type::Texts) {
                    let before = self.problems.len();
                    for (name, item) in members {
                        self.at(name, |checker| checker.text(item).map(drop));
                    }
                    if self.problems.len() > before {
                        return None;
                    }
                }
                Some(value.clone())
            }
            Type::Integer(minimum) => self.integer(*minimum, value),
            Type::Share => self.share(value),
            Type::Date => self.date(value),
            Type::Quantity => self.quantity(value),
            Type::Choice(choices) => match value {
                Value::String(text) if choices.contains(&text.as_str()) => Some(value.clone()),
                _ => self.wrong(&format!("Input should be {}", alternatives(choices))),
            },
            Type::Text
            | Type::NotEmpty
            | Type::Id(_)
            | Type::Digest
            | Type::Account
            | Type::Commodity => {
                let text = self.text(value)?;
                self.format(kind, text)?;
                Some(value.clone())
            }
        }
    }

    fn text<'a>(&mut self, value: &'a Value) -> Option<&'a str> {
        match value {
            Value::String(text) => Some(text),
            _ => self.wrong("Input should be a valid string"),
        }
    }

    fn format(&mut self, kind: &Type, text: &str) -> Option<()> {
        let named = match kind {
            Type::Account => check_account_name(text),
            Type::Commodity => check_commodity(text),
            Type::NotEmpty if text.is_empty() => {
                return self.wrong("String should have at least 1 character");
            }
            Type::Id(prefix) if !text.starts_with(prefix) => {
                return self.wrong(&format!("String should match pattern '^{prefix}'"));
            }
            Type::Digest if !is_digest(text) => {
                return self.wrong("String should match pattern '^[0-9a-f]{64}$'");
            }
            _ => Ok(()),
        };
        match named {
            Ok(()) => Some(()),
            Err(
                engine::Error::InvalidAccountName(message)
                | engine::Error::InvalidCommodity(message),
            ) => self.problem(Message::new("Value error, ").then(message)),
            Err(error) => self.wrong(&format!("Value error, {error}")),
        }
    }

    fn list(&mut self, item: &Type, minimum: usize, value: &Value) -> Option<Value> {
        let Value::Array(items) = value else {
            return self.wrong("Input should be a valid list");
        };
        let before = self.problems.len();
        let mut checked = Vec::with_capacity(items.len());
        for (index, value) in items.iter().enumerate() {
            checked.extend(self.at(index.to_string(), |checker| checker.value(item, value)));
        }
        if self.problems.len() > before {
            return None;
        }
        if checked.len() < minimum {
            let plural = if minimum == 1 { "" } else { "s" };
            return self.wrong(&format!(
                "List should have at least {minimum} item{plural} after validation, not {}",
                checked.len()
            ));
        }
        Some(Value::Array(checked))
    }

    fn quantity(&mut self, value: &Value) -> Option<Value> {
        let (text, shown) = match value {
            Value::String(text) => (text, Message::default().quoted(text)),
            Value::Number(text) if is_whole(text) => (text, Message::new(text)),
            _ => {
                return self.wrong(
                    "Value error, amounts must be decimal strings, e.g. \"-12.50\" (floats are not accepted)",
                );
            }
        };
        match Decimal::parse(text) {
            Ok(quantity) => Some(Value::String(quantity.to_string())),
            Err(ParseError::NotANumber) => {
                self.problem(Message::new("Value error, not a decimal number: ").then(shown))
            }
            Err(ParseError::NotFinite) => {
                self.problem(Message::new("Value error, amount must be finite: ").then(shown))
            }
        }
    }

    fn integer(&mut self, minimum: u8, value: &Value) -> Option<Value> {
        const TOO_LONG: &str = "Unable to parse input string as an integer, exceeded maximum size";
        let number = match value {
            Value::Bool(value) => u8::from(*value).to_string(),
            Value::Number(text) if is_whole(text) => whole_number(text)?,
            Value::Number(text) => {
                let number = float(text)?;
                if !number.is_finite() {
                    return self.wrong("Input should be a finite number");
                }
                if number.fract() != 0.0 {
                    return self.wrong(
                        "Input should be a valid integer, got a number with a fractional part",
                    );
                }
                // Inside 64 bits; Pydantic takes neither bound.
                if number.abs() >= 9_223_372_036_854_775_808.0 {
                    return self.wrong(TOO_LONG);
                }
                // Adding zero turns -0 into 0.
                format!("{:.0}", number + 0.0)
            }
            Value::String(text) => match written_integer(text) {
                Some(number) if number.trim_start_matches('-').len() > MAX_INTEGER_DIGITS => {
                    return self.wrong(TOO_LONG);
                }
                Some(number) => number,
                None => {
                    return self.wrong(
                        "Input should be a valid integer, unable to parse string as an integer",
                    );
                }
            },
            _ => return self.wrong("Input should be a valid integer"),
        };
        // Without a sign or leading zeros, only a single digit can be below the minimum.
        if number.starts_with('-') || number.parse::<u8>().is_ok_and(|number| number < minimum) {
            return self.wrong(&format!(
                "Input should be greater than or equal to {minimum}"
            ));
        }
        Some(Value::Number(number))
    }

    fn share(&mut self, value: &Value) -> Option<Value> {
        let number = match value {
            Value::Bool(value) => Some(f64::from(u8::from(*value))),
            Value::Number(text) => {
                // A whole number that no float can hold is refused, an infinity is only too large.
                float(text).filter(|number| number.is_finite() || !is_whole(text))
            }
            Value::String(text) => match written_float(text) {
                Some(number) => Some(number),
                None => {
                    return self.wrong(
                        "Input should be a valid number, unable to parse string as a number",
                    );
                }
            },
            _ => None,
        };
        let Some(number) = number else {
            return self.wrong("Input should be a valid number");
        };
        if number.is_nan() || number > 1.0 {
            return self.wrong("Input should be less than or equal to 1");
        }
        if number < 0.0 {
            return self.wrong("Input should be greater than or equal to 0");
        }
        Some(Value::Number(python_float(number)))
    }

    fn date(&mut self, value: &Value) -> Option<Value> {
        let invalid = "Input should be a valid date";
        // Decimals of a second beyond the sixth are cut off.
        let precision = MicrosecondsPrecisionOverflowBehavior::Truncate;
        let config = DateTimeConfig {
            time_config: TimeConfig {
                microseconds_precision_overflow_behavior: precision,
                ..TimeConfig::default()
            },
            ..DateTimeConfig::default()
        };
        let moment = match value {
            Value::String(text) => match Date::parse_str(text) {
                Ok(date) => return self.day(date),
                // A time of day is accepted when it is midnight, and so is a timestamp.
                Err(_) => DateTime::parse_str_with_config(text, &config),
            },
            Value::Number(text) => {
                let whole = text.parse::<i64>().ok();
                let number = float(text)?;
                if let Some(seconds) = whole {
                    DateTime::from_timestamp(seconds, 0)
                } else if number.is_nan() {
                    return self.wrong(&format!("{invalid} or datetime, NaN values not permitted"));
                } else if number.is_infinite() && is_whole(text) {
                    return self.wrong(invalid);
                } else {
                    DateTime::from_float_with_config(number, &config)
                }
            }
            _ => return self.wrong(invalid),
        };
        let moment = match moment {
            Ok(moment) => moment,
            Err(error) => {
                let reason = error.get_documentation().unwrap_or_default();
                return self.wrong(&format!("{invalid} or datetime, {reason}"));
            }
        };
        let time = &moment.time;
        if (time.hour, time.minute, time.second, time.microsecond) != (0, 0, 0, 0) {
            return self
                .wrong("Datetimes provided to dates should have zero time - e.g. be exact dates");
        }
        self.day(moment.date)
    }

    fn day(&mut self, date: Date) -> Option<Value> {
        if date.year == 0 {
            return self.wrong(
                "Input should be a valid date in the format YYYY-MM-DD, year 0 is out of range",
            );
        }
        Some(Value::String(format!(
            "{:04}-{:02}-{:02}",
            date.year, date.month, date.day
        )))
    }
}

/// Lists texts as `'a', 'b' or 'c'`.
fn alternatives(choices: &[&str]) -> String {
    let mut text = String::new();
    for (index, choice) in choices.iter().enumerate() {
        let separator = match index {
            0 => "",
            index if index + 1 == choices.len() => " or ",
            _ => ", ",
        };
        // Writing to a String cannot fail.
        let _ = write!(text, "{separator}'{choice}'");
    }
    text
}

fn is_digest(text: &str) -> bool {
    text.len() == 64
        && text
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

/// Reports whether a JSON number is an integer to Python, which `1.0` and `1e3` are not.
fn is_whole(number: &str) -> bool {
    number
        .strip_prefix('-')
        .unwrap_or(number)
        .bytes()
        .all(|byte| byte.is_ascii_digit())
}

/// Reads a JSON number, or one of the names that Python writes for infinities and `NaN`.
fn float(number: &str) -> Option<f64> {
    number.parse().ok()
}

/// Normalises an integer's text: no plus, no leading zeros, and no minus on zero.
fn whole_number(text: &str) -> Option<String> {
    let (minus, digits) = match text.strip_prefix('-') {
        Some(digits) => ("-", digits),
        None => ("", text),
    };
    if digits.is_empty() || !digits.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    match digits.trim_start_matches('0') {
        "" => Some("0".to_owned()),
        digits => Some(format!("{minus}{digits}")),
    }
}

/// Reads an integer from text as Pydantic does: `+5`, `005`, `5.00` and `1_000` are accepted.
///
/// One oddity is left out: Pydantic drops leading zeros before it looks for a sign, so it reads `0-5`
/// as -5. Such a text is refused here.
fn written_integer(text: &str) -> Option<String> {
    let text = text.trim();
    let text = match text.strip_prefix('+') {
        Some(rest) if rest.starts_with('-') => return None,
        Some(rest) => rest,
        None => text,
    };
    let text = match text.split_once('.') {
        Some((_, "")) => return None,
        Some((whole, zeros)) if zeros.bytes().all(|byte| byte == b'0') => whole,
        Some(_) => return None,
        None => text,
    };
    if text.starts_with("-_") {
        return None;
    }
    whole_number(&without_underscores(text)?)
}

/// Reads a number from text as Pydantic does, which takes either spaces around it or underscores.
fn written_float(text: &str) -> Option<f64> {
    float(text.trim()).or_else(|| float(&without_underscores(text)?))
}

/// Removes underscores between digits; at an end, or two in a row, they are wrong.
fn without_underscores(text: &str) -> Option<String> {
    let misplaced = text.starts_with('_') || text.ends_with('_') || text.contains("__");
    (!misplaced).then(|| text.replace('_', ""))
}

/// Writes a number from 0 to 1 as Python's `repr` does.
fn python_float(number: f64) -> String {
    if number != 0.0 && number < 1e-4 {
        // Rust writes 1e-5 where Python writes 1e-05.
        let text = format!("{number:e}");
        return match text.split_once("e-") {
            Some((digits, exponent)) => format!("{digits}e-{exponent:0>2}"),
            None => text,
        };
    }
    format!("{number:?}")
}
