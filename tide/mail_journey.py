"""Local, approval-first Apple Mail handoff; never opens a client or sends."""
import argparse
from contextlib import closing
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage
from email.policy import SMTP
from email.headerregistry import Address
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from zoneinfo import ZoneInfo

from .app import EMAIL
from .providers import instant, verified_url

VIDEO = {
    "zoom": ("Zoom", ("zoom.us", "zoomgov.com")),
    "meet": ("Google Meet", ("meet.google.com",)),
    "teams": ("Microsoft Teams", ("teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft")),
}
STAGES = {"confirmation": "Meeting confirmed", "reminder": "Meeting reminder"}
COLORS = {"ink": "#132638", "accent": "#145C71"}


def _label(value, max_len):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > max_len:
        raise ValueError("Invalid text field")
    return value.strip()


def _addr(value):
    if not isinstance(value, str) or not EMAIL.fullmatch(value) or len(value) > 254:
        raise ValueError("Provide one plain email address")
    return Address(addr_spec=value)


def render(booking, stage, sender, zone, brand="Tide Scheduler", now=None, colors=None):
    """Render a current verified booking to a MIME draft and stable review key."""
    if (stage not in STAGES or booking.get("state") != "confirmed"
            or not re.fullmatch("[0-9a-f]{32}", booking.get("id", ""))):
        raise ValueError("Only verified, confirmed bookings support these drafts")
    name, title = _label(brand, 60), _label(booking["title"], 100)
    sender, guest = _addr(sender), _addr(booking["email"])
    start, end = instant(booking["start"]), instant(booking["end"])
    now = datetime.now(timezone.utc) if now is None else now
    if start <= now or end <= start:
        raise ValueError("Booking must be in the future")
    if stage == "reminder" and start - now > timedelta(hours=24):
        raise ValueError("Reminder can be drafted during the 24 hours before the meeting")
    tz = ZoneInfo(zone)
    def stamp(t):
        return t.astimezone(tz).strftime("%a, %b %d, %Y at %I:%M %p %Z")
    line = f"{stamp(start)} to {stamp(end)}"
    provider = booking["provider"]
    if provider == "none":
        join = None
    else:
        if provider not in VIDEO:
            raise ValueError("Unknown meeting provider")
        join = verified_url(booking.get("join_url"), VIDEO[provider][1])
    colors = COLORS | (colors or {})
    if set(colors) != set(COLORS) or any(not isinstance(v, str) or not re.fullmatch("#[0-9a-fA-F]{6}", v) for v in colors.values()):
        raise ValueError("Brand colors must be six-digit hex values")
    kind = STAGES[stage]
    provider_text = f"Join on {VIDEO[provider][0]}" if join else "No video link"
    action_plain = f"{provider_text}: {join}" if join else provider_text
    plain = f"{kind}\n\n{title}\n{line}\n{action_plain}\n\nTo request a change, reply to this message.\n\n{name}"
    action = (f'<a href="{escape(join, quote=True)}" style="background:{colors["accent"]};color:white;text-decoration:none;'
              f'border-radius:8px;padding:12px 16px;display:inline-block;font-weight:700">{escape(provider_text)}</a>'
              if join else f"<span>{provider_text}</span>")
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8"><body style="margin:0;background:#EDF5F8;color:#132638">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:20px 10px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:580px;background:white;border:1px solid #D9E6EA;border-radius:14px;text-align:left">
<tr><td style="padding:27px 23px;background:{colors['ink']};color:white;font:700 15px Arial,sans-serif;letter-spacing:2px">{escape(name.upper())}</td></tr>
<tr><td style="padding:22px 23px;font:16px/1.55 Arial,sans-serif;color:#132638">
<h1 style="font-size:30px;margin:0 0 14px">{escape(kind)}</h1>
<h2 style="font-size:19px;margin:0">{escape(title)}</h2><p style="margin:8px 0 18px">{escape(line)}</p>
<p style="margin:0 0 18px">{action}</p><p style="margin:0">To request a change, reply to this message.</p>
</td></tr><tr><td style="padding:15px 23px;background:#EDF5F8;font:13px Arial,sans-serif;color:#405969">Scheduled with {escape(name)}</td></tr>
</table></td></tr></table></body></html>"""
    # A single prepared draft per stage and confirmed meeting. Changed files
    # are held for operator review rather than producing a second draft.
    key = hashlib.sha256(f"{booking['id']}:{stage}".encode()).hexdigest()
    msg = EmailMessage(policy=SMTP)
    msg["From"], msg["To"], msg["Subject"] = sender, guest, f"{kind}: {title}"
    msg["X-Unsent"] = "1"
    msg["Message-ID"] = f"<tide-{key[:32]}@{sender.domain}>"
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")
    msg.set_boundary("tide_" + key)
    return key, msg, html


def stage_draft(db, drafts, booking_id, stage, sender, zone, brand="Tide Scheduler", now=None, colors=None):
    if not re.fullmatch("[0-9a-f]{32}", booking_id):
        raise ValueError("Invalid booking ID")
    db_uri = Path(db).expanduser().resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(db_uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
    if row is None:
        raise ValueError("Booking not found")
    key, msg, _ = render(dict(row), stage, sender, zone, brand, now, colors)
    folder = Path(drafts).expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode & 0o077:
        raise ValueError("Use a private draft folder with mode 0700, not a symlink")
    path = folder / f"{stage}-{key[:24]}.eml"
    payload = msg.as_bytes()
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
        temporary = Path(tmp.name)
        tmp.write(payload)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        try:
            os.link(temporary, path)
            return "prepared_for_review", path
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.stat().st_size != len(payload) or path.read_bytes() != payload:
                return "review_existing_draft", path
            return "already_prepared", path
    finally:
        temporary.unlink()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", required=True)
    p.add_argument("--drafts", required=True)
    p.add_argument("--booking", required=True)
    p.add_argument("--stage", choices=STAGES, required=True)
    p.add_argument("--from-mailbox", required=True, dest="sender")
    p.add_argument("--zone", required=True)
    p.add_argument("--brand", default="Tide Scheduler")
    p.add_argument("--brand-colors", type=Path, help="Optional local JSON object with ink and accent hex colors")
    a = p.parse_args()
    colors = json.loads(a.brand_colors.read_text()) if a.brand_colors else None
    state, path = stage_draft(a.db, a.drafts, a.booking, a.stage, a.sender, a.zone, a.brand, colors=colors)
    print(json.dumps({"state": state, "local_path": str(path)}))


if __name__ == "__main__":
    main()
