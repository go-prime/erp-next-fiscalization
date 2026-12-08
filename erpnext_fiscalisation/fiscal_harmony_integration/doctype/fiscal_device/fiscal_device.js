// Copyright (c) 2026, Eskill Trading (Pvt) Ltd and contributors
// For license information, please see license.txt

frappe.ui.form.on("Fiscal Device", {
  refresh(frm) {
    if (frm.is_new()) return;

    frm.add_custom_button(__("Update API Key"), () => updateApiKey(frm));

    if (!frm.doc.api_key) return;

    const call = (method) => {
      if (frm.is_dirty()) {
        frappe.msgprint(__("Save the device first."));
        return;
      }
      frappe.call({ doc: frm.doc, method, callback: () => frm.reload_doc() });
    };

    frm.add_custom_button(__("Get Device Info"), () => call("get_device_info"), __("Fiscal Harmony"));
    frm.add_custom_button(__("Check User Profile"), () => call("check_user_profile"), __("Fiscal Harmony"));
    frm.add_custom_button(__("Push Mappings"), () => call("push_mappings"), __("Fiscal Harmony"));
  },
});

/**
 * Prompt for this device's API key and secret, and store them if Fiscal Harmony accepts them.
 * @param frm A reference to the form body.
 */
const updateApiKey = (frm) => {
  frappe.prompt(
    [
      { label: "API Key", fieldname: "api_key", fieldtype: "Data", reqd: true, default: frm.doc.api_key },
      { label: "API Secret", fieldname: "api_secret", fieldtype: "Password", reqd: true },
    ],
    (values) => {
      frappe.call({
        doc: frm.doc,
        method: "validate_api_details",
        args: { api_key: values.api_key.trim(), api_secret: values.api_secret.trim() },
        callback: () => frm.reload_doc(),
      });
    },
    __("Update API Key & Secret"),
    __("Submit")
  );
};
