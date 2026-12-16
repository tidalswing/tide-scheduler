# CLNDR

A self-hosted scheduler from Tidal Swing. Connect a calendar once, let people book, and give authorized agents the same workflow. MIT licensed. The existing Tide Scheduler repository URL still works.

**Release candidate:** Self-hosted preview. Try it locally first; live scheduling,
email delivery, and CRM permissions require your own provider testing. No
production service is enabled by installing this source.

- **One availability call** returns open slots and the host-enabled meeting tools. Bookers can choose Zoom, Google Meet, Microsoft Teams, or no video link. Unconfigured tools are not shown.
- **Fast reads; fresh check on confirmation.** External calendars are queried in parallel; identical read windows can reuse up to 12 seconds of provider data. Local reservations are always read directly. A SQLite transaction claims the slot before a fresh calendar check. It prevents double bookings **through this scheduler**; independent edits in an external calendar do not share that lock.
- **Review before committing.** Preview signs a five-minute proposal without creating an event. Confirm writes only the approved time, invitee, title and meeting tool. Reusing the same proposal does not create a second meeting.
- **Private by default.** Public availability contains no busy-event titles or invitees. Protected endpoints return linked calendar titles and confirmed booking details. Provider credentials stay on the server.

## Run the demo

Requires Python 3.11+ and system IANA timezone data. No pip packages or cloud accounts are required for the local demo.

```sh
git clone https://github.com/tidalswing/tide-scheduler.git
cd tide-scheduler
python3 -m tide.app
```

Open <http://127.0.0.1:8080>. The demo saves local bookings only. It doesn't create links or send invitations. Change the host timezone and meeting duration with `TIDE_ZONE` and `TIDE_DURATION` (default 30 minutes, weekdays, 9 a.m.–5 p.m. in Los Angeles). Data stays in a local SQLite database. To let guests choose a duration, set
`TIDE_DURATIONS=15,30,45,60` and keep the default in that list.

## Standalone or with Quotient

Run CLNDR on your own host with no Quotient account. The optional [Quotient](https://quotient.technology/) harness can use the same [API contract](docs/openapi.yaml) to share approved calendar and CRM connections across tools. That connection is an operator setup, not a hosted service enabled by this repository.

## Agent workflow

Use the [OpenAPI description](docs/openapi.yaml) or these routes. Works with Dot, Duet, or any authorized client that can call HTTP; no agent-specific SDK is required. Dot itself does not auto-install this API.

| Step | Route | Result |
|---|---|---|
| Find availability | `GET /api/availability?days=7` | Slots in UTC, host timezone, and enabled meeting tools. Optional host-local `date=YYYY-MM-DD`. |
| Review details | `POST /api/preview` | Submit `start`, `title`, `email`, and `provider`; send `duration_minutes` plus `window_start` and `window_days` from availability to reuse that read. Returns exact proposal and token. |
| Finalize | `POST /api/book` | Submit only the proposal's `confirmation_token` after user authorization. Returns the booking ID, status, time, provider and verified join link if available. |
| Retrieve booking | `GET /api/bookings/{id}` | Read-key or book-key bearer required; returns the booking, attendee and provider IDs. |
| Read connected calendars | `GET /api/calendar?days=7` | Read-key or book-key bearer required; returns limited event fields, not descriptions or attendee lists. |

The app does not assert human approval from possession of a booking key: agents must present the proposal and obtain approval unless the user already authorized that particular booking. A `202` means pending or needs review, **not booked**. Retain the preview's ID and use the protected GET; don't generate a new proposal after ambiguous confirmation. Don't log bearer keys or proposal tokens (which encode attendee details and are valid to confirm the proposal).

Example availability: `curl -sS 'http://127.0.0.1:8080/api/availability?days=3'`.

## Connect video and calendar providers

| Booker’s option | Required configuration | Where the link goes |
|---|---|---|
| Zoom | Zoom Server-to-Server OAuth app and host | Attendee join URL is returned and added to the default calendar event if connected. The host start URL is not stored. |
| Google Meet | Google Calendar OAuth plus a Meet-capable calendar | Google creates and attaches conference data to its calendar event. |
| Microsoft Teams | Microsoft Graph delegated OAuth plus a Teams-capable Outlook calendar | Outlook creates the Teams meeting on the event and returns its join URL. |
| No video link | None | Local booking and, if configured, a normal event on the default calendar. |

Google and Microsoft can both be connected. Both contribute availability, but each booking writes **one** calendar event: the native calendar for Meet or Teams, or the configured default for Zoom/no link. See [provider setup and deployment](docs/setup.md).

Automatic invites are off unless the host enables them; the booking preview tells the booker if an invite will be sent. Production provider behavior and permissions should be verified with organizer-owned test calendars and addresses before enabling public booking.

## Branded confirmation and reminder drafts on a Mac

The optional [Mac Mail review bridge](docs/mac-mail-journey.md) prepares branded HTML and plain-text `.eml` drafts from confirmed bookings. It never sends automatically. Supply local color tokens from your [Brand Book Starter](https://github.com/tidalswing/brand-book-starter) and use the [Dot + Duet Desktop Pack](https://github.com/tidalswing/dot-duet-desktop-pack) to document the Mac handoff and who approves it. Rescheduling and automatic reminder delivery are not implemented.

## Salesforce and other CRMs

An optional [CRM worker](docs/salesforce-crm.md) syncs confirmed bookings after the booking is finished. Salesforce is the first adapter. The booking page never waits on the CRM.

## Test

```sh
python3 -m unittest discover -s tests -v
node --check tide/web/app.js # optional JS syntax check
```

Tests use synthetic calendar/Zoom responses, including stale availability, an ambiguous upstream write, duplicate requests, and competing confirmations. No live calendar or Zoom credentials are used. This first release is for one host; it does not include round-robin assignment, self-service cancellations, webhooks, or a production service operated by Tidal Swing.

For an optional local harness workflow, see [meeting prep handoff](docs/attendance.md).
