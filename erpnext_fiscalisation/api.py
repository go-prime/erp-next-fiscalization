"""This module defines API endpoints for receiving data from the Fiscal Harmony platform."""

import json
import jsonschema

from werkzeug.wrappers import Response

import frappe

from erpnext_fiscalisation.fiscal_harmony_integration.doctype.fiscal_harmony_settings.fiscal_harmony_settings import (
    FiscalHarmonySettings,
)

from erpnext_fiscalisation.fiscal_harmony_integration.doctype.fiscal_harmony_log.fiscal_harmony_log import (
    fh_log,
    FiscalHarmonyLogData,
)

SIGNATURE_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "RequestId": {"type": "string"},
            "Success": {"type": "boolean"},
            "Error": {"type": ["string", "null"]},
            "FiscalInvoicePdf": {"type": ["string", "null"]},
            "QrData": {
                "type": ["object", "null"],  # QrData can be an object or null
                "properties": {
                    "QrCodeUrl": {"type": "string"},
                    "VerificationCode": {"type": "string"},
                    "FiscalDay": {"type": "integer"},
                    "DeviceId": {"type": "integer"},
                    "InvoiceNumber": {"type": "integer"},
                },
                "required": [
                    "QrCodeUrl",
                    "VerificationCode",
                    "FiscalDay",
                    "DeviceId",
                    "InvoiceNumber",
                ],
            },
        },
        "required": ["RequestId", "Success"],
    },
}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def capture_signatures() -> Response:
    """Endpoint for the Fiscal Harmony platform to post fiscal signatures to.

    Fiscal Harmony expects a 2xx reply within 5 seconds and retries otherwise, so slow work
    (PDF downloads) is queued, and an unknown request ID is logged and skipped instead of
    failing the whole batch.

    Returns:
        Response: Custom response based on validation of received payload."""

    fiscal_harmony_settings: FiscalHarmonySettings = frappe.get_single(
        "Fiscal Harmony Settings"
    )

    response = Response(mimetype="application/json")
    raw_data = frappe.request.get_data(as_text=True)
    log_data: FiscalHarmonyLogData = {
        "request_url": frappe.request.url,
        "payload": raw_data,
    }

    def reply(status_code: int, body: dict, status: str, error_details: str | None = None):
        response.status_code = status_code
        response.data = json.dumps(body, separators=(",", ":"))
        log_data["response"] = json.dumps(body, indent=2)
        log_data["response_status_code"] = status_code
        log_data["status"] = status
        if error_details:
            log_data["error_details"] = error_details

    received_signature = frappe.get_request_header("X-Api-Signature")
    if not fiscal_harmony_settings.test_signature(received_signature, raw_data):
        log_data["signature_valid"] = False
        reply(
            401,
            {"error": "Unauthorized - Invalid signature"},
            "Unauthorised",
            "Received an invalid signature.",
        )
        fh_log(log_data)
        return response

    try:
        payload = json.loads(raw_data)
        jsonschema.validate(payload, SIGNATURE_SCHEMA)

        unknown = []
        for result in payload:
            name = frappe.db.get_value(
                "Fiscal Signature",
                {"fiscal_harmony_id": result["RequestId"]},
                "name",
                order_by="creation desc",
            )
            if not name:
                unknown.append(result["RequestId"])
                continue

            frappe.get_doc("Fiscal Signature", name).apply_result(result)

        frappe.db.commit()
        reply(
            200,
            {"status": "Success"},
            "Success",
            f"Unknown RequestIds skipped: {', '.join(unknown)}" if unknown else None,
        )

    except json.JSONDecodeError:
        reply(
            400,
            {"error": "Invalid JSON"},
            "Invalid JSON",
            "Invalid JSON data received from Fiscal Harmony.",
        )

    except jsonschema.ValidationError as exc:
        reply(
            400,
            {"error": "Invalid JSON structure", "details": str(exc)},
            "Invalid JSON",
            "Invalid JSON structure received from Fiscal Harmony.",
        )

    except Exception as exc:  # pylint: disable=broad-except
        frappe.db.rollback()
        frappe.log_error(
            "Fiscal Harmony Integration",
            f"Exception occurred: {str(exc)}\nReceived data: {raw_data}",
        )
        reply(
            500,
            {"error": "Internal Server Error", "details": str(exc)},
            "Failure",
            str(exc),
        )

    fh_log(log_data)

    return response
