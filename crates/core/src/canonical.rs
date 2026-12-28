//! Canonical JSON, and the record identifiers derived from it.
//!
//! Every record's identifier is a digest of its canonical JSON, and each record names the one before
//! it. A single byte of difference here would make every existing book fail verification, so the
//! output format is frozen.

use std::fmt::Write as _;

use sha2::{Digest, Sha256};

/// Hexadecimal digits of the digest kept in an identifier: 128 bits, which is collision-safe for any
/// plausible personal ledger and still short enough to type.
const ID_HEX_LENGTH: usize = 32;

/// Values nested deeper than this are refused, both when read and when written. Without a limit they
/// would overflow the stack and end the process. No record comes near it, and it holds even on a
/// 256 KB stack.
///
/// Version 0.2.0 had no limit of its own, so it could write a record nested deeper than this. Such
/// a record is refused on purpose.
pub const MAX_DEPTH: usize = 200;

/// A JSON value.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Value {
    /// `null`.
    Null,
    /// `true` or `false`.
    Bool(bool),
    /// A number, as the exact text to write. Keeping the text avoids any limit on size, and any
    /// difference in how two languages print the same float.
    Number(String),
    /// A string.
    String(String),
    /// An array.
    Array(Vec<Value>),
    /// An object, as its members in the order to write. Build it with [`Value::object`].
    Object(Vec<(String, Value)>),
}

impl Value {
    /// Makes an object with its members in canonical order: by the UTF-8 bytes of the key, which is
    /// also code point order. The keys must differ.
    #[must_use]
    pub fn object(mut members: Vec<(String, Self)>) -> Self {
        members.sort_by(|(left, _), (right, _)| left.cmp(right));
        Self::Object(members)
    }

    /// A member of an object.
    #[must_use]
    pub fn get(&self, name: &str) -> Option<&Self> {
        match self {
            Self::Object(members) => members
                .iter()
                .find(|(member, _)| member == name)
                .map(|(_, value)| value),
            _ => None,
        }
    }

    /// The content of a text.
    #[must_use]
    pub fn as_text(&self) -> Option<&str> {
        match self {
            Self::String(text) => Some(text),
            _ => None,
        }
    }

    /// Whether the value can be read back when it sits `depth` levels deep in a text: whether nothing
    /// in it is nested deeper than [`MAX_DEPTH`].
    #[must_use]
    pub fn fits(&self, depth: usize) -> bool {
        depth <= MAX_DEPTH
            && match self {
                Self::Array(items) => items.iter().all(|item| item.fits(depth + 1)),
                Self::Object(members) => members.iter().all(|(_, item)| item.fits(depth + 1)),
                _ => true,
            }
    }

    /// Serialises the value canonically: sorted keys, no whitespace, and text left unescaped except
    /// where JSON requires an escape.
    #[must_use]
    pub fn to_canonical_json(&self) -> String {
        let mut out = String::new();
        self.write(&mut out);
        out
    }

    fn write(&self, out: &mut String) {
        match self {
            Self::Null => out.push_str("null"),
            Self::Bool(true) => out.push_str("true"),
            Self::Bool(false) => out.push_str("false"),
            Self::Number(text) => out.push_str(text),
            Self::String(text) => write_string(text, out),
            Self::Array(items) => {
                out.push('[');
                for (index, item) in items.iter().enumerate() {
                    if index > 0 {
                        out.push(',');
                    }
                    item.write(out);
                }
                out.push(']');
            }
            Self::Object(members) => {
                out.push('{');
                for (index, (key, item)) in members.iter().enumerate() {
                    if index > 0 {
                        out.push(',');
                    }
                    write_string(key, out);
                    out.push(':');
                    item.write(out);
                }
                out.push('}');
            }
        }
    }
}

/// Writes a float as Python's `repr` and `json` do.
///
/// Both languages write the fewest digits that read back as the same float. When two such texts are equally
/// near, Python takes the one with an even last digit, and Rust's shortest form may not.
pub(crate) fn python_float(number: f64) -> String {
    if number.is_nan() {
        return "NaN".to_owned();
    }
    if number.is_infinite() {
        return if number > 0.0 {
            "Infinity"
        } else {
            "-Infinity"
        }
        .to_owned();
    }
    let shortest = format!("{number:e}");
    let places = shortest.find('e').map_or(0, |end| {
        let digits = shortest[..end].bytes().filter(u8::is_ascii_digit);
        digits.count().saturating_sub(1)
    });
    // Rounds the exact value, a tie to the even digit. Next to a power of two the result can miss the float.
    let nearest = format!("{number:.places$e}");
    let text = if nearest.parse() == Ok(number) {
        nearest
    } else {
        shortest
    };
    let (digits, exponent) = text.split_once('e').unwrap_or((&text, "0"));
    if number == 0.0 || (1e-4..1e16).contains(&number.abs()) {
        return positional(digits, exponent.parse().unwrap_or(0));
    }
    match exponent.strip_prefix('-') {
        Some(exponent) => format!("{digits}e-{exponent:0>2}"),
        None => format!("{digits}e+{exponent:0>2}"),
    }
}

