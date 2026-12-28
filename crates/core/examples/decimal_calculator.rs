//! Answers decimal calculations, one per line, for `tests/compare_decimals.py`.

use std::io::{self, BufRead, BufWriter, Write};

#[path = "../tests/calculator/mod.rs"]
mod calculator;

fn main() -> io::Result<()> {
    let mut output = BufWriter::new(io::stdout().lock());
    for line in io::stdin().lock().lines() {
        writeln!(output, "{}", calculator::evaluate(&line?))?;
    }
    output.flush()
}
