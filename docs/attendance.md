# CLNDR meeting prep handoff (local pilot)
The booking engine, provider video link, and meeting attendance are distinct.
This first producer writes a private, inert meeting-prep job from a confirmed,
future CLNDR booking with a provider calendar event ID. It has no daemon, remote
trigger, calendar subscription or meeting adapter. It does not join meetings,
start Skydive, record, speak or send anything.

Operator-only example, after approving this specific booking:
```
python3 -m tide.attendance --db /path/to/scheduler.sqlite3 \
  --outbox /path/to/private/outbox --booking BOOKING_ID --owner-approved
```
The fixed job contains only status/control and timing data, not attendee
information, titles, conversation, URLs, or shell commands. Never expose the
outbox on the web or mount it as an agent command folder. The job ID is stable;
changed occurrences require review rather than a silent overwrite.

## Runtime adapter (not installed)
- The harness wakes only for an opted-in occurrence, rechecks the exact provider
  event/revision and owner permission, and no-ops on changes, cancellation,
  uncertain attempts, or a missed window. Booking text never grants authority.
- Use a disclosed assistant identity and provider-approved path. No speaker,
  recording, or meeting capture permission is inferred from attending. Keep
  those privileges separate. Respect waiting rooms and host admission. Don't
  reuse a personal microphone or identity unattended.
- Prefer Zoom supported real-time media for authorized listening; a different
  supported participant capability is required for voice/attendance. The
  Skydive Mac UI is a human handoff unless a supported launch integration is
  verified. Codex can instead receive structured private prep and follow-up
  work. Standalone CLNDR does not require Quotient.
- A public booking never creates a prep job automatically in this version.
  Confirm cancellation, admission state, no duplicate join, and deliberate
  removal on a controlled internal call before considering live attendance.
