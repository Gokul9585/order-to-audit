# Order-to-Audit System

Prototype for a small food manufacturer: salesman order -> GST invoice -> dispatch, and raw material -> BOM production run -> finished goods -> reports.

## How to run
Python 3.9 or newer. No install needed.
    python app.py
Open http://localhost:8000
Test the benchmark: python test_benchmark.py

## Logins (password for all: pass)
- sales_a, sales_b: salesman
- admin: factory admin
- prod: production supervisor
- auditor: read-only reports
- owner: dashboard

## Stack and why
Python standard library and SQLite. One command to run, nothing to install.

## Features built
- Roles and login
- Masters: products, customers, raw materials, BOM
- Mobile order entry, admin approval with stock check
- GST invoice (CGST+SGST or IGST) as PDF, FY invoice numbers
- Dispatch, payments, outstanding and ageing
- Production run: raw stock down, finished stock up, variance flags above 3%
- Stock summary and stock ledger
- Cost per packet
- Reports with CSV export: sales, GST, purchase, stock, production, outstanding
- Audit log, credit note for cancelled invoices

## Benchmark results
- Flour 120 kg, oil 19.5 L, pouches 306
- Finished goods: 238 after run, 88 after dispatch
- Yield variance -6% (flagged), oil variance +5% (flagged)
- Retailer A invoice: 7500 + 187.50 + 187.50 = 7875
- Retailer A outstanding: 3875
- Distributor B: shortage of 32 packets flagged, IGST applies
- Cost per packet: Rs 31.14

## Costing method
Raw and packaging cost = weighted average purchase rate (opening stock + purchases).
Flour = (100x42 + 60x45)/160 = 43.125 per kg.
Labour (1200) and gas/power (600) are added fully to the run.
Cost per packet = total 5855 / 188 good packets = 31.14.

## Notes
- Cartons show -10% variance (9 used vs 10 standard) and are flagged.
- Money uses Decimal, not float.
- Stock is the sum of ledger movements, never overwritten.

## Known gaps
- No offline order sync
- No batch or expiry tracking
- PDF is simple text
- Passwords are plain text (demo only)# order-to-audit
Order-to-audit system for a food manufacturer: orders, GST invoices, BOM production, stock ledger and reports
