# Daily machine production and waste

The integrated ERP exposes GET/POST `/api/erp/machine-production/`. Records are
stored in `MachineProductionEntry`; migrations 0013 and 0014 add the table and
role permissions. Apply migrations before opening the new screen.

## Inventory machine register

Inventory → Machines uses the existing `erp.ProductionMachine` master, shared
with Configuration → Processes & Machines and job-card routing. GET/POST
`/api/erp/machines/` lists or adds machines; PATCH `/api/erp/machines/<id>/`
edits details or active status. Required fields are unique machine name/number and department.
Machine type, supported process IDs and notes are optional.
Names are checked without case.

Migration 0015 adds a protected machine foreign key to production entries;
0016 grants machine read access to production/inventory/finance/project roles
and machine create/edit access to admin, store keeper, production manager and
receptionist. Apply these migrations on EC2 before restarting the application.

Production entries may select `machine_record` from the shared master and
use its saved name and department as historical snapshots. The active-machine dropdown loads
on entering the production screen and on Filter / Reload; selecting a machine
fills the first supported process and offers its other processes. The server
rejects unknown/inactive machines and unsupported processes. Old entries keep
their original text and may have no foreign key; no uncertain name matching is
performed. Renaming/deactivating machines preserves production history and
idempotent retries of existing production saves. Machines can be deactivated
through Edit instead of deleting historical equipment.

The client paper register is a field reference: date, shift, start/end/idle
time, item, cutting size, pieces per packet, roll number and input weight,
temperature, cartons, individual output weights, waste, operators and remarks.
Machine and process identify which equipment/workflow the entry describes.
Cutting size includes its unit as text because the sample does not identify it.
All weights are explicitly kg. No handwritten sample rows are seeded.

Entries are append-only and record their creator and creation timestamp.
UUID request IDs prevent repeated saves of the same entry; conflicting reuse
returns 409. The UI retains the ID after a failed request until the form changes.
Date range and machine filters apply to the register and its displayed totals.
The machine filter is a saved-machine dropdown (including inactive equipment)
and sends `machine_record` to filter by exact ID, independent of historical
machine names. Date boundaries are inclusive; inverted ranges are rejected.
Clear filters reloads all records, including entries without a machine.

Running minutes = elapsed minutes minus idle minutes. Overnight is explicit;
when both times are supplied, elapsed time must be positive and no more than 24 hours. Output weight is the
sum of individual decimal measurements. Waste percentage = waste / (output +
waste) * 100. Roll input is recorded independently: a partially consumed roll
or work in progress can span shifts, so input/output equality is not enforced.

Admin, store keeper, production manager and production operator can create and
read records. Project manager and accounts can read. Existing ERP authentication
and role permissions enforce access on the server. There is no demo persistence
fallback. Production records do not automatically issue raw stock, receive
finished goods, or transfer waste to recycling; these require the existing stock
workflows and confirmed material/product identities.

Optional shift is selected as Day or Night in the production form and validated by the
API. The overnight checkbox independently records whether the end time falls
on the next day; historical shift text remains readable.

Validation: `python manage.py test inventory.test_machine_production
--settings=navapackbackend.local_settings --noinput`.

## Optional daily fields and department links

Only Waste (kg) is required for a daily entry; zero is valid. All other business
fields are optional. Omitted dates default to today. Migration 0017 allows missing
measurements to stay unknown; output, running time and waste percentage return
null when their inputs are unavailable. Supplied values still receive validation.
Machine dropdown loading failures do not prevent waste-only saves.

Every newly registered machine belongs to one existing Masters department by
stable `departmentId`, stored in the existing machine data. The API resolves the
canonical department name and rejects unknown departments; legacy callers may
supply an unambiguous existing department name. Inventory and Configuration use
the same master list. Migration 0018 links existing machines only when their
saved department names match one master department unambiguously. Unmatched
machines can be linked by editing them.

Administrators can add, edit and delete departments in Masters → Departments.
Department names must be unique without regard to case. A department linked to
any machine, including inactive equipment, cannot be deleted; reassign the
machines first. Renaming a department retains its ID and updates machine labels.
Machine registration, reassignment and master edits lock the shared department
record to serialize these operations on databases supporting row locks.

Selecting a machine in a daily entry displays its department automatically.
The backend writes department name/ID snapshots from the selected machine,
ignoring client-supplied department overrides. Historical production records and
idempotent retries retain their original snapshots after reassignment or rename.
No department is required for a waste-only entry without a machine. Older
production records keep unknown departments instead of inferring past assignments.

Apply migrations 0017 and 0018 before restarting the application on EC2.

## Automatic roll numbers

New entries receive `ROLL-YYYYMMDD-NNNN` on confirmed save, using their production
date (today when omitted). The sequence is shared across machines and resets for
each date; backdated entries use that date's counter. Roll number is read-only in
the API and form. The form previews the date prefix with `####` because the final
sequence is allocated on save, and the save confirmation displays the actual number.

Migration 0019 adds a persistent daily counter and a unique date/sequence
constraint. Allocation runs in the entry transaction under a row lock; failed
validation does not allocate a number and repeated request IDs keep their saved
roll number. Existing manual roll numbers are preserved, including blank values;
the allocator skips historical values that match an upcoming generated number.
Apply migration 0019 before restarting the backend on EC2.

## Add and edit supported processes

Inventory → Machines includes an Add / edit supported processes dialog using the
existing `erp.ProductionProcess` master. It saves through POST
`/api/erp/production-workflow/processes/` and PATCH
`/api/erp/production-workflow/processes/<id>/`. Process name and department are required. Input, output and waste units and
instructions are optional in the process master. Blank units remain blank;
production routing still validates units when configuring an actual workflow. Newly added processes are selected in the current machine draft; save
the machine to persist its supported-process choices. Existing machine details
are kept while the dialog is open.

Editing a process retains its ID and existing machine links, updates future
selection labels, and leaves saved production/job snapshots unchanged. Duplicate
names are rejected. Migration 0020 grants add/edit access to admin, store keeper,
production manager and receptionist; other users keep read-only access.
