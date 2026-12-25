import json
import pytest
import hashlib
from app.services.scraper import fetch_url, validate_public_url, RawPage, URLValidationError
from app.services.comparison_service import content_hash
from app.ai.schemas import DiscoveryOutput, ReviewOutput
from app.ai.discovery_agent import discover

def test_beautifulsoup_extraction(monkeypatch):
    class Resp:
        url="https://example.org/"; headers={"Content-Type":"text/html"}; status_code=200; text='<html><body><h1>Opportunity</h1><script>bad()</script><a href="/apply">Apply</a></body></html>'
        def raise_for_status(self): pass
    class Session:
        headers={}
        def get(self,url,**kw): return Resp()
        def __init__(self): self.headers={}
    monkeypatch.setattr("app.services.scraper.requests.Session",Session)
    monkeypatch.setattr("app.services.scraper.resolve_public_addresses",lambda host:("93.184.216.34",))
    page=fetch_url("https://example.org/")
    assert "Opportunity" in page.text and "bad()" not in page.text
    assert page.links[0]["url"]=="https://example.org/apply"

def test_notice_cards_are_split_into_separate_pages(monkeypatch):
    class Resp:
        url="https://example.org/notices"; headers={"Content-Type":"text/html"}; status_code=200
        text='''<html><body><div class="notice-item"><span class="notice-subject">First notice</span> First notice details</div><div class="notice-item"><span class="notice-subject">Second notice</span> Second notice details</div></body></html>'''
        def raise_for_status(self): pass
    class Session:
        def __init__(self): self.headers={}
        def get(self, url, **kw): return Resp()
    monkeypatch.setattr("app.services.scraper.requests.Session", Session)
    monkeypatch.setattr("app.services.scraper.resolve_public_addresses", lambda host:("93.184.216.34",))
    page=fetch_url("https://example.org/notices")
    assert [item["text"] for item in page.pages]==["First notice First notice details", "Second notice Second notice details"]
    assert [item["title"] for item in page.entries]==["First notice", "Second notice"]

def test_structured_notice_cards_do_not_require_llm(monkeypatch):
    from app.services.maintenance_engine import extract_records
    raw=RawPage("https://example.org/notices", "", [], entries=[
        {"title":"First campus notice", "description":"20 Nov 2026 First campus notice details"},
        {"title":"Second campus notice", "description":"Second campus notice details"},
    ])
    monkeypatch.setattr("app.services.maintenance_engine.discover", lambda _: (_ for _ in ()).throw(AssertionError("LLM should not be called")))
    records=extract_records(raw)
    assert [record.title for record in records]==["First campus notice", "Second campus notice"]
    assert str(records[0].published_date)=="2026-11-20"

def test_url_validation_private_and_scheme(monkeypatch):
    import socket
    monkeypatch.setattr(socket,"getaddrinfo",lambda *a:[(None,None,None,None,("127.0.0.1",0))])
    assert not validate_public_url("http://localhost/")
    assert not validate_public_url("file:///etc/passwd")

def test_rgukt_notices_url_is_accepted_when_dns_returns_public_address(monkeypatch):
    seen=[]
    def resolver(host):
        seen.append(host)
        return ("122.252.252.130",)
    monkeypatch.setattr("app.services.scraper.resolve_public_addresses",resolver)
    url="https://hub2.rgukt.ac.in/hub/notice/index"
    assert validate_public_url(url)
    assert seen==["hub2.rgukt.ac.in"]

def test_private_ipv4_and_ipv6_results_are_rejected(monkeypatch):
    monkeypatch.setattr("app.services.scraper.socket.getaddrinfo",lambda *a,**kw:[(None,None,None,None,("10.0.0.2",443))])
    assert not validate_public_url("https://private.example/notice")
    monkeypatch.setattr("app.services.scraper.socket.getaddrinfo",lambda *a,**kw:[(None,None,None,None,("fd00::1",443,0,0))])
    assert not validate_public_url("https://private.example/notice")

def test_dns_failure_is_rejected_without_permitting_the_url(monkeypatch):
    import socket
    monkeypatch.setattr("app.services.scraper.socket.getaddrinfo",lambda *a,**kw:(_ for _ in ()).throw(socket.gaierror("name not known")))
    assert not validate_public_url("https://missing.example/notice")

