//! Decimal numbers that behave as Python's `decimal` module does in its default context.
//!
//! Books were written with Python's `Decimal`, and three of its properties reach the ledger: a number
//! keeps its exponent (`1.50` is not written `1.5`, and the exponent sets a balancing tolerance), a
//! result is rounded half to even at 28 significant digits, and a number may have any length when it
//! is read. Types of a fixed size have none of the three, hence this one.

use std::cmp::Ordering;
use std::fmt;

/// The significant digits a result keeps.
const PRECISION: usize = 28;
/// The largest exponent of a result's first digit.
const MAX_EXPONENT: i64 = 999_999;
/// The smallest exponent of a result's last digit.
const MIN_LAST_EXPONENT: i64 = -1_000_026;
/// The bounds on a number that is read, which is never rounded.
const MAX_READ_EXPONENT: i128 = 999_999_999_999_999_999;
const MIN_READ_LAST_EXPONENT: i128 = -1_999_999_999_999_999_997;

/// The first character of every run of ten decimal digits outside ASCII.
const DIGIT_ZEROS: &[u32] = &[
    0x660, 0x6F0, 0x7C0, 0x966, 0x9E6, 0xA66, 0xAE6, 0xB66, 0xBE6, 0xC66, 0xCE6, 0xD66, 0xDE6,
    0xE50, 0xED0, 0xF20, 0x1040, 0x1090, 0x17E0, 0x1810, 0x1946, 0x19D0, 0x1A80, 0x1A90, 0x1B50,
    0x1BB0, 0x1C40, 0x1C50, 0xA620, 0xA8D0, 0xA900, 0xA9D0, 0xA9F0, 0xAA50, 0xABF0, 0xFF10,
    0x104A0, 0x10D30, 0x10D40, 0x11066, 0x110F0, 0x11136, 0x111D0, 0x112F0, 0x11450, 0x114D0,
    0x11650, 0x116C0, 0x116D0, 0x116DA, 0x11730, 0x118E0, 0x11950, 0x11BF0, 0x11C50, 0x11D50,
    0x11DA0, 0x11F50, 0x16130, 0x16A60, 0x16AC0, 0x16B50, 0x16D70, 0x1CCF0, 0x1D7CE, 0x1D7D8,
    0x1D7E2, 0x1D7EC, 0x1D7F6, 0x1E140, 0x1E2F0, 0x1E4F0, 0x1E5F1, 0x1E950, 0x1FBF0,
];

/// A finite decimal number: `digits * 10^exponent`, with a sign that zero has as well.
///
/// Equality and order are by value, so `1.0` equals `1.00`; the text tells them apart.
#[derive(Clone, Debug)]
pub struct Decimal {
    negative: bool,
    /// Digits from the most significant one, without leading zeros; zero is a single `0`.
    digits: Vec<u8>,
    exponent: i64,
}

/// Why a text is not a [`Decimal`].
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ParseError {
    /// The text is no number, or its exponent is out of range.
    NotANumber,
    /// The text is an infinity or a `NaN`.
    NotFinite,
}

/// Why an operation has no result. Python raises the exception of the same name.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ArithmeticError {
    /// The result is too large.
    Overflow,
    /// The divisor is zero.
    DivisionByZero,
    /// The operation is undefined, such as zero divided by zero.
    InvalidOperation,
}

type Result<T> = std::result::Result<T, ArithmeticError>;

impl Decimal {
    /// Zero, with the exponent 0.
    #[must_use]
    pub fn zero() -> Self {
        Self::small(0)
    }

    /// One, with the exponent 0.
    #[must_use]
    pub fn one() -> Self {
        Self::small(1)
    }

    fn small(digit: u8) -> Self {
        Self {
            negative: false,
            digits: vec![digit],
            exponent: 0,
        }
    }

