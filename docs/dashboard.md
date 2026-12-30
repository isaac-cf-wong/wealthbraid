---
title: Overview and charts
description: Choose which figures and charts the overview of the web UI shows.
---

The first page of the web UI is made of widgets. Select **Customize** to add,
remove, and reorder them, to make one half or full width, and to choose its
period and account. You can add the same chart more than once, for example for
two accounts. Nothing changes until you save.

| Widget                         | `type`              | Period | Account     |
| ------------------------------ | ------------------- | ------ | ----------- |
| Key figures                    | `figures`           |        |             |
| Net worth                      | `net-worth`         | yes    |             |
| Income and spending            | `income-spending`   | yes    |             |
| Spending by category           | `spending-category` | yes    | an expense  |
| Spending trend                 | `spending-trend`    | yes    | an expense  |
| This month against the average | `month-average`     | yes    | an expense  |
| Savings rate                   | `savings-rate`      | yes    |             |
| Assets by account              | `assets`            |        |             |
| Balance of an account          | `account-balance`   | yes    | any, needed |
| Holdings by commodity          | `holdings`          |        |             |
| Recent activity                | `recent`            |        |             |

## What is counted

- Charts of income and spending count amounts in the book's currency only. They
  convert nothing, like `wealthbraid report cashflow`.
- Charts of what you own convert other commodities with the prices recorded in
  the book, like `wealthbraid report net-worth`.
- Below each chart is what it left out. **Numbers** opens a table with the exact
  values.
- A category is the account directly below `Expenses`. Choose an expense account
  to divide that one instead.
- A row or a period of a chart leads to the entries of that account and period
  in the ledger. The list can hold more than the chart counts, such as amounts
  in another currency. The point of a balance leads to the entries of its period
  only, while the balance includes all earlier ones.
- Where money is booked on an account that has others below it, that part has a
  row of its own.
- A period starts no earlier than the month of the first entry. Up to 24 months
  are shown by month, longer periods by quarter or year.

## The settings file

The layout is saved in `dashboard.toml` in the book's directory, next to
`wealthbraid.toml`. It is not part of the record log, and `wealthbraid verify`
ignores it. Without the file, the overview shows a default. You can edit it by
hand:

```toml
[[widget]]
type = "net-worth"
width = "full"      # or "half"
period = "12m"      # or "3m", "6m", "ytd", "all"

[[widget]]
type = "account-balance"
width = "half"
period = "6m"
account = "Assets:Bank:Checking"
```

The overview names any mistake in the file and shows the rest. Saving on the
page replaces the file, including any comments in it.
