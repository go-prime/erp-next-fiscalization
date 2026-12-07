// Copyright (c) 2024, Eskill Trading (Pvt) Ltd and contributors
// For license information, please see license.txt

const statusColours = {
  Queued: "orange",
  Submitted: "blue",
  Fiscalised: "green",
  Failed: "red",
  Rejected: "red",
  Cancelled: "gray",
};

frappe.listview_settings["Fiscal Signature"] = {
  add_fields: ["sales_invoice", "status", "error"],
  colwidths: {
    sales_invoice: 1,
  },
  get_indicator: (doc) => [
    __(doc.status || "Queued"),
    statusColours[doc.status] || "gray",
    `status,=,${doc.status || "Queued"}`,
  ],
  hide_name_column: true,
};
