# Provider setup and hosting

## Configure

Use a private shell environment or your host's secret manager. Environment variables are read at startup; the app does not load `.env` automatically. Use `.env.example` as a reference, not a source container image. Generate *three separate* keys, e.g. run `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'` once per key.

- `TIDE_SECRET` signs short-lived booking proposals; keep it stable across intended restarts.
- `TIDE_READ_KEY` reads private details; `TIDE_BOOK_KEY` can book as well as read. Both are bearer secrets; no browser storage or URL parameters.
- `TIDE_DEFAULT_CALENDAR` can be `google` or `microsoft`. With both connected, the default is Google unless specified.
- Live credentials disable public booking by default. Enable `TIDE_PUBLIC_BOOKING=1` only after testing authorization, abuse controls, calendar delivery, and your privacy notice. The owner API still works with the book key when public booking is off.
- `TIDE_SEND_INVITES=1` includes the attendee and requests provider invitations. Otherwise appointments appear only on the host calendar and the join link appears in the booking result. A Zoom-only setup has no calendar invitations.

### Google

Create an OAuth client in your Google Cloud project with Calendar API enabled. Authorize the correct calendar owner with offline access and obtain a refresh token through your OAuth setup. Use the least-privileged scopes for your setup: Calendar Events for event creation and reading, with Calendar Events Freebusy for availability. For an owned calendar that supports it, test the narrower Calendar Events Owned grant. Configure `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`, optionally `GOOGLE_CALENDAR_ID` (default `primary`). The calendar must support Google Meet; creation can take a few seconds. A calendar event may exist even if its Meet link is not ready.

Primary docs: [Google Calendar scopes](https://developers.google.com/workspace/calendar/api/auth), [free/busy](https://developers.google.com/workspace/calendar/api/v3/reference/freebusy/query), [event creation and Meet](https://developers.google.com/workspace/calendar/api/guides/create-events).

### Microsoft

Register a confidential application in Microsoft Entra with delegated Microsoft Graph `Calendars.ReadWrite`; authorize the organizer with `offline_access`. Supply `MICROSOFT_TENANT`, `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET`, and `MICROSOFT_REFRESH_TOKEN`. Use a Teams-enabled work/school host mailbox with `teamsForBusiness` as an allowed online meeting provider. This starter reads and writes the signed-in user's default Outlook calendar, not arbitrary shared mailboxes. Maintain the initial refresh token in your secret manager and replace it as required by tenant policy; this starter does not persist rotated OAuth credentials.

Primary docs: [Outlook online meetings](https://learn.microsoft.com/graph/outlook-calendar-online-meetings), [Microsoft Graph event creation](https://learn.microsoft.com/graph/api/user-post-events).

### Zoom

Create and activate a Zoom Server-to-Server OAuth app in your own organization. Grant the create-meeting scope (`meeting:write:meeting:admin` for account-admin hosting; see current Zoom scope list). Set `ZOOM_ACCOUNT_ID`, `ZOOM_CLIENT_ID`, `ZOOM_CLIENT_SECRET`, and `ZOOM_HOST` (the exact eligible host's user ID or email in that account). The app creates scheduled meetings with a waiting room, disables join before host, and doesn't use the personal meeting ID. Confirm your organization's passcode and waiting-room policies in a test booking.

Primary docs: [Zoom server-to-server app](https://developers.zoom.us/docs/internal-apps/), [Zoom meeting API](https://developers.zoom.us/docs/api/meetings/).

## Deployment and limits

- The included development server listens only on loopback. For real use, put a production WSGI server behind HTTPS with request limits and a rate-limiting/authentication gateway. For example, install Waitress in a separate venv, then start `waitress-serve --listen=127.0.0.1:8080 --threads=8 tide.wsgi:app`. Use a single host and local persistent disk for SQLite; not a network filesystem. Run as a dedicated account and keep scheduler data and backups private. Bind the trust boundary at the reverse proxy; do not proxy a port publicly without controls. Don't log bodies, authentication headers, or join links.
- Public booking is for trusted audiences unless you add appropriate email verification, anti-abuse, and rate limiting. Without those controls anyone who can book publicly can reserve a slot or (if invites are enabled) generate guest invitations.
- Availability fails closed if a configured calendar can't be read completely. The cache is process-local and for lookups only. Confirmation rechecks every configured calendar before any provider writes. Outside edits in Google/Outlook can still race with scheduler confirmation.
- If the API returns `pending`/`needs_review`, keep the slot reserved; verify the booking ID and saved provider IDs against the correct host's calendar and conference administration. Google event IDs are deterministically `tide` plus the booking ID; Microsoft uses the booking ID as `transactionId`. Zoom may have created a meeting even without a returned ID. Never repeat a blind create. This starter does not expose public reconciliation, cancellation or administrative mutation routes. For unresolved reservations, use administrator review with a backup and coordinated downtime before repairing local state.
- Protect guest contact data, set a retention policy, and avoid exposing read/booking bearer keys to apps that don't need them. Use separate test credentials and calendars before operating live.

### Availability policy (optional)
Set `TIDE_HOURS_FILE` to the path of a private JSON file. Hours use
`TIDE_ZONE`; the file is read when the process starts. Leave it unset for
the default weekday schedule. Example (not an imported schedule):

```json
{
  "weekly": {"mon": [["09:00","12:00"],["13:00","16:30"]], "thu": [["10:30","14:00"]]},
  "overrides": {"2027-01-01": [], "2027-01-02": [["11:00","13:00"]]},
  "notice_minutes": 120,
  "horizon_days": 30,
  "step_minutes": 15
}
```

An override replaces that day's weekly hours; an empty list closes the day.
Use sorted, nonoverlapping local intervals; omit unused days. Horizon includes
today. Slot increments do not change meeting duration. Invalid rules stop
startup; ambiguous or nonexistent clock times are not offered. Set separate
instances only for isolated pilots: this version does not share slot locks
across databases or implement per-meeting buffers, booking caps, or legacy
reschedule migration. Do not put real customer schedules in the repository.

Set `TIDE_REQUIRE_CALENDAR=microsoft` (or `google`) and the same explicit
`TIDE_DEFAULT_CALENDAR` on a production host to refuse demo startup if the
organizer credentials or default provider are missing.

### Selectable meeting lengths

`TIDE_DURATION` remains the default. To offer several lengths under one
organizer and one availability policy, set `TIDE_DURATIONS=15,30,45,60`
including the default. The web display only offers configured lengths; API
clients use `GET /api/availability?duration=60` and include
`duration_minutes: 60` when previewing. The signed proposal preserves the
length at confirmation. Bookings of different lengths share the same overlap
lock. Different per-duration calendars or rules are not imported by this
feature; check them separately before replacing another scheduler.
