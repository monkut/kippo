# Contract billing (契約・請求エントリ)

How a project's contract becomes billing entries, and what happens when the contract changes.
Code: `kippo/projects/models/contract.py`.

## Status

Last updated 2026-12-27. Parts that are decided but may not be deployed yet:

| Part | Where |
|---|---|
| Delivery contract billed once; 実績に修正 keeps manual and future entries, and works for delivery | [#130](https://github.com/kiconiaworks/kippo/issues/130) |
| Spreading after a contract change, with confirmation; 調整済 | [#119](https://github.com/kiconiaworks/kippo/issues/119) |
| Warning when the effort is over 契約金額 | [#121](https://github.com/kiconiaworks/kippo/issues/121) |

Not decided: weeks that cross a month ([#120](https://github.com/kiconiaworks/kippo/issues/120)) and the received total
in the customer list ([#124](https://github.com/kiconiaworks/kippo/issues/124)). This page describes how they work now.

## The parts

- A project has at most one **contract** (契約). It says how the project is billed. Its period also sets the project's dates.
  **A new contract needs a new project.**
- The contract has **billing entries** (請求エントリ), at most one per date. All revenue figures come from the entries.
- 請求方法 decides **when** is billed, 料金体系 decides **how much**:

| | 固定 (`fixed`) | 実績 (`effort`) |
|---|---|---|
| **納品** (`delivery`) | 契約金額, once, on the end date | effort of the whole period, once, on the end date |
| **月額** (`monthly`) | 契約金額 split evenly, one entry per month | effort per month, or 月額 until it is corrected |

Monthly entries are dated on the last day of the month. A partial first or last month counts as a whole month.
Amounts are whole yen; the rounding remainder is in the last month.

**Example, 月額 × 固定:** ¥1,000,000 from January to March gives ¥333,333, ¥333,333 and ¥333,334.

## When entries are created

- When the contract is saved for the first time.
- With 契約から請求エントリを生成 in the admin. It only adds what is missing and can be run again:
  - 納品: nothing, when there already is a generated entry.
  - 月額 × 固定: the part of 契約金額 that no entry has yet, split over the months without an entry.
  - 月額 × 実績: months without an entry; a month without effort gets none, unless 月額 is set.

## Changing entries by hand

| Mark | Meaning | Effect |
|---|---|---|
| 手動追加 | Added by hand, e.g. travel costs | Extra: not part of 契約金額, never changed by kippo |
| 調整済 | Generated, then date or amount changed by hand (set automatically; can be unchecked) | Keeps its amount when the contract changes |
| 入金済 | Payment received | Final |

## Changing the contract

### 月額 × 固定: period or 契約金額

What is left of 契約金額 is spread evenly over the months of the new period. These entries stay as they are:

- 入金済, 手動追加 and 調整済
- entries whose billing date has passed, because that invoice is out

Months that are no longer in the period lose their entry; new months get one. The admin and kippo-ui ask for confirmation
before saving. When nothing is left to spread, the entries do not change.

**Example:** ¥900,000 from January to March, ¥300,000 a month. In February, after January was billed, the end moves to May:
January stays ¥300,000, February to May get ¥150,000 each.

### 納品: end date

The entry moves to the new end date, unless it is 入金済, its date was changed by hand, or the new date already has an entry.

### Not handled

Changing 請求方法 or 料金体系 of a saved contract does not rebuild the entries. Check them by hand.

## 実績 contracts

Effort is valued as hours ÷ working hours per day of the organization × daily rate. The rate is the project's rate for the
member's role in that month's assignment (without a role: developer), or the default rate when the project has none.

- **請求エントリを実績に修正** (admin) sets generated entries that are not 入金済 to the actual effort:
  - 月額: entries whose billing date has come, each with the effort of its month. A month without effort becomes ¥0.
    Later months keep their planned amount.
  - 納品: the single entry, with the effort logged so far. Run it before sending the invoice.
- **契約金額 is not a limit.** The actual effort is billed in full. When it is over 契約金額, the contract in the admin and in
  kippo-ui, and 請求一覧, show a warning with the difference.

## Weeks that cross a month (not decided)

Effort is logged per week. For billing, a week counts in the month of its Monday, and only when that Monday is in the contract
period. A contract that starts on a Thursday therefore does not bill the hours of its first, partial week. The monthly effort
CSV splits a week by calendar days instead, so it can differ from the billed month.

## Received total in the customer list (not decided)

入金済合計 in the header adds the received entries of contracts that **end** in the current fiscal year. 入金済合計 (今期) in the rows
goes by **billing date** in the fiscal year.
