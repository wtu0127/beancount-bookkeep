"""Citi credit card importer."""

from beancount.core.number import D
from dateutil.parser import parse as parse_date

from .base import BaseCSVImporter, parse_decimal


class CitiImporter(BaseCSVImporter):
    required_headers = {"Date", "Description", "Debit", "Credit"}
    forbidden_headers = {"Transaction Date"}
    skip_patterns = (r"citi autopay pymt",)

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
            parse_date(row["Date"]).date(),
            row["Description"],
            acct_amt,
        )
