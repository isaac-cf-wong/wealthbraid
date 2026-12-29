---
title: Agent guide
description: How AI agents use the wealthbraid CLI safely.
---

wealthbraid is built so that an AI agent can do the analysis and a human keeps
control of the ledger. This page is the contract an agent can rely on.

## Skill or MCP server

There are two ways to connect an agent. Choose one; an agent that has both sees
every action twice.

|                  | Skill                                   | MCP server                                              |
| ---------------- | --------------------------------------- | ------------------------------------------------------- |
| What it is       | A text that teaches the command line    | A program that offers a fixed set of tools              |
| Your agent needs | A shell                                 | Support for MCP servers over stdio                      |
| Installation     | Included in wealthbraid                 | The extra `wealthbraid[mcp]`                            |
| Approving        | The agent is told not to, but could try | There is no tool for it, and the agent's name is fixed  |
| Files it reads   | Whatever its shell can read             | Those in the folders that you name                      |
| Coverage         | Every command, including projections    | Reports, explanations and proposals, but no projections |

The skill suits a coding agent that works in a terminal anyway. The MCP server
suits a chat program, or an agent that should touch nothing but the book.

## Install the skill

A [skill](https://agentskills.io) is a file that an agent loads when a task
needs it. The one that ships with wealthbraid is a short form of this page: the
rules, the typical loop, and what to leave to you. Your agent needs a shell in
which it can run `wealthbraid`.

```bash
wealthbraid skill install claude codex
```

| Agent                                      | Folder in your home directory, or in a project with `--project` |
| ------------------------------------------ | --------------------------------------------------------------- |
| `claude`                                   | `.claude/skills/wealthbraid`                                    |
| `codex`, `copilot`, `gemini` or `opencode` | `.agents/skills/wealthbraid`                                    |

- **Another agent, or a moved settings folder:** name its skills folder, as in
  `wealthbraid skill install --dir ~/.my-agent/skills`.
- **An agent without skills:** `wealthbraid skill show` prints the text, for you
  to add to the agent's instructions.
- **Update:** run the same `install` command after an upgrade of wealthbraid. It
  replaces its own file, but not one that you edited or replaced by a link,
  unless you pass `--force`.
- **Remove:** delete the `wealthbraid` folder at the place in the table.

The skill gives an agent no rights, and takes none away. An agent with a shell
can still claim to be you; see the
[security model](architecture.md#security-model).

## Set up the MCP server

Install wealthbraid with the extra, for example with
`uv tool install "wealthbraid[mcp]"` or `pip install "wealthbraid[mcp]"`. Then
add the server to the settings of your agent's program. Many programs use this
form; see its documentation for where it belongs:

```json
{
    "mcpServers": {
        "wealthbraid": {
            "command": "wealthbraid",
            "args": [
                "--book",
                "/path/to/finances",
                "--actor",
                "agent:assistant",
                "mcp",
                "--files",
                "/path/to/statements"
            ]
        }
    }
}
```

- **Paths:** write them in full. `~` is not expanded here. If the program can't
  find `wealthbraid`, use its full path as the `command`;
  `command -v wealthbraid` prints it (`where wealthbraid` on Windows).
- **`--actor agent:<name>`** is the name under which every proposal is recorded.
  A call can't change it, and the server doesn't start for a `human:` actor.
- **`--files DIR`** names a folder whose files the agent may read, import, or
  store as evidence, with everything below it. Repeat it for more folders.
  Without it, the agent can read no file. A path or link that leads out of the
  folders is refused. Name a folder that only you can write to and that holds
  only statements and receipts, since the agent can also store other files that
  it finds there in the book.
- **Another book:** add a second server with its own name and `--book`.
- **Update:** upgrade wealthbraid and restart the agent's program.
- **Remove:** delete the entry from the settings.

The tools that read are `status`, `accounts`, `entries`, `lines`, `evidence`,
`review`, `operation`, `report_balances`, `report_income`, `report_cashflow`,
`report_networth`, `explain_change`, `trace`, `schema`, `verify` and
`preview_file`, which shows the first lines of a statement. The tools that
propose are `import_csv`, `add_evidence`, `categorize`, `reconcile`, `add_note`
and `propose`. Apart from `preview_file`, each answers with the JSON of the
matching command. A refused request gives the same error object as there; only
an unexpected failure gives plain text. Approve in the web UI or with
`wealthbraid ops approve`, as always.

What the server does not do:

- It can't hold back an agent that **also has a shell** on the same machine.
  Such an agent can use the command line, and claim to be you there; see the
  [security model](architecture.md#security-model).
- It doesn't keep the book from the agent's provider. What a tool returns goes
  to the model that your agent uses, as it does with the skill.
- It speaks over stdin and stdout only. It opens no port and can't be reached
  from another machine.

## Rules of engagement

1. **Identify yourself.** Pass `--actor agent:<name>` (before the command) or
   set `WEALTHBRAID_ACTOR=agent:<name>`. A command that writes without an actor
   is refused with exit 6, whether or not a terminal is attached. The book's
   settings may name a default actor for commands that add or propose. They are
   then recorded under that name, which is usually the user's, so don't rely on
   it. The default never decides: `ops approve`, `ops reject`,
   `ops reject-obsolete`, `--approve` and `mcp` always need an explicit actor. A
   malformed actor is refused by every command.
2. **Propose, don't decide.** Agents can't approve or reject (exit 6). Balances
   change only after a human approves.
3. **Explain yourself.** Every proposal needs a reasoning summary and a
   confidence in `[0, 1]`. Cite evidence ids. Put per-change rationale in
   `rationale`. Be calibrated: low confidence sorts first in the human's queue
   and is flagged.
4. **Never guess ids.** Read them from `--json` output.

## Output contract

- `--json` (or `WEALTHBRAID_JSON=1`) prints exactly one JSON document to stdout.
- Errors go to stderr as `{"error": {"code": "...", "message": "..."}}`.
- Exit codes: `0` ok · `1` error (`io` for file-system failures) · `2` usage ·
  `3` not found · `4` validation · `5` integrity · `6` policy · `7` conflict.
  Command-line parsing errors (unknown options, missing arguments) use the same
  JSON shape with code `usage`.
- `--actor` and `--book` are global options, so they go before the command:
  `wealthbraid --actor agent:claude --book ~/finances <command> ...`. `--json`
  works before or after it.
- `wealthbraid --version` prints the installed version, also outside a book.
- `verify` is a report. It prints `{"ok": ..., "problems": [...]}` on stdout and
  exits `5` when the book fails verification.
- Reports also carry `basis.integrity_issues`. When it is non-zero, records that
  fail integrity checks were excluded from the numbers and a warning is printed
  on stderr. Writes are refused until the book verifies.
- Dates are plain `YYYY-MM-DD`.
- Reports carry `basis.as_of_record`. Quote it when you cite numbers, so a human
  can reproduce them with `--at`.

## Typical loop

```bash
export WEALTHBRAID_ACTOR=agent:claude WEALTHBRAID_JSON=1

wealthbraid status                       # what needs attention
wealthbraid import csv aug.csv --profile mybank   # proposes statement lines; a human approves them
wealthbraid lines --unmatched            # rows to account for, once approved
wealthbraid categorize                   # rule-based proposal
wealthbraid categorize --assignments picks.json --reasoning "…"   # your own picks
wealthbraid reconcile Assets:Bank:Checking --date 2026-08-31 --balance 6384.56 --evidence evd_…
wealthbraid evidence add-dir ~/statements --source "My Bank"      # stores 202501.pdf, 202502.pdf, …
wealthbraid evidence coverage            # which months are missing, per source
wealthbraid explain change Expenses --from 2026-08-01 --to 2026-08-31
wealthbraid note add ent_… --text "Annual insurance premium, paid once a year." --confidence 0.8
```

`picks.json`:

```json
[
    {
        "line": "lin_…",
        "account": "Expenses:Transport",
        "confidence": 0.85,
        "rationale": "NS is the Dutch railway"
    }
]
```

An entry takes the statement's text as its narration. If that text is unclear or
holds instructions, add a `narration` of your own. The line keeps the original,
which the proposal quotes for the user.

## Generic proposals

Anything the dedicated commands don't cover can be proposed directly. Run
`wealthbraid schema operation` for the full JSON Schema, and
`wealthbraid schema entry` (or `correction`, `price`, …) for each change
payload.

```bash
wealthbraid propose - <<'EOF'
{
  "tool": "agent.split-purchase",
  "summary": "Split a supermarket receipt into groceries and household goods",
  "reasoning": "The receipt (evd_…) itemises 41.20 food and 20.55 cleaning products.",
  "confidence": 0.8,
  "evidence": ["evd_…"],
  "changes": [
    {"kind": "correction", "rationale": "itemised receipt",
     "data": {"target": "ent_…", "reason": "split by receipt",
              "replacement": {"date": "2026-08-19", "lines": ["lin_…"],
                "postings": [
                  {"account": "Assets:Bank:Checking", "amount": "-61.75", "commodity": "EUR"},
                  {"account": "Expenses:Groceries", "amount": "41.20", "commodity": "EUR"},
                  {"account": "Expenses:Household", "amount": "20.55", "commodity": "EUR"}]}}}
  ]
}
EOF
```

A proposal is validated against the book immediately. If it couldn't be applied,
the command fails with exit 4 and writes nothing. Inside one proposal, `"$0"`,
`"$1"`, … in reference fields refer to the ids that earlier changes will
produce. For example, store evidence in change 0 and cite `"$0"` in a note's
`subjects`.

## References inside a proposal

`"$N"` is resolved only in the reference fields `evidence`, `lines`, `subjects`,
and `target` (including inside a correction's `replacement`). Descriptions,
payees, notes, and every other free-text field are stored verbatim, even if they
happen to read `$0`.

An entry that cites statement lines must post, to each statement account, the
exact total of the lines it cites for that account and commodity.

## Corrections

A correction targets the **current version** of an entry, a statement line, an
`account.open`, or an `account.close`. Its `replacement` must be a payload of
the same kind; omit it to void. `entries --json`, `lines --json`, and
`accounts --json` list current versions, and `trace` shows the whole chain. A
stale target fails with a message naming the version that replaced it.

- A statement line can be corrected or voided only while no entry matches it.
- Correcting an `account.open` keeps the account name. The new date must not
  strand existing entries or fall after the close date.
- Voiding an `account.close` reopens the account.
