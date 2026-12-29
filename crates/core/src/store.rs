//! The append-only record log and the evidence files of a book.
//!
//! ```text
//! records/2026/09.jsonl            log segments, one record per line
//! records/HEAD                     anchor: sequence number and id of the newest record
//! evidence/sha256/ab/abcdef…       documents, named by digest
//! .wealthbraid/lock                the write lock
//! ```
//!
//! An append writes all its records in one go, flushes them to disk, and then moves the anchor. The
//! anchor shows when records were deleted from the end of the log, which the chain of identifiers
//! cannot. Nothing here changes or deletes a record or a document.

use std::collections::HashSet;
use std::fmt::Write as _;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead as _, BufReader, ErrorKind, Write as _};
use std::path::{Component, Path, PathBuf};

use sha2::{Digest as _, Sha256};

use crate::canonical::Value;
use crate::json::parse;
use crate::lock;
use crate::record::{Kind, Record, SCHEMA_VERSION};

/// What went wrong with a book.
#[derive(Debug)]
pub enum Error {
    /// The files are corrupt or inconsistent.
    Integrity(String),
    /// Another writer holds the lock.
    Conflict(String),
    /// A document is not stored.
    NotFound(String),
    /// An argument has the wrong form.
    Invalid(String),
    /// The operating system refused to read or write a path.
    Io(PathBuf, io::Error),
}

impl std::fmt::Display for Error {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Integrity(message)
            | Self::Conflict(message)
            | Self::NotFound(message)
            | Self::Invalid(message) => formatter.write_str(message),
            Self::Io(path, error) => write!(formatter, "{}: {error}", path.display()),
        }
    }
}

impl std::error::Error for Error {}

/// The result of an operation on a book.
pub type Result<T> = std::result::Result<T, Error>;

/// Adds the path to an input or output error.
pub(crate) fn at(path: &Path) -> impl FnOnce(io::Error) -> Error + '_ {
    move |error| Error::Io(path.to_owned(), error)
}

/// The newest record, as the anchor names it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Anchor {
    /// Its sequence number.
    pub seq: i64,
    /// Its identifier.
    pub id: String,
}

/// The files of one book.
#[derive(Clone, Debug)]
pub struct Store {
    root: PathBuf,
}

impl Store {
    /// Opens the store of the book in a folder. Nothing is read yet.
    #[must_use]
    pub fn new(root: PathBuf) -> Self {
        Self { root }
    }

    /// The folder of the log.
    #[must_use]
    pub fn records_dir(&self) -> PathBuf {
        self.root.join("records")
    }

    /// The folder of the documents.
    #[must_use]
    pub fn evidence_dir(&self) -> PathBuf {
        self.root.join("evidence")
    }

    /// The anchor file.
    #[must_use]
    pub fn anchor_path(&self) -> PathBuf {
        self.records_dir().join("HEAD")
    }

    /// Where the document with a digest is stored, whether or not it exists.
    #[must_use]
    pub fn evidence_path(&self, sha256: &str) -> PathBuf {
        self.evidence_dir()
            .join("sha256")
            .join(sha256.chars().take(2).collect::<String>())
            .join(sha256)
    }

    fn lock_path(&self) -> PathBuf {
        self.root.join(".wealthbraid").join("lock")
    }

