# beancount-bookkeep

A 100% local, zero-telemetry CLI and reusable CSV importer toolkit for monthly [Beancount](https://beancount.github.io/) (v2) bookkeeping.

It replaces manual statement renaming, repetitive expense typing, and fragile shell scripts with a clean 4-step terminal workflow:

```
Downloads/*.csv  ──►  bookkeep pull  ──►  bookkeep extract  ──►  bookkeep review  ──►  bookkeep finish  ──►  bookkeep balance
                       (auto-sort)        (dedup + learn)         (1-key TUI)          (bean-check +         (optional
                                                                                        merge + archive)      reconcile)
```

## Features

- **Zero manual file renaming**: identifies bank statements by mutually exclusive CSV headers + card hints (`Card No.`, `Account #`, or filename), and prompts with a 3-row preview only when multiple cards share the same bank format.
- **Auto-deduplication & local merchant learning**: runs `bean-extract -e main.beancount` to comment out already-imported transactions and automatically learns merchant → expense mappings from your existing ledger history.
  - Single-category repeat merchant → auto-filled (`*`)
  - Multi-category merchant (e.g. Amazon / Costco) → prefilled with most common category + `!` flag
  - Optional bank `Category` column fallback (Chase CC, Capital One) → prefilled + `!` flag
- **Fast interactive review (`bookkeep review`)**:
  - Only prompts for uncategorized (1-posting) and flagged (`!`) transactions
  - Press `1–9` to pick from frequency-ranked accounts, or type keywords to fuzzy-search
  - Attach narration & `#tags` inline on the same line (`1 #trip ; dinner` or `rest #trip ; ramen`)
  - Type `#` or `# <keyword>` to browse/search your existing ledger tags
- **Safe merge & archiving (`bookkeep finish`)**: validates the combined ledger via `bean-check main.beancount` *before* touching your ledger, then appends, clears `temp.beancount`, and archives CSVs into `history/<slug>/YYYY-MM-DD_<name>.csv` using each file's real latest transaction date.
- **Interactive balance assertions (`bookkeep balance`)**: defaults to tomorrow's date (Beancount `00:00` semantics), auto-negates positive credit card balances, and runs `bean-check` before saving.

## Supported Banks

Built-in CSV importers (all subclasses of `BaseCSVImporter` — adding a new bank takes ~15 lines):
- **Chase** (`ChaseBankImporter`, `ChaseCCImporter`)
- **American Express** (`AmexImporter`)
- **Capital One** (`C1Importer`)
- **Bilt / Wells Fargo** (`BiltImporter`)
- **Bank of America** (`BoaCCImporter`)
- **Citi** (`CitiImporter`)

## Installation

Install in the same Python environment where your `beancount` (`bean-extract`, `bean-check`) lives:

```bash
# Editable local install (changes take effect immediately)
pip install -e /path/to/beancount-bookkeep

# Or directly from GitHub
pip install git+https://github.com/<your-username>/beancount-bookkeep.git
```

## Quickstart

Expected layout in your **private** Beancount ledger folder:

```text
my-ledger/
├── main.beancount              # includes accounts.beancount and 2026/2026_main.beancount
├── accounts.beancount
├── 2026/
│   └── 2026_main.beancount
└── importer/
    ├── conf.py                 # copy from examples/conf.example.py
    └── rules.py                # copy from examples/rules.example.py
```

1. Copy `examples/conf.example.py` → `importer/conf.py` and `examples/rules.example.py` → `importer/rules.py`, then edit your accounts, last-four digits, and rules.
2. Download this month's statements from your banks into `~/Downloads` (no need to rename anything).
3. Run your monthly workflow from your ledger directory:

```bash
cd /path/to/my-ledger

bookkeep run          # pull from ~/Downloads -> bean-extract -e -> interactive review
# (optional) nvim 2026/temp.beancount   # only for complex splits or skipped entries
bookkeep finish       # pre-check via main.beancount -> append -> clear temp -> archive CSVs
bookkeep balance      # optional: verify & record current account balances
```

### Review Key Cheatsheet

| Input | Action |
|---|---|
| `1` – `9` | Pick candidate account |
| `Enter` | Confirm suggested account on a `!` transaction (skips on uncategorized) |
| `rest` / `food groc` | Fuzzy-search all accounts in your ledger |
| `1 #trip ; dinner` | Pick `[1]`, add `#trip`, set narration `"dinner"` |
| `rest #trip ; ramen` | Fuzzy-search `rest`, add `#trip`, set narration `"ramen"` |
| `#trip ; hotel` | Confirm `!` transaction + add `#trip` + set narration `"hotel"` |
| `#` / `# tri` | List top existing tags / fuzzy-search existing tags |
| `s` | Skip (leave for manual editing in `nvim`) |
| `q` / `Ctrl+C` | Save progress made so far and exit |

### Year Rollover

By default `bookkeep` targets the current calendar year (`<year>/<year>_main.beancount`). When finishing December statements in January, simply pass `-y`:

```bash
bookkeep run -y 2026
bookkeep finish -y 2026
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## Privacy

`beancount-bookkeep` runs 100% locally. It makes zero network requests and keeps your private `conf.py`, `rules.py`, statements, and ledgers strictly inside your own private ledger directory.
