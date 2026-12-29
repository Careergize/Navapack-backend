# Account ERP and TallyPrime comparison

Local comparison against TallyPrime Release 7.2.1 and the NavaPack comparison sample. This is a working inventory of the areas reviewed. A matching screen does not establish matching accounting behavior. No production deployment is included.

| Area | NavaPack local implementation | Comparison and remaining work |
| --- | --- | --- |
| Gateway and navigation | Keyboard navigation, Go To, company selection | Screen structure reviewed. Full menu and shortcut coverage remains incomplete. |
| Groups | Create, alter, hierarchy, chart list | Group creation and list workflows reviewed. Group Summary now supports group and ledger views and monthly totals. Advanced group settings need further comparison. |
| Ledgers | Create, alter, chart list, ledger vouchers, opening balance | List and entry workflows reviewed. Bank, tax, bill-wise and interest options need further scenario testing. |
| Contra, payment, receipt, journal | Voucher entry, ledger selection, bill allocation, narration, drafts and correction | Entry screens and configuration reviewed. Automated tests cover posting, drafts, rollback and eligible corrections. Complex linked vouchers need further comparison. |
| Sales and purchase | Item/accounting entry, tax, party, orders and stock links | Entry workflows exist. Invoice printing, returns, discounts, round-off and tax scenarios need end-to-end comparison. |
| Credit and debit notes | Linked returns and adjustments | Implementation present. Detailed Tally interaction and tax cases remain unverified. |
| Optional and post-dated vouchers | Draft lifecycle and explicit posting | Draft behavior tested. Full memorandum and optional voucher inclusion in scenarios remains incomplete. |
| Reversing journals and scenarios | Separate temporary journals, expiry, cancellation and scenario trial balance | Register layout reviewed against TallyPrime. Tests verify that temporary entries do not post to the regular books. Scenario voucher-type inclusion/exclusion and comparative columns remain open. |
| Day Book | Period, filters, views, columnar display, voucher actions | Layout and menus reviewed. Additional Tally exception and comparison options remain incomplete. |
| Profit & Loss | Classified income and expenses, drill-down, configurable view | Financial reporting exists. Full Tally stock valuation, manufacturing and closing adjustment parity remains unverified. |
| Balance Sheet and Trial Balance | Balance-sheet and ledger balances, drill-down | Reports exist. Comparative columns and every Tally configuration remain incomplete. |
| Receipts and Payments | Two-column report, cash movements, opening/closing, group/ledger view | Layout inspected. Internal transfers are excluded. Mixed cash entries are shown separately for review. Additional Tally report controls remain incomplete. |
| Statistics | Voucher and master counts, period, monthly drill-down, configuration | Layout and drill-down inspected. Automated count tests cover posted and cancelled vouchers. Full audit statistics remain incomplete. |
| Cash and Bank Book | Cash/bank activity and ledger access | Banking workspace exists. Exact book layout and all drill-downs remain unverified. |
| Banking | Reconciliation and bank document workflows | Available locally. Statement formats, payment instruments and bank integrations need further comparison. |
| Receivables and payables | Bill allocation, ageing, outstanding reports and interest tools | Available locally. Advanced credit and interest scenarios remain unverified. |
| Stock masters and summary | Items, groups, categories, units, godowns and movement reports | Available locally. Tally monthly stock, group/category and godown report interactions need further comparison. |
| Stock vouchers | Receipts, deliveries, stock journal, physical stock and transfers | Local workflows exist. Linked voucher and valuation edge cases need further comparison. |
| Orders and job work | Sales/purchase orders and stock job-work movements | Available locally. Tally job-work order lifecycle and third-party stock reporting remain incomplete. |
| Budgets and cost centres | Planning, cost categories and allocation | Available locally. Tally scenarios and budget comparison views remain unverified. |
| Currency | Company currency and explicit transaction exchange rate | Available locally. Full forex gain/loss and revaluation workflows remain unverified. |
| Tax | Uganda VAT/LED and configurable company tax settings | Local rules require jurisdiction-specific validation. Indian GST/TDS statutory returns and filing parity remain incomplete. |
| Security and audit | Company roles, immutable postings and reversal evidence | Local controls exist. Tally audit edit-log, user statistics and security configuration parity remain incomplete. |
| Data exchange | Local exports and master import | Tally XML/TDL exchange, backup/restore, synchronization and integration parity remain incomplete. |
| Payroll | No verified equivalent in the accounting workspace | Payroll masters, attendance, processing and statutory reporting remain open. |
| Analysis | Cash flow, customer profitability, group summaries, Funds Flow and Ratio Analysis | Funds Flow and Ratio Analysis screens and calculations are available locally. Ratio definitions and current-account classifications need validation against identical Tally data. Full comparative report controls remain open. |

## Reference material

- [Accounting in TallyPrime](https://help.tallysolutions.com/tally-prime/accounting/accounting-in-tally-prime/)
- [Accounting and financial reports](https://help.tallysolutions.com/accounting-financial-reports-tally/)
- [Ledgers and groups](https://help.tallysolutions.com/ledgers-and-groups-in-tallyprime/)
- [Stock item management](https://help.tallysolutions.com/stock-item-management-tally/)
- [Godown reports](https://help.tallysolutions.com/tally-prime/inventory-reports/godown-summary-tally/)
- [Bank reconciliation reports](https://help.tallysolutions.com/bank-recon-reports/)

## Validation

Use a separate local comparison company for sample entries. Compare the voucher, ledger, trial balance, P&L, balance sheet and inventory consequences for each scenario. Keep production and client records unchanged during comparison. Run the accounting workflow tests and frontend type check and build after each change.
