"""Base CSV importer shared by all bank and credit-card importers."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import re
from typing import Iterable, Optional

from beancount import loader
from beancount.core import amount, data, flags
from beancount.core.number import D
from beancount.ingest import importer
from dateutil.parser import parse as parse_date
from titlecase import titlecase

# Registry of instantiated importer slugs so a file placed inside one card's
# folder (e.g. data/amex_gold/) is never matched by another importer.
KNOWN_SLUGS: set[str] = set()

# Cache parsed extra history ledgers (from BOOKKEEP_EXTRA_HISTORY) across importers in one run.
_EXTRA_HISTORY_CACHE: dict[str, list] = {}

_GATEWAY_PREFIX_RE = re.compile(
    r"^(?:tst\*\s*|sq\s*\*\s*|sp\s+|pp\*\s*|paypal\s*\*\s*|aplpay\s+|wpy\*\s*|chk\*\s*|pos\s+)",
    re.IGNORECASE,
)


def parse_decimal(value: str) -> Decimal:
    """Parse a currency/number string like '$1,234.56' into Decimal."""
    cleaned = value.strip().replace(",", "").replace("$", "")
    return D(cleaned)


def normalize_payee(text: str) -> str:
    """Normalize merchant names so repeat visits match across store numbers and POS prefixes."""
    s = (text or "").strip().lower()
    s = _GATEWAY_PREFIX_RE.sub("", s)
    s = re.sub(r"#\s*\d+", " ", s)
    s = re.sub(r"\b\d{3,}\b", " ", s)
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def build_history_index(
    entries: Iterable,
    *,
    allow_income: bool = False,
) -> dict[str, Counter]:
    """Build {normalized_payee: Counter({account: count})} from existing ledger entries."""
    index: dict[str, Counter] = defaultdict(Counter)
    allowed_prefixes = ("Expenses:", "Income:") if allow_income else ("Expenses:",)

    for entry in entries or ():
        if not isinstance(entry, data.Transaction):
            continue
        payee = entry.payee or entry.narration or ""
        norm = normalize_payee(payee)
        if not norm:
            continue

        matched_accounts = [
            p.account
            for p in entry.postings
            if p.account and p.account.startswith(allowed_prefixes)
        ]
        if not matched_accounts:
            continue
        for acct in set(matched_accounts):
            index[norm][acct] += 1

    return index


def _load_extra_history_entries() -> list:
    """Optionally load prior-year ledgers specified via BOOKKEEP_EXTRA_HISTORY."""
    raw = os.environ.get("BOOKKEEP_EXTRA_HISTORY", "").strip()
    if not raw:
        return []
    entries = []
    for path_str in raw.split(os.pathsep):
        path_str = path_str.strip()
        if not path_str or not os.path.isfile(path_str):
            continue
        if path_str not in _EXTRA_HISTORY_CACHE:
            loaded, _, _ = loader.load_file(path_str)
            _EXTRA_HISTORY_CACHE[path_str] = loaded
        entries.extend(_EXTRA_HISTORY_CACHE[path_str])
    return entries


class BaseCSVImporter(importer.ImporterProtocol):
    """Common CSV importer with header sniffing, slug routing, rules, and history learning."""

    # Subclasses define EITHER required_headers (DictReader) OR headerless_col_count (csv.reader).
    required_headers: Optional[set[str]] = None
    forbidden_headers: set[str] = set()
    headerless_col_count: Optional[int] = None

    # Optional CSV column containing the card/account number (e.g. "Card No." or "Account #").
    card_col: Optional[str] = None
    # Optional CSV column containing bank's merchant category (e.g. "Category" on Chase CC / C1).
    category_col: Optional[str] = None
    # Optional filename prefix for fallback matching (e.g. "Chase").
    filename_prefix: str = ""

    # Case-insensitive regexes for autopay rows to skip (recorded on the checking side).
    skip_patterns: tuple[str, ...] = ()
    default_patterns: dict[str, str] = {}
    warning_patterns: set[str] = set()
    category_fallbacks: dict[str, str] = {}
    allow_income_history: bool = False
    currency: str = "USD"

    def __init__(
        self,
        account: str,
        lastfour: str,
        slug: Optional[str] = None,
        patterns: Optional[dict[str, str]] = None,
        warning_patterns: Optional[set[str]] = None,
        category_fallbacks: Optional[dict[str, str]] = None,
        skip_patterns: Optional[Iterable[str]] = None,
        currency: Optional[str] = None,
    ):
        self.account = account
        self.lastfour = str(lastfour)
        self.slug = (slug or self._default_slug(account)).lower()
        KNOWN_SLUGS.add(self.slug)

        merged = dict(self.default_patterns)
        if patterns:
            merged.update(patterns)
        self.patterns = merged

        self.warning_patterns = (
            set(warning_patterns) if warning_patterns is not None else set(self.warning_patterns)
        )
        self.category_fallbacks = (
            {k.strip().lower(): v for k, v in category_fallbacks.items()}
            if category_fallbacks is not None
            else {k.strip().lower(): v for k, v in self.category_fallbacks.items()}
        )
        if skip_patterns is not None:
            self.skip_patterns = tuple(skip_patterns)
        if currency is not None:
            self.currency = currency

    @staticmethod
    def _default_slug(account: str) -> str:
        parts = account.split(":")
        return "_".join(parts[-2:]).lower() if len(parts) >= 2 else account.lower()

    # ------------------------------------------------------------------
    # CSV reading & format detection
    # ------------------------------------------------------------------

    def _read_first_row(self, filepath: str) -> Optional[list[str]]:
        try:
            with open(filepath, encoding="utf-8-sig", errors="replace", newline="") as fh:
                reader = csv.reader(fh)
                for row in reader:
                    if row and any(cell.strip() for cell in row):
                        return [cell.strip() for cell in row]
        except OSError:
            return None
        return None

    def matches_csv_format(self, filepath: str) -> bool:
        """Return True if the file's CSV structure matches this bank's export format."""
        if not filepath.lower().endswith(".csv"):
            return False

        first_row = self._read_first_row(filepath)
        if not first_row:
            return False

        if self.required_headers is not None:
            headers = set(first_row)
            return self.required_headers.issubset(headers) and not (
                self.forbidden_headers & headers
            )

        if self.headerless_col_count is not None:
            if len(first_row) != self.headerless_col_count:
                return False
            if not re.search(r"\d", first_row[0]):
                return False
            try:
                parse_date(first_row[0])
                parse_decimal(first_row[1])
            except (ValueError, InvalidOperation, OverflowError):
                return False
            return True

        return False

    def _card_col_matches(self, filepath: str) -> Optional[bool]:
        """If card_col exists in CSV, return True/False based on lastfour; else None."""
        if not self.card_col or self.required_headers is None:
            return None
        try:
            with open(filepath, encoding="utf-8-sig", errors="replace", newline="") as fh:
                reader = csv.DictReader(fh)
                if not reader.fieldnames:
                    return None
                clean_fields = [h.strip() for h in reader.fieldnames]
                if self.card_col not in clean_fields:
                    return None
                reader.fieldnames = clean_fields
                for row in reader:
                    raw = (row.get(self.card_col) or "").strip()
                    if raw:
                        digits = re.sub(r"\D", "", raw)
                        if digits:
                            return digits.endswith(self.lastfour)
        except OSError:
            return None
        return None

    def matches_card_hint(self, filepath: str) -> bool:
        """Check whether filename or CSV card column explicitly identifies this card."""
        col_match = self._card_col_matches(filepath)
        if col_match is not None:
            return col_match

        basename = os.path.basename(filepath)
        if self.filename_prefix:
            return bool(
                re.search(
                    rf"{re.escape(self.filename_prefix)}{re.escape(self.lastfour)}",
                    basename,
                    re.IGNORECASE,
                )
            )
        return bool(re.search(rf"(?<!\d){re.escape(self.lastfour)}(?!\d)", basename))

    # ------------------------------------------------------------------
    # ImporterProtocol methods
    # ------------------------------------------------------------------

    def identify(self, f) -> bool:
        filepath = f.name
        if not self.matches_csv_format(filepath):
            return False

        parent_dir = Path(filepath).parent.name.lower()
        if parent_dir == self.slug:
            return True
        if parent_dir in KNOWN_SLUGS:
            return False

        return self.matches_card_hint(filepath)

    def file_account(self, f) -> str:
        return self.account

    def file_name(self, f) -> str:
        return os.path.basename(f.name)

    def file_date(self, f) -> Optional[date]:
        dates = [txn_date for _, txn_date, _, _, _ in self._iter_parsed_rows(f.name)]
        return max(dates) if dates else None

    def _iter_parsed_rows(
        self, filepath: str
    ) -> Iterable[tuple[int, date, str, Decimal, Optional[str]]]:
        with open(filepath, encoding="utf-8-sig", newline="") as fh:
            if self.required_headers is not None:
                reader = csv.DictReader(fh)
                if reader.fieldnames:
                    reader.fieldnames = [h.strip() for h in reader.fieldnames]
                for index, row in enumerate(reader, start=1):
                    if not row or not any((v or "").strip() for v in row.values()):
                        continue
                    parsed = self.parse_row(row)
                    if parsed is not None:
                        bank_cat = (
                            (row.get(self.category_col) or "").strip()
                            if self.category_col
                            else None
                        )
                        yield (index, *parsed, bank_cat or None)
            else:
                reader = csv.reader(fh)
                for index, row in enumerate(reader, start=1):
                    if not row or not any(cell.strip() for cell in row):
                        continue
                    parsed = self.parse_row(row)
                    if parsed is not None:
                        yield (index, *parsed, None)

    def parse_row(self, row) -> Optional[tuple[date, str, Decimal]]:
        """Parse one CSV row into (trans_date, raw_description, account_amount)."""
        raise NotImplementedError

    def _should_skip(self, raw_desc: str) -> bool:
        return any(re.search(pat, raw_desc, re.IGNORECASE) for pat in self.skip_patterns)

    def _match_pattern(self, raw_desc: str) -> tuple[Optional[str], bool]:
        for pattern, account_name in self.patterns.items():
            if re.search(pattern, raw_desc, re.IGNORECASE):
                return account_name, pattern in self.warning_patterns
        return None, False

    def _resolve_target(
        self,
        raw_desc: str,
        bank_cat: Optional[str],
        history_index: dict[str, Counter],
    ) -> tuple[Optional[str], bool]:
        """Resolve (target_account, needs_review) using rules -> history -> bank Category."""
        # 1. Explicit pattern rules
        target, needs_review = self._match_pattern(raw_desc)
        if target:
            return target, needs_review

        # 2. Local history learning from existing ledger(s)
        norm = normalize_payee(raw_desc)
        if norm and norm in history_index:
            counts = history_index[norm]
            top_account, _ = counts.most_common(1)[0]
            return top_account, len(counts) > 1

        # 3. Bank CSV Category fallback (coarse guess -> always flag '!')
        if bank_cat and self.category_fallbacks:
            fallback = self.category_fallbacks.get(bank_cat.strip().lower())
            if fallback:
                return fallback, True

        return None, False

    def extract(self, f, existing_entries=None):
        all_history = list(existing_entries or ())
        all_history.extend(_load_extra_history_entries())
        history_index = build_history_index(
            all_history, allow_income=self.allow_income_history
        )

        entries = []
        for index, trans_date, raw_desc, acct_amt, bank_cat in self._iter_parsed_rows(f.name):
            if self._should_skip(raw_desc):
                continue

            payee = titlecase(raw_desc.strip())
            target_account, needs_review = self._resolve_target(
                raw_desc, bank_cat, history_index
            )
            txn_flag = flags.FLAG_WARNING if needs_review else flags.FLAG_OKAY

            postings = []
            if target_account:
                postings.append(
                    data.Posting(
                        target_account,
                        amount.Amount(-acct_amt, self.currency),
                        None,
                        None,
                        None,
                        None,
                    )
                )
            postings.append(
                data.Posting(
                    self.account,
                    amount.Amount(acct_amt, self.currency),
                    None,
                    None,
                    None,
                    None,
                )
            )

            entries.append(
                data.Transaction(
                    meta=data.new_metadata(f.name, index),
                    date=trans_date,
                    flag=txn_flag,
                    payee=payee,
                    narration="",
                    tags=set(),
                    links=set(),
                    postings=postings,
                )
            )
        return entries

    # ------------------------------------------------------------------
    # Helper for interactive CLI sorting
    # ------------------------------------------------------------------

    def preview(
        self, filepath: str, limit: int = 3
    ) -> tuple[Optional[date], Optional[date], int, list[tuple[date, str, Decimal]]]:
        """Return (min_date, max_date, total_rows, sample_rows) for interactive disambiguation."""
        rows = list(self._iter_parsed_rows(filepath))
        if not rows:
            return None, None, 0, []
        dates = [r[1] for r in rows]
        samples = [(r[1], r[2].strip(), r[3]) for r in rows[:limit]]
        return min(dates), max(dates), len(rows), samples