    /// Reads a number as `Decimal(text)` does: exactly, whatever its length.
    ///
    /// Space around the number, underscores and the decimal digits of any script are accepted.
    ///
    /// # Errors
    ///
    /// When the text is not a finite number.
    pub fn parse(text: &str) -> std::result::Result<Self, ParseError> {
        let ascii = to_ascii(text).ok_or(ParseError::NotANumber)?;
        let (negative, unsigned) = split_sign(ascii.as_bytes());
        if is_special(unsigned) {
            return Err(ParseError::NotFinite);
        }
        let (number, exponent) = match unsigned.iter().position(|byte| matches!(byte, b'e' | b'E'))
        {
            Some(at) => (&unsigned[..at], read_exponent(&unsigned[at + 1..])?),
            None => (unsigned, 0),
        };
        let (whole, fraction) = match number.iter().position(|&byte| byte == b'.') {
            Some(at) => (&number[..at], &number[at + 1..]),
            None => (number, &[][..]),
        };
        if whole.len() + fraction.len() == 0
            || !whole.iter().chain(fraction).all(u8::is_ascii_digit)
        {
            return Err(ParseError::NotANumber);
        }
        let digits = without_leading_zeros(
            whole
                .iter()
                .chain(fraction)
                .map(|byte| byte - b'0')
                .collect(),
        );
        let last = exponent - i128::from(signed(fraction.len()));
        let first = last + i128::from(signed(digits.len())) - 1;
        if first > MAX_READ_EXPONENT || last < MIN_READ_LAST_EXPONENT {
            return Err(ParseError::NotANumber);
        }
        Ok(Self {
            negative,
            digits,
            exponent: i64::try_from(last).map_err(|_| ParseError::NotANumber)?,
        })
    }

    /// Returns the exponent of the last digit; `1.50` has -2.
    #[must_use]
    pub fn exponent(&self) -> i64 {
        self.exponent
    }

    /// Reports whether the number is zero, of either sign.
    #[must_use]
    pub fn is_zero(&self) -> bool {
        self.digits == [0]
    }

    /// Reports whether the number is less than zero.
    #[must_use]
    pub fn is_negative(&self) -> bool {
        self.negative && !self.is_zero()
    }

    /// Returns `self + other`.
    ///
    /// # Errors
    ///
    /// When the result is too large.
    pub fn add(&self, other: &Self) -> Result<Self> {
        self.add_signed(other, other.negative)
    }

    /// Returns `self - other`.
    ///
    /// # Errors
    ///
    /// When the result is too large.
    pub fn sub(&self, other: &Self) -> Result<Self> {
        self.add_signed(other, !other.negative)
    }

    fn add_signed(&self, other: &Self, other_negative: bool) -> Result<Self> {
        let (mut high, mut low) = (
            (self.negative, self.digits.clone(), self.exponent),
            (other_negative, other.digits.clone(), other.exponent),
        );
        if high.2 < low.2 {
            std::mem::swap(&mut high, &mut low);
        }
        if high.1 != [0] {
            // A number far below the last digit that counts can only decide the rounding, so a single
            // digit stands in for it. This keeps 1E+900000 + 1 from needing 900,000 digits.
            let kept = (signed(high.1.len()) - signed(PRECISION) - 1).min(0);
            let floor = high.2 - 1 + kept;
            if low.2 + signed(low.1.len()) - 1 < floor {
                low.1 = vec![u8::from(low.1 != [0])];
                low.2 = floor;
            }
            let shift = usize::try_from(high.2 - low.2).unwrap_or(0);
            high.1.resize(high.1.len() + shift, 0);
        }
        let exponent = low.2;
        let (negative, digits) = if high.0 == low.0 {
            (high.0, add_digits(&high.1, &low.1))
        } else {
            match compare_digits(&high.1, &low.1) {
                Ordering::Greater => (high.0, subtract_digits(&high.1, &low.1)),
                Ordering::Less => (low.0, subtract_digits(&low.1, &high.1)),
                Ordering::Equal => (false, vec![0]),
            }
        };
        Self {
            negative,
            digits,
            exponent,
        }
        .rounded()
    }

