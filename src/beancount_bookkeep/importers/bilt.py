"""Bilt (Wells Fargo) credit card importer."""

from dateutil.parser import parse as parse_date

from .base import BaseCSVImporter, parse_decimal


class BiltImporter(BaseCSVImporter):
    headerless_col_count = 5
    skip_patterns = (r"automatic payment.*thank you",)

    def parse_row(self, row):
        if len(row) < 5:
            return None
        return (
            parse_date(row[0]).date(),
            row[4],
            parse_decimal(row[1]),
        )
