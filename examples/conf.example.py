"""Example importer configuration — copy into your private ledger as `importer/conf.py`."""

import os
import sys

# Allow importing your private `rules.py` placed next to `conf.py`
sys.path.append(os.path.dirname(__file__))

from beancount_bookkeep.importers import (
    AmexImporter,
    BiltImporter,
    BoaCCImporter,
    C1Importer,
    ChaseBankImporter,
    ChaseCCImporter,
    CitiImporter,
)
from rules import (  # your private rules.py
    BANK_CATEGORY_FALLBACKS,
    CHECKING_PATTERNS,
    CHECKING_WARNING_PATTERNS,
    CREDIT_CARD_PATTERNS,
)

CONFIG = [
    # Chase
    ChaseBankImporter(
        "Assets:US:Chase:Checking",
        "1001",
        slug="chase_checking",
        patterns=CHECKING_PATTERNS,
        warning_patterns=CHECKING_WARNING_PATTERNS,
    ),
    ChaseCCImporter(
        "Liabilities:US:Chase:Sapphire",
        "1002",
        slug="chase_sapphire",
        patterns=CREDIT_CARD_PATTERNS,
        category_fallbacks=BANK_CATEGORY_FALLBACKS,
    ),
    # Amex
    AmexImporter(
        "Liabilities:US:Amex:Gold",
        "2001",
        slug="amex_gold",
        patterns=CREDIT_CARD_PATTERNS,
    ),
    AmexImporter(
        "Liabilities:US:Amex:Delta",
        "2002",
        slug="amex_delta",
        patterns=CREDIT_CARD_PATTERNS,
    ),
    # Capital One
    C1Importer(
        "Liabilities:US:C1:VentureX",
        "3001",
        slug="c1_vx",
        patterns=CREDIT_CARD_PATTERNS,
        category_fallbacks=BANK_CATEGORY_FALLBACKS,
    ),
    # Bilt (Wells Fargo)
    BiltImporter(
        "Liabilities:US:Bilt",
        "4001",
        slug="bilt",
        patterns=CREDIT_CARD_PATTERNS,
    ),
    # Bank of America
    BoaCCImporter(
        "Liabilities:US:BoA:Travel",
        "5001",
        slug="boa_travel",
        patterns=CREDIT_CARD_PATTERNS,
    ),
    # Citi
    CitiImporter(
        "Liabilities:US:Citi:CustomCash",
        "6001",
        slug="citi_custom",
        patterns=CREDIT_CARD_PATTERNS,
    ),
]
