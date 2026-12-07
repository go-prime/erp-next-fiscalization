# Copyright (c) 2026, Eskill Trading (Pvt) Ltd and contributors
# For license information, please see license.txt

from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
from frappe.model.document import Document

from erpnext_fiscalisation.devices import Credentials, get_credentials

if TYPE_CHECKING:
    from frappe.types import DF


class FiscalDevice(Document):
    """A fiscal device for one branch, with its own Fiscal Harmony API key and station."""

    if TYPE_CHECKING:
        branch: DF.Link
        enabled: DF.Check
        fiscalise_from: DF.Date | None
        station: DF.Data
        api_key: DF.Data
        api_secret: DF.Password
        user_profile_id: DF.Data
        last_successful_request: DF.Datetime | None

    def validate(self):
        self.station = (self.station or "").strip()

        if self.has_value_changed("station") and not self.is_new():
            sent = frappe.db.exists(
                "Fiscal Signature",
                {"fiscal_device": self.name, "fiscal_harmony_id": ["is", "set"]},
            )
            if sent:
                frappe.throw(
                    "The station can't change once invoices have been fiscalised on this device."
                )

        duplicate = frappe.db.get_value(
            "Fiscal Device", {"station": self.station, "name": ["!=", self.name]}, "name"
        )
        if duplicate:
            frappe.throw(f"Station {self.station} is already used by {duplicate}.")

    @frappe.whitelist()
    def validate_api_details(self, api_key: str, api_secret: str):
        """Check the API key and secret with Fiscal Harmony, then store them."""

        settings = frappe.get_single("Fiscal Harmony Settings")
        settings.check_credentials(
            Credentials(api_key=api_key, api_secret=api_secret, station=self.station)
        )

        self.api_key = api_key
        self.api_secret = api_secret
        self.last_successful_request = frappe.utils.now_datetime()
        self.save()

        frappe.msgprint(
            "Successfully validated and stored the provided API details.",
            "Authentication Validated",
        )

    @frappe.whitelist()
    def get_device_info(self):
        """Display this device's configuration in Fiscal Harmony."""

        frappe.get_single("Fiscal Harmony Settings").show_device_info(self._credentials())

    @frappe.whitelist()
    def check_user_profile(self):
        """Fetch the Fiscal Harmony user profile ID of this device's account."""

        settings = frappe.get_single("Fiscal Harmony Settings")
        self.user_profile_id = settings.fetch_profile_id(self._credentials())
        self.save()
        frappe.msgprint("User profile fetched and updated.", "Fiscal Harmony: Check User Profile")

    @frappe.whitelist()
    def push_mappings(self):
        """Copy the tax and currency mappings from Fiscal Harmony Settings to this account."""

        if not self.user_profile_id:
            frappe.throw("Check the user profile first.")

        settings = frappe.get_single("Fiscal Harmony Settings")
        credentials = self._credentials()
        settings.sync_mappings("tax", credentials, self.user_profile_id)
        settings.sync_mappings("currency", credentials, self.user_profile_id)
        frappe.msgprint("Tax and currency mappings pushed.", "Fiscal Harmony Mappings")

    def _credentials(self) -> Credentials:
        credentials = get_credentials(self.name)
        if not (credentials.api_key and credentials.api_secret):
            frappe.throw("Set the API key and secret first.")
        return credentials