    /// Returns `self * other`.
    ///
    /// # Errors
    ///
    /// When the result is too large.
    pub fn mul(&self, other: &Self) -> Result<Self> {
        Self {
            negative: self.negative != other.negative,
            digits: multiply_digits(&self.digits, &other.digits),
            exponent: self.exponent.saturating_add(other.exponent),
        }
        .rounded()
    }

    /// Returns `self / other`.
    ///
    /// # Errors
    ///
    /// When `other` is zero, or the result is too large.
    pub fn div(&self, other: &Self) -> Result<Self> {
        if other.is_zero() {
            return Err(if self.is_zero() {
                ArithmeticError::InvalidOperation
            } else {
                ArithmeticError::DivisionByZero
            });
        }
        let negative = self.negative != other.negative;
        let ideal = self.exponent.saturating_sub(other.exponent);
        if self.is_zero() {
            return Self {
                negative,
                digits: vec![0],
                exponent: ideal,
            }
            .rounded();
        }
        // Long division, for one digit more than a result keeps.
        let steps = other.digits.len() + PRECISION + 1;
        let mut quotient = Vec::with_capacity(steps);
        let mut remainder = vec![0];
        for step in 0..steps {
            remainder.push(self.digits.get(step).copied().unwrap_or(0));
            remainder = without_leading_zeros(remainder);
            let mut digit = 0;
            while compare_digits(&remainder, &other.digits) != Ordering::Less {
                remainder = subtract_digits(&remainder, &other.digits);
                digit += 1;
            }
            quotient.push(digit);
        }
        let mut digits = without_leading_zeros(quotient);
        let shift = signed(steps) - signed(self.digits.len());
        let mut exponent = ideal.saturating_sub(shift);
        let exact = remainder == [0] && self.digits.iter().skip(steps).all(|&digit| digit == 0);
        if exact {
            while exponent < ideal && digits.len() > 1 && digits.last() == Some(&0) {
                digits.pop();
                exponent += 1;
            }
        } else if let Some(last) = digits.last_mut() {
            // Marks an inexact result, so that rounding does not take it for a tie.
            if *last == 0 || *last == 5 {
                *last += 1;
            }
        }
        Self {
            negative,
            digits,
            exponent,
        }
        .rounded()
    }

    /// Returns `-self`, rounded as every result is; zero has no sign afterwards.
    ///
    /// # Errors
    ///
    /// When the result is too large.
    pub fn neg(&self) -> Result<Self> {
        Self {
            negative: !self.negative && !self.is_zero(),
            ..self.clone()
        }
        .rounded()
    }

    /// Returns the absolute value, rounded as every result is.
    ///
    /// # Errors
    ///
    /// When the result is too large.
    pub fn abs(&self) -> Result<Self> {
        Self {
            negative: false,
            ..self.clone()
        }
        .rounded()
    }

    /// Returns `Decimal(1).scaleb(exponent)`, a one at the given place.
    ///
    /// # Errors
    ///
    /// When the exponent is out of range.
    pub fn power_of_ten(exponent: i64) -> Result<Self> {
        let limit = 2 * (MAX_EXPONENT + signed(PRECISION));
        if !(-limit..=limit).contains(&exponent) {
            return Err(ArithmeticError::InvalidOperation);
        }
        Self {
            exponent,
            ..Self::one()
        }
        .rounded()
    }

    /// Returns the exponent of the first digit.
    fn first_exponent(&self) -> i64 {
        self.exponent + signed(self.digits.len()) - 1
    }

