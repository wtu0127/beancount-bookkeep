"""Chase credit card and checking account importers."""

from dateutil.parser import parse as parse_date

from .base import BaseCSVImporter, parse_decimal


class ChaseCCImporter(BaseCSVImporter):
    required_headers = {"Transaction Date", "Description", "Amount"}
    forbidden_headers = {"Debit", "Credit", "Posting Date"}
    category_col = "Category"
    filename_prefix = "Chase"
    skip_patterns = (r"automatic payment.*thank",)

    def parse_row(self, row):
        return (
            parse_date(row["Transaction Date"]).date(),
            row["Description"],
            parse_decimal(row["Amount"]),
        )


class ChaseBankImporter(BaseCSVImporter):
    required_headers = {"Posting Date", "Description", "Amount"}
    filename_prefix = "Chase"
    allow_income_history = True

    def parse_row(self, row):
        return (
            parse_date(row["Posting Date"]).date(),
            row["Description"],
            parse_decimal(row["Amount"]),
        )
