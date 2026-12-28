//! Record envelopes: the kinds of record, and how one is built, read and written.

use crate::canonical::{Value, record_id};

/// The version of the record schema that new records carry.
pub const SCHEMA_VERSION: i64 = 1;

macro_rules! kinds {
    ($($(#[$doc:meta])* $variant:ident = $name:literal, $prefix:literal;)*) => {
        /// The kinds of record a book can contain.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub enum Kind {
            $($(#[$doc])* $variant,)*
        }

        impl Kind {
            /// The text stored on disk.
            #[must_use]
            pub fn name(self) -> &'static str {
                match self { $(Self::$variant => $name,)* }
            }

            /// The three letters that start the identifiers of this kind.
            #[must_use]
            pub fn prefix(self) -> &'static str {
                match self { $(Self::$variant => $prefix,)* }
            }

            /// Finds the kind stored on disk as `name`.
            ///
            /// # Errors
            ///
            /// When no kind has that name.
            pub fn from_name(name: &str) -> Result<Self, MalformedRecord> {
                match name {
                    $($name => Ok(Self::$variant),)*
                    other => Err(MalformedRecord(format!("unknown record kind '{other}'"))),
                }
            }
        }
    };
}

kinds! {
    /// An account opened.
    AccountOpen = "account.open", "acc";
    /// An account closed.
    AccountClose = "account.close", "acx";
    /// A stored source document.
    Evidence = "evidence", "evd";
    /// A statement line extracted from evidence.
    Line = "line", "lin";
    /// A journal entry.
    Entry = "entry", "ent";
    /// A correction of an earlier record.
    Correction = "correction", "cor";
    /// A price of one commodity in another.
    Price = "price", "prc";
    /// A balance checked against a statement.
    Reconciliation = "reconciliation", "rec";
    /// A note on other records.
    Note = "note", "not";
    /// A proposed set of changes.
    Operation = "operation", "opr";
    /// A verdict on an operation.
    Decision = "decision", "dec";
    /// The outcome of an approved operation.
    Applied = "applied", "app";
}

/// Why a JSON value is not a record.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MalformedRecord(String);

impl std::fmt::Display for MalformedRecord {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(formatter, "Malformed record: {}", self.0)
    }
}

impl std::error::Error for MalformedRecord {}

/// One record of a book's log.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Record {
    /// The identifier, derived from everything else.
    pub id: String,
    /// The 1-based position in the log.
    pub seq: i64,
    /// The identifier of the record before this one.
    pub prev: Option<String>,
    /// The kind.
    pub kind: Kind,
    /// When it was written, in UTC.
    pub recorded_at: String,
    /// Who caused it.
    pub actor: String,
    /// The operation it results from.
    pub operation: Option<String>,
    /// The payload, whose shape depends on the kind.
    pub data: Value,
    /// The schema version.
    pub v: i64,
}

impl Record {
    /// Returns the record with the identifier that its content implies.
    #[must_use]
    pub fn with_derived_id(mut self) -> Self {
        self.id = self.expected_id();
        self
    }

    /// Returns the identifier that the content implies, whatever the record says.
    #[must_use]
    pub fn expected_id(&self) -> String {
        record_id(self.kind.prefix(), &Value::object(self.body()))
    }

    /// The members that the identifier covers: all but the identifier itself.
    fn body(&self) -> Vec<(String, Value)> {
        let text = |value: &str| Value::String(value.to_owned());
        let optional =
            |value: &Option<String>| value.as_ref().map_or(Value::Null, |value| text(value));
        [
            ("actor", text(&self.actor)),
            ("data", self.data.clone()),
            ("kind", text(self.kind.name())),
            ("operation", optional(&self.operation)),
            ("prev", optional(&self.prev)),
            ("recorded_at", text(&self.recorded_at)),
            ("seq", Value::Number(self.seq.to_string())),
            ("v", Value::Number(self.v.to_string())),
        ]
        .map(|(name, value)| (name.to_owned(), value))
        .into()
    }

