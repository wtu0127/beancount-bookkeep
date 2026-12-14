"""Synthetic unit tests for beancount-bookkeep importers and CLI helpers."""

from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace
import tempfile
import unittest

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from beancount.core import amount, data, flags
from beancount.core.number import D

from beancount_bookkeep import cli
from beancount_bookkeep.importers import (
    AmexImporter,
    BiltImporter,
    BoaCCImporter,
    C1Importer,
    ChaseBankImporter,
    ChaseCCImporter,
    CitiImporter,
    normalize_payee,
)

SAMPLE_CC_PATTERNS = {
    "Trader Joe": "Expenses:Food:Grocery",
    "WHOLEFDS": "Expenses:Food:Grocery",
    "Amazon Pharmacy": "Expenses:Health:Pharmacy",
    r"\bgrab\b": "Expenses:Transport:Taxi",
    "Bilt Rewards": "Expenses:Home:Rent",
    "City Light": "Expenses:Home:Utilities",
}

SAMPLE_CHECKING_PATTERNS = {
    "ACME PAYROLL": "Income:Salary",
    r"American Express Ach PMT": "Liabilities:US:Amex:Delta",
    r"Capital One\s+Crcardpmt": "Liabilities:US:C1:VX",
}

SAMPLE_CATEGORY_FALLBACKS = {
    "food & drink": "Expenses:Food:Restaurant",
    "groceries": "Expenses:Food:Grocery",
}


def build_test_config():
    return [
        ChaseBankImporter(
            "Assets:US:Chase:Checking",
            "1001",
            slug="chase_checking",
            patterns=SAMPLE_CHECKING_PATTERNS,
            warning_patterns={r"American Express Ach PMT"},
        ),
        ChaseCCImporter(
            "Liabilities:US:Chase:CSP",
            "1002",
            slug="chase_csp",
            patterns=SAMPLE_CC_PATTERNS,
            category_fallbacks=SAMPLE_CATEGORY_FALLBACKS,
        ),
        AmexImporter(
            "Liabilities:US:Amex:Gold",
            "2001",
            slug="amex_gold",
            patterns=SAMPLE_CC_PATTERNS,
        ),
        AmexImporter(
            "Liabilities:US:Amex:Delta",
            "1004",
            slug="amex_delta",
            patterns=SAMPLE_CC_PATTERNS,
        ),
        C1Importer(
            "Liabilities:US:C1:VX",
            "3001",
            slug="c1_vx",
            patterns=SAMPLE_CC_PATTERNS,
            category_fallbacks=SAMPLE_CATEGORY_FALLBACKS,
        ),
        BiltImporter(
            "Liabilities:US:Bilt",
            "4001",
            slug="bilt",
            patterns=SAMPLE_CC_PATTERNS,
        ),
        BoaCCImporter(
            "Liabilities:US:BoA:Travel",
            "5001",
            slug="boa_travel",
            patterns=SAMPLE_CC_PATTERNS,
        ),
        CitiImporter(
            "Liabilities:US:Citi:AA",
            "6001",
            slug="citi_aa",
            patterns=SAMPLE_CC_PATTERNS,
        ),
    ]


def write_csv(root: Path, rel_path: str, content: str, encoding: str = "utf-8") -> SimpleNamespace:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding=encoding)
    return SimpleNamespace(name=str(path))


def make_hist_txn(payee: str, expense_acct: str, card_acct: str, amt: str) -> data.Transaction:
    val = D(amt)
    return data.Transaction(
        meta=data.new_metadata("hist.beancount", 1),
        date=date(2026, 10, 1),
        flag=flags.FLAG_OKAY,
        payee=payee,
        narration="",
        tags=set(),
        links=set(),
        postings=[
            data.Posting(expense_acct, amount.Amount(val, "USD"), None, None, None, None),
            data.Posting(card_acct, amount.Amount(-val, "USD"), None, None, None, None),
        ],
    )


class BookkeepTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.config = build_test_config()
        self.by_slug = {imp.slug: imp for imp in self.config}

    def tearDown(self):
        self.tmpdir.cleanup()

    def _identifying_slugs(self, f) -> list[str]:
        return [imp.slug for imp in self.config if imp.identify(f)]

    def test_normalize_payee(self):
        self.assertEqual(normalize_payee("TST* NOODLE HOUSE #014"), "noodle house")
        self.assertEqual(normalize_payee("SQ *COFFEE ROASTERS 10293"), "coffee roasters")
        self.assertEqual(normalize_payee("85C Bakery Cafe"), "85c bakery cafe")

    def test_chase_cc_and_no_date_lastfour_collision(self):
        # Filename contains 1004 (Oct 4) which matches amex_delta's lastfour; header signature prevents collision.
        f = write_csv(
            self.root,
            "Chase/Chase1002_Activity_20261004.csv",
            "Transaction Date,Post Date,Description,Category,Type,Amount,Memo\n"
            "10/01/2026,10/02/2026,TRADER JOE S #123,Groceries,Sale,-42.50,\n"
            "10/04/2026,10/04/2026,AUTOMATIC PAYMENT - THANK,Payment,Payment,500.00,\n",
        )
        self.assertEqual(self._identifying_slugs(f), ["chase_csp"])

        imp = self.by_slug["chase_csp"]
        self.assertEqual(imp.file_date(f), date(2026, 10, 4))
        txns = imp.extract(f)
        self.assertEqual(len(txns), 1)
        self.assertEqual(txns[0].postings[0].account, "Expenses:Food:Grocery")
        self.assertEqual(txns[0].postings[0].units.number, Decimal("42.50"))
        self.assertEqual(txns[0].postings[1].units.number, Decimal("-42.50"))

    def test_history_learning_and_category_fallback(self):
        history = [
            make_hist_txn("Noodle House #001", "Expenses:Food:Restaurant", "Liabilities:US:Chase:CSP", "45.00"),
            make_hist_txn("Amazon Mktpl", "Expenses:Shopping:Online", "Liabilities:US:Chase:CSP", "30.00"),
            make_hist_txn("Amazon Mktpl", "Expenses:Shopping:Online", "Liabilities:US:Chase:CSP", "25.00"),
            make_hist_txn("Amazon Mktpl", "Expenses:Food:Grocery", "Liabilities:US:Chase:CSP", "15.00"),
        ]
        f = write_csv(
            self.root,
            "chase_csp/activity.csv",
            "Transaction Date,Post Date,Description,Category,Type,Amount,Memo\n"
            "12/01/2026,12/02/2026,TST* NOODLE HOUSE #014,Food & Drink,Sale,-65.00,\n"
            "12/02/2026,12/03/2026,AMAZON MKTPL,Shopping,Sale,-47.32,\n"
            "12/03/2026,12/04/2026,BRAND NEW RAMEN,Food & Drink,Sale,-22.00,\n"
            "12/04/2026,12/05/2026,MYSTERY BOUTIQUE,Shopping,Sale,-50.00,\n",
        )
        txns = self.by_slug["chase_csp"].extract(f, existing_entries=history)
        self.assertEqual(len(txns), 4)
        self.assertEqual((txns[0].flag, txns[0].postings[0].account), ("*", "Expenses:Food:Restaurant"))
        self.assertEqual((txns[1].flag, txns[1].postings[0].account), ("!", "Expenses:Shopping:Online"))
        self.assertEqual((txns[2].flag, txns[2].postings[0].account), ("!", "Expenses:Food:Restaurant"))
        self.assertEqual(len(txns[3].postings), 1)

    def test_chase_checking_flags_multicard_autopay(self):
        f = write_csv(
            self.root,
            "chase_checking/Chase1001_Activity_20261115.csv",
            "Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #\n"
            "CREDIT,11/01/2026,ACME PAYROLL,3000.00,ACH_CREDIT,5000.00,\n"
            "DEBIT,11/05/2026,AMERICAN EXPRESS ACH PMT,-400.00,ACH_DEBIT,4600.00,\n"
            "DEBIT,11/06/2026,CAPITAL ONE      CRCARDPMT,-250.00,ACH_DEBIT,4350.00,\n",
        )
        self.assertEqual(self._identifying_slugs(f), ["chase_checking"])
        txns = self.by_slug["chase_checking"].extract(f)
        self.assertEqual(len(txns), 3)
        self.assertEqual((txns[0].flag, txns[0].postings[0].account), ("*", "Income:Salary"))
        self.assertEqual((txns[1].flag, txns[1].postings[0].account), ("!", "Liabilities:US:Amex:Delta"))
        self.assertEqual((txns[2].flag, txns[2].postings[0].account), ("*", "Liabilities:US:C1:VX"))

    def test_amex_slug_routing_no_rename_needed(self):
        f = write_csv(
            self.root,
            "amex_delta/activity.csv",
            "Date,Description,Amount\n"
            "11/10/2026,WHOLEFDS MARKET,65.20\n"
            "11/12/2026,AUTOPAY PAYMENT - THANK YOU,-200.00\n",
            encoding="utf-8-sig",
        )
        self.assertEqual(self._identifying_slugs(f), ["amex_delta"])
        txns = self.by_slug["amex_delta"].extract(f)
        self.assertEqual(len(txns), 1)
        self.assertEqual(txns[0].postings[0].units.number, Decimal("65.20"))
        self.assertEqual(txns[0].postings[1].units.number, Decimal("-65.20"))

    def test_c1_card_no_column_matching(self):
        f = write_csv(
            self.root,
            "Downloads/2026-11-15_transaction_download.csv",
            "Transaction Date,Posted Date,Card No.,Description,Category,Debit,Credit\n"
            "2026-11-03,2026-11-04,3001,AMAZON PHARMACY,Health Care,18.00,\n"
            "2026-11-05,2026-11-06,3001,REFUND SHOP,Merchandise,,10.00\n"
            "2026-11-08,2026-11-08,3001,CAPITAL ONE AUTOPAY PYMT,Payment/Credit,,300.00\n",
        )
        self.assertEqual(self._identifying_slugs(f), ["c1_vx"])
        txns = self.by_slug["c1_vx"].extract(f)
        self.assertEqual(len(txns), 2)
        self.assertEqual(txns[0].postings[0].account, "Expenses:Health:Pharmacy")
        self.assertEqual(txns[1].postings[0].units.number, Decimal("10.00"))

    def test_boa_bilt_citi(self):
        f_boa = write_csv(
            self.root,
            "boa_travel/stmt.csv",
            "Posted Date,Reference Number,Payee,Address,Amount\n"
            "11/02/2026,123456,BA ELECTRONIC PAYMENT,ONLINE,450.00\n"
            "11/04/2026,123457,GRAB *TRIP,CITY,-12.30\n",
        )
        self.assertEqual(self._identifying_slugs(f_boa), ["boa_travel"])
        self.assertEqual(len(self.by_slug["boa_travel"].extract(f_boa)), 1)

        f_bilt = write_csv(
            self.root,
            "bilt/CreditCard1.csv",
            '"11/01/2026","-2100.00","*","","BILT REWARDS RENT"\n'
            '"11/05/2026","2100.00","*","","AUTOMATIC PAYMENT - THANK YOU"\n',
        )
        self.assertEqual(self._identifying_slugs(f_bilt), ["bilt"])
        self.assertEqual(len(self.by_slug["bilt"].extract(f_bilt)), 1)

        f_citi = write_csv(
            self.root,
            "citi_aa/0301.CSV",
            "Status,Date,Description,Debit,Credit\n"
            "Cleared,11/07/2026,CITY LIGHT,95.40,\n"
            "Cleared,11/09/2026,CITI AUTOPAY PYMT,,95.40\n",
        )
        self.assertEqual(self._identifying_slugs(f_citi), ["citi_aa"])
        self.assertEqual(len(self.by_slug["citi_aa"].extract(f_citi)), 1)

    def test_review_narration_tags_and_tag_search(self):
        self.assertEqual(cli.parse_review_input("#")["tag_search"], "")
        self.assertEqual(cli.parse_review_input("# tri")["tag_search"], "tri")

        parsed = cli.parse_review_input("1 #trip #friends ; dinner")
        self.assertEqual(parsed["action"], "1")
        self.assertEqual(parsed["tags"], ["trip", "friends"])
        self.assertEqual(parsed["narration"], "dinner")

        tag_counts = Counter({"trip-west": 5, "travel": 12, "misc": 1})
        self.assertEqual(cli.search_tags("tr", tag_counts), [("travel", 12), ("trip-west", 5)])

        blk = '2026-12-04 * "Noodle House" ""\n  Liabilities:US:Amex:Gold  -84.50 USD'
        info = cli.inspect_txn_block(blk)
        out = cli.apply_account_to_block(
            blk,
            info,
            chosen_account="Expenses:Food:Restaurant",
            tags=["trip-west"],
            narration='dinner "yum"',
        )
        self.assertTrue(out.startswith('2026-12-04 * "Noodle House" "dinner \\"yum\\"" #trip-west'))
        self.assertIn("  Expenses:Food:Restaurant  84.50 USD", out)

    def test_balance_parsing_and_root_check_rewrite(self):
        self.assertEqual(cli.parse_balance_amount("5,432.10", "Assets:US:Chase:Checking"), Decimal("5432.10"))
        self.assertEqual(cli.parse_balance_amount("320.50", "Liabilities:US:Chase:CSP"), Decimal("-320.50"))
        self.assertEqual(cli.parse_balance_amount("-320.50", "Liabilities:US:Chase:CSP"), Decimal("-320.50"))
        self.assertEqual(cli.parse_balance_amount("+15.00", "Liabilities:US:Chase:CSP"), Decimal("15.00"))

        root_ledger = self.root / "main.beancount"
        year_ledger = self.root / "2026" / "2026_main.beancount"
        check_tmp = self.root / "2026" / ".bookkeep_check.beancount"
        year_ledger.parent.mkdir(parents=True, exist_ok=True)
        year_ledger.write_text("", encoding="utf-8")
        check_tmp.write_text("", encoding="utf-8")
        root_ledger.write_text(
            'include "accounts.beancount"\ninclude "2026/2026_main.beancount"\n',
            encoding="utf-8",
        )
        rewritten = cli.build_check_root_content(root_ledger, year_ledger, check_tmp)
        self.assertIn('include "2026/.bookkeep_check.beancount"', rewritten)
        self.assertNotIn('include "2026/2026_main.beancount"', rewritten)


if __name__ == "__main__":
    unittest.main(verbosity=2)
