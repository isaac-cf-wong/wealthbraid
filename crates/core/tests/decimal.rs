//! Compares decimal calculations with results recorded from Python's `decimal` module.
//!
//! `compare_decimals.py --record` writes the recorded ones; without the option it compares any
//! number of new random ones.

mod calculator;

#[test]
fn calculations_match_python() {
    let recorded = include_str!("decimal_cases.txt");
    let mut count = 0;
    for case in recorded.lines() {
        let (calculation, expected) = case.split_once(" = ").expect("a case has a result");
        assert_eq!(calculator::evaluate(calculation), expected, "{calculation}");
        count += 1;
    }
    assert!(count > 3000, "only {count} cases");
}