    /// Serialises the record as its line in the log, without the line break.
    #[must_use]
    pub fn to_line(&self) -> String {
        let mut members = self.body();
        members.push(("id".to_owned(), Value::String(self.id.clone())));
        Value::object(members).to_canonical_json()
    }

    /// Reads a record from its JSON object. The identifier is not verified.
    ///
    /// # Errors
    ///
    /// When the value is not an object, or a field is missing or has the wrong type.
    pub fn from_value(value: Value) -> Result<Self, MalformedRecord> {
        let Value::Object(members) = value else {
            return Err(MalformedRecord("not a JSON object".to_owned()));
        };
        let (mut id, mut seq, mut prev, mut kind) = (None, None, None, None);
        let (mut recorded_at, mut actor, mut operation) = (None, None, None);
        let (mut data, mut v) = (Value::Object(vec![]), SCHEMA_VERSION);
        for (name, value) in members {
            match name.as_str() {
                "id" => id = Some(text("id", value)?),
                "seq" => seq = Some(integer("seq", &value)?),
                "prev" => prev = Some(optional_text("prev", value)?),
                "kind" => kind = Some(Kind::from_name(&text("kind", value)?)?),
                "recorded_at" => recorded_at = Some(text("recorded_at", value)?),
                "actor" => actor = Some(text("actor", value)?),
                "operation" => operation = optional_text("operation", value)?,
                "data" => data = value,
                "v" => v = integer("v", &value)?,
                _ => {}
            }
        }
        Ok(Self {
            id: required("id", id)?,
            seq: required("seq", seq)?,
            prev: required("prev", prev)?,
            kind: required("kind", kind)?,
            recorded_at: required("recorded_at", recorded_at)?,
            actor: required("actor", actor)?,
            operation,
            data,
            v,
        })
    }
}

fn required<T>(name: &str, value: Option<T>) -> Result<T, MalformedRecord> {
    value.ok_or_else(|| MalformedRecord(format!("missing field '{name}'")))
}

fn text(name: &str, value: Value) -> Result<String, MalformedRecord> {
    match value {
        Value::String(text) => Ok(text),
        _ => Err(MalformedRecord(format!("field '{name}' must be a string"))),
    }
}

fn optional_text(name: &str, value: Value) -> Result<Option<String>, MalformedRecord> {
    match value {
        Value::Null => Ok(None),
        value => text(name, value).map(Some),
    }
}

fn integer(name: &str, value: &Value) -> Result<i64, MalformedRecord> {
    match value {
        Value::Number(text) => text.parse().ok(),
        _ => None,
    }
    .ok_or_else(|| MalformedRecord(format!("field '{name}' must be an integer")))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::parse;

    fn read(text: &str) -> Result<Record, MalformedRecord> {
        Record::from_value(parse(text).expect("the test's JSON is valid"))
    }

    const LINE: &str = r#"{"actor":"human:a","data":{"n":1},"id":"not_x","kind":"note","operation":null,"prev":null,"recorded_at":"2026-01-01T00:00:00Z","seq":1,"v":1}"#;

    #[test]
    fn a_line_is_read_and_written_unchanged() {
        assert_eq!(read(LINE).map(|record| record.to_line()), Ok(LINE.into()));
    }

    #[test]
    fn missing_and_mistyped_fields_are_named() {
        for (from, to, message) in [
            (r#""seq":1,"#, "", "missing field 'seq'"),
            (r#""prev":null,"#, "", "missing field 'prev'"),
            (
                r#""seq":1,"#,
                r#""seq":"1","#,
                "field 'seq' must be an integer",
            ),
            (
                r#""actor":"human:a""#,
                r#""actor":null"#,
                "field 'actor' must be a string",
            ),
            (
                r#""kind":"note""#,
                r#""kind":"x""#,
                "unknown record kind 'x'",
            ),
        ] {
            assert!(LINE.contains(from));
            assert_eq!(
                read(&LINE.replace(from, to)),
                Err(MalformedRecord(message.to_owned()))
            );
        }
        assert!(read("[]").is_err());
    }
}
