from datetime import datetime, date
from sqlalchemy.exc import IntegrityError
from ..extensions import db
from difflib import SequenceMatcher
from ..models import Proposal, Record, ReviewEvent, utcnow
from .comparison_service import content_hash
from .telegram_service import notify_accepted

def title_duplicate_note(title):
    """Return an admin-visible warning for a similar proposal or record."""
    candidates = [("published record", row.title) for row in Record.query.all()]
    candidates += [("proposal", row.proposed_data.get("title", "")) for row in Proposal.query.all()]
    for kind, other_title in candidates:
        score = SequenceMatcher(None, title.casefold(), other_title.casefold()).ratio()
        if score >= 0.85:
            return f"Possible duplicate of existing {kind}: {other_title!r} ({score:.0%} title similarity)."
    return None

def build_proposal(draft, source_id, existing=None, verification=None, review=None, duplicate_note=None):
    data = draft.model_dump(mode="json") if hasattr(draft, "model_dump") else dict(draft)
    action = "update" if existing and content_hash(data) != existing.content_hash else ("skip_duplicate" if existing else "add")
    duplicate_note = duplicate_note or title_duplicate_note(data["title"])
    fuzzy_duplicate = bool(duplicate_note)
    hash_duplicate = bool(verification and verification.get("duplicate_match") in ("likely_duplicate", "possible_duplicate") and existing is None)
    duplicate_flag = fuzzy_duplicate or hash_duplicate
    # Keep fuzzy title matches reviewable: the administrator may decide they
    # are distinct. Only the prior exact-match pathway may be skipped.
    if hash_duplicate and not fuzzy_duplicate: action = "skip_duplicate"
    prior = {k:getattr(existing,k) for k in ("title","category","source_url","apply_url","deadline","eligibility","description","published_date","status") } if existing else None
    for obj in (data, prior):
        if obj:
            for k,v in list(obj.items()):
                if isinstance(v,(date,datetime)): obj[k]=v.isoformat()
    reason = review.reason if review and not duplicate_flag else (duplicate_note or "Review unavailable")
    p=Proposal(record_id=existing.id if existing else None, source_id=source_id, action=action, proposed_data=data, previous_data=prior, verification=verification or {}, eligibility=data.get("eligibility"), stipend_or_reward=data.get("stipend_or_reward"), deadline=date.fromisoformat(data["deadline"]) if data.get("deadline") else None, apply_url=data.get("apply_url"), review_verdict=review.verdict if review and not duplicate_flag else "FLAG", review_reason=reason, confidence=review.confidence if review and not duplicate_flag else 0, status="flagged" if duplicate_flag else "pending")
    db.session.add(p); db.session.flush(); return p

def decide(proposal_id, decision, reviewer_id, reason=None):
    if decision not in ("accepted", "rejected", "flagged"): raise ValueError("Decision must be accepted, rejected, or flagged")
    try:
        p=Proposal.query.filter_by(id=proposal_id).with_for_update().first_or_404()
        if p.status not in ("pending", "flagged"): raise ValueError("Proposal has already been decided")
        old=p.status
        if decision == "accepted":
            if p.action not in ("add","update","archive"): raise ValueError("This proposal action cannot be published")
            if p.action == "archive" and p.record_id:
                rec=db.session.get(Record,p.record_id); rec.status="archived"
            else:
                d=p.proposed_data
                def parse_date(v): return date.fromisoformat(v) if v else None
                if p.action == "add": rec=Record(source_id=p.source_id, source_url=d["source_url"], content_hash=content_hash(d), first_seen=utcnow())
                else:
                    rec=db.session.get(Record,p.record_id)
                    if rec is None: raise ValueError("Target record no longer exists")
                    rec.content_hash=content_hash(d)
                for k in ("title","category","source_url","apply_url","eligibility","stipend_or_reward","description"):
                    setattr(rec,k,d.get(k))
                rec.deadline=parse_date(d.get("deadline")); rec.published_date=parse_date(d.get("published_date")); rec.status="current"; rec.last_checked=utcnow()
                db.session.add(rec)
            p.status="accepted"
        elif decision == "rejected": p.status="rejected"
        else: p.status="flagged"
        p.reviewed_at=utcnow(); p.reviewed_by=reviewer_id
        ev=ReviewEvent(proposal_id=p.id, reviewer_id=reviewer_id, decision=decision, reason=reason, changes={"from":old,"to":p.status})
        db.session.add(ev); db.session.commit()
        if decision == "accepted" and p.action != "archive":
            # Notification failure is deliberately non-fatal after approval.
            notify_accepted(rec)
        return p
    except Exception:
        db.session.rollback(); raise