def test_every_redirect_destination_is_validated_before_fetch(monkeypatch):
    class Resp:
        def __init__(self,status,url,headers=None,text=""):
            self.status_code=status; self.url=url; self.headers=headers or {}; self.text=text
        def raise_for_status(self): pass
    class Session:
        def __init__(self): self.headers={}; self.calls=[]
        def get(self,url,**kwargs):
            self.calls.append(url)
            if url.endswith("robots.txt"): return Resp(404,url)
            return Resp(302,url,{"Location":"http://127.0.0.1/private"})
    session=Session()
    monkeypatch.setattr("app.services.scraper.requests.Session",lambda:session)
    def fake_getaddrinfo(host,*_args,**_kwargs):
        address="127.0.0.1" if host=="127.0.0.1" else "122.252.252.130"
        return [(None,None,None,None,(address,443))]
    monkeypatch.setattr("app.services.scraper.socket.getaddrinfo",fake_getaddrinfo)
    with pytest.raises(URLValidationError,match="non-public"):
        fetch_url("https://hub2.rgukt.ac.in/hub/notice/index")
    assert session.calls==["https://hub2.rgukt.ac.in/robots.txt","https://hub2.rgukt.ac.in/hub/notice/index"]

def test_public_cross_domain_redirect_is_fetched_after_validation(monkeypatch):
    class Resp:
        def __init__(self, status, url, headers=None, text="<html><body>Notice</body></html>"):
            self.status_code=status; self.url=url; self.headers=headers or {"Content-Type":"text/html"}; self.text=text
        def raise_for_status(self): pass
    class Session:
        def __init__(self): self.headers={}; self.calls=[]
        def get(self, url, **kwargs):
            self.calls.append(url)
            if url.endswith("robots.txt"): return Resp(404, url)
            if url.startswith("https://old.example"): return Resp(301, url, {"Location":"https://new.example/notices"})
            return Resp(200, url)
    session=Session()
    monkeypatch.setattr("app.services.scraper.requests.Session", lambda:session)
    monkeypatch.setattr("app.services.scraper.resolve_public_addresses", lambda _:("93.184.216.34",))
    page=fetch_url("https://old.example/notices")
    assert page.url=="https://new.example/notices"
    assert "https://new.example/robots.txt" in session.calls

def test_schema_validation():
    assert DiscoveryOutput.model_validate({"records":[]}).records==[]
    assert ReviewOutput.model_validate({"verdict":"FLAG","reason":"Needs check","confidence":.2}).verdict=="FLAG"

def test_malformed_llm_response_fails(monkeypatch):
    monkeypatch.setattr("app.ai.discovery_agent.complete",lambda *a:"not json")
    try: discover(RawPage("https://x.test","some text",[]))
    except RuntimeError as e: assert "failed validation" in str(e)
    else: assert False, "malformed response must fail"

def test_discovery_payload_is_bounded_and_not_duplicated(monkeypatch):
    from app.ai.discovery_agent import discover
    seen=[]
    response={"records":[{"title":"Campus Notice","category":"notice","source_url":"https://example.org/one","apply_url":None,"deadline":None,"eligibility":None,"description":"Announcement","published_date":None,"evidence":[{"field":"title","quote":"Campus Notice"}]}]}
    monkeypatch.setattr("app.ai.discovery_agent.complete", lambda _system, payload: seen.append(payload) or json.dumps(response))
    pages=[{"url":"https://example.org/one","text":"Campus Notice " + "A"*500}, {"url":"https://example.org/two","text":"B"*500}, {"url":"https://example.org/three","text":"C"*500}]
    discover(RawPage("https://example.org/one", "\n".join(page["text"] for page in pages), [], pages))
    payload=json.loads(seen[0])
    assert "text" not in payload
    assert sum(len(page["text"]) for page in payload["pages"]) <= 12000

