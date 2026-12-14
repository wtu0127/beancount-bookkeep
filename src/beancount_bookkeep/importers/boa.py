"""Bank of America credit card importer."""

from dateutil.parser import parse as parse_date

from .base import BaseCSVImporter, parse_decimal


class BoaCCImporter(BaseCSVImporter):
    required_headers = {"Posted Date", "Payee", "Amount"}
    skip_patterns = (r"ba electronic payment",)

    def parse_row(self, row):
        return (
            parse_date(row["Posted Date"]).date(),
            row["Payee"],
            parse_decimal(row["Amount"]),
        )
