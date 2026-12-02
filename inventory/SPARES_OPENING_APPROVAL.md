# Spares quantities and opening workflows

## Current behavior

Quantity entered when adding a spare posts opening stock immediately with the
selected date, unit, creator, and stock transaction reference. Spare-create
permission is sufficient; no spare-opening request/review grant is required.
Item creation, quantity, prices and audit records commit together or roll back.
Repeating the same creation request ID does not duplicate stock; changed payloads
with the same ID are rejected. Leaving quantity blank preserves an unknown opening.

Active Admin accounts (effective Admin role or superuser) have full Spares
catalogue, movement-history, stock-posting and unit-price access. This is enforced
on the backend, independently of explicit opening grants. Admin can initialize an
existing spare through Edit → Quantity or Stock IN; no approval queue is shown.
Once initialized, dated Stock IN/OUT changes quantities instead of overwriting
history. Zero openings, duplicate-save protection, date checks and insufficient
stock checks remain supported.

The frontend's previous opening-authority notice is removed. Admin direct openings
supersede pending proposals with audited rejection decisions, rather than leaving
an impossible-to-approve queue. Migration 0022 adds an Admin-override marker with a
model-level Admin check; independent review constraints still apply to ordinary
review decisions. No existing stock is changed by the migration.

The older independent opening-request/review API remains for non-Admin accounts
that explicitly use it to initialize existing spares. Its explicit grants and
no-self-review rules remain applicable to that separate API. They do not gate
Quantity on Add Spare or Admin's direct stock workflow.

Spares departments load from Masters → Departments and preserve historical labels.
`quantity_date` marks the opening business date; the authenticated actor and
recorded timestamp are retained. Monthly balances and Excel use dated stock facts.

Deploy the frontend/backend and run `python manage.py migrate` before restarting
for the Admin override marker (inventory 0022).

Stock IN now uses a searchable Spare textbox, querying the active register by
name/code across catalogue pages. No matches offers Add new spare to users with
create permission. The inline form saves the new master and its dated initial
quantity in the existing atomic creation operation; retry IDs avoid duplicate
items or stock. Initial price, supplier, department and storage location are
preserved. Selecting an existing result loads its latest unit/available stock.

Stock OUT uses the same name/code search textbox. Its `available_only=true`
filter removes unknown/zero stock before pagination, so issuing is not limited
to spares visible on the current catalogue page. Creation stays in Stock IN.
