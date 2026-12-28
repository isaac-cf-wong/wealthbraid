//! Compares checked payloads with those of the released version 0.2.0, which used Pydantic.
//!
//! `schema_cases.txt` was recorded with version 0.2.0 and Pydantic 2.14.4. Each line has a kind of
//! record, a payload, and either `= ` and the payload as stored or `! ` and the message. It must not
//! be recorded again from newer code, which would only compare that code with itself.

use wealthbraid_core::{Kind, json, schema};

#[test]
fn payloads_are_checked_as_in_version_0_2_0() {
    let recorded = include_str!("schema_cases.txt");
    let (mut valid, mut invalid) = (0, 0);
    for case in recorded.lines() {
        let mut fields = case.splitn(3, '\t');
        let mut field = || fields.next().expect("a case has three fields");
        let (kind, payload, expected) = (field(), field(), field());
        let data = json::parse(payload).expect("a payload is JSON");
        let checked = if kind == "change" {
            schema::check_change(&data)
        } else {
            schema::check_data(Kind::from_name(kind).expect("a kind of record"), &data)
        };
        let result = match checked {
            Ok(data) => {
                valid += 1;
                format!("= {}", data.to_canonical_json())
            }
            Err(message) => {
                invalid += 1;
                format!("! {}", message.to_string().replace('\n', "\\n"))
            }
        };
        assert_eq!(result, expected, "{kind} {payload}");
    }
    assert!(
        valid > 200 && invalid > 1000,
        "{valid} valid, {invalid} invalid"
    );
}
