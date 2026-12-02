# Monthly spares ledger and Excel

Open ERP → Inventory → Spares → Monthly ledger & Excel. Select a month and
optionally search an item/code. Download Excel includes all matching spares,
independent of catalogue pagination, and a second tab of dated transactions.

GET `/api/erp/spares/monthly-ledger/?month=2026-11` requires spare-view and
movement-history permissions. Add `download=xlsx` for an Excel workbook with
typed dates/numbers, literal client text, column filters and frozen headers.

Opening equals the recorded initial count plus preceding IN minus preceding OUT.
If the initial count is in the selected month, its quantity is shown as the opening
with its actual date. Monthly IN/OUT exclude that count to avoid double counting.
Closing = Opening + IN − OUT. The following month's opening uses the same dated
history and equals this closing, including year boundaries and inactive items.
Backdated records recalculate all affected months; there is no period-lock feature.

Amount = closing × latest dated price on/before month end, rounded to two decimal
places. Priced IN entries and explicit effective-date price records supply rates;
recording time breaks same-date ties. This follows the client's unit-price rule,
not FIFO/weighted-average costing. Unlike units are not summed. Known amounts are
summed separately from the count of incomplete items. Existing price fields have
no currency, so no currency is invented.

POST `/api/erp/spares/<id>/unit-prices/` takes `request_id`, `date`, `price` and
requires spare-edit permission. Price records are immutable, audited and retry-safe.
Corrections append a record; they preserve old effective-date prices. Existing
master prices are seeded only as of migration day. Use Set unit price to enter a
confirmed historical price. New/master price edits also create dated records.

Unknown openings/prices remain unknown. Undated historical movements are flagged
rather than silently dated from timestamps. Transactions show business dates and
recorded timestamps. Add Spare accepts optional `quantity_date` alongside quantity
to record a correctly dated initial quantity directly, without approval.
Stock posting continues to reject pre-opening dates and dated negative balances.

Deploy migration 0021, restart the backend and rebuild/deploy the frontend. Excel
generation uses the backend's existing openpyxl dependency. No live deployment was
performed. Tests cover November/December carry-forward, backdated movements,
historical/zero rates, permissions, quantity dates and Excel values/types.

Money outputs use three-digit comma grouping and two decimal places, such as
10,000.00, in the UI and Excel. The UI formats decimal strings without floating
point conversion; quantities and stored unit-price precision are unchanged.
