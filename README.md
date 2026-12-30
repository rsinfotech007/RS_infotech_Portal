# Invoice Correction (portal app)

**Open files** or **Open folder**: every PDF is corrected in turn (the `L_IC_1` line is removed, **Total gross amount** and the
**Amount in words** are rewritten) and listed with View and Download. **Select / Select all** then **Download** gives a zip holding
one folder, `<folder>-corrected`, with the files under their original names and in the same order (by name, subfolders kept).
The browser does the batch and builds the zip; nothing is stored on the server. Keep the tab open until it finishes.

* Works with IGST, or CGST + SGST, or any other rows between *Net value of goods* and *Total gross amount*.
* The rows below the removed line move up one row, so no blank gap is left.
* The invoice's own embedded fonts are reused (the file stays PDF/A). Where the bold font lacks a character, bold is imitated.
* The words follow the invoice's own style: Lakh/Crore or Million. Under one lakh both read the same, so an INR invoice uses Lakh.

It **refuses, and changes nothing**, when: there is no `L_IC` line; net value plus the remaining rows do not equal the new total;
the old amount in words does not match the old total; the file is signed, password protected, or not made the way the
system makes invoices.

## Add it to the portal
Admin → Apps → **Add an app from GitHub**: repository `https://github.com/rsinfotech007/RS_infotech_Portal`,
branch `invoice-correction`. Then give the app to the company (Companies → Manage) and to each person (Users → Manage).

## Tests
`python -m pytest -q` (needs Flask and pytest). The tests build their own small PDFs: **never commit a real invoice**.
