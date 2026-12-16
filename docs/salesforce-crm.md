# Salesforce sync

CLNDR queues a CRM record only after a booking is confirmed. The web app makes no CRM network calls. A separate operator-run worker sends the record and checks what Salesforce saved.

**Off by default.** The record contains a unique CLNDR booking ID, UTC start/end and meeting provider. It omits meeting titles, addresses, descriptions and join links. It does not create contacts, send emails, or fire a scheduler-controlled marketing journey.

## Sandbox first

1. In the intended Salesforce sandbox, review the DX metadata in [integrations/salesforce](../integrations/salesforce). Deploy **only** the new private `Tide_Booking__c` object and fields after a validation run. `Tide_Booking_ID__c` is **Unique** and **External ID**; do not relax either property. Review any org-wide flows or triggers and make sure test records cannot send notifications.
2. Use a dedicated integration user with API access and read/create/update only for this object and the three meeting fields plus external ID. Do not grant View All Data, access to standard Contacts, or permission to send mail. Use your org-approved OAuth client to obtain an access token for its exact My Domain. The host should inject it securely; the worker does not mint or store refresh tokens.
3. Set `TIDE_CRM_OUTBOX=1` on the scheduler **before** the approved sandbox test booking. Turn on `TIDE_SF_INSTANCE`, `TIDE_SF_API_VERSION`, and `TIDE_SF_ACCESS_TOKEN` only in the worker environment, not the booking page or browser. The existing scheduler DB must be accessible to both on private local storage. Confirm one synthetic meeting and inspect its queue before running an explicit sync.

```sh
python3 -m tide.crm status --db /path/to/clndr.sqlite3
python3 -m tide.crm sync --db /path/to/clndr.sqlite3 --limit 1
```

For a local Mac harness, you can reuse an existing Salesforce CLI sandbox login. Set the same exact `TIDE_SF_INSTANCE` and run `python3 -m tide.crm sync --db /path/to/clndr.sqlite3 --sf-org approved-sandbox --limit 1`. The alias is explicit and the CLI-reported My Domain must match. The worker uses the CLI’s authenticated REST transport under the verified identity; it does not extract a token or silently use the default org. A hosted scheduler should use a separate integration identity instead.

The first claim binds this database's outbox to a single exact Salesforce My Domain. Do not repurpose a production DB for another tenant. Default sync limit is 10, capped at 50. CLNDR uses [Salesforce REST upsert by external ID](https://developer.salesforce.com/docs/platform/api-rest/guide/resources-sobject-upsert-patch.html) followed by an exact readback. Confirm the draft's destination, record, and data in the sandbox before enabling a production worker.

## Uncertain outcome

If a connection drops after a write, the row is held for review; a later worker will not blindly replay it. A process stop can leave a row in `working`. Use `python3 -m tide.crm review --db /path/to/clndr.sqlite3` locally to list held booking IDs without exposing attendees. An operator can verify an existing record with a read-only provider query:

```sh
python3 -m tide.crm reconcile --db /path/to/clndr.sqlite3 --booking-id <booking-id>
```

The operator must investigate an absent or differing record; reconcile never writes to Salesforce. Existing bookings are not backfilled. The worker currently handles booking confirmations, not reschedules, cancellations or CRM-to-CLNDR updates.

## Other CRM adapters

Implement `upsert(booking)` and `verify(booking)`, with a stable `destination` string for that CRM and organization. Return true only after reading back the exact booking ID and persisted fields. Pass that adapter to `run_worker(db, adapter)`. Use the same privacy limits and no-replay behavior rather than giving a webhook unrestricted access to booking data.
