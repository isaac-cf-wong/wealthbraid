//! Reading JSON as Python's `json` module reads it.
//!
//! Books were written by Python, and a line that Python could read must stay readable. The parser
//! therefore keeps every digit of an integer, writes other numbers as Python does, takes `NaN` and the infinities, and lets the last of several
//! equal keys win. It refuses escapes for unpaired surrogates, which no record can hold.

use std::fmt;

use crate::canonical::{MAX_DEPTH, Value, python_float};

/// Python refuses to read integers with more digits than this from text.
pub(crate) const MAX_INTEGER_DIGITS: usize = 4300;

/// Why a text is not JSON.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ParseError {
    message: &'static str,
    /// The 1-based character position of the problem.
    column: usize,
}

impl fmt::Display for ParseError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            formatter,
            "not valid JSON: {} at column {}",
            self.message, self.column
        )
    }
}

impl std::error::Error for ParseError {}

/// Parses one JSON value, which must be the whole text.
///
/// # Errors
///
/// When the text is not JSON, or nests deeper than [`MAX_DEPTH`].
pub fn parse(text: &str) -> Result<Value, ParseError> {
    let mut parser = Parser { text, position: 0 };
    let value = parser.value(0)?;
    parser.skip_whitespace();
    if parser.position < text.len() {
        return Err(parser.error("unexpected text after the value"));
    }
    Ok(value)
}

struct Parser<'a> {
    text: &'a str,
    /// A byte offset into `text`, always on a character boundary.
    position: usize,
}

