import hmac
from flask import Blueprint, request, jsonify, current_app
from flask_login import login_required
from sqlalchemy import or_
from datetime import date
from datetime import datetime
from ..models import Record
from ..extensions import csrf
from ..services.scraper import validate_public_url
from ..services.telegram_service import send_message, command_reply

bp=Blueprint("api",__name__)

@bp.get("/records")
def records():
    q=Record.query.filter_by(status="current")
    term=request.args.get("q","").strip()
    if term: q=q.filter(or_(Record.title.ilike(f"%{term}%"),Record.description.ilike(f"%{term}%"),Record.eligibility.ilike(f"%{term}%")))
    cats=request.args.getlist("category")
    if cats: q=q.filter(Record.category.in_(cats))
    if request.args.get("deadline") == "upcoming": q=q.filter(Record.deadline >= date.today())
    sort=request.args.get("sort","newest")
    q=q.order_by(Record.deadline.asc().nullslast() if sort=="deadline" else Record.created_at.desc())
    page=max(1,request.args.get("page",1,type=int)); per=min(50,max(1,request.args.get("per_page",12,type=int)))
    total=q.count(); items=q.offset((page-1)*per).limit(per).all()
    return jsonify(items=[serialize(r) for r in items],page=page,per_page=per,total=total,pages=(total+per-1)//per)

@bp.get("/records/<int:record_id>")
def record(record_id):
    r=Record.query.filter_by(id=record_id,status="current").first_or_404(); return jsonify(serialize(r))

@bp.get("/categories")
def categories():
    rows=Record.query.filter_by(status="current").with_entities(Record.category).all()
    from collections import Counter
    from ..ai.schemas import CATEGORIES
    counts=Counter(c for (c,) in rows)
    return jsonify(counts={category:counts.get(category,0) for category in CATEGORIES})

@bp.post("/admin/discover-sources")
@login_required
def discover_sources():
    payload=request.get_json(silent=True) or request.form
    query=(payload.get("query") or "").strip()
    if not query: return jsonify(error="A search query is required."),400
    try:
        from duckduckgo_search import DDGS
        results=[]
        for item in DDGS().text(query, max_results=10):
            url=(item.get("href") or item.get("url") or "").strip()
            if not validate_public_url(url): continue
            results.append({"title":item.get("title", "")[:300],"url":url,"snippet":(item.get("body") or item.get("snippet") or "")[:800]})
            if len(results)==5: break
        return jsonify(results=results)
    except Exception:
        current_app.logger.exception("Source discovery failed")
        return jsonify(error="Source discovery is temporarily unavailable."),503

@bp.post("/admin/telegram/test")
@login_required
def telegram_test():
    delivered=send_message(current_app.config.get("TELEGRAM_ADMIN_CHAT_ID"), "UniSync Telegram test alert: integration is working.")
    return jsonify(ok=delivered, configured=bool(current_app.config.get("TELEGRAM_BOT_TOKEN")))

@bp.post("/telegram/webhook")
@csrf.exempt
def telegram_webhook():
    expected=current_app.config.get("TELEGRAM_WEBHOOK_SECRET", "")
    provided=request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not expected or not hmac.compare_digest(provided, expected):
        return jsonify(error="Unauthorized"),401
    update=request.get_json(silent=True) or {}
    message=update.get("message") or {}
    chat_id=(message.get("chat") or {}).get("id")
    text=message.get("text")
    if chat_id and text and text.startswith("/"):
        send_message(chat_id, command_reply(text.split("@",1)[0]))
    return jsonify(ok=True)

def serialize(r):
    result={}
    for k in ("id","title","category","source_id","source_url","apply_url","deadline","eligibility","stipend_or_reward","description","published_date","status","first_seen","last_checked","created_at"):
        value=getattr(r,k)
        result[k]=value.isoformat() if isinstance(value,(date,datetime)) else value
    return result
