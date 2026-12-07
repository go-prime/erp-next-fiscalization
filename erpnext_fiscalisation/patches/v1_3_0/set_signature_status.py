"""Give existing Fiscal Signatures a status.

None of them is left in a state the scheduler resends automatically: signatures that were
never accepted become Rejected, so they can still be retried by hand as before.
"""

import frappe


def execute():
    """Set the status of existing Fiscal Signatures from the fields they already have."""

    frappe.db.sql(
        """
        UPDATE `tabFiscal Signature`
        SET status = CASE
            WHEN IFNULL(fdms_url, '') != '' THEN 'Fiscalised'
            WHEN IFNULL(fiscal_harmony_id, '') != '' AND is_retry = 0 THEN 'Submitted'
            ELSE 'Rejected'
        END,
        submitted_at = CASE
            WHEN IFNULL(fiscal_harmony_id, '') != '' THEN creation
            ELSE NULL
        END
        """
    )