def test_discovery_returns_one_record_per_distinct_notice(monkeypatch):
    from app.ai.discovery_agent import discover
    response={"records":[
        {"title":"First campus notice","category":"notice","source_url":"https://example.org/notices","apply_url":None,"deadline":None,"eligibility":None,"description":"First notice details","published_date":None,"evidence":[{"field":"title","quote":"First campus notice"}]},
        {"title":"Second campus notice","category":"notice","source_url":"https://example.org/notices","apply_url":None,"deadline":None,"eligibility":None,"description":"Second notice details","published_date":None,"evidence":[{"field":"title","quote":"Second campus notice"}]}
    ]}
    monkeypatch.setattr("app.ai.discovery_agent.complete", lambda *_: json.dumps(response))
    pages=[
        {"url":"https://example.org/notices","text":"First campus notice First notice details"},
        {"url":"https://example.org/notices","text":"Second campus notice Second notice details"},
    ]
    records=discover(RawPage("https://example.org/notices", "\n".join(page["text"] for page in pages), [], pages))
    assert [record.title for record in records]==["First campus notice", "Second campus notice"]

def test_review_agent_rejects_invalid_json(monkeypatch):
    from app.ai.review_agent import review
    monkeypatch.setattr("app.ai.review_agent.complete",lambda *a:"{broken")
    try: review({"proposed":{}})
    except Exception: pass
    else: assert False, "malformed Review Agent output must not validate"

def test_llm_error_includes_safe_provider_detail(monkeypatch):
    from app.ai.client import complete, LLMError
    class Response:
        status_code=400; ok=False
        def json(self): return {"error":{"message":"response format is unsupported"}}
    monkeypatch.setattr("app.ai.client.requests.post", lambda *args, **kwargs: Response())
    monkeypatch.setenv("LLM_API_KEY", "test-key"); monkeypatch.setenv("LLM_MODEL", "test-model"); monkeypatch.setenv("LLM_BASE_URL", "https://llm.example")
    with pytest.raises(LLMError, match="response format is unsupported"):
        complete("system", "payload")

def test_verification_flags_bad_application_url():
    from app.services.verification_service import verify
    result=verify({"title":"Internship listing","source_url":"https://example.org","apply_url":"javascript:alert(1)","evidence":[{"quote":"Listing"}]},"https://example.org")
    assert not result["valid"] and any("Application URL" in x for x in result["concerns"])

def test_content_hash_change():
    a={"title":"A","category":"notice","description":"one"}; b={**a,"description":"two"}
    assert content_hash(a)!=content_hash(b)

def test_duplicate_detection_and_changed_record(app):
    from app.extensions import db
    from app.models import Record
    from app.services.comparison_service import find_match
    with app.app_context():
        data={"title":"Summer Research Internship","category":"internship","source_url":"https://example.org/intern","apply_url":None,"deadline":None,"eligibility":None,"description":"Research students"}
        rec=Record(**{k:v for k,v in data.items() if k not in ("deadline",)},deadline=None,content_hash=content_hash(data),status="current")
        db.session.add(rec); db.session.commit()
        match,kind=find_match(data)
        assert match.id==rec.id and kind=="exact_hash"
        changed={**data,"description":"Research students with stipend"}
        match,kind=find_match(changed)
        assert match.id==rec.id and kind in ("likely_duplicate","possible_duplicate")

def test_explicit_expiry_is_recorded_for_review(app):
    from datetime import date, timedelta
    from app.extensions import db
    from app.models import Source, Record, Proposal
    from app.services.maintenance_engine import expire_deadlines
    with app.app_context():
        src=Source(name="Configured source",source_url="https://example.org",source_type="web",default_category="internship")
        db.session.add(src); db.session.flush()
        rec=Record(title="Internship with explicit date",category="internship",source_id=src.id,source_url=src.source_url,content_hash="a"*64,deadline=date.today()-timedelta(days=1),status="current")
        db.session.add(rec); db.session.commit()
        assert expire_deadlines()==1
        assert rec.status=="expired"
        assert Proposal.query.filter_by(record_id=rec.id,action="archive").count()==1

def test_public_empty_and_admin_protected(client):
    assert client.get("/").status_code==200
    assert client.get("/api/records").json["total"]==0
    assert client.get("/admin/").status_code in (302,401)
    assert client.get("/favicon.ico").status_code==404

def test_missing_secret_key_fails_clearly(monkeypatch):
    from app import create_app
    monkeypatch.setattr("app.Config.SECRET_KEY", None)
    try: create_app()
    except RuntimeError as exc: assert "SECRET_KEY is required" in str(exc)
    else: assert False, "startup must reject an empty secret key"

