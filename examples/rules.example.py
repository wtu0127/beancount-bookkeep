"""Example categorization rules — copy into your private ledger as `importer/rules.py`.

Keys are case-insensitive regexes matched against bank transaction descriptions.
More specific patterns should appear before generic ones.
"""

CHECKING_PATTERNS = {
    "ACME PAYROLL": "Income:Salary",
    r"Comcast|Verizon": "Expenses:Home:Internet",
    # Credit card autopays
    r"Capital One\s+Crcardpmt": "Liabilities:US:C1:VentureX",
    r"WF Credit Card\s+AUTO PAY": "Liabilities:US:Bilt",
    # Multi-card issuers (flagged with '!' via CHECKING_WARNING_PATTERNS below)
    r"American Express Ach PMT": "Liabilities:US:Amex:Gold",
    r"Chase Credit CRD Autopay": "Liabilities:US:Chase:Sapphire",
}

# Autopay patterns where you hold multiple cards at the same issuer.
# Matched entries get flag '!' so `bookkeep review` prompts you to confirm which card.
CHECKING_WARNING_PATTERNS = {
    r"American Express Ach PMT",
    r"Chase Credit CRD Autopay",
}

CREDIT_CARD_PATTERNS = {
    # Specific matches before generic ones
    "Amazon Pharmacy": "Expenses:Health:Pharmacy",
    "Amazon Prime": "Expenses:Entertainment:Subscriptions",
    "Costco Gas": "Expenses:Transport:Gas",
    "Costco Whse": "Expenses:Food:Grocery",
    # Groceries
    "WHOLEFDS": "Expenses:Food:Grocery",
    "Trader Joe": "Expenses:Food:Grocery",
    "Safeway": "Expenses:Food:Grocery",
    # Transport & Travel
    "Uber": "Expenses:Transport:Taxi",
    "Airlines": "Expenses:Transport:Airlines",
    "Airbnb": "Expenses:Travel:Hotel",
    r"BOOKING\.COM": "Expenses:Travel:Hotel",
    # Rent
    "Bilt Rewards": "Expenses:Home:Rent",
}

# Coarse fallback mapping for banks that include a `Category` column (Chase CC, Capital One).
# Entries matched via this fallback always get flag '!' so you can confirm with Enter in `bookkeep review`.
# Deliberately omits vague categories like "Shopping" or "Merchandise".
BANK_CATEGORY_FALLBACKS = {
    "food & drink": "Expenses:Food:Restaurant",
    "dining": "Expenses:Food:Restaurant",
    "groceries": "Expenses:Food:Grocery",
    "supermarkets": "Expenses:Food:Grocery",
    "gas": "Expenses:Transport:Gas",
    "gas/automotive": "Expenses:Transport:Gas",
    "airfare": "Expenses:Transport:Airlines",
    "lodging": "Expenses:Travel:Hotel",
    "bills & utilities": "Expenses:Home:Utilities",
    "utilities": "Expenses:Home:Utilities",
    "internet": "Expenses:Home:Internet",
}
