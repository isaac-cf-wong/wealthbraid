//! Error messages whose quoted parts the caller may quote in its own way.

use std::fmt;

/// A message for people, in pieces.
///
/// The messages of the Python package quote names as Python's `repr` does, and which characters that
/// escapes depends on the Python version. The bindings therefore quote with `repr` itself, through
/// [`Message::render`]; Rust callers can print the message as it is.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Message(Vec<Part>);

#[derive(Clone, Debug, PartialEq, Eq)]
enum Part {
    Text(String),
    Quoted(String),
}

impl Message {
    /// Starts a message.
    pub fn new(text: impl Into<String>) -> Self {
        Self(vec![Part::Text(text.into())])
    }

    /// Adds text as it is.
    #[must_use]
    pub fn text(mut self, text: impl Into<String>) -> Self {
        self.0.push(Part::Text(text.into()));
        self
    }

    /// Adds text that is shown in quotes.
    #[must_use]
    pub fn quoted(mut self, text: impl Into<String>) -> Self {
        self.0.push(Part::Quoted(text.into()));
        self
    }

    /// Adds another message.
    #[must_use]
    pub fn then(mut self, other: Self) -> Self {
        self.0.extend(other.0);
        self
    }

    /// Joins the pieces, quoting with `quote`.
    pub fn render(&self, mut quote: impl FnMut(&str) -> String) -> String {
        self.0
            .iter()
            .map(|part| match part {
                Part::Text(text) => text.clone(),
                Part::Quoted(text) => quote(text),
            })
            .collect()
    }
}

impl fmt::Display for Message {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(&self.render(quote))
    }
}

/// Quotes as `repr` does, but for rare characters that only some versions of Python escape.
fn quote(text: &str) -> String {
    let mark = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut quoted = String::from(mark);
    for character in text.chars() {
        if character == mark {
            quoted.push('\\');
            quoted.push(mark);
        } else if matches!(character, '\'' | '"') {
            quoted.push(character);
        } else {
            quoted.extend(character.escape_debug());
        }
    }
    quoted.push(mark);
    quoted
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quotes_like_python() {
        let shown = |text: &str| Message::new("got ").quoted(text).to_string();
        assert_eq!(shown("a\n\\"), r"got 'a\n\\'");
        assert_eq!(shown("it's"), "got \"it's\"");
        assert_eq!(shown("'\""), "got '\\'\"'");
        assert_eq!(
            Message::new("got ")
                .quoted("x")
                .render(|text| format!("<{text}>")),
            "got <x>"
        );
    }
}
