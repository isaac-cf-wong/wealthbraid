//! A decimal calculator with a line of text in and out, so that Python can check the results.

use wealthbraid_core::decimal::{Decimal, ParseError};

/// Answers `operation<TAB>number[<TAB>number]` with the result, or with `!` and the error's name.
pub fn evaluate(line: &str) -> String {
    let fields: Vec<&str> = line.split('\t').collect();
    let numbers: Result<Vec<Decimal>, ParseError> = fields[1..]
        .iter()
        .map(|text| Decimal::parse(text))
        .collect();
    let numbers = match numbers {
        Ok(numbers) => numbers,
        Err(error) => return format!("!{error:?}"),
    };
    let result = match (fields[0], numbers.as_slice()) {
        ("read", [number]) => Ok(number.clone()),
        ("neg", [number]) => number.neg(),
        ("abs", [number]) => number.abs(),
        ("add", [left, right]) => left.add(right),
        ("sub", [left, right]) => left.sub(right),
        ("mul", [left, right]) => left.mul(right),
        ("div", [left, right]) => left.div(right),
        ("cmp", [left, right]) => return format!("{:?}", left.cmp(right)),
        // The balancing tolerance: a multiple of the last decimal place.
        ("tolerance", [multiplier, number]) => {
            Decimal::power_of_ten(number.exponent()).and_then(|place| multiplier.mul(&place))
        }
        _ => panic!("not a calculation: {line}"),
    };
    match result {
        Ok(number) => number.to_string(),
        Err(error) => format!("!{error:?}"),
    }
}
