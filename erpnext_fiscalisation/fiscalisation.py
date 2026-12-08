"""Queue, send and follow up fiscal signatures.

Submitting a Sales Invoice only creates a Queued Fiscal Signature. The request to Fiscal
Harmony is sent by a background job after the invoice's transaction commits, so a slow or
unreachable Fiscal Harmony never blocks or rolls back the invoice.

The scheduler then:
- resends Failed signatures whose retry time has come, and Queued ones whose job was lost;
- asks Fiscal Harmony for the result of Submitted signatures that the webhook has not
  answered.
"""

from collections import defaultdict

import frappe
from frappe.utils import add_to_date, now_datetime

from erpnext_fiscalisation.devices import get_credentials, should_fiscalise

LOST_JOB_MINUTES = 10
"""A Queued signature older than this is assumed to have lost its job."""

STATUS_CHECK_AFTER_MINUTES = 10
"""Wait this long for the webhook before asking for a result."""

STATUS_WINDOW_DAYS = 7
"""Fiscal Harmony only keeps results for this many days."""

BATCH_LIMIT = 200
"""Most signatures handled by one scheduler run, per step."""


def queue_fiscalisation(invoice):
    """Create a Queued signature for a submitted invoice and schedule it to be sent.

    Does nothing when fiscalisation is disabled, the invoice's branch has no device, the
    invoice predates the go-live date, or a signature already exists."""

    if frappe.db.get_single_value("Fiscal Harmony Settings", "disabled"):
        return

    device = should_fiscalise(invoice)
    if device is False:
        return

    if frappe.db.exists("Fiscal Signature", {"sales_invoice": invoice.name}):
        return

    signature = frappe.new_doc("Fiscal Signature")
    signature.sales_invoice = invoice.name
    signature.fiscal_device = device
    signature.status = "Queued"
    signature.insert(ignore_permissions=True)

    frappe.enqueue(
        "erpnext_fiscalisation.fiscalisation.send_signature",
        queue="short",
        enqueue_after_commit=True,
        signature=signature.name,
    )


def cancel_unsent_signature(invoice: str) -> bool:
    """Mark the invoice's signature Cancelled if it has not been sent.

    Returns:
        bool: True when the invoice may be cancelled: there is no signature, or it has not
        reached Fiscal Harmony."""

    name = frappe.db.get_value("Fiscal Signature", {"sales_invoice": invoice}, "name")
    if not name:
        return True

    # Lock the row so the send job and the cancellation can't both proceed.
    signature = frappe.get_doc("Fiscal Signature", name, for_update=True)
    if signature.status == "Cancelled":
        return True

    if signature.fiscal_harmony_id or signature.status not in ("Queued", "Failed"):
        return False

    signature.status = "Cancelled"
    signature.is_retry = 0
    signature.next_attempt_at = None
    signature.save(ignore_permissions=True)
    return True


def send_signature(signature: str):
    """Background job: send one signature if it is still waiting to be sent."""

    if frappe.db.get_single_value("Fiscal Harmony Settings", "disabled"):
        return

    doc = frappe.get_doc("Fiscal Signature", signature, for_update=True)
    if doc.status not in ("Queued", "Failed"):
        return

    doc.fiscalise()
    frappe.db.commit()


def process_queue():
    """Scheduler: resend due signatures and fetch missing results."""

    if frappe.db.get_single_value("Fiscal Harmony Settings", "disabled"):
        return

    resend_due()
    fetch_missing_results()


def resend_due():
    """Send Failed signatures that are due, and Queued ones whose job was lost."""

    now = now_datetime()
    names = frappe.get_all(
        "Fiscal Signature",
        filters={"status": "Failed", "next_attempt_at": ["<=", now]},
        order_by="next_attempt_at asc",
        limit=BATCH_LIMIT,
        pluck="name",
    )
    names += frappe.get_all(
        "Fiscal Signature",
        filters={
            "status": "Queued",
            "creation": ["<", add_to_date(now, minutes=-LOST_JOB_MINUTES)],
        },
        order_by="creation asc",
        limit=BATCH_LIMIT,
        pluck="name",
    )

    for name in names:
        try:
            send_signature(name)
        except Exception:  # pylint: disable=broad-except
            frappe.db.rollback()
            frappe.log_error("Fiscal Harmony: resend failed", reference_doctype="Fiscal Signature", reference_name=name)


def fetch_missing_results():
    """Ask Fiscal Harmony for Submitted signatures the webhook has not answered."""

    now = now_datetime()
    rows = frappe.get_all(
        "Fiscal Signature",
        filters={
            "status": "Submitted",
            "submitted_at": [
                "between",
                [
                    add_to_date(now, days=-STATUS_WINDOW_DAYS),
                    add_to_date(now, minutes=-STATUS_CHECK_AFTER_MINUTES),
                ],
            ],
        },
        fields=["name", "fiscal_device"],
        order_by="submitted_at asc",
        limit=BATCH_LIMIT,
    )

    by_device = defaultdict(list)
    for row in rows:
        by_device[row.fiscal_device or None].append(row.name)

    settings = frappe.get_single("Fiscal Harmony Settings")
    for device, names in by_device.items():
        signatures = [frappe.get_doc("Fiscal Signature", name) for name in names]
        try:
            settings.fetch_statuses(get_credentials(device), signatures)
            frappe.db.commit()
        except Exception:  # pylint: disable=broad-except
            frappe.db.rollback()
            frappe.log_error("Fiscal Harmony: status check failed")