    /// Shows a path in the book without the folder of the book.
    pub(crate) fn relative<'a>(&self, path: &'a Path) -> std::path::Display<'a> {
        path.strip_prefix(&self.root).unwrap_or(path).display()
    }

    /// The segments of the log, in the order of the chain.
    ///
    /// # Errors
    ///
    /// When a folder cannot be read.
    pub fn segments(&self) -> Result<Vec<PathBuf>> {
        let mut segments = Vec::new();
        for year in entries(&self.records_dir())? {
            if !is_number(&name(&year), 4) || !is_dir(&year)? {
                continue;
            }
            segments.extend(entries(&year)?.into_iter().filter(|path| {
                name(path)
                    .strip_suffix(".jsonl")
                    .is_some_and(|month| is_number(month, 2))
            }));
        }
        segments.sort();
        Ok(segments)
    }

    /// The files under `records/` that are neither segments nor the anchor, relative to the book.
    ///
    /// # Errors
    ///
    /// When a folder cannot be read.
    pub fn stray_files(&self) -> Result<Vec<PathBuf>> {
        let mut expected = self.segments()?;
        expected.push(self.anchor_path());
        let mut stray = Vec::new();
        let records = self.records_dir();
        let mut folders = vec![records.clone()];
        while let Some(folder) = folders.pop() {
            for path in entries(&folder)? {
                if is_dir(&path)? {
                    // A link to a folder is not followed, as it could lead back here, unless the
                    // log is read through it.
                    let year = folder == records && is_number(&name(&path), 4);
                    if year || !path.is_symlink() {
                        folders.push(path);
                    }
                } else if is_file(&path)? && !expected.contains(&path) {
                    stray.push(
                        path.strip_prefix(&self.root)
                            .map_or_else(|_| path.clone(), Path::to_path_buf),
                    );
                }
            }
        }
        stray.sort();
        Ok(stray)
    }

    /// Reads the anchor, if one has been written. Its fields must have the types that the store
    /// writes: a `seq` in quotes, which version 0.2.0 let pass, is refused.
    ///
    /// # Errors
    ///
    /// When the anchor exists but cannot be read.
    pub fn read_anchor(&self) -> Result<Option<Anchor>> {
        let path = self.anchor_path();
        if !is_file(&path)? {
            return Ok(None);
        }
        let bytes = fs::read(&path).map_err(at(&path))?;
        parse_anchor(&bytes).map(Some).map_err(|message| {
            Error::Integrity(format!("{} is unreadable: {message}", self.relative(&path)))
        })
    }

    fn write_anchor(&self, record: &Record) -> Result<()> {
        let path = self.anchor_path();
        // The spaces are what Python's json module writes. An identifier needs no escapes.
        let text = format!("{{\"seq\": {}, \"id\": \"{}\"}}\n", record.seq, record.id);
        replace(&path, text.as_bytes())?;
        flush_folder(&self.records_dir())
    }

    /// Reads the log from its start.
    ///
    /// # Errors
    ///
    /// When a folder cannot be read. Errors in the segments come from the reader.
    pub fn records(&self) -> Result<Reader> {
        Ok(Reader {
            store: self.clone(),
            segments: self.segments()?.into_iter(),
            current: None,
            location: String::new(),
            failed: false,
        })
    }

    /// Reads the newest record of the log, if there is one.
    ///
    /// # Errors
    ///
    /// When the last line cannot be read as a record.
    pub fn head(&self) -> Result<Option<Record>> {
        Ok(self.located_head()?.map(|(_, record)| record))
    }

    /// Reads the newest record together with the segment that holds it, as a path in the book.
    ///
    /// # Errors
    ///
    /// When the last line cannot be read as a record.
    pub fn located_head(&self) -> Result<Option<(String, Record)>> {
        for segment in self.segments()?.iter().rev() {
            let bytes = fs::read(segment).map_err(at(segment))?;
            let last = bytes
                .split_inclusive(|byte| *byte == b'\n')
                .rev()
                .find(|line| !is_blank(line));
            if let Some(line) = last {
                let place = self.relative(segment).to_string();
                return match parse_line(line) {
                    Ok(record) => Ok(Some((place, record))),
                    Err(message) => Err(unreadable_head(&place, &message)),
                };
            }
        }
        Ok(None)
    }

    /// Takes the write lock. It stays taken until [`Store::unlock`].
    ///
    /// # Errors
    ///
    /// When another live process holds the lock.
    pub fn lock(&self) -> Result<()> {
        let path = self.lock_path();
        create_parent(&path)?;
        lock::acquire(&path)
    }

    /// Releases the write lock, if this process still holds it.
    ///
    /// # Errors
    ///
    /// When the lock file cannot be removed.
    pub fn unlock(&self) -> Result<()> {
        lock::release(&self.lock_path())
    }

    /// Starts collecting records that follow the newest one. The caller holds the lock until
    /// [`Pending::commit`].
    ///
    /// # Errors
    ///
    /// When the newest record cannot be read.
    pub fn begin(&self, recorded_at: String) -> Result<Pending> {
        let head = self.head()?;
        Ok(Pending {
            store: self.clone(),
            recorded_at,
            seq: head.as_ref().map_or(0, |record| record.seq),
            prev: head.map(|record| record.id),
            records: Vec::new(),
        })
    }

    /// The segment that new records go to: the one of the month, but never one before the newest
    /// segment, so that the order of the files stays the order of the chain when the clock goes back.
    fn segment_for(&self, recorded_at: &str) -> Result<PathBuf> {
        let (Some(year), Some(month)) = (
            recorded_at.get(..4).filter(|year| is_number(year, 4)),
            recorded_at.get(5..7).filter(|month| is_number(month, 2)),
        ) else {
            return Err(Error::Invalid(format!(
                "not a timestamp of the form 2026-09-16T12:00:00Z: '{recorded_at}'"
            )));
        };
        let segment = self.records_dir().join(year).join(format!("{month}.jsonl"));
        Ok(match self.segments()?.pop() {
            Some(newest) if newest > segment => newest,
            _ => segment,
        })
    }

    /// Stores a document and returns its digest. Storing the same bytes again changes nothing.
    ///
    /// # Errors
    ///
    /// When other bytes already occupy the digest's path, or writing fails.
    pub fn put_evidence(&self, content: &[u8]) -> Result<String> {
        let digest = sha256(content);
        let path = self.evidence_path(&digest);
        if path.exists() {
            if digest_of(&path)? != digest {
                return Err(Error::Integrity(format!(
                    "Evidence blob {digest} is corrupt on disk"
                )));
            }
            return Ok(digest);
        }
        create_parent(&path)?;
        replace(&path, content)?;
        make_read_only(&path)?;
        Ok(digest)
    }

    /// Reads a document.
    ///
    /// # Errors
    ///
    /// When no document with that digest is stored.
    pub fn read_evidence(&self, sha256: &str) -> Result<Vec<u8>> {
        let path = self.evidence_path(sha256);
        if !path.is_file() {
            return Err(Error::NotFound(format!(
                "Evidence blob not found: {sha256}"
            )));
        }
        fs::read(&path).map_err(at(&path))
    }
}