/// Writes `digits`, which have one digit before the point, times a power of ten without an exponent.
fn positional(digits: &str, exponent: i32) -> String {
    let (sign, digits) = match digits.strip_prefix('-') {
        Some(digits) => ("-", digits),
        None => ("", digits),
    };
    let mut digits = digits.replace('.', "");
    let zeros = usize::try_from(-exponent).unwrap_or(0);
    digits.insert_str(0, &"0".repeat(zeros));
    let point = usize::try_from(exponent).unwrap_or(0) + 1;
    while digits.len() <= point {
        digits.push('0');
    }
    digits.insert(point, '.');
    format!("{sign}{digits}")
}

fn write_string(text: &str, out: &mut String) {
    out.push('"');
    for character in text.chars() {
        match character {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            control if control < ' ' => {
                // Writing to a String cannot fail.
                let _ = write!(out, "\\u{:04x}", u32::from(control));
            }
            other => out.push(other),
        }
    }
    out.push('"');
}

/// Derives a record's identifier from its kind's prefix and its envelope without the `id` field.
///
/// ```
/// use wealthbraid_core::{Value, record_id};
///
/// let id = record_id("ent", &Value::object(vec![]));
/// assert_eq!(id, "ent_44136fa355b3678a1146ad16f7e8649e");
/// ```
#[must_use]
pub fn record_id(prefix: &str, body: &Value) -> String {
    let digest = Sha256::digest(body.to_canonical_json().as_bytes());
    let mut id = format!("{prefix}_");
    for byte in &digest[..ID_HEX_LENGTH / 2] {
        // Writing to a String cannot fail.
        let _ = write!(id, "{byte:02x}");
    }
    id
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(value: &str) -> Value {
        Value::String(value.to_owned())
    }

    #[test]
    fn keys_are_sorted_by_code_point_not_by_utf16() {
        // U+FFFF sorts before U+1F600 by code point, and after it by UTF-16 code unit.
        let object = Value::object(
            [("\u{1f600}", "2"), ("\u{ffff}", "1"), ("B", "0")]
                .map(|(key, value)| (key.to_owned(), Value::Number(value.to_owned())))
                .into(),
        );
        assert_eq!(
            object.to_canonical_json(),
            "{\"B\":0,\"\u{ffff}\":1,\"\u{1f600}\":2}"
        );
    }

    #[test]
    fn floats_are_written_as_python_writes_them() {
        // The first two are ties between two shortest texts; next to 2**-44 the nearest text is another float.
        for text in [
            "1234129035280083.2",
            "-2062269513127268.2",
            "5.684341886080802e-14",
            "9007199254740992.0",
            "9999999999999998.0",
            "1e+16",
            "1.2345e+22",
            "0.0001",
            "0.00012345",
            "1e-05",
            "5e-324",
            "1.7976931348623157e+308",
            "0.1",
            "-0.0",
            "0.0",
            "100.0",
            "12.5",
        ] {
            assert_eq!(text.parse().map(python_float).as_deref(), Ok(text));
        }
    }

    #[test]
    fn only_required_characters_are_escaped() {
        assert_eq!(
            text("\u{0}\u{8}\t\n\u{b}\u{c}\r\u{1f}\"\\/\u{7f}\u{2028}é").to_canonical_json(),
            "\"\\u0000\\b\\t\\n\\u000b\\f\\r\\u001f\\\"\\\\/\u{7f}\u{2028}é\""
        );
    }

    #[test]
    fn containers_have_no_whitespace() {
        let array = Value::Array(vec![
            Value::Null,
            Value::Bool(true),
            Value::Bool(false),
            Value::Array(vec![]),
            Value::object(vec![]),
            text(""),
        ]);
        assert_eq!(array.to_canonical_json(), "[null,true,false,[],{},\"\"]");
    }
}
