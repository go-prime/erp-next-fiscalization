"""Decide whether an invoice's buyer is sent to Fiscal Harmony.

Every field in BuyerContact is optional, so a walk-in sale is fiscalised with an empty
BuyerContact (Fiscal Harmony still requires the object itself). Other apps say which
customers are walk-ins through the hook below, in their hooks.py:

    fiscal_harmony_anonymous_buyer = ["my_app.fiscal.is_walk_in"]

Each function receives the Sales Invoice and returns True when the buyer's details must
be left out.
"""

import frappe


def is_anonymous_buyer(invoice) -> bool:
    """Whether any app marks the buyer of `invoice` as anonymous."""

    for method in frappe.get_hooks("fiscal_harmony_anonymous_buyer"):
        if frappe.get_attr(method)(invoice):
            return True

    return False