/// Reads the records of a log one by one, and ends after the first error.
#[derive(Debug)]
pub struct Reader {
    store: Store,
    segments: std::vec::IntoIter<PathBuf>,
    current: Option<(PathBuf, BufReader<File>, usize)>,
    location: String,
    failed: bool,
}

/// The error for a newest record that cannot be read.
#[must_use]
pub fn unreadable_head(place: &str, message: &dyn std::fmt::Display) -> Error {
    Error::Integrity(format!("{place}: unreadable last record: {message}"))
}

impl Reader {
    /// The file and line of the record read last, such as `records/2026/09.jsonl:3`.
    #[must_use]
    pub fn location(&self) -> &str {
        &self.location
    }

    fn read(&mut self) -> Result<Option<Record>> {
        loop {
            let Some((segment, file, number)) = &mut self.current else {
                let Some(segment) = self.segments.next() else {
                    return Ok(None);
                };
                let file = File::open(&segment).map_err(at(&segment))?;
                self.current = Some((segment, BufReader::new(file), 0));
                continue;
            };
            let mut line = Vec::new();
            if file.read_until(b'\n', &mut line).map_err(at(segment))? == 0 {
                self.current = None;
                continue;
            }
            *number += 1;
            if is_blank(&line) {
                continue;
            }
            self.location = format!("{}:{number}", self.store.relative(segment));
            return parse_line(&line)
                .map(Some)
                .map_err(|message| Error::Integrity(format!("{}: {message}", self.location)));
        }
    }
}

