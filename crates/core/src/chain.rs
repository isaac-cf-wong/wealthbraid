//! The chain of records: each one's identifier covers its content and names the record before it.

use crate::record::Record;

/// The check that a finding belongs to.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Check {
    /// The identifier does not match the content.
    Id,
    /// The record does not follow the one before it.
    Chain,
}

/// Something wrong with one record.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Finding {
    /// The check that failed.
    pub check: Check,
    /// The record's identifier.
    pub record: String,
    /// What is wrong.
    pub message: String,
}

fn or_none(id: Option<&str>) -> &str {
    id.unwrap_or("None")
}

/// Returns the first reason why a record may not count, given the one before it in the log.
#[must_use]
pub fn integrity_problem(record: &Record, previous: Option<&Record>) -> Option<String> {
    let expected = record.expected_id();
    if record.id != expected {
        return Some(format!(
            "record content does not match its id (content hashes to {expected}); excluded"
        ));
    }
    let expected = previous.map_or(1, |previous| i128::from(previous.seq) + 1);
    if i128::from(record.seq) != expected {
        return Some(format!(
            "sequence number {}, expected {expected}; excluded",
            record.seq
        ));
    }
    let expected = previous.map(|previous| previous.id.as_str());
    if record.prev.as_deref() != expected {
        return Some(format!(
            "prev is {}, expected {}; excluded",
            or_none(record.prev.as_deref()),
            or_none(expected)
        ));
    }
    None
}

/// Checks the identifiers, sequence numbers, links and times of a whole log, in file order.
#[must_use]
pub fn verify(records: &[Record]) -> Vec<Finding> {
    let mut findings = Vec::new();
    let mut previous: Option<&Record> = None;
    for (record, position) in records.iter().zip(1_i64..) {
        let mut found = |check, message| {
            findings.push(Finding {
                check,
                record: record.id.clone(),
                message,
            });
        };
        let expected = record.expected_id();
        if record.id != expected {
            let message = format!("content does not match id (content hashes to {expected})");
            found(Check::Id, message);
        }
        if record.seq != position {
            let message = format!("sequence number {}, expected {position}", record.seq);
            found(Check::Chain, message);
        }
        let expected = previous.map(|previous| previous.id.as_str());
        if record.prev.as_deref() != expected {
            let actual = or_none(record.prev.as_deref());
            let message = format!("prev is {actual}, expected {}", or_none(expected));
            found(Check::Chain, message);
        }
        if previous.is_some_and(|previous| record.recorded_at < previous.recorded_at) {
            let message = "recorded_at is earlier than the previous record";
            found(Check::Chain, message.to_owned());
        }
        previous = Some(record);
    }
    findings
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::canonical::Value;
    use crate::record::Kind;

    fn log(length: i64) -> Vec<Record> {
        let mut records: Vec<Record> = Vec::new();
        for seq in 1..=length {
            let record = Record {
                id: String::new(),
                seq,
                prev: records.last().map(|previous| previous.id.clone()),
                kind: Kind::Note,
                recorded_at: format!("2026-01-0{seq}T00:00:00Z"),
                actor: "human:a".to_owned(),
                operation: None,
                data: Value::Object(vec![]),
                v: 1,
            };
            records.push(record.with_derived_id());
        }
        records
    }

    fn messages(records: &[Record]) -> Vec<(Check, String)> {
        let findings = verify(records).into_iter();
        findings
            .map(|finding| (finding.check, finding.message))
            .collect()
    }

    #[test]
    fn an_intact_log_has_no_findings() {
        let records = log(4);
        assert_eq!(verify(&records), []);
        for (index, record) in records.iter().enumerate() {
            let previous = index.checked_sub(1).map(|index| &records[index]);
            assert_eq!(integrity_problem(record, previous), None);
        }
    }

    #[test]
    fn changed_content_is_found() {
        let mut records = log(2);
        "human:b".clone_into(&mut records[1].actor);
        let expected = records[1].expected_id();
        assert_eq!(
            messages(&records),
            [(
                Check::Id,
                format!("content does not match id (content hashes to {expected})")
            )]
        );
        assert_eq!(
            integrity_problem(&records[1], Some(&records[0])),
            Some(format!(
                "record content does not match its id (content hashes to {expected}); excluded"
            ))
        );
    }

    #[test]
    fn a_missing_record_is_found() {
        let mut records = log(3);
        let missing = records.remove(0);
        assert_eq!(
            messages(&records),
            [
                (Check::Chain, "sequence number 2, expected 1".to_owned()),
                (
                    Check::Chain,
                    format!("prev is {}, expected None", missing.id)
                ),
                (Check::Chain, "sequence number 3, expected 2".to_owned()),
            ]
        );
        assert_eq!(
            integrity_problem(&records[0], None),
            Some("sequence number 2, expected 1; excluded".to_owned())
        );
    }

    #[test]
    fn a_wrong_link_and_an_earlier_time_are_found() {
        let mut records = log(2);
        records[1].prev = None;
        "2025-01-01T00:00:00Z".clone_into(&mut records[1].recorded_at);
        records[1] = records[1].clone().with_derived_id();
        let link = format!("prev is None, expected {}", records[0].id);
        assert_eq!(
            messages(&records),
            [
                (Check::Chain, link.clone()),
                (
                    Check::Chain,
                    "recorded_at is earlier than the previous record".to_owned()
                ),
            ]
        );
        assert_eq!(
            integrity_problem(&records[1], Some(&records[0])),
            Some(format!("{link}; excluded"))
        );
    }
}
