"""American Express credit card importer."""

from dateutil.parser import parse as parse_date

from .base import BaseCSVImporter, parse_decimal


class AmexImporter(BaseCSVImporter):
    required_headers = {"Date", "Description", "Amount"}
    forbidden_headers = {"Debit", "Credit", "Transaction Date", "Posting Date"}
    card_col = "Account #"
    skip_patterns = (r"autopay payment.*thank you",)

    def parse_row(self, row):
        # Amex CSV uses positive numbers for expenses; negate for liability account.
        return (
            parse_date(row["Date"]).date(),
            row["Description"],
            -parse_decimal(row["Amount"]),
        )