impl Iterator for Reader {
    type Item = Result<Record>;

    fn next(&mut self) -> Option<Self::Item> {
        if self.failed {
            return None;
        }
        let item = self.read().transpose();
        self.failed = matches!(item, Some(Err(_)));
        item
    }
}

/// Records staged for one append to the log.
#[derive(Debug)]
pub struct Pending {
    store: Store,
    recorded_at: String,
    seq: i64,
    prev: Option<String>,
    records: Vec<Record>,
}

impl Pending {
    /// Stages a record that follows the one staged before it, and returns it.
    ///
    /// # Errors
    ///
    /// When the data is nested too deeply to be read back, or the log is full. Nothing is staged then.
    pub fn add(
        &mut self,
        kind: Kind,
        actor: String,
        operation: Option<String>,
        data: Value,
    ) -> Result<Record> {
        // The data sits one level below the record.
        if !data.fits(1) {
            return Err(Error::Invalid("the data is nested too deeply".to_owned()));
        }
        self.seq = self.seq.checked_add(1).ok_or_else(|| {
            Error::Invalid("the log has reached the highest sequence number".to_owned())
        })?;
        let record = Record {
            id: String::new(),
            seq: self.seq,
            prev: self.prev.take(),
            kind,
            recorded_at: self.recorded_at.clone(),
            actor,
            operation,
            data,
            v: SCHEMA_VERSION,
        }
        .with_derived_id();
        self.prev = Some(record.id.clone());
        self.records.push(record.clone());
        Ok(record)
    }

    /// Appends the staged records to the log and moves the anchor.
    ///
    /// # Errors
    ///
    /// When writing fails, or the timestamp names no month.
    pub fn commit(&self) -> Result<()> {
        let Some(last) = self.records.last() else {
            return Ok(());
        };
        let segment = self.store.segment_for(&self.recorded_at)?;
        let created = !segment.exists();
        if created {
            create_parent(&segment)?;
            flush_folder(&self.store.records_dir())?;
        }
        let mut lines = String::new();
        for record in &self.records {
            lines.push_str(&record.to_line());
            lines.push('\n');
        }
        let mut file = OpenOptions::new()
            .append(true)
            .create(true)
            .open(&segment)
            .map_err(at(&segment))?;
        file.write_all(lines.as_bytes()).map_err(at(&segment))?;
        flush(&file).map_err(at(&segment))?;
        if let Some(folder) = segment.parent().filter(|_| created) {
            flush_folder(folder)?;
        }
        self.store.write_anchor(last)
    }
}

/// What a path leads to, or `None` when it leads nowhere.
///
/// The tests of [`Path`] also say no to what may not be looked at, which would then pass as checked.
fn target(path: &Path) -> Result<Option<fs::Metadata>> {
    match fs::metadata(path) {
        Ok(metadata) => Ok(Some(metadata)),
        Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::NotADirectory) => {
            Ok(None)
        }
        Err(error) if error.kind() == ErrorKind::PermissionDenied => Err(at(path)(error)),
        // The system may use the same error for a loop and for a chain that is too long for it.
        Err(_) if leads_back(path) => Ok(None),
        Err(error) => Err(at(path)(error)),
    }
}

/// The most links that are followed to tell a loop from a long chain; systems give up far earlier.
const MOST_LINKS: usize = 1000;

/// Reports whether following a path needs a link that is being followed already.
fn leads_back(path: &Path) -> bool {
    /// Finds the place of a path without links, or says whether a loop is why there is none.
    fn follow(
        path: &Path,
        open: &mut HashSet<PathBuf>,
        left: &mut usize,
    ) -> std::result::Result<PathBuf, bool> {
        let mut place = PathBuf::new();
        for part in path.components() {
            if part == Component::ParentDir {
                place.pop();
                continue;
            }
            place.push(part);
            if let Ok(next) = fs::read_link(&place) {
                *left = left.checked_sub(1).ok_or(false)?;
                let link = place.clone();
                if !open.insert(link.clone()) {
                    return Err(true);
                }
                place.pop();
                place = follow(&place.join(next), open, left)?;
                open.remove(&link);
            }
        }
        Ok(place)
    }

    std::path::absolute(path)
        .is_ok_and(|path| follow(&path, &mut HashSet::new(), &mut { MOST_LINKS }) == Err(true))
}