def test_public_api_search_and_pagination(app, client):
    from app.extensions import db
    from app.models import Record
    with app.app_context():
        db.session.add_all([
            Record(title="Scholarship Alpha",category="scholarship",source_url="https://example.org/a",content_hash="1"*64,description="Merit support",status="current"),
            Record(title="Campus Notice",category="notice",source_url="https://example.org/b",content_hash="2"*64,description="Library hours",status="current")])
        db.session.commit()
    data=client.get("/api/records?q=scholarship&per_page=1").json
    assert data["total"]==1 and data["items"][0]["title"]=="Scholarship Alpha"
    assert client.get("/api/records?category=notice").json["total"]==1

def test_proposal_decisions(app):
    from app.models import Admin, Source, Proposal, Record
    from app.services.proposal_service import decide
    with app.app_context():
        user=Admin(username="reviewer",password_hash="x"); src=Source(name="Test",source_url="https://example.org",source_type="web",default_category="notice"); dbs=app.extensions["sqlalchemy"]
        from app.extensions import db
        db.session.add_all([user,src]); db.session.flush()
        data={"title":"Actual Notice","category":"notice","source_url":"https://example.org","apply_url":None,"deadline":None,"eligibility":None,"description":"Text","published_date":None}
        p=Proposal(source_id=src.id,action="add",proposed_data=data,status="pending"); db.session.add(p); db.session.commit()
        decide(p.id,"accepted",user.id); assert Record.query.count()==1
        p2=Proposal(source_id=src.id,action="add",proposed_data=data,status="pending"); db.session.add(p2); db.session.commit(); decide(p2.id,"rejected",user.id); assert p2.status=="rejected"
        p3=Proposal(source_id=src.id,action="add",proposed_data=data,status="pending"); db.session.add(p3); db.session.commit(); decide(p3.id,"flagged",user.id); assert p3.status=="flagged"

def test_scheduler_prevents_overlapping_local_cycle():
    from app.services import maintenance_engine
    assert maintenance_engine._lock.acquire(blocking=False)
    try: assert maintenance_engine.run_cycle()["status"]=="skipped"
    finally: maintenance_engine._lock.release()

def test_unchanged_scan_skips_extraction_and_saves_hash(app, monkeypatch):
    from app.extensions import db
    from app.models import Source, ScanRun
    from app.services import maintenance_engine
    raw=RawPage("https://example.org/notices", "cleaned public text", [], [{"url":"https://example.org/notices","text":"cleaned public text"}])
    with app.app_context():
        src=Source(name="Source", source_url=raw.url, source_type="web", default_category="notice")
        db.session.add(src); db.session.flush()
        db.session.add(ScanRun(source_id=src.id, status="success", content_hash=hashlib.sha256(raw.text.encode()).hexdigest()))
        db.session.commit()
        monkeypatch.setattr(maintenance_engine, "fetch_source", lambda _: raw)
        monkeypatch.setattr(maintenance_engine, "extract_records", lambda _: (_ for _ in ()).throw(AssertionError("LLM extraction should be skipped")))
        result=maintenance_engine.run_cycle(src.id)
        latest=ScanRun.query.order_by(ScanRun.id.desc()).first()
        assert result["proposals_created"]==0 and latest.status=="success" and latest.content_hash

def test_structured_notice_scan_skips_llm_review(app, monkeypatch):
    from app.extensions import db
    from app.models import Source
    from app.services import maintenance_engine
    raw=RawPage("https://example.org/notices", "Notice title", [], [{"url":"https://example.org/notices","text":"Notice title"}], [{"title":"Notice title","description":"Notice title"}])
    with app.app_context():
        src=Source(name="Cards", source_url=raw.url, source_type="web", default_category="notice")
        db.session.add(src); db.session.commit()
        monkeypatch.setattr(maintenance_engine, "fetch_source", lambda _: raw)
        monkeypatch.setattr(maintenance_engine, "review_proposal", lambda _: (_ for _ in ()).throw(AssertionError("LLM review should not run")))
        result=maintenance_engine.run_cycle(src.id)
        assert result["proposals_created"]==1

