# What is fixed on a company's invoice, and what comes from the portal

One file per portal company that bills through this app. A company with no file here must get no invoice
screen: another firm's PAN or bank account can never appear on its bill.

| On the invoice | Where it comes from |
|---|---|
| Your company's name and address | the portal (`environ["portal.company"]`) |
| ESIC code, EPF code, PAN, GST number | the company's file here |
| Bank details, payment line | the company's file here |
| Bill number's first part (`KE/26-27/0292`) | `bill_prefix` in the company's file; the year follows the bill's date (April to March) |
| Client's name, address, GST number, state | the portal (`portal.sub_companies`) |
| Bill number, date, month, particulars, quantity, rate, amounts | typed or worked out when the bill is made |

To add a company, copy `khushi-enterprises.json` and fill it in. `portal_company_id` is the number the portal
gives that company; the file is used only for that number.