impl Parser<'_> {
    fn error(&self, message: &'static str) -> ParseError {
        ParseError {
            message,
            column: self.text[..self.position].chars().count() + 1,
        }
    }

    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.position).copied()
    }

    fn skip_whitespace(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.position += 1;
        }
    }

    fn take(&mut self, token: &str) -> bool {
        let found = self.text[self.position..].starts_with(token);
        if found {
            self.position += token.len();
        }
        found
    }

    fn value(&mut self, depth: usize) -> Result<Value, ParseError> {
        if depth > MAX_DEPTH {
            return Err(self.error("nested too deeply"));
        }
        self.skip_whitespace();
        match self.peek() {
            Some(b'{') => self.object(depth),
            Some(b'[') => self.array(depth),
            Some(b'"') => self.string().map(Value::String),
            Some(b'-' | b'0'..=b'9') => self.number(),
            _ => {
                for (token, value) in [
                    ("null", Value::Null),
                    ("true", Value::Bool(true)),
                    ("false", Value::Bool(false)),
                    ("NaN", Value::Number("NaN".to_owned())),
                    ("Infinity", Value::Number("Infinity".to_owned())),
                ] {
                    if self.take(token) {
                        return Ok(value);
                    }
                }
                Err(self.error("expected a value"))
            }
        }
    }

    fn object(&mut self, depth: usize) -> Result<Value, ParseError> {
        self.position += 1;
        let mut members = Vec::new();
        self.skip_whitespace();
        if self.take("}") {
            return Ok(Value::Object(members));
        }
        loop {
            self.skip_whitespace();
            if self.peek() != Some(b'"') {
                return Err(self.error("expected a key in double quotes"));
            }
            let key = self.string()?;
            self.skip_whitespace();
            if !self.take(":") {
                return Err(self.error("expected ':'"));
            }
            members.push((key, self.value(depth + 1)?));
            self.skip_whitespace();
            if self.take("}") {
                break;
            }
            if !self.take(",") {
                return Err(self.error("expected ',' or '}'"));
            }
        }
        // Reversed, the last of several equal keys comes first; the sort is stable, and removing
        // duplicates keeps the first.
        members.reverse();
        members.sort_by(|(left, _), (right, _)| left.cmp(right));
        members.dedup_by(|(left, _), (right, _)| left == right);
        Ok(Value::Object(members))
    }

    fn array(&mut self, depth: usize) -> Result<Value, ParseError> {
        self.position += 1;
        let mut items = Vec::new();
        self.skip_whitespace();
        if self.take("]") {
            return Ok(Value::Array(items));
        }
        loop {
            items.push(self.value(depth + 1)?);
            self.skip_whitespace();
            if self.take("]") {
                return Ok(Value::Array(items));
            }
            if !self.take(",") {
                return Err(self.error("expected ',' or ']'"));
            }
        }
    }

    fn string(&mut self) -> Result<String, ParseError> {
        self.position += 1;
        let mut out = String::new();
        loop {
            let start = self.position;
            while !matches!(self.peek(), None | Some(b'"' | b'\\' | 0..=0x1f)) {
                self.position += 1;
            }
            // The bytes that stop the loop are ASCII, so both ends are character boundaries.
            out.push_str(&self.text[start..self.position]);
            match self.peek() {
                Some(b'"') => {
                    self.position += 1;
                    return Ok(out);
                }
                Some(b'\\') => {
                    self.position += 1;
                    out.push(self.escape()?);
                }
                Some(_) => return Err(self.error("control character in a string")),
                None => return Err(self.error("unterminated string")),
            }
        }
    }

    fn escape(&mut self) -> Result<char, ParseError> {
        for (token, character) in [
            ("\"", '"'),
            ("\\", '\\'),
            ("/", '/'),
            ("b", '\u{8}'),
            ("f", '\u{c}'),
            ("n", '\n'),
            ("r", '\r'),
            ("t", '\t'),
        ] {
            if self.take(token) {
                return Ok(character);
            }
        }
        if !self.take("u") {
            return Err(self.error("unknown escape"));
        }
        let first = self.hex()?;
        if !(0xd800..0xdc00).contains(&first) {
            return char::from_u32(first).ok_or_else(|| self.error("unpaired surrogate"));
        }
        if !self.take("\\u") {
            return Err(self.error("unpaired surrogate"));
        }
        let second = self.hex()?;
        if !(0xdc00..0xe000).contains(&second) {
            return Err(self.error("unpaired surrogate"));
        }
        char::from_u32(0x10000 + ((first - 0xd800) << 10) + (second - 0xdc00))
            .ok_or_else(|| self.error("unpaired surrogate"))
    }

    fn hex(&mut self) -> Result<u32, ParseError> {
        let digits = self
            .text
            .get(self.position..self.position + 4)
            .filter(|digits| digits.bytes().all(|byte| byte.is_ascii_hexdigit()))
            .and_then(|digits| u32::from_str_radix(digits, 16).ok())
            .ok_or_else(|| self.error("expected four hexadecimal digits"))?;
        self.position += 4;
        Ok(digits)
    }

    fn digits(&mut self) -> bool {
        let start = self.position;
        while matches!(self.peek(), Some(b'0'..=b'9')) {
            self.position += 1;
        }
        self.position > start
    }

    fn number(&mut self) -> Result<Value, ParseError> {
        let start = self.position;
        if self.take("-") && self.take("Infinity") {
            return Ok(Value::Number("-Infinity".to_owned()));
        }
        let digits = self.position;
        // A leading zero stands alone: "01" is a 0 followed by unexpected text.
        if !self.take("0") && !self.digits() {
            return Err(self.error("expected a digit"));
        }
        let mut whole = self.position;
        if self.take(".") && !self.digits() {
            return Err(self.error("expected a digit"));
        }
        if self.take("e") || self.take("E") {
            let _ = self.take("+") || self.take("-");
            if !self.digits() {
                return Err(self.error("expected a digit"));
            }
        }
        let text = &self.text[start..self.position];
        if self.position > whole {
            // Every number of this form is one that Rust reads, too.
            let number = text.parse().map_err(|_| self.error("expected a number"))?;
            return Ok(Value::Number(python_float(number)));
        }
        whole -= digits;
        if whole > MAX_INTEGER_DIGITS {
            return Err(self.error("Exceeds the limit (4300 digits) for integers"));
        }
        // An integer has no negative zero.
        let text = if text == "-0" { "0" } else { text };
        Ok(Value::Number(text.to_owned()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn canonical(text: &str) -> String {
        parse(text).map_or_else(|error| error.to_string(), |value| value.to_canonical_json())
    }

    #[test]
    fn canonical_text_is_read_back_unchanged() {
        for text in [
            r#"{"a":[1,-2,1.5,1e+16,1e-05,NaN,Infinity,-Infinity],"b":{"":null,"c":true},"d":false}"#,
            "\"\\u0000\\b\\t\\n\\f\\r\\\"\\\\/\u{7f}\u{2028}é\u{1f600}\"",
            "123456789012345678901234567890",
            "[[],{}]",
        ] {
            assert_eq!(canonical(text), text);
        }
    }

    #[test]
    fn other_spellings_of_the_same_value_are_accepted() {
        assert_eq!(
            canonical(" { \"b\" : 1 ,\t\"a\" : [ 1 , 2 ] }\r\n"),
            r#"{"a":[1,2],"b":1}"#
        );
        assert_eq!(canonical(r#""\u00e9\/\ud83d\ude00""#), "\"é/\u{1f600}\"");
        assert_eq!(canonical(r#"{"a":1,"b":2,"a":3}"#), r#"{"a":3,"b":2}"#);
    }

    #[test]
    fn numbers_are_written_as_python_writes_them() {
        for (text, expected) in [
            ("-0", "0"),
            ("-0.0", "-0.0"),
            ("1.50", "1.5"),
            ("1E5", "100000.0"),
            ("0.0001", "0.0001"),
            ("0.00001234", "1.234e-05"),
            ("1e15", "1000000000000000.0"),
            ("-1e16", "-1e+16"),
            ("1.5e300", "1.5e+300"),
            ("1e999", "Infinity"),
            ("-1e999", "-Infinity"),
        ] {
            assert_eq!(canonical(text), expected);
        }
        let longest = "9".repeat(4300);
        assert_eq!(canonical(&longest), longest);
        assert!(canonical(&format!("-{longest}")).starts_with("-9"));
        assert!(canonical(&format!("{longest}9")).contains("Exceeds the limit"));
    }

    #[test]
    fn invalid_text_is_refused() {
        for text in [
            "",
            " ",
            "nul",
            "01",
            "1.",
            ".5",
            "-",
            "1e",
            "+1",
            "[1,]",
            "[1 2]",
            "{\"a\":1,}",
            "{\"a\" 1}",
            "{a:1}",
            "\"a",
            "\"\t\"",
            r#""\x""#,
            r#""\u12""#,
            r#""\u+123""#,
            r#""\ud800""#,
            r#""\udc00""#,
            r#""\ud800\u0041""#,
            "1 2",
        ] {
            assert!(parse(text).is_err(), "{text:?} was accepted");
        }
        assert_eq!(
            canonical("[é"),
            "not valid JSON: expected a value at column 2"
        );
    }

    #[test]
    fn nesting_has_the_same_limit_as_writing() {
        let nested = |levels: usize| "[".repeat(levels) + &"]".repeat(levels);
        assert!(parse(&nested(MAX_DEPTH + 1)).is_ok());
        assert!(parse(&nested(MAX_DEPTH + 2)).is_err());
    }
}
