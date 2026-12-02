# Daily machine production and waste

The integrated ERP exposes GET/POST `/api/erp/machine-production/`. Records are
stored in `MachineProductionEntry`; migrations 0013 and 0014 add the table and
role permissions. Apply migrations before opening the new screen.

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

Running minutes = elapsed minutes minus idle minutes. Overnight is explicit;
elapsed time must be positive and no more than 24 hours. Output weight is the
sum of individual decimal measurements. Waste percentage = waste / (output +
waste) * 100. Roll input is recorded independently: a partially consumed roll
or work in progress can span shifts, so input/output equality is not enforced.

Admin, store keeper, production manager and production operator can create and
read records. Project manager and accounts can read. Existing ERP authentication
and role permissions enforce access on the server. There is no demo persistence
fallback. Production records do not automatically issue raw stock, receive
finished goods, or transfer waste to recycling; these require the existing stock
workflows and confirmed material/product identities.

Validation: `python manage.py test inventory.test_machine_production
--settings=navapackbackend.local_settings --noinput`.
