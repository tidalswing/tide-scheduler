# Local Mac Mail review journey

This optional bridge stages a branded confirmation or reminder as a local, unsent `.eml` file. It reads a confirmed booking from the host's local Tide SQLite database using read-only access. It never touches Apple Mail directly, sends email, reads a mailbox, posts to providers, or stores SMTP credentials. A recurring workflow for actual sends, triggering reminders, changing meetings, and reconciling Mail Sent receipts is not included.

## Operator flow

1. Confirm the booking in Tide Scheduler. Pick and verify the correct existing sending account; do not select a different account for convenience.
2. Prepare a draft from the private Mac:

   ```sh
   python3 -m tide.mail_journey --db /private/path/to/tide.sqlite \
     --drafts "$HOME/.local/share/tide/private-eml" \
     --booking <confirmed-booking-id> --stage confirmation --zone America/Los_Angeles \
     --from-mailbox host@example.org --brand "Tide Scheduler"
   ```

   Use a mode-0700 directory; the files contain personal addresses and join links. `--brand-colors` takes an optional local JSON file with approved six-digit hex color tokens for `ink` and `accent`. Copy these from your brand book, not an attendee-controlled prompt. No remote images, tracking, scripts, or marketing subscriptions are included.
3. Open the exported file in Apple Mail for visual review. Apple Mail may show a reviewed `.eml` as received mail depending on version; use **Message → Send Again** to create an editable compose window where available. Verify From, To, title, time and actual guest join link. Send manually only if approved. This tool does not claim Mail imported, saved, delivered, or sent anything.
4. A reminder can be prepared inside 24 hours before the same verified meeting using `--stage reminder`. Prepare-only commands can be driven by a trusted Mac-local operator or harness; they are not a grant of sending permission.

## Reconciliation and privacy

A stage plus booking ID has a deterministic artifact and message ID. Existing files are never overwritten; if confirmed details have changed, the tool reports `review_existing_draft` for manual reconciliation. It neither prevents a person from clicking Send twice nor assumes that a prepared file was delivered. Keep review files out of Git and shared directories; purge after the appropriate private retention period. Use only a protected trusted DB path and export only the two approved notice types. Calendar-provider invitation and this branded follow-up are independent; avoid duplicating guest notices.
