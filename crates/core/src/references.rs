//! References between the changes of one proposal.
//!
//! A proposed change can name the record that an earlier change of the same proposal will produce,
//! whose identifier is not known yet: `$0` stands for the first change's record, `$1` for the
//! second's. Only the fields that hold record identifiers may do so.

use crate::canonical::Value;
use crate::decimal::digit_value;
use crate::message::Message;

/// The fields that hold record identifiers.
const REFERENCE_KEYS: [&str; 4] = ["evidence", "lines", "subjects", "target"];

/// Returns the change that a text refers to, or `None` when it is no reference.
fn referenced(text: &str) -> Option<usize> {
    let digits = text.strip_prefix('$').filter(|digits| !digits.is_empty())?;
    digits.chars().try_fold(0_usize, |index, character| {
        let digit = digit_value(character)? as usize;
        Some(index.saturating_mul(10).saturating_add(digit))
    })
}

/// Reports whether a text is a reference, such as `$0`.
#[must_use]
pub fn is_reference(text: &str) -> bool {
    referenced(text).is_some()
}

/// Reports whether a payload has a reference in one of the fields that may hold one.
#[must_use]
pub fn has_references(value: &Value) -> bool {
    let refers = |value: &Value| matches!(value, Value::String(text) if is_reference(text));
    match value {
        Value::Object(members) => members.iter().any(|(key, item)| {
            let here = REFERENCE_KEYS.contains(&key.as_str())
                && match item {
                    Value::Array(items) => items.iter().any(refers),
                    item => refers(item),
                };
            here || has_references(item)
        }),
        Value::Array(items) => items.iter().any(has_references),
        _ => false,
    }
}

/// Replaces the references in a payload with the identifiers of the records produced so far.
///
/// Other fields are left alone, so a description may say `$0`.
///
/// # Errors
///
/// With a message, when a reference names a change that has not been produced yet.
pub fn resolve_references(value: &Value, produced: &[String]) -> Result<Value, Message> {
    let resolve = |item: &Value| match item {
        Value::String(text) => match referenced(text) {
            None => Ok(item.clone()),
            Some(index) => produced
                .get(index)
                .map(|id| Value::String(id.clone()))
                .ok_or_else(|| {
                    Message::new(format!(
                        "reference {text} points at a change that has not been produced yet"
                    ))
                }),
        },
        item => Ok(item.clone()),
    };
    Ok(match value {
        Value::Object(members) => Value::Object(
            members
                .iter()
                .map(|(key, item)| {
                    let item = match item {
                        item if !REFERENCE_KEYS.contains(&key.as_str()) => {
                            resolve_references(item, produced)
                        }
                        Value::Array(items) => items
                            .iter()
                            .map(resolve)
                            .collect::<Result<_, _>>()
                            .map(Value::Array),
                        item => resolve(item),
                    }?;
                    Ok((key.clone(), item))
                })
                .collect::<Result<_, Message>>()?,
        ),
        Value::Array(items) => Value::Array(
            items
                .iter()
                .map(|item| resolve_references(item, produced))
                .collect::<Result<_, _>>()?,
        ),
        item => item.clone(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::json::parse;

    fn json(text: &str) -> Value {
        parse(text).expect("the test's JSON is valid")
    }

    #[test]
    fn only_a_dollar_and_digits_refer() {
        for text in ["$0", "$12", "$007", "$\u{661}"] {
            assert!(is_reference(text), "{text}");
        }
        for text in ["", "$", "0", "$-1", "$1a", " $1", "$ 1", "$\u{b2}"] {
            assert!(!is_reference(text), "{text}");
        }
    }

    #[test]
    fn references_are_found_in_their_fields_at_any_depth() {
        for text in [
            r#"{"target":"$0"}"#,
            r#"{"lines":["lin_1","$1"]}"#,
            r#"{"replacement":{"evidence":["$0"]}}"#,
            r#"[{"a":[{"subjects":["$0"]}]}]"#,
        ] {
            assert!(has_references(&json(text)), "{text}");
        }
        for text in [
            r#"{"description":"$0"}"#,
            r#"["$0"]"#,
            r#"{"lines":[1,null]}"#,
            "{}",
        ] {
            assert!(!has_references(&json(text)), "{text}");
        }
    }

    #[test]
    fn references_become_identifiers() {
        let produced = ["evd_a".to_owned(), "lin_b".to_owned()];
        let resolved = |text: &str| resolve_references(&json(text), &produced);
        assert_eq!(
            resolved(r#"{"replacement":{"evidence":"$0","lines":["$1","lin_x",3]},"text":"$0"}"#),
            Ok(json(
                r#"{"replacement":{"evidence":"evd_a","lines":["lin_b","lin_x",3]},"text":"$0"}"#
            ))
        );
        for reference in ["$2", "$99999999999999999999999999"] {
            assert_eq!(
                resolved(&format!(r#"{{"target":"{reference}"}}"#)),
                Err(Message::new(format!(
                    "reference {reference} points at a change that has not been produced yet"
                )))
            );
        }
    }
}
