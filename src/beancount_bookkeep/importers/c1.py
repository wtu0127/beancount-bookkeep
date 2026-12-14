"""Capital One credit card importer."""

from beancount.core.number import D
from dateutil.parser import parse as parse_date

from .base import BaseCSVImporter, parse_decimal


class C1Importer(BaseCSVImporter):
    required_headers = {"Transaction Date", "Description", "Debit", "Credit"}
    card_col = "Card No."
    category_col = "Category"
    skip_patterns = (r"capital one autopay pymt",)

    def parse_row(self, row):
        debit = (row.get("Debit") or "").strip()
        credit = (row.get("Credit") or "").strip()
        if debit:
            acct_amt = -parse_decimal(debit)
        elif credit:
            acct_amt = parse_decimal(credit)
        else:
            acct_amt = D("0")

        return (
            parse_date(row["Transaction Date"]).date(),
            row["Description"],
            acct_amt,
        )