    /// Brings an exact result into the range and precision of results.
    fn rounded(mut self) -> Result<Self> {
        if self.is_zero() {
            self.exponent = self.exponent.clamp(MIN_LAST_EXPONENT, MAX_EXPONENT);
            return Ok(self);
        }
        if self.first_exponent() > MAX_EXPONENT {
            return Err(ArithmeticError::Overflow);
        }
        let excess = (signed(self.digits.len()) - signed(PRECISION))
            .max(MIN_LAST_EXPONENT.saturating_sub(self.exponent));
        if excess <= 0 {
            return Ok(self);
        }
        let length = self.digits.len();
        self.exponent += excess;
        let kept = usize::try_from(signed(length) - excess).ok();
        let round_up = kept.is_some_and(|kept| {
            let odd = kept > 0 && self.digits[kept - 1] % 2 == 1;
            let rest_is_zero = self.digits[kept + 1..].iter().all(|&digit| digit == 0);
            match self.digits[kept].cmp(&5) {
                Ordering::Less => false,
                Ordering::Greater => true,
                Ordering::Equal => odd || !rest_is_zero,
            }
        });
        self.digits.truncate(kept.unwrap_or(0));
        if self.digits.is_empty() {
            self.digits.push(0);
        }
        if round_up {
            self.digits = add_digits(&self.digits, &[1]);
            if self.digits.len() > PRECISION {
                self.digits.pop();
                self.exponent += 1;
            }
        }
        if self.first_exponent() > MAX_EXPONENT {
            return Err(ArithmeticError::Overflow);
        }
        Ok(self)
    }
}

impl fmt::Display for Decimal {
    /// Writes the number as `str()` does, with an exponent only where Python uses one.
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        let digits: String = self
            .digits
            .iter()
            .map(|&digit| char::from(b'0' + digit))
            .collect();
        if self.negative {
            formatter.write_str("-")?;
        }
        let whole = self.exponent + signed(digits.len());
        if self.exponent <= 0 && whole > -6 {
            return match usize::try_from(whole) {
                Ok(whole) if whole == digits.len() => formatter.write_str(&digits),
                Ok(whole) if whole > 0 => {
                    write!(formatter, "{}.{}", &digits[..whole], &digits[whole..])
                }
                _ => {
                    let zeros = usize::try_from(-whole).unwrap_or(0);
                    write!(formatter, "0.{}{digits}", "0".repeat(zeros))
                }
            };
        }
        formatter.write_str(&digits[..1])?;
        if digits.len() > 1 {
            write!(formatter, ".{}", &digits[1..])?;
        }
        write!(formatter, "E{:+}", whole - 1)
    }
}

