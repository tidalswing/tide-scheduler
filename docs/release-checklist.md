# CLNDR provider preflight and release checklist

**Install from source first.** Use a fresh data directory, run the local HTTP
acceptance tests and try the local demo. You should see available times and
review before confirmation. No provider account is needed for this step.

**Pilot gate (private):**
1. Confirm the intended host, exact organizer identity and existing availability
   rules. Capture approved schedules, exceptions, durations, travel/timezone
   changes, notice, reminders, and any outside booking that could conflict.
2. Register and authorize the calendar and meeting providers under dedicated
   test identities. Verify a busy slot is blocked and test one confirmed
   meeting with an owned tester. Verify the *attendee* join link in the calendar
   event; check what actually arrives in the test inbox. A staged Mac Mail
   draft is not delivery.
3. If enabled, verify one private Salesforce booking record keyed by the
   booking ID. Replays must not create a second event, confirmation, or CRM row.
   The default Salesforce adapter syncs time and provider, not join links or
   email receipts. Test the exact permissions and any separately added fields.
4. Keep secrets out of pages and logs. Use a persistent single-writer host with
   backups, HTTPS, rate limits and public-abuse controls. Start with public
   booking off. Verify the reverse proxy path and intentional failure
   behavior on a test host before routing any real traffic.

**Cutover gate:** Record provider and receipts for the actual target; don't
substitute source tests or a sandbox CRM test for this evidence. If moving
from an existing scheduler, reconcile its future bookings before switching and
keep their original join links. Preserve the former scheduler until legacy
reschedule and reminder obligations are covered. Keep a page-specific rollback
and never rerun an uncertain operation just to prove it worked.

**Scope:** The source release is for testing and self-hosting, not a hosted
service. It does not implement automated meeting attendance, native email
delivery, self-service cancellations, or parity with another vendor's rules.

## Read-only Outlook and Zoom preflight

In a private shell with the exact provider settings loaded, use:

```sh
python3 -m tide.preflight --outlook-owner you@example.org --check-zoom
```

This verifies the returned Outlook calendar owner, reported write access, a
bounded calendar read without event titles or attendees, and the active Zoom
host where enabled. Add `--require-teams` to require that Outlook advertise
Teams; leave it off for a Zoom-only rollout. Zoom user read permission is
needed to check the host; if that probe fails under your existing scope, do
not broaden production privileges solely to run it. See [Microsoft's calendar
object](https://learn.microsoft.com/graph/api/resources/calendar?view=graph-rest-1.0)
and [Zoom's Users API](https://developers.zoom.us/docs/api/users/).

The probe does not create calendar events, generate meeting links, deliver
invitations, query Salesforce, or open the scheduler database. It reports
`production_ready: false` even when the read-only checks pass. Use the real
owner-controlled pilot above to verify those remaining conditions.
