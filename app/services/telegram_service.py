"""Optional Telegram delivery. All functions are no-ops when unconfigured."""
import logging
import requests
from flask import current_app
from sqlalchemy import or_

from ..models import Record

log = logging.getLogger(__name__)

def _configured():
    return bool(current_app.config.get("TELEGRAM_BOT_TOKEN"))

def send_message(chat_id, text):
    """Send a Telegram message without allowing notification faults to affect UniSync."""
    if not _configured() or not chat_id:
        return False
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{current_app.config['TELEGRAM_BOT_TOKEN']}/sendMessage",
            json={"chat_id": str(chat_id), "text": text[:4000], "disable_web_page_preview": True},
            timeout=10,
        )
        return response.ok
    except requests.RequestException:
        log.info("Telegram notification could not be delivered", exc_info=True)
        return False

def format_record(record):
    lines = [f"📢 {record.title}", f"Category: {record.category}"]
    if record.deadline: lines.append(f"Deadline: {record.deadline.isoformat()}")
    if record.stipend_or_reward: lines.append(f"Reward: {record.stipend_or_reward}")
    if record.apply_url: lines.append(f"Apply: {record.apply_url}")
    lines.append(f"Source: {record.source_url}")
    return "\n".join(lines)

def notify_accepted(record):
    return send_message(current_app.config.get("TELEGRAM_STUDENT_CHAT_ID"), format_record(record))

def notify_new_proposals(count):
    return send_message(current_app.config.get("TELEGRAM_ADMIN_CHAT_ID"), f"UniSync: {count} new proposal(s) are ready for review.")

def command_reply(text):
    command = (text or "").strip()
    query = Record.query.filter_by(status="current")
    if command == "/latest":
        rows = query.order_by(Record.created_at.desc()).limit(5).all()
    elif command in ("/internships", "/scholarships", "/notices"):
        rows = query.filter_by(category=command[1:-1]).order_by(Record.created_at.desc()).limit(5).all()
    elif command.startswith("/search ") and command[8:].strip():
        term = command[8:].strip()
        rows = query.filter(or_(Record.title.ilike(f"%{term}%"), Record.description.ilike(f"%{term}%"))).order_by(Record.created_at.desc()).limit(5).all()
    else:
        return "Commands: /latest, /internships, /scholarships, /notices, /search <keyword>"
    if not rows:
        return "No approved records found."
    return "\n\n".join(format_record(row) for row in rows)
