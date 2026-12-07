"""Pick the fiscal device, and so the API credentials, that signs a transaction.

There are two modes:

- Single device: no Fiscal Device records exist. Every invoice is signed with the key and
  secret held on Fiscal Harmony Settings, as before.
- Per branch: one or more Fiscal Device records exist. An invoice is signed by the enabled
  device for its branch. Invoices for a branch with no enabled device are not fiscalised.
"""

from dataclasses import dataclass

import frappe
from frappe.utils import getdate

DEFAULT_STATION = "ERPNext"


@dataclass(frozen=True)
class Credentials:
    """What is needed to sign and send a request on behalf of one device."""

    api_key: str
    api_secret: str
    station: str
    device: str | None = None
    """Name of the Fiscal Device, or None for the credentials on Fiscal Harmony Settings."""


def per_branch_mode() -> bool:
    """Whether devices are configured per branch."""

    return bool(frappe.db.count("Fiscal Device"))


def resolve_device(invoice) -> tuple[str | None, str | None] | None:
    """Return the device that should sign `invoice`, and the date fiscalisation starts from.

    Args:
        invoice: The Sales Invoice being submitted.

    Returns:
        (device, fiscalise_from) where device is None in single device mode, or None when the
        invoice must not be fiscalised."""

    if not per_branch_mode():
        fiscalise_from = frappe.db.get_single_value("Fiscal Harmony Settings", "fiscalise_from")
        return None, fiscalise_from

    branch = invoice.get("branch")
    if not branch:
        return None

    device = frappe.db.get_value(
        "Fiscal Device",
        {"branch": branch, "enabled": 1},
        ["name", "fiscalise_from"],
        as_dict=True,
    )
    if not device:
        return None

    return device.name, device.fiscalise_from


def should_fiscalise(invoice) -> str | None | bool:
    """Decide whether `invoice` is fiscalised.

    Returns:
        False when it is not, otherwise the device name (None in single device mode)."""

    target = resolve_device(invoice)
    if target is None:
        return False

    device, fiscalise_from = target
    if fiscalise_from and getdate(invoice.posting_date) < getdate(fiscalise_from):
        return False

    return device


def get_credentials(device: str | None) -> Credentials:
    """Return the credentials for `device`, or those on Fiscal Harmony Settings when None."""

    if device:
        doc = frappe.get_doc("Fiscal Device", device)
        return Credentials(
            api_key=doc.api_key or "",
            api_secret=doc.get_password("api_secret", raise_exception=False) or "",
            station=doc.station or DEFAULT_STATION,
            device=doc.name,
        )

    settings = frappe.get_single("Fiscal Harmony Settings")
    return Credentials(
        api_key=settings.api_key or "",
        api_secret=settings.get_password("api_secret", raise_exception=False) or "",
        station=settings.get("station") or DEFAULT_STATION,
        device=None,
    )


def all_credentials() -> list[Credentials]:
    """Every set of credentials in use, for checking webhook signatures."""

    credentials = []
    for name in frappe.get_all("Fiscal Device", filters={"enabled": 1}, pluck="name"):
        credentials.append(get_credentials(name))

    settings_credentials = get_credentials(None)
    if settings_credentials.api_key and settings_credentials.api_secret:
        credentials.append(settings_credentials)

    return [c for c in credentials if c.api_secret]


def mark_successful_request(device: str | None):
    """Stamp the last successful request time without saving the whole document.

    Saving the settings document from several background jobs at once fails with a timestamp
    mismatch, so the value is written directly."""

    now = frappe.utils.now_datetime()
    if device:
        frappe.db.set_value(
            "Fiscal Device", device, "last_successful_request", now, update_modified=False
        )
    else:
        frappe.db.set_single_value(
            "Fiscal Harmony Settings", "last_successful_request", now, update_modified=False
        )