def test_fuzzy_title_duplicate_is_flagged_for_admin(app):
    from app.extensions import db
    from app.models import Record
    from app.services.proposal_service import build_proposal
    from app.ai.schemas import RecordDraft, Evidence
    with app.app_context():
        db.session.add(Record(title="Summer Research Internship", category="internship", source_url="https://example.org/old", content_hash="x"*64, status="current")); db.session.commit()
        draft=RecordDraft(title="Summer Research Internship", category="internship", source_url="https://example.org/new", evidence=[Evidence(field="title", quote="Summer Research Internship")])
        proposal=build_proposal(draft, 1)
        assert proposal.status=="flagged" and "duplicate" in proposal.review_reason.lower()

def test_admin_source_discovery_filters_results(app, client, monkeypatch):
    import sys, types
    from app.extensions import db
    from app.models import Admin
    class FakeDDGS:
        def text(self, *_args, **_kwargs): return [{"title":"Public source","href":"https://public.example/a","body":"Useful"},{"title":"Bad","href":"http://127.0.0.1/private","body":"No"}]
    monkeypatch.setitem(sys.modules, "duckduckgo_search", types.SimpleNamespace(DDGS=FakeDDGS))
    monkeypatch.setattr("app.routes.api.validate_public_url", lambda url: url.startswith("https://"))
    with app.app_context():
        admin=Admin(username="discoverer"); admin.set_password("a sufficiently long test password"); db.session.add(admin); db.session.commit()
    client.post("/admin/login", data={"username":"discoverer","password":"a sufficiently long test password"})
    response=client.post("/api/admin/discover-sources", json={"query":"student notices"})
    assert response.status_code==200 and response.json["results"]==[{"title":"Public source","url":"https://public.example/a","snippet":"Useful"}]

def test_telegram_send_and_webhook_commands(app, client, monkeypatch):
    from app.extensions import db
    from app.models import Record
    from app.services import telegram_service
    calls=[]
    class Response: ok=True
    monkeypatch.setattr(telegram_service.requests, "post", lambda *args, **kwargs: calls.append((args,kwargs)) or Response())
    with app.app_context():
        app.config.update(TELEGRAM_BOT_TOKEN="token", TELEGRAM_ADMIN_CHAT_ID="1", TELEGRAM_WEBHOOK_SECRET="secret")
        db.session.add(Record(title="Approved Scholarship", category="scholarship", source_url="https://example.org", content_hash="z"*64, status="current")); db.session.commit()
        assert telegram_service.send_message("1", "test")
    response=client.post("/api/telegram/webhook", headers={"X-Telegram-Bot-Api-Secret-Token":"secret"}, json={"message":{"chat":{"id":44},"text":"/scholarships"}})
    assert response.status_code==200 and len(calls)==2

def test_manual_run_handles_an_active_cycle(app, client, monkeypatch):
    from app.extensions import db
    from app.models import Admin
    admin=Admin(username="admin-user"); admin.set_password("a sufficiently long test password")
    with app.app_context(): db.session.add(admin); db.session.commit()
    assert client.post("/admin/login", data={"username":"admin-user","password":"a sufficiently long test password"}).status_code==302
    monkeypatch.setattr("app.routes.admin.run_cycle", lambda: {"status":"skipped", "error":"A maintenance cycle is already running."})
    response=client.post("/admin/maintenance/run", follow_redirects=True)
    assert response.status_code==200
    assert b"A maintenance cycle is already running." in response.data

def test_manual_run_shows_source_error(app, client, monkeypatch):
    from app.extensions import db
    from app.models import Admin
    admin=Admin(username="scan-admin"); admin.set_password("a sufficiently long test password")
    with app.app_context(): db.session.add(admin); db.session.commit()
    client.post("/admin/login", data={"username":"scan-admin","password":"a sufficiently long test password"})
    monkeypatch.setattr("app.routes.admin.run_cycle", lambda: {"status":"partial_failure", "proposals_created":0, "errors":[{"source":"College notices", "error":"LLM returned HTTP 400."}]})
    response=client.post("/admin/maintenance/run", follow_redirects=True)
    assert b"College notices failed: LLM returned HTTP 400." in response.data
