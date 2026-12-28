//! The audit of a whole book, from its files.

use std::collections::HashSet;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};

use sha2::{Digest, Sha256};

use crate::chain::{self, Check};
use crate::message::Message;
use crate::record::{Kind, Record};
use crate::state::{State, Status};
use crate::store::{Error, Store, at};

/// Something that is wrong with a book.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Problem {
    /// The check that found it: `chain`, `id`, `anchor`, `evidence`, `ledger`, `operation` or `file`.
    pub check: &'static str,
    /// The record that it is about.
    pub record: Option<String>,
    /// What is wrong.
    pub message: Message,
}

/// What an audit found.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Report {
    /// The number of records read.
    pub records: usize,
    /// The newest record.
    pub head: Option<String>,
    /// Everything that is wrong.
    pub problems: Vec<Problem>,
}

impl Report {
    fn add(&mut self, check: &'static str, record: Option<&str>, message: impl Into<String>) {
        self.problems.push(Problem {
            check,
            record: record.map(str::to_owned),
            message: Message::new(message),
        });
    }
}

/// Runs every check: that all records are intact and in order, that none are missing at the end, that
/// every document has a record and the other way round, and that no rule of the ledger is broken.
///
/// # Errors
///
/// When a file or folder cannot be read. A damaged log is no error but a problem in the report.
pub fn verify(store: &Store) -> Result<Report, Error> {
    let mut report = Report::default();
    let mut state = State::default();
    let mut damage = None;
    for record in store.records()? {
        match record {
            Ok(record) => drop(state.apply(record)),
            Err(Error::Integrity(message)) => damage = Some(message),
            Err(error) => return Err(error),
        }
    }
    let records = &state.records;
    report.records = records.len();
    report.head = records.last().map(|record| record.id.clone());
    if let Some(message) = damage {
        let count = records.len();
        let message = format!(
            "{message} ({count} intact record(s) precede it; nothing after it can be read)"
        );
        report.add("file", None, message);
        return Ok(report);
    }
    for finding in chain::verify(records) {
        let check = match finding.check {
            Check::Id => "id",
            Check::Chain => "chain",
        };
        report.add(check, Some(&finding.record), finding.message);
    }
    verify_anchor(store, records, &mut report)?;
    for path in store.stray_files()? {
        let message = format!("unexpected file in the record log: {}", path.display());
        report.add("file", None, message);
    }
    for issue in state.issues.iter().filter(|issue| !issue.integrity) {
        report.problems.push(Problem {
            check: "ledger",
            record: Some(issue.record.clone()),
            message: issue.message.clone(),
        });
    }
    verify_evidence(store, &state, &mut report)?;
    for (id, operation) in state.operations.iter() {
        if operation.status() == Status::Approved {
            let message = "approved but its changes were never applied";
            report.add("operation", Some(id), message);
        }
    }
    Ok(report)
}

fn verify_anchor(store: &Store, records: &[Record], report: &mut Report) -> Result<(), Error> {
    let anchor = match store.read_anchor() {
        Ok(anchor) => anchor,
        Err(Error::Integrity(message)) => {
            report.add("anchor", None, message);
            return Ok(());
        }
        Err(error) => return Err(error),
    };
    let (Some(last), count) = (records.last(), records.len()) else {
        if let Some(anchor) = anchor {
            truncated(&anchor.id, anchor.seq, 0, report);
        }
        return Ok(());
    };
    let Some(anchor) = anchor else {
        let message = "records exist but the head anchor records/HEAD is missing";
        report.add("anchor", None, message);
        return Ok(());
    };
    let (seq, id) = (anchor.seq, anchor.id.as_str());
    let place = usize::try_from(seq).unwrap_or(0);
    if place > count {
        truncated(id, seq, count, report);
    } else if place == 0 || records[place - 1].id != id {
        let message = format!("record {seq} is not the anchored record {id}");
        report.add("anchor", Some(id), message);
    } else if place < count {
        let message = format!(
            "{} record(s) follow the anchored head {id}; a write was interrupted or records were \
             appended outside wealthbraid",
            count - place
        );
        report.add("anchor", Some(&last.id), message);
    }
    Ok(())
}

