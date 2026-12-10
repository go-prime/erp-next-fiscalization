# Copyright (c) 2024, Eskill Trading (Pvt) Ltd and contributors
# For license information, please see license.txt

# pylint: disable=not-an-iterable

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from typing import TYPE_CHECKING

import requests

import frappe
from frappe.model.document import Document

from erpnext_fiscalisation.devices import (
    Credentials,
    all_credentials,
    get_credentials,
    mark_successful_request,
)
from erpnext_fiscalisation.fiscal_harmony_integration.doctype.fiscal_harmony_log.fiscal_harmony_log import (
    fh_log,
    FiscalHarmonyLogData,
)

if TYPE_CHECKING:
    from frappe.types import DF
    from erpnext_fiscalisation.fiscal_harmony_integration.doctype.fiscal_signature.fiscal_signature import (
        FiscalSignature,
    )

DEFAULT_APPLICATION = "ESkill"
STATUS_BATCH_SIZE = 100
"""Fiscal Harmony accepts at most 100 request IDs per status call."""


class FiscalHarmonySettings(Document):
    """This doctype manages interactions with the Fiscal Harmony API."""

    __ERROR_TITLE = "Fiscal Harmony Error"
    __TIMEOUT = 30
    """Default timeout for requests."""

    if TYPE_CHECKING:
        endpoint: DF.Data
        application_name: DF.Data
        station: DF.Data
        fiscalise_from: DF.Date
        user_profile_id: DF.Data
        api_key: DF.Data
        api_secret: DF.Password
        last_successful_request: DF.Datetime
        currency_mappings: DF.Table
        tax_mappings: DF.Table

    def validate(self):
        """Validate the Fiscal Harmony Settings form data."""

        url_regex = r"^https://[a-z]+\.([a-z]+\.)*(co\.zw|com)/[a-z]+$"

        if not re.match(url_regex, self.endpoint or ""):
            frappe.throw("Please enter a valid URL for the endpoint, then try again.")

    # ------------------------------------------------------------------
    # Form actions on the settings (single device credentials)
    # ------------------------------------------------------------------

    @frappe.whitelist()
    def check_supported_currencies(self):
        """Display a list of currency codes supported by Fiscal Harmony."""

        response = self.get_or_throw("/currencymapping/supported-currencies", self._credentials())

        message = "Supported currencies are:<br/><ul>"
        currency_list = response.text.strip(r"[]").replace('"', "").split(r",")
        for currency in currency_list:
            message += f"<li>{currency}</li>"
        message += "</ul>"

        frappe.msgprint(message)

    @frappe.whitelist()
    def check_user_profile(self):
        """Updates the Fiscal Harmony user profile."""

        self.user_profile_id = self.fetch_profile_id(self._credentials())
        self.save()
        frappe.msgprint(
            "User profile fetched and updated.",
            title="Fiscal Harmony: Check User Profile",
        )

    @frappe.whitelist()
    def get_device_info(self):
        """Displays the Fiscal Harmony fiscal device config to the user."""

        self.show_device_info(self._credentials())

    @frappe.whitelist()
    def validate_api_details(self, api_key: str, api_secret: str):
        """Validate the provided API details, and submit them if they are correct.

        Args:
            api_key (str): The API Key to authenticate with Fiscal Harmony.
            api_secret (str): The API Secret to authenticate with Fiscal Harmony."""

        self.check_credentials(
            Credentials(api_key=api_key, api_secret=api_secret, station=self._station())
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
    def validate_currency_mappings(self):
        """Push the currency mappings to the account of the settings' credentials."""

        self._validate_mappings("currency")

    @frappe.whitelist()
    def validate_tax_mappings(self):
        """Push the tax mappings to the account of the settings' credentials."""

        self._validate_mappings("tax")

    def _validate_mappings(self, route_name: str):
        if not self.user_profile_id:
            frappe.throw("Check the user profile first.", title=self.__ERROR_TITLE)

        ids = self.sync_mappings(route_name, self._credentials(), self.user_profile_id)
        for row in self.get(f"{route_name}_mappings"):
            row.set(f"{route_name}_id", ids.get(row.name))
        self.save()

        frappe.msgprint(
            f"{route_name.capitalize()} mappings successfully validated.",
            f"Validate {route_name.capitalize()} Mappings",
        )

    # ------------------------------------------------------------------
    # Operations used by both the settings and Fiscal Device forms
    # ------------------------------------------------------------------

    def check_credentials(self, credentials: Credentials):
        """Throw unless `credentials` authenticate with Fiscal Harmony."""

        response, error = self.request("GET", "/fiscaldevice", credentials)
        if response is None:
            frappe.throw(f"Fiscal Harmony could not be reached: {error}")

        if not response.ok:
            match response.status_code:
                case 401:
                    frappe.throw("Failed to authenticate. Please check API details.")
                case 404:
                    frappe.throw("Unable to locate service, please check endpoint address.")
                case _ if response.status_code >= 500:
                    frappe.throw("The revenue authority is unavailable.")
                case _:
                    frappe.throw("Failed to authenticate. Please check provided details.")

    def fetch_profile_id(self, credentials: Credentials) -> str:
        """Return the Fiscal Harmony user profile ID of `credentials`."""

        response = self.get_or_throw("/profile", credentials)
        return str(response.json().get("Id", ""))

    def show_device_info(self, credentials: Credentials):
        """Display the fiscal device configuration of `credentials`."""

        response = self.get_or_throw("/fiscaldevice", credentials)

        def print_value(key: str, value, indent: int = 0) -> str:
            if isinstance(value, str) and value.startswith(r"{") and value.endswith(r"}"):
                value = json.loads(value)

            message = f'<strong style="margin-left: {indent}rem">{key}</strong>:'
            if isinstance(value, dict):
                message += "<br/>"
                for inner_key, inner_value in value.items():
                    message += print_value(inner_key, inner_value, indent + 1)

            elif isinstance(value, list):
                message += '<br/><ol style="margin-bottom: 0">'
                for item in value:
                    message += f"<li>{print_value(key, item, indent + 1)}</li>"
                message += "</ol>"

            else:
                message += f" {value}<br/>"

            return message

        message = ""
        for key, value in response.json().items():
            message += print_value(key, value)

        frappe.msgprint(message, "Fiscal Device Info")

    def sync_mappings(
        self,
        route_name: str,
        credentials: Credentials,
        user_profile_id: str,
    ) -> dict[str, int]:
        """Make the remote mappings of one account match this document's mapping table.

        Remote mappings are matched on their key (tax code or source currency), so this works
        for any account, not only the one whose IDs were stored on the rows.

        Args:
            route_name (str): "tax" or "currency".
            credentials (Credentials): The account to update.
            user_profile_id (str): The account's Fiscal Harmony user profile ID.

        Returns:
            dict[str, int]: Remote mapping ID by mapping row name."""

        fields = {
            "tax": {"TaxCode": "tax_code", "DestinationTaxId": "destination_tax_id"},
            "currency": {
                "SourceCurrency": "system_currency",
                "DestinationCurrency": "fiscal_harmony_currency",
            },
        }[route_name]
        key_field = next(iter(fields))
        route = f"/{route_name}mapping"

        remote_by_key: dict[str, int] = {}
        remote_ids: set[int] = set()
        for remote in self.get_or_throw(route, credentials).json() or []:
            remote_ids.add(remote["Id"])
            if remote.get(key_field) is not None:
                remote_by_key.setdefault(str(remote[key_field]), remote["Id"])

        kept: dict[str, int] = {}
        for row in self.get(f"{route_name}_mappings"):
            data = {"UserId": int(user_profile_id)}
            for fh_field, erp_field in fields.items():
                data[fh_field] = row.get(erp_field)

            remote_id = remote_by_key.get(str(data[key_field]))
            stored_id = row.get(f"{route_name}_id")
            if remote_id is None and stored_id and int(stored_id) in remote_ids:
                remote_id = int(stored_id)

            if remote_id is None:
                response = self.send_or_throw("POST", route, credentials, data)
                remote_id = response.json()["Id"]
            else:
                data["Id"] = remote_id
                self.send_or_throw("PUT", f"{route}/{remote_id}", credentials, data)

            kept[row.name] = int(remote_id)

        for remote_id in remote_ids - set(kept.values()):
            self.send_or_throw("DELETE", f"{route}/{remote_id}", credentials)

        return kept

    # ------------------------------------------------------------------
    # Fiscalisation
    # ------------------------------------------------------------------

    def fiscalise_transaction(self, signature: "FiscalSignature"):
        """Send the invoice/credit note of `signature` to Fiscal Harmony.

        Never raises: every failure is recorded on the signature, which the scheduler
        retries later.

        Args:
            signature (FiscalSignature): The document that stores the fiscal result."""

        credentials = get_credentials(signature.fiscal_device)
        if not (credentials.api_key and credentials.api_secret):
            signature.mark_failed("No API key and secret are set for this device.")
            signature.save(ignore_permissions=True)
            return

        try:
            data = signature.get_payload_data()
        except Exception as exc:  # pylint: disable=broad-except
            frappe.clear_last_message()
            signature.mark_failed(f"Could not build the fiscal payload: {_text(exc)}")
            signature.save(ignore_permissions=True)
            return

        route = "creditnote" if "CreditNoteId" in data else "invoice"
        response, error = self.request("POST", route, credentials, data)

        if response is None:
            signature.mark_failed(f"Fiscal Harmony could not be reached: {error}")
        elif response.ok:
            signature.mark_submitted(response.text.strip().strip('"'))
        else:
            signature.mark_failed(
                f"Fiscal Harmony returned {response.status_code} {response.reason}: "
                f"{response.text[:1000]}"
            )

        signature.save(ignore_permissions=True)

    def fetch_statuses(self, credentials: Credentials, signatures: list["FiscalSignature"]):
        """Ask Fiscal Harmony for the result of submitted signatures and record it.

        Only requests from the last 7 days are available. Never raises.

        Args:
            credentials (Credentials): The device the signatures were sent with.
            signatures (list[FiscalSignature]): Signatures with a Fiscal Harmony request ID."""

        by_id = {s.fiscal_harmony_id: s for s in signatures if s.fiscal_harmony_id}
        ids = list(by_id)

        for start in range(0, len(ids), STATUS_BATCH_SIZE):
            batch = ids[start : start + STATUS_BATCH_SIZE]
            response, _error = self.request("POST", "status", credentials, batch)
            if response is None or not response.ok:
                continue

            try:
                results = response.json() or []
            except ValueError:
                continue

            for result in results:
                signature = by_id.get(result.get("RequestId"))
                if signature:
                    signature.apply_result(result)

    def fetch_signature_data(self, signature: "FiscalSignature"):
        """Fetch the result of one signature that did not arrive by webhook."""

        if not signature.fiscal_harmony_id or signature.fdms_url:
            return

        self.fetch_statuses(get_credentials(signature.fiscal_device), [signature])

    def download_fiscal_pdf(self, signature: "FiscalSignature") -> bytes | None:
        """Download the fiscal PDF listed on the signature.

        Args:
            signature (FiscalSignature): The document that stores the fiscal result.

        Returns:
            bytes|None: The content of the downloaded PDF."""

        if not signature.fiscal_harmony_filename:
            frappe.log_error(
                "Fiscal Harmony: PDF Error",
                f"No PDF available for signature {signature.name}.",
            )
            return None

        response, _error = self.request(
            "GET",
            f"/download/{signature.fiscal_harmony_filename}",
            get_credentials(signature.fiscal_device),
            log_response=False,
        )
        if response is None or not response.ok:
            return None

        return response.content

    def test_signature(self, received_signature: str | None, raw_data: str) -> Credentials | None:
        """Return the credentials whose secret produced `received_signature`, if any.

        Args:
            received_signature (str): The signature included in the headers of the received request.
            raw_data (str): The body of the received request.

        Returns:
            Credentials|None: The matching credentials, or None when the signature is invalid."""

        if not received_signature:
            return None

        for credentials in all_credentials():
            expected = sign_payload(credentials.api_secret, raw_data)
            if hmac.compare_digest(received_signature, expected):
                return credentials

        return None

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def request(
        self,
        method: str,
        route: str,
        credentials: Credentials,
        data=None,
        log_response: bool = True,
    ) -> tuple[requests.Response | None, str | None]:
        """Send one request to Fiscal Harmony and log it. Never raises.

        Args:
            method (str): The HTTP method.
            route (str): The path for the request.
            credentials (Credentials): The device to send it as.
            data (optional): The JSON body. Bodies are signed.
            log_response (bool): Whether to store the response body in the log.

        Returns:
            tuple: (response, None), or (None, error) when Fiscal Harmony could not be reached."""

        url = self._get_request_url(route)
        headers = self._get_headers(credentials)
        payload = None
        if data is not None:
            payload = encode_data(data)
            headers["X-Api-Signature"] = sign_payload(credentials.api_secret, payload)
            headers["Content-Type"] = "application/json"

        log_data: FiscalHarmonyLogData = {
            "request_url": f"{method} {url}",
            "payload": json.dumps(data, indent=2) if data is not None else "",
        }

        try:
            response = requests.request(
                method,
                url,
                data=payload,
                headers=headers,
                timeout=FiscalHarmonySettings.__TIMEOUT,
            )
        except requests.RequestException as exc:
            log_data["status"] = "Failure"
            log_data["response_status_code"] = 0
            log_data["response"] = "(no response)"
            log_data["error_details"] = str(exc)
            fh_log(log_data)
            return None, str(exc)

        log_data["response_status_code"] = response.status_code
        # The log's response field is mandatory, so say why a body was left out.
        log_data["response"] = response.text if log_response else "(response body not logged)"
        if response.ok:
            log_data["status"] = "Success"
            mark_successful_request(credentials.device)
        else:
            log_data["error_details"] = response.reason
            match response.status_code:
                case 400:
                    log_data["status"] = "Invalid JSON"
                case 401:
                    log_data["status"] = "Unauthorised"
                    log_data["signature_valid"] = False
                case _:
                    log_data["status"] = "Failure"

        fh_log(log_data)
        return response, None

    def get_or_throw(self, route: str, credentials: Credentials) -> requests.Response:
        """GET `route`, throwing a readable error unless it succeeds."""

        return self.send_or_throw("GET", route, credentials)

    def send_or_throw(
        self, method: str, route: str, credentials: Credentials, data=None
    ) -> requests.Response:
        """Send a request, throwing a readable error unless it succeeds."""

        response, error = self.request(method, route, credentials, data)
        if response is None:
            frappe.throw(f"Fiscal Harmony could not be reached: {error}", title=self.__ERROR_TITLE)
        if not response.ok:
            frappe.throw(
                f"{method} {route} failed with {response.status_code}: {response.reason}",
                title=self.__ERROR_TITLE,
            )
        return response

    def _credentials(self) -> Credentials:
        if not self.api_key:
            frappe.throw("Set the API key and secret first.", title=self.__ERROR_TITLE)

        return Credentials(
            api_key=self.api_key,
            api_secret=self.get_password("api_secret", raise_exception=False) or "",
            station=self._station(),
        )

    def _station(self) -> str:
        return self.get("station") or "ERPNext"

    def _get_request_url(self, route: str) -> str:
        if route.startswith(r"/"):
            return self.endpoint + route

        return f"{self.endpoint}/{route}"

    def _get_headers(self, credentials: Credentials) -> dict[str, str]:
        return {
            "X-Api-Key": credentials.api_key,
            "X-Application": self.get("application_name") or DEFAULT_APPLICATION,
            "X-App-Station": credentials.station,
        }


def encode_data(data) -> str:
    """Encode `data` as the exact JSON string that is sent and signed."""

    return json.dumps(data, separators=(",", ":"), sort_keys=True)


def sign_payload(api_secret: str, payload: str) -> str:
    """Return the Base64 HMAC-SHA256 signature of `payload` keyed with `api_secret`."""

    digest = hmac.new(
        api_secret.encode("utf-8"),
        msg=payload.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()

    return base64.b64encode(digest).decode("utf-8")


def _text(exc: Exception) -> str:
    """A plain-text message for `exc`, without the HTML frappe.throw may add."""

    return re.sub(r"<[^>]+>", " ", str(exc)).strip() or exc.__class__.__name__
