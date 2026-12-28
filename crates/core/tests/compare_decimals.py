"""Compare the core's decimal arithmetic with Python's ``decimal`` module on random numbers.

Run from the repository's root::

    cargo build --release --example decimal_calculator
    python crates/core/tests/compare_decimals.py --count 200000

With ``--record`` it writes the results of Python to ``decimal_cases.txt``, which ``cargo test`` reads.
"""

from __future__ import annotations

import argparse
import random
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from decimal import Decimal, DecimalException
from pathlib import Path

HERE = Path(__file__).resolve().parent
CALCULATOR = HERE.parents[2] / "target" / "release" / "examples" / "decimal_calculator"

BINARY: dict[str, Callable[[Decimal, Decimal], Decimal]] = {
    "add": lambda a, b: a + b,
    "sub": lambda a, b: a - b,
    "mul": lambda a, b: a * b,
    "div": lambda a, b: a / b,
    "tolerance": lambda a, b: a * Decimal(1).scaleb(b.as_tuple().exponent),
}
UNARY: dict[str, Callable[[Decimal], Decimal]] = {"read": lambda a: a, "neg": lambda a: -a, "abs": abs}
OPERATIONS = (*UNARY, *BINARY, "cmp")

ODD_TEXTS = (
    *("", " ", ".", "-", "+", "e5", "1e", "1e+", "--1", "1.2.3", "1 2", "0x1", "1,5", "NaN", "-nan12", "sNaN", "nanx"),
    *("inf", "-Infinity", "infx", " 1.50 ", "\u20031\u2003", "\x1c1\x1f", "1_000.5_0", "_1_", "1__0", "_", "_ 1"),
    *("+.5", "5.", "-0", "-0.00", "00012.300", "1E5", "1e-07", "0E+3", "0e-7", "0.000001", "0.0000001", "-1E+27"),
    *("\u0661\u0662.\u0663", "\uff11\uff12", "\U0001d7ce\U0001d7d9", "\u00b2", "\u4e00", "1e\u0665", "1\u00a02"),
    *("1e999999999999999999", "1e1000000000000000000", "0e999999999999999999", "0e1000000000000000000"),
    *("1e-1999999999999999997", "1e-1999999999999999998", "0e-1999999999999999998", "1e99999999999999999999999"),
    *("9" * 28, "9" * 29, "1" + "0" * 40, "1e999999", "1e1000000", "9.99e999999", "1e-999999", "1e-1000026"),
    *("1e-1000027", "5e-1000027", "15e-1000027", "25e-1000027", "0e-2000000", "0e2000000", "1e2000000", "1e-3000000"),
)


def random_number(rng: random.Random) -> str:
    """Return a number with 1 to 40 significant digits and an exponent from -30 to 30."""
    length = rng.randint(1, 40)
    # Runs of 0, 4, 5 and 9 bring about ties, carries and results that end in zeros.
    alphabet = rng.choice(("0123456789", "0123456789", "09", "05", "0459"))
    digits = "".join(rng.choice(alphabet) for _ in range(length))
    if rng.random() > 0.05:  # noqa: PLR2004 - otherwise zeros may lead, and all may be zero
        digits = rng.choice("123456789") + digits[1:]
    return f"{rng.choice(('', '-'))}{digits}e{rng.randint(-30, 30)}"


def neighbour(rng: random.Random, text: str) -> str:
    """Return a number close to another in size, so that sums cancel and comparisons are close."""
    number = Decimal(text)
    sign, digits, exponent = number.as_tuple()
    added = rng.randint(0, 3)
    digits = (*digits, *([0] * added))
    if rng.random() > 0.5:  # noqa: PLR2004
        digits = (*digits[:-1], rng.randint(0, 9))
    return str(Decimal((rng.choice((sign, 1 - sign)), digits, int(exponent) - added)))


def cases(rng: random.Random, count: int) -> list[str]:
    """Return calculations: all pairs of the odd texts, then ``count`` random ones per operation."""
    lines = [f"{name}\t{text}" for name in UNARY for text in ODD_TEXTS]
    # Only numbers whose exact result is small enough for Python to hold are paired.
    lines += [f"{name}\t{a}\t{b}" for name in (*BINARY, "cmp") for a in ODD_TEXTS[-14:] for b in ODD_TEXTS[-14:]]
    for name in OPERATIONS:
        for _ in range(count):
            first = random_number(rng)
            if name in UNARY:
                lines.append(f"{name}\t{first}")
                continue
            second = neighbour(rng, first) if rng.random() < 0.3 else random_number(rng)  # noqa: PLR2004
            lines.append(f"{name}\t{first}\t{second}")
    return lines


def expected(line: str) -> str:
    """Return Python's answer to a calculation, written as the calculator writes it."""
    name, *texts = line.split("\t")
    try:
        numbers = [Decimal(text) for text in texts]
    except DecimalException:
        return "!NotANumber"
    if not all(number.is_finite() for number in numbers):
        return "!NotFinite"
    if name == "cmp":
        first, second = numbers
        return "Less" if first < second else "Greater" if first > second else "Equal"
    try:
        return str(UNARY[name](*numbers) if name in UNARY else BINARY[name](*numbers))
    except DecimalException as exc:
        # DivisionUndefined is the InvalidOperation of zero divided by zero.
        found = type(exc).__name__
        return "!InvalidOperation" if found == "DivisionUndefined" else f"!{found}"


def main() -> int:
    """Compare, or record."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--count", type=int, default=200_000, help="random calculations per operation")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--record", action="store_true", help="write decimal_cases.txt instead of comparing")
    options = parser.parse_args()
    seed = random.randrange(2**32) if options.seed is None else options.seed  # noqa: S311 - not for security
    lines = cases(random.Random(seed), options.count)  # noqa: S311 - not for security

    if options.record:
        text = "".join(f"{line} = {expected(line)}\n" for line in lines)
        (HERE / "decimal_cases.txt").write_text(text, encoding="utf-8", newline="\n")
        print(f"recorded {len(lines)} calculations with seed {seed}")
        return 0

    answers = subprocess.run(  # noqa: S603
        [CALCULATOR], input="\n".join(lines) + "\n", capture_output=True, encoding="utf-8", check=True
    ).stdout.split("\n")[:-1]
    if len(answers) != len(lines):
        print(f"{len(lines)} calculations but {len(answers)} answers")
        return 1
    compared: Counter[str] = Counter()
    differences = []
    for line, answer in zip(lines, answers, strict=True):
        compared[line.split("\t")[0]] += 1
        if answer != (wanted := expected(line)):
            differences.append(f"{line!r}: Python {wanted}, core {answer}")
    print(f"seed {seed}: {dict(compared)}")
    print(f"{len(differences)} differences")
    print("\n".join(differences[:20]))
    return bool(differences)


if __name__ == "__main__":
    sys.exit(main())