fn truncated(id: &str, seq: i64, count: usize, report: &mut Report) {
    let message = if seq < 1 {
        format!("record {seq} is not the anchored record {id}")
    } else {
        format!(
            "the log was truncated: the anchor names record {seq} ({id}) but only {count} remain"
        )
    };
    report.add("anchor", Some(id), message);
}

fn verify_evidence(store: &Store, state: &State, report: &mut Report) -> Result<(), Error> {
    let mut checked = HashSet::new();
    for (id, data) in state.evidence.iter() {
        let digest = data.get("sha256").and_then(|digest| digest.as_text());
        let digest = digest.unwrap_or_default();
        let path = store.evidence_path(digest);
        checked.extend(path.canonicalize());
        if !is_file(&path)? {
            let message = format!("blob missing: {}", store.relative(&path));
            report.add("evidence", Some(id), message);
        } else if digest_of(&path)? != digest {
            let message = "blob content does not match its digest";
            report.add("evidence", Some(id), message);
        }
    }
    // Documents of proposals that nobody has decided on are stored already.
    let proposed: HashSet<&str> = (state.operations.values())
        .filter(|operation| operation.status() == Status::Pending)
        .flat_map(|operation| &operation.changes)
        .filter(|change| change.kind == Kind::Evidence)
        .filter_map(|change| change.data.get("sha256")?.as_text())
        .collect();
    for path in files_under(&store.evidence_dir())? {
        let known = (path.canonicalize()).is_ok_and(|path| checked.contains(&path));
        if known {
            continue;
        }
        let digest = digest_of(&path)?;
        if !state.evidence_by_sha.contains(&digest) && !proposed.contains(digest.as_str()) {
            let message = format!("file without an evidence record: {}", store.relative(&path));
            report.add("evidence", None, message);
        }
    }
    Ok(())
}

fn digest_of(path: &Path) -> Result<String, Error> {
    use std::fmt::Write as _;
    let digest = Sha256::digest(fs::read(path).map_err(at(path))?);
    Ok(digest.iter().fold(String::new(), |mut text, byte| {
        // Writing to a String cannot fail.
        let _ = write!(text, "{byte:02x}");
        text
    }))
}

/// Reports whether a path leads to a file; a link that leads nowhere does not.
fn is_file(path: &Path) -> Result<bool, Error> {
    match fs::metadata(path) {
        Ok(metadata) => Ok(metadata.is_file()),
        Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => {
            Ok(false)
        }
        // What may not be looked at must not pass as checked.
        Err(error) if error.kind() == ErrorKind::PermissionDenied => Err(at(path)(error)),
        // A link that leads back to itself has no portable name here.
        Err(_) if fs::symlink_metadata(path).is_ok_and(|metadata| metadata.is_symlink()) => {
            Ok(false)
        }
        Err(error) => Err(at(path)(error)),
    }
}

/// Lists the files under a folder, also those behind links, and enters each real folder once.
fn files_under(root: &Path) -> Result<Vec<PathBuf>, Error> {
    let mut found = Vec::new();
    let mut seen = HashSet::new();
    let mut folders = Vec::new();
    if root.is_dir() {
        folders.push(root.to_owned());
    }
    while let Some(folder) = folders.pop() {
        if !seen.insert(folder.canonicalize().map_err(at(&folder))?) {
            continue;
        }
        // A folder that cannot be read must not pass as checked.
        let mut paths = fs::read_dir(&folder)
            .and_then(|items| {
                items
                    .map(|item| Ok(item?.path()))
                    .collect::<Result<Vec<_>, _>>()
            })
            .map_err(at(&folder))?;
        paths.sort();
        let (inner, files): (Vec<_>, Vec<_>) = paths.into_iter().partition(|path| path.is_dir());
        for file in files {
            if is_file(&file)? {
                found.push(file);
            }
        }
        // The last one is taken next.
        folders.extend(inner.into_iter().rev());
    }
    Ok(found)
}