impl PartialEq for Decimal {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for Decimal {}

impl PartialOrd for Decimal {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Decimal {
    fn cmp(&self, other: &Self) -> Ordering {
        let sign = |number: &Self| match (number.is_zero(), number.negative) {
            (true, _) => 0,
            (false, true) => -1,
            (false, false) => 1,
        };
        let by_sign = sign(self).cmp(&sign(other));
        if by_sign != Ordering::Equal || self.is_zero() {
            return by_sign;
        }
        let by_size = self
            .first_exponent()
            .cmp(&other.first_exponent())
            .then_with(|| compare_fractions(&self.digits, &other.digits));
        if self.negative {
            by_size.reverse()
        } else {
            by_size
        }
    }
}

/// Returns the value of a decimal digit of any script.
pub(crate) fn digit_value(character: char) -> Option<u32> {
    if character.is_ascii() {
        return character.to_digit(10);
    }
    let code = u32::from(character);
    let zero = DIGIT_ZEROS[..DIGIT_ZEROS.partition_point(|&zero| zero <= code)].last()?;
    Some(code - zero).filter(|&value| value < 10)
}

/// Reduces a text to ASCII as `Decimal` does before it reads a number.
fn to_ascii(text: &str) -> Option<String> {
    text.trim_matches(is_python_space)
        .chars()
        .filter(|&character| character != '_')
        .map(|character| {
            if character.is_ascii() {
                return Some(character);
            }
            char::from_digit(digit_value(character)?, 10)
        })
        .collect()
}

/// Reports whether `str.isspace` holds; Python counts four control characters that Unicode does not.
fn is_python_space(character: char) -> bool {
    character.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&character)
}

fn is_special(unsigned: &[u8]) -> bool {
    let lower = unsigned.to_ascii_lowercase();
    if lower == b"inf" || lower == b"infinity" {
        return true;
    }
    lower
        .strip_prefix(b"s")
        .unwrap_or(&lower)
        .strip_prefix(b"nan")
        .is_some_and(|payload| payload.iter().all(u8::is_ascii_digit))
}

/// Splits a sign off, and reports whether it is a minus.
fn split_sign(text: &[u8]) -> (bool, &[u8]) {
    match text.split_first() {
        Some((b'-', rest)) => (true, rest),
        Some((b'+', rest)) => (false, rest),
        _ => (false, text),
    }
}

fn read_exponent(text: &[u8]) -> std::result::Result<i128, ParseError> {
    let (negative, digits) = split_sign(text);
    if digits.is_empty() || !digits.iter().all(u8::is_ascii_digit) {
        return Err(ParseError::NotANumber);
    }
    // Far out of range already, so capping it changes nothing.
    let size = digits.iter().fold(0_i128, |size, byte| {
        (size * 10 + i128::from(byte - b'0')).min(1 << 100)
    });
    Ok(if negative { -size } else { size })
}

/// Turns a count of digits, which always fits, into the type of exponents.
fn signed(count: usize) -> i64 {
    i64::try_from(count).unwrap_or(i64::MAX)
}

fn without_leading_zeros(mut digits: Vec<u8>) -> Vec<u8> {
    let zeros = digits.iter().take_while(|&&digit| digit == 0).count();
    digits.drain(..zeros.min(digits.len().saturating_sub(1)));
    digits
}

/// Compares two whole numbers without leading zeros.
fn compare_digits(left: &[u8], right: &[u8]) -> Ordering {
    left.len().cmp(&right.len()).then_with(|| left.cmp(right))
}

/// Compares digits that start at the same place; missing ones at the end are zeros.
fn compare_fractions(left: &[u8], right: &[u8]) -> Ordering {
    let common = left.len().min(right.len());
    left[..common].cmp(&right[..common]).then_with(|| {
        let more = |rest: &[u8]| rest.iter().any(|&digit| digit != 0);
        more(&left[common..]).cmp(&more(&right[common..]))
    })
}

fn add_digits(left: &[u8], right: &[u8]) -> Vec<u8> {
    let length = left.len().max(right.len());
    let mut sum = vec![0; length + 1];
    let mut carry = 0;
    let (mut left, mut right) = (left.iter().rev(), right.iter().rev());
    for place in sum.iter_mut().rev() {
        let total = left.next().unwrap_or(&0) + right.next().unwrap_or(&0) + carry;
        *place = total % 10;
        carry = total / 10;
    }
    without_leading_zeros(sum)
}

/// Subtracts a whole number from one that is not smaller.
fn subtract_digits(left: &[u8], right: &[u8]) -> Vec<u8> {
    let mut difference = left.to_vec();
    let mut borrow = 0;
    let mut right = right.iter().rev();
    for place in difference.iter_mut().rev() {
        let taken = right.next().unwrap_or(&0) + borrow;
        borrow = u8::from(*place < taken);
        *place = *place + 10 * borrow - taken;
    }
    without_leading_zeros(difference)
}

fn multiply_digits(left: &[u8], right: &[u8]) -> Vec<u8> {
    let mut product = vec![0_u8; left.len() + right.len()];
    for (offset, &digit) in left.iter().rev().enumerate() {
        let mut carry = 0;
        let end = product.len() - offset;
        let mut right = right.iter().rev();
        for place in product[..end].iter_mut().rev() {
            let total = match right.next() {
                Some(other) => *place + digit * other + carry,
                None if carry == 0 => break,
                None => *place + carry,
            };
            *place = total % 10;
            carry = total / 10;
        }
    }
    without_leading_zeros(product)
}
