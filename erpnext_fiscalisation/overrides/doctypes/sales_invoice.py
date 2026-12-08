"""This module defines an override for the Sales Invoice doctype."""

import frappe

from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice

from erpnext_fiscalisation.fiscalisation import (
    cancel_unsent_signature,
    queue_fiscalisation,
)


class FiscalSalesInvoice(SalesInvoice):
    """This subclass of SalesInvoice implements fiscalisation processes."""

    def on_submit(self):
        super().on_submit()
        queue_fiscalisation(self)

    def before_cancel(self):
        super().before_cancel()

        # A fiscalised invoice can't be withdrawn: it has to be reversed with a credit note.
        # An invoice that has not been sent yet can still be cancelled.
        if not cancel_unsent_signature(self.name):
            frappe.throw(
                f"Sales Invoice {self.name} has been sent for fiscalisation and can't be "
                "cancelled. Create a return (credit note) against it instead.",
                title="Fiscalised Invoice",
            )