/// Reports whether a path leads to a file; a link that leads nowhere does not.
pub(crate) fn is_file(path: &Path) -> Result<bool> {
    Ok(target(path)?.is_some_and(|metadata| metadata.is_file()))
}

/// Reports whether a path leads to a folder; a link that leads nowhere does not.
pub(crate) fn is_dir(path: &Path) -> Result<bool> {
    Ok(target(path)?.is_some_and(|metadata| metadata.is_dir()))
}

/// The paths in a folder; none when there is no such folder.
fn entries(folder: &Path) -> Result<Vec<PathBuf>> {
    if !is_dir(folder)? {
        return Ok(Vec::new());
    }
    fs::read_dir(folder)
        .and_then(|entries| {
            entries
                .map(|entry| entry.map(|entry| entry.path()))
                .collect()
        })
        .map_err(at(folder))
}

fn name(path: &Path) -> std::borrow::Cow<'_, str> {
    path.file_name().unwrap_or_default().to_string_lossy()
}

fn is_number(text: &str, digits: usize) -> bool {
    text.len() == digits && text.bytes().all(|byte| byte.is_ascii_digit())
}

/// Reports whether a line holds nothing. Version 0.2.0 also skipped lines of other white space, such
/// as no-break spaces. The store never writes one, so it is damage, and refused on purpose.
fn is_blank(line: &[u8]) -> bool {
    line.iter().all(u8::is_ascii_whitespace)
}

fn parse_line(line: &[u8]) -> std::result::Result<Record, String> {
    if !line.ends_with(b"\n") {
        return Err("truncated record (no trailing newline)".to_owned());
    }
    let text = std::str::from_utf8(line).map_err(|error| error.to_string())?;
    let value = parse(text).map_err(|error| error.to_string())?;
    Record::from_value(value).map_err(|error| error.to_string())
}

fn parse_anchor(bytes: &[u8]) -> std::result::Result<Anchor, String> {
    let text = std::str::from_utf8(bytes).map_err(|error| error.to_string())?;
    let Value::Object(members) = parse(text).map_err(|error| error.to_string())? else {
        return Err("not a JSON object".to_owned());
    };
    let (mut seq, mut id) = (None, None);
    for member in members {
        match member {
            (name, Value::Number(number)) if name == "seq" => seq = number.parse().ok(),
            (name, Value::String(text)) if name == "id" => id = Some(text),
            _ => {}
        }
    }
    Ok(Anchor {
        seq: seq.ok_or("'seq' must be an integer")?,
        id: id.ok_or("'id' must be a string")?,
    })
}

fn sha256(content: &[u8]) -> String {
    hexadecimal(Sha256::digest(content).as_slice())
}

