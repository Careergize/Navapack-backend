# Navapack Backend

Standalone Job Cards can select a saved Costing Mixing product using its stable
mix ID and current entry version. The server copies the saved mix, chosen Kgs or
Actual Mixing basis, explicit kg batch output and exact raw-material links into
the job, calculates scaled requirements, and retains that snapshot for costing
revisions. Stale mix versions and missing materials/output are rejected. Existing
model-based jobs and finished-goods inventory postings keep their own workflow.

## Integrated ERP

This Django project now hosts HR/Marketing and the existing ERP apps:
`accounts`, `erp`, `inventory`, `quotations`, `accounting`, and `finance_gateway`.
Start this backend locally with `python manage.py runserver 8000 --settings=navapackbackend.local_settings`
and `Navapack-UI` on port 3000/3001. The explicit local settings use the migrated
SQLite database and preserve the main settings' PostgreSQL configuration. The original
ERP sibling projects are retained as source references, with no runtime dependency.

ERP APIs are namespaced under `/api/erp/`, including `/auth/login/`, `/auth/me/`,
`/auth/refresh/`, `/auth/logout/`, `/production-workflow/`, `/raw-inventory/`,
`/accounting/`, `/quotations/`, `/customers/` and `/finished-stock/`.
The existing `/api/login/`, `/api/users/`, marketing and public product routes
retain their behavior. ERP product, unit and user models are distinct from the
existing marketing models; their routes do not collide.

Install `requirements.txt` and run `python manage.py migrate`. The default Django
user remains unchanged for HR/Marketing; `accounts.User` preserves ERP identities,
assigned roles and permissions. ERP foreign keys point explicitly to that model.
ERP JWT sessions use access/refresh tokens, rotating refresh identifiers and
server-side revocation, independently of the HR/Marketing token API.

For a first-time SQLite import into an unused ERP schema:

```powershell
python manage.py migrate --settings=navapackbackend.local_settings
python manage.py import_erp_database ..\ERP-Backend\db.sqlite3 --settings=navapackbackend.local_settings
```

Back up the destination database first. The importer opens the source read-only,
preserves ERP primary keys and password hashes, remaps content types/permissions,
and validates foreign keys before committing. It refuses to overwrite existing
ERP operational records. It replaces migration-seeded ERP reference data only;
existing HR/Marketing users and records are preserved. The local integration
backup is `.local/pre-erp-integration.sqlite3` and is excluded from Git.
This importer targets SQLite; production PostgreSQL cutover requires a separate
data migration. No production deployment has been performed.

External Finance/Frappe launch remains disabled. Configure server email/WhatsApp
settings explicitly before using those delivery features. Original ERP modules
retain their existing persistence and workflow limitations.

Run backend regressions against the disposable test database:

```powershell
python manage.py test --settings=navapackbackend.test_settings --noinput
```

The test settings use a fast password hasher only for tests; the running server
continues to use its normal password hashing configuration.

## Setup

```powershell
py -m venv .venv
.venv\\Scripts\\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Create a local `.env` file with your PostgreSQL connection settings
(`DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, and `DB_PORT`) before
running migrations.

After pulling changes, run `python -m pip install -r requirements.txt`
and `python manage.py migrate`. The requirements include
`django-auditlog==3.4.1`, which provides the `auditlog` module; migrations
create its database tables. Each developer installs dependencies in
their own Python environment.

## Salesperson linking

Active users with an approved profile in the Sales department automatically
receive a linked salesperson when their user or profile is saved, including
approval through the API and edits in Django admin. Names fall back to email
or username when blank; duplicate names receive a user ID suffix. Existing
unlinked salesperson records are not automatically claimed by matching names
or emails.

Run `python manage.py migrate` during deployment to backfill existing approved
Sales users. Users without profiles need a profile with an employee ID,
department `Sales`, and approval first. Losing approval, leaving Sales, account
deactivation, or profile deletion deactivates the linked Sales salesperson while
preserving historical records. Bulk `QuerySet.update()` bypasses synchronization;
use individual model saves for profile/account changes.

## Department API

Departments are managed in Django admin and through these endpoints:

- `GET /api/departments/` — list departments (initial values: Sales, HR, Marketing)
- `POST /api/departments/` — create a department with `{"name": "Operations"}`
- `GET /api/departments/<id>/` — retrieve a department
- `PUT` / `PATCH /api/departments/<id>/` — update a department
- `DELETE /api/departments/<id>/` — delete a department

The migration also adds Sales, HR, and Marketing to the existing
`/api/lists/` department dropdown while preserving existing options.

## Customer contact email

Customer pipeline records also accept and return `estimated_price`, a decimal
amount with up to 15 digits and two decimal places (for example,
`"estimated_price": "1250.75"`). It defaults to `0.00` for existing records and
when omitted on creation. It is editable and visible in Django admin. The field
is stored independently of `estimated_value_ugx`; no total is calculated automatically.
The API also accepts and returns `estimated_price_ugx` as an alias for the same
database field. If both names are supplied, their values must match.

Customer pipeline (`/api/pipeline/`) and daily activity (`/api/daily-activities/`)
records accept and return an optional `email` field, for example
`"email": "contact@example.com"`. POST, PUT, and PATCH validate email format;
omit it on creation or send `"email": ""` when no contact email is available.
Existing records receive an empty string after `python manage.py migrate`.
Both fields can be edited and searched in Django admin.

## Product API

- `GET /api/products/` — list products
- `POST /api/products/` — create a product
- `GET /api/products/<id>/` — retrieve a product
- `PUT` / `PATCH /api/products/<id>/` — update a product
- `DELETE /api/products/<id>/` — delete a product

Example POST payload:

```json
{
  "name": "Sample box",
  "category": "Packaging",
  "categorySlug": "packaging",
  "description": "A durable sample box.",
  "tag": "popular",
  "imageUrl": "https://example.com/sample-box.jpg",
  "active": true
}
```

Recycling Module 2 supports **Bag options & monthly rates**: configure multiple
kg-per-bag sizes and per-kg prices by material, month and currency. Selecting an
option copies its weight and price into a bag entry; later option edits do not
reprice saved entries. Entries without a saved bag weight retain the original
40 kg default. Reports and Excel separate bag sizes and sum actual entry weights.
This uses versioned shared entries and requires no database migration.

## Download a database backup

Set ERP_DATABASE_BACKUP_ENABLED=true in the backend service environment and
restart Django. Serve the ERP over HTTPS. An ERP superuser can open Masters,
expand Database backup, and confirm their password to download a Django
.json.gz fixture. The server reads its configured database. No inbound
database access is needed. The archive contains sensitive records and password
hashes. It excludes login sessions and tokens, environment configuration, and
uploaded file contents. Store it as restricted data.

Use the same application revision and a separate, migrated database when
restoring the fixture with Django's loaddata command.

New quotation snapshots and draft saves normalize VAT to zero and price basis to
exclusive. Supplied legacy VAT fields cannot add VAT to a new quotation. Existing
approved documents are not rewritten. LED remains separate, without VAT on LED.
Quotation PDFs omit VAT labels when no VAT is applied. No database migration is
required for this policy.

New quotation saves also discard LED inputs and snapshots, so totals contain only
entered line prices less discount. Historical saved documents are not rewritten.
Sales Order levy settings remain separate. No migration is required.

Direct Sales Order items persist a boolean vatApplicable checkbox selection. The
server applies VAT only to selected lines, apportions discounts proportionally,
and retains this treatment through dispatch/invoice calculations. Missing flags
retain legacy order-wide VAT behavior; quotation source snapshots stay protected.