/// The digest of a file, which is read in pieces because it may not fit in memory.
pub(crate) fn digest_of(path: &Path) -> Result<String> {
    struct Hasher(Sha256);

    impl io::Write for Hasher {
        fn write(&mut self, piece: &[u8]) -> io::Result<usize> {
            self.0.update(piece);
            Ok(piece.len())
        }

        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    let mut hasher = Hasher(Sha256::new());
    File::open(path)
        .and_then(|mut file| io::copy(&mut file, &mut hasher))
        .map_err(at(path))?;
    Ok(hexadecimal(hasher.0.finalize().as_slice()))
}

fn hexadecimal(bytes: &[u8]) -> String {
    let mut text = String::new();
    for byte in bytes {
        // Writing to a String cannot fail.
        let _ = write!(text, "{byte:02x}");
    }
    text
}

fn create_parent(path: &Path) -> Result<()> {
    path.parent().map_or(Ok(()), |folder| {
        fs::create_dir_all(folder).map_err(at(folder))
    })
}

/// Puts a complete file in place at once, so that a crash leaves the old one or the new one.
fn replace(path: &Path, content: &[u8]) -> Result<()> {
    let temporary = path.with_extension("tmp");
    let mut file = File::create(&temporary).map_err(at(&temporary))?;
    file.write_all(content)
        .and_then(|()| flush(&file))
        .map_err(at(&temporary))?;
    drop(file);
    fs::rename(&temporary, path).map_err(at(path))
}

/// Flushes a file with a plain `fsync`. The standard library asks for more on macOS, which some file
/// systems there refuse.
#[cfg(unix)]
fn flush(file: &File) -> io::Result<()> {
    Ok(rustix::fs::fsync(file)?)
}

#[cfg(windows)]
fn flush(file: &File) -> io::Result<()> {
    file.sync_all()
}

/// Flushes a folder, so that a new or renamed file in it survives a loss of power.
#[cfg(unix)]
fn flush_folder(folder: &Path) -> Result<()> {
    File::open(folder)
        .and_then(|file| flush(&file))
        .map_err(at(folder))
}

/// Windows cannot open a folder as a file, and NTFS journals the change itself.
#[cfg(windows)]
#[expect(clippy::unnecessary_wraps, reason = "it can fail elsewhere")]
fn flush_folder(_folder: &Path) -> Result<()> {
    Ok(())
}

#[cfg(unix)]
fn make_read_only(path: &Path) -> Result<()> {
    use std::os::unix::fs::PermissionsExt as _;

    fs::set_permissions(path, fs::Permissions::from_mode(0o444)).map_err(at(path))
}

#[cfg(windows)]
fn make_read_only(path: &Path) -> Result<()> {
    fs::metadata(path)
        .and_then(|metadata| {
            let mut permissions = metadata.permissions();
            permissions.set_readonly(true);
            fs::set_permissions(path, permissions)
        })
        .map_err(at(path))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pending(seq: i64) -> Pending {
        Pending {
            store: Store::new(PathBuf::from("unused")),
            recorded_at: "2026-09-01T00:00:00Z".to_owned(),
            seq,
            prev: None,
            records: Vec::new(),
        }
    }

    fn add(pending: &mut Pending, data: Value) -> Result<Record> {
        pending.add(Kind::Note, "human:alice".to_owned(), None, data)
    }

    #[test]
    fn data_is_staged_only_if_its_line_can_be_read_back() {
        for innermost in [Value::Null, Value::Array(vec![]), Value::object(vec![])] {
            let mut accepted = 0;
            let mut data = innermost;
            for _ in 0..=crate::MAX_DEPTH {
                data = Value::Array(vec![data]);
                let mut pending = pending(0);
                let line = Record {
                    id: String::new(),
                    seq: 1,
                    prev: None,
                    kind: Kind::Note,
                    recorded_at: String::new(),
                    actor: String::new(),
                    operation: None,
                    data: data.clone(),
                    v: SCHEMA_VERSION,
                }
                .to_line();
                let staged = add(&mut pending, data.clone()).is_ok();
                assert_eq!(staged, crate::json::parse(&line).is_ok());
                assert_eq!(pending.records.len(), usize::from(staged));
                accepted += usize::from(staged);
            }
            assert_eq!(accepted, crate::MAX_DEPTH - 1);
        }
    }

    #[test]
    fn the_sequence_number_does_not_overflow() {
        let mut pending = pending(i64::MAX - 1);
        assert!(add(&mut pending, Value::Null).is_ok());
        assert!(matches!(
            add(&mut pending, Value::Null),
            Err(Error::Invalid(_))
        ));
        assert_eq!(pending.seq, i64::MAX);
        assert_eq!(pending.records.len(), 1);
    }
}
