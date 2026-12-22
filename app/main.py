import os, re, json, csv, io, base64, secrets, logging, time
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import FastAPI, Request, Depends, HTTPException, Response, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import select, func, or_
from starlette.middleware.sessions import SessionMiddleware
from .db import Base, engine, SessionLocal
from .models import Admin, Department, PaymentMethod, Payment, Registration, Setting, AuditLog, NotificationLog, StudentProfile, DEFAULT_PAYMENT_METHODS
from .security import hash_password, verify_password, csrf_token
from .notifications import dispatch, render, DEFAULT_TEMPLATE
from .paths import INDEX_HTML, STATIC_DIR, UPLOAD_DIR, ensure_dir
from .permissions import P, ROLES, has_permission, permissions_for, require, role_summary

logging.basicConfig(level=logging.INFO)
log=logging.getLogger("farewell")
app=FastAPI(title="University Farewell Registration", version="1.0.0")
_session_secret=os.getenv("SESSION_SECRET")
if os.getenv("APP_ENV","development").lower()=="production":
    if not _session_secret or len(_session_secret)<32: raise RuntimeError("Production requires SESSION_SECRET with at least 32 characters")
    if os.getenv("COOKIE_SECURE","false").lower()!="true": raise RuntimeError("Production requires COOKIE_SECURE=true")
app.add_middleware(SessionMiddleware, secret_key=_session_secret or secrets.token_urlsafe(32), https_only=os.getenv("COOKIE_SECURE","false").lower()=="true", same_site="lax", session_cookie="farewell_session", max_age=60*60*8)
app.mount("/static",StaticFiles(directory=STATIC_DIR),name="static")
# Serverless filesystems are read-only; UPLOAD_DIR falls back to the writable temp
# directory there. Never raise at import time because of the filesystem.
if not ensure_dir(UPLOAD_DIR):
    log.warning("Upload directory %s is not writable; banner uploads will be unavailable",UPLOAD_DIR)
app.mount("/uploads",StaticFiles(directory=UPLOAD_DIR,check_dir=False),name="uploads")

BASE_SETTINGS={"ticket_header":"BOARDING PASS","ticket_subtitle":"FAREWELL CEREMONY • FIRST CLASS TICKET","event_title_en":"Farewell Ceremony","event_title_bn":"বার্ষিক বিদায় সংবর্ধনা অনুষ্ঠান","event_day":"","checkin_time":"","boarding_time":"","venue_room":"","dress_code":"Formal / Traditional","card_paid_amount":"","rsvp_contacts":"","card_footer_note":"","event_name":"University Annual Farewell Ceremony","event_description":"Celebrate the graduating session together.","event_date":"","event_time":"","event_end_time":"","event_venue":"","venue_address":"","registration_start":"","registration_deadline":"","bkash_number":"","registration_fee":"","payment_type":"Send Money","payment_instructions":"Pay the registration fee via bKash, then submit the Transaction ID. Keep your transaction details. Never share your PIN or OTP.","whatsapp_group_link":"","event_banner_url":"","seat_prefixes":"A,B","seat_start":"1","seats_per_prefix":"50","seat_format":"serial","approval_template":DEFAULT_TEMPLATE,"benefit_options":"Farewell Crest / Souvenir,Food Package,Gift Items,Event Kit,Certificate,Photography Access"}

def get_db():
    db=SessionLocal()
    try: yield db
    finally: db.close()

# --- Student portal helpers -------------------------------------------------
# A registration number is the only thing a student types to open their record,
# so it is normalised once here: " 123/22 " and "123/22" must be the same person.
REGNO_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9\-/.]{2,79}")
# Printed on the card's PAID seal when no amount is recorded anywhere yet.
DEFAULT_PAYMENT_AMOUNT = Decimal("600")

def normalize_regno(raw) -> str:
    value = re.sub(r"\s+", "", str(raw or "")).upper()
    if not REGNO_PATTERN.fullmatch(value):
        raise HTTPException(422, "Enter a valid registration number (3-80 letters, digits, - / .)")
    return value

def parse_rsvp(raw):
    """Turn the RSVP textarea into [{name, phone}] pairs for the card stub.

    One contact per line: ``Name | 01712345678`` (a dash or dash-like separator
    works too). A line without a separator is kept as a name only, so a partial
    list never breaks the card.
    """
    contacts = []
    for line in str(raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        name, phone = line, ""
        for separator in ("|", "—", "–", "·"):
            if separator in line:
                name, phone = line.split(separator, 1)
                break
        else:
            if " - " in line:
                name, phone = line.split(" - ", 1)
        name, phone = name.strip()[:80], phone.strip()[:40]
        if name or phone:
            contacts.append({"name": name, "phone": phone})
        if len(contacts) == 4:
            break
    return contacts

def public_event(settings):
    """Event facts the student pages and the invitation card are allowed to show."""
    keys = ("event_name", "event_date", "event_time", "event_end_time", "event_venue", "venue_address",
            "whatsapp_group_link", "ticket_header", "ticket_subtitle", "event_title_en", "event_title_bn",
            "event_day", "checkin_time", "boarding_time", "venue_room", "dress_code", "card_footer_note")
    event = {k: settings.get(k, BASE_SETTINGS.get(k, "")) for k in keys}
    # Boarding time falls back to the configured starting time so older installs
    # keep showing the right hour without touching any new field.
    event["boarding_time"] = event.get("boarding_time") or event.get("event_time") or ""
    event["rsvp"] = parse_rsvp(settings.get("rsvp_contacts"))
    return event

def profile_state(db, profile):
    """Everything the portal shows for one registration number.

    The status always comes from the registration row, so the portal can never
    claim "Approved" while the committee has not approved anything.
    """
    reg = profile.registration
    status = reg.registration_status if reg else "Draft"
    settings = {s.key: s.value for s in db.query(Setting).all()}
    registration = None
    if reg:
        registration = {
            "registration_id": reg.registration_id,
            "student_name": reg.student_name,
            "student_id": reg.student_id,
            "session": reg.session,
            "department": reg.department.name if reg.department else "",
            "transaction_id": reg.transaction_id,
            "payment_status": reg.payment_status,
            "registration_status": reg.registration_status,
            "rejection_reason": reg.rejection_reason or "",
            "seat_number": reg.seat_number or "",
            "submitted_at": reg.created_at.isoformat() if reg.created_at else "",
            "approved_at": reg.approved_at.isoformat() if reg.approved_at else "",
        }
    return {
        "registration_number": profile.registration_number,
        "status": status,
        "entry_count": profile.entry_count or 0,
        "session": settings.get("session") or "2022-2023",
        "event": public_event(settings),
        "registration": registration,
        # The card stays locked for Draft, Pending and Rejected profiles.
        "card_available": status == "Approved",
        "form_available": status == "Draft",
    }

def grant_approval(db, reg, user):
    """Approve a registration: seat, stamps, audit trail and consented notices.

    Shared by the classic decision endpoint and the one-click profile approval so
    both paths produce exactly the same state. The caller commits.
    """
    if reg.registration_status == "Approved":
        return
    if not reg.seat_number:
        reg.seat_number = next_seat(db)
    reg.registration_status = "Approved"
    reg.approved_by = user.id
    reg.approved_at = datetime.now(timezone.utc)
    reg.rejection_reason = None
    audit(db, user.id, "registration_approved", "registration", reg.id, f"seat={reg.seat_number}")
    for channel in ("email", "whatsapp"):
        if not db.query(NotificationLog).filter_by(idempotency_key=f"approval:{reg.id}:{channel}").first():
            dispatch(db, reg, channel, "approval")

def verify_payment_for_approval(db, reg, user):
    """One-click profile approval also confirms the submitted transaction.

    Payment and registration remain separate columns and the append-only ledger
    keeps the original submitted amount/reference; only the verification fields
    are stamped, with the admin id and timestamp recorded.
    """
    if reg.payment_status == "Approved":
        return False
    now = datetime.now(timezone.utc)
    previous = reg.payment_status
    reg.payment_status = "Approved"
    reg.payment_verified_by = user.id
    reg.payment_verified_at = now
    reg.payment_rejection_reason = None
    ledger = (db.query(Payment)
                .filter(Payment.registration_id == reg.id, Payment.kind == "payment")
                .order_by(Payment.id.desc()).first())
    if ledger:
        ledger.status = "Approved"
        ledger.verified_by = user.id
        ledger.verified_at = now
    audit(db, user.id, "payment_status_changed", "registration", reg.id,
          f"{previous} -> Approved (confirmed while approving the profile)")
    return True

def audit(db, admin_id, action, entity_type, entity_id, details=""):
    db.add(AuditLog(admin_id=admin_id,action=action,entity_type=entity_type,entity_id=str(entity_id),details=details[:4000]))

def admin_user(request: Request, db: Session=Depends(get_db)):
    aid=request.session.get("admin_id")
    if not aid: raise HTTPException(401,"Admin sign-in required")
    user=db.get(Admin,aid)
    if not user: request.session.clear(); raise HTTPException(401,"Session expired")
    if not getattr(user,"active",True): request.session.clear(); raise HTTPException(403,"This account has been disabled")
    return user

def require_csrf(request: Request):
    expected=request.session.get("csrf")
    supplied=request.headers.get("x-csrf-token")
    if not expected or not supplied or not secrets.compare_digest(expected,supplied): raise HTTPException(403,"Invalid or expired security token")
    return True

def initialize():
    Base.metadata.create_all(bind=engine)  # additive only; migrations are also provided for controlled deployments
    with SessionLocal() as db:
        if db.query(Setting).count()==0:
            db.add_all([Setting(key=k,value=v) for k,v in BASE_SETTINGS.items()])
        if db.query(PaymentMethod).count()==0:
            db.add_all([PaymentMethod(code=code,display_name=name,account_type=account_type,display_order=order) for code,name,account_type,order in DEFAULT_PAYMENT_METHODS])
        if db.query(Admin).count()==0:
            username=os.getenv("ADMIN_USERNAME","admin")
            password=os.getenv("ADMIN_PASSWORD") or secrets.token_urlsafe(15)
            # The first account on a fresh installation owns the system, so it needs
            # every permission (managing other administrators included).
            db.add(Admin(username=username,password_hash=hash_password(password),role="super_admin"))
            db.flush()
            log.warning("BOOTSTRAP ADMIN created username=%s password=%s — change/configure this immediately",username,password)
        db.commit()

@app.on_event("startup")
def startup():
    try:
        initialize()
    except Exception:
        log.exception("Database initialisation failed. Check DATABASE_URL and filesystem permissions; "
                      "pages that need the database will return errors until this is fixed.")

@app.get("/",response_class=HTMLResponse)
def home():
    with open(INDEX_HTML,encoding="utf8") as f: return f.read()

@app.get("/admin",response_class=HTMLResponse)
@app.get("/committee",response_class=HTMLResponse)
def admin_page():
    """Deep links that serve the single page app and open the committee sign-in panel.

    The public pages no longer link here; the committee bookmarks this URL.
    """
    with open(INDEX_HTML,encoding="utf8") as f: return f.read()

@app.get("/health")
def health(): return {"status":"ok"}

@app.get("/api/public-config")
def public_config(db: Session=Depends(get_db)):
    settings={r.key:r.value for r in db.query(Setting).all()}
    depts=[{"id":d.id,"name":d.name,"code":d.code or ""} for d in db.query(Department).filter_by(active=True).order_by(Department.display_order,Department.name).all()]
    methods=[method_json(m,public=True) for m in db.query(PaymentMethod).filter(PaymentMethod.active==True).order_by(PaymentMethod.display_order,PaymentMethod.id).all()]
    return {"settings":{k:settings.get(k,v) for k,v in BASE_SETTINGS.items() if k!="approval_template"},"departments":depts,"payment_methods":methods,"session":"2022-2023"}

RATE={}
def limited(key, max_hits=8, window=3600):
    now=time.time(); hits=[t for t in RATE.get(key,[]) if now-t<window]
    if len(hits)>=max_hits: raise HTTPException(429,"Too many attempts. Please try again later.")
    hits.append(now); RATE[key]=hits

@app.post("/api/register")
def register(request: Request, payload: dict, db: Session=Depends(get_db)):
    limited(request.client.host if request.client else "unknown",8,3600)
    required=["student_name","registration_number","session","student_id","department_id","transaction_id","email","mobile","consent"]
    missing=[x for x in required if payload.get(x) in (None,"")]
    if missing: raise HTTPException(422,{"message":"Please complete all required fields.","fields":missing})
    if payload.get("session")!="2022-2023": raise HTTPException(422,"Only session 2022-2023 can register")
    name=str(payload["student_name"]).strip(); regno=str(payload["registration_number"]).strip().upper(); sid=str(payload["student_id"]).strip().upper(); tx=str(payload["transaction_id"]).strip().upper()
    if len(regno)>80 or len(sid)>80 or len(tx)>100: raise HTTPException(422,"Registration, student ID, or Transaction ID exceeds the allowed length")
    email=str(payload["email"]).strip().lower(); mobile=re.sub(r"[\s()-]","",str(payload["mobile"]))
    if len(name)<2 or len(name)>180 or not re.fullmatch(r"[\w.!#$%&'*+/=?^`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",email): raise HTTPException(422,"Enter a valid name and email address")
    if not re.fullmatch(r"(?:\+8801[3-9]\d{8}|8801[3-9]\d{8}|01[3-9]\d{8})",mobile): raise HTTPException(422,"Enter a valid Bangladeshi mobile number")
    if payload.get("consent") not in (True,"true","on",1): raise HTTPException(422,"Communication consent is required")
    settings={s.key:s.value for s in db.query(Setting).all()}
    today=datetime.now(ZoneInfo("Asia/Dhaka")).date()
    for key, is_deadline in [("registration_start",False),("registration_deadline",True)]:
        raw=settings.get(key,"")
        if raw:
            try: boundary=datetime.fromisoformat(raw[:10]).date()
            except ValueError: raise HTTPException(500,"Registration date settings must use YYYY-MM-DD")
            # Say *when* instead of a bare "not open yet": a student should not have
            # to guess the window, and the committee can see the exact boundary.
            if not is_deadline and today < boundary:
                raise HTTPException(403,f"Registration opens on {boundary.isoformat()}. Please come back on or after that date.")
            if is_deadline and today > boundary:
                raise HTTPException(403,f"The registration deadline ({boundary.isoformat()}) has passed.")
    dept=db.get(Department,int(payload["department_id"]))
    if not dept or not dept.active: raise HTTPException(422,"Select an available department")
    if db.query(Registration).filter(or_(func.lower(Registration.registration_number)==regno.lower(),func.lower(Registration.student_id)==sid.lower())).first(): raise HTTPException(409,"A registration already exists for this registration number or student ID")
    if db.query(Registration).filter(func.lower(Registration.transaction_id)==tx.lower()).first(): raise HTTPException(409,"This Transaction ID has already been submitted")
    try: fee=Decimal(settings.get("registration_fee") or "0")
    except InvalidOperation: raise HTTPException(500,"Configured registration fee must be a valid amount")
    if fee < 0: raise HTTPException(500,"Configured registration fee cannot be negative")
    method=None
    requested_method=str(payload.get("payment_method") or "").strip().lower()
    if requested_method:
        method=db.query(PaymentMethod).filter(func.lower(PaymentMethod.code)==requested_method).first()
        if not method or not method.active: raise HTTPException(422,"Select an available payment method")
    reg=Registration(registration_id="FAR-"+secrets.token_hex(5).upper(),student_name=name,registration_number=regno,session="2022-2023",student_id=sid,department_id=dept.id,transaction_id=tx,payment_amount=fee,payment_method_id=method.id if method else None,email=email,mobile=mobile,consent=True)
    db.add(reg); db.flush()
    # Attach the submission to the portal profile the student opened with this
    # registration number (create it when the form was posted without entering
    # the portal first, and adopt older registrations that predate profiles).
    profile=db.query(StudentProfile).filter(func.lower(StudentProfile.registration_number)==regno.lower()).first()
    if not profile:
        profile=StudentProfile(registration_number=regno); db.add(profile); db.flush()
    profile.registration_id=reg.id
    # Ledger row only: submitting a Transaction ID never verifies a payment.
    db.add(Payment(registration_id=reg.id,payment_method_id=method.id if method else None,transaction_id=tx,amount=fee,status="Pending Verification",kind="payment",note="Submitted by student"))
    try: db.commit()
    except Exception:
        db.rollback(); raise HTTPException(409,"A duplicate registration or Transaction ID was submitted")
    return {"message":"Registration submitted. It is pending payment verification and committee approval.","registration_id":reg.registration_id,"registration_status":reg.registration_status,"payment_status":reg.payment_status,"payment_method":method.code if method else None}

@app.post("/api/admin/login")
def login(request: Request, payload: dict, response: Response, db: Session=Depends(get_db)):
    limited("login:"+(request.client.host if request.client else "unknown"),12,900)
    user=db.query(Admin).filter_by(username=str(payload.get("username",""))).first()
    if not user or not verify_password(str(payload.get("password","")),user.password_hash): raise HTTPException(401,"Invalid username or password")
    if not getattr(user,"active",True): raise HTTPException(403,"This account has been disabled")
    user.last_login_at=datetime.now(timezone.utc); db.commit()
    request.session.clear(); request.session["admin_id"]=user.id; request.session["csrf"]=csrf_token()
    return {"username":user.username,"role":user.role,"permissions":sorted(permissions_for(user.role)),"csrf":request.session["csrf"]}

@app.post("/api/admin/logout")
def logout(request: Request, _: bool=Depends(require_csrf), user: Admin=Depends(admin_user)):
    request.session.clear(); return {"ok":True}

@app.post("/api/admin/change-password")
def change_password(payload: dict, db: Session=Depends(get_db), user: Admin=Depends(admin_user), _: bool=Depends(require_csrf)):
    current=str(payload.get("current_password","")); new=str(payload.get("new_password",""))
    if not verify_password(current,user.password_hash): raise HTTPException(403,"Current password is incorrect")
    if len(new)<12: raise HTTPException(422,"New password must be at least 12 characters")
    user.password_hash=hash_password(new); audit(db,user.id,"admin_password_changed","admin",user.id,"Password changed by account owner"); db.commit()
    return {"ok":True}

@app.get("/api/admin/me")
def me(user: Admin=Depends(admin_user),request: Request=None): return {"username":user.username,"role":user.role,"csrf":request.session.get("csrf")}

@app.get("/api/admin/summary")
def summary(db: Session=Depends(get_db), user: Admin=Depends(require(P["registrations_view"]))):
    count=lambda **kw: db.query(Registration).filter_by(**kw).count()
    depts=db.query(Department.name,func.count(Registration.id)).outerjoin(Registration,Registration.department_id==Department.id).group_by(Department.id).all()
    amount=float(db.query(func.coalesce(func.sum(Registration.payment_amount),0)).filter(Registration.payment_status=="Approved").scalar() or 0)
    return {"total":db.query(Registration).count(),"pending":count(registration_status="Pending"),"approved":count(registration_status="Approved"),"rejected":count(registration_status="Rejected"),"verified_payments":count(payment_status="Approved"),"collected_amount":amount,"department_counts":[{"department":n,"count":c} for n,c in depts]}

@app.get("/api/admin/registrations")
def registrations(search: str="", department: str="", session: str="", payment_status: str="", registration_status: str="", page: int=1, per_page: int=25, db: Session=Depends(get_db), user: Admin=Depends(require(P["registrations_view"]))):
    q=db.query(Registration).options(joinedload(Registration.department))
    if search:
        term=f"%{search.strip()}%"; q=q.filter(or_(Registration.student_name.ilike(term),Registration.registration_number.ilike(term),Registration.student_id.ilike(term),Registration.transaction_id.ilike(term),Registration.registration_id.ilike(term)))
    if department: q=q.join(Department).filter(Department.name==department)
    if session: q=q.filter(Registration.session==session)
    if payment_status: q=q.filter(Registration.payment_status==payment_status)
    if registration_status: q=q.filter(Registration.registration_status==registration_status)
    total=q.count(); rows=q.order_by(Registration.created_at.desc()).offset(max(page-1,0)*min(per_page,100)).limit(min(per_page,100)).all()
    return {"total":total,"page":page,"items":[reg_json(r) for r in rows]}

def reg_json(r):
    return {"id":r.id,"registration_id":r.registration_id,"student_name":r.student_name,"registration_number":r.registration_number,"session":r.session,"student_id":r.student_id,"department":r.department.name if r.department else "","department_id":r.department_id,"transaction_id":r.transaction_id,"payment_amount":float(r.payment_amount or 0),"payment_method_id":r.payment_method_id,"payment_method":r.payment_method.display_name if r.payment_method else "","payment_verified_at":r.payment_verified_at.isoformat() if r.payment_verified_at else "","refunded_amount":float(r.refunded_amount or 0),"email":r.email,"mobile":r.mobile,"consent":r.consent,"registration_status":r.registration_status,"payment_status":r.payment_status,"rejection_reason":r.rejection_reason,"payment_rejection_reason":r.payment_rejection_reason,"seat_number":r.seat_number,"benefits":json.loads(r.benefits or "[]"),"created_at":r.created_at.isoformat() if r.created_at else "","approved_at":r.approved_at.isoformat() if r.approved_at else ""}

@app.get("/api/admin/registrations/{rid}")
def detail(rid: int, db: Session=Depends(get_db), user: Admin=Depends(require(P["registrations_view"]))):
    r=db.query(Registration).options(joinedload(Registration.department)).filter_by(id=rid).first()
    if not r: raise HTTPException(404,"Registration not found")
    logs=db.query(NotificationLog).filter_by(registration_id=rid).order_by(NotificationLog.created_at.desc()).all()
    return {**reg_json(r),"approved_by":db.get(Admin,r.approved_by).username if r.approved_by and db.get(Admin,r.approved_by) else "","notifications":[{"id":n.id,"channel":n.channel,"kind":n.kind,"status":n.status,"recipient":n.recipient,"error":n.error,"attempt_count":n.attempt_count,"created_at":n.created_at.isoformat()} for n in logs]}

@app.patch("/api/admin/registrations/{rid}")
def edit_registration(rid: int,payload: dict,request: Request, db: Session=Depends(get_db), user: Admin=Depends(require(P["registrations_edit"])), _: bool=Depends(require_csrf)):
    r=db.get(Registration,rid)
    if not r: raise HTTPException(404,"Registration not found")
    allowed={"student_name","registration_number","student_id","transaction_id","email","mobile","department_id","benefits"}
    before={}
    for k,v in payload.items():
        if k not in allowed: continue
        before[k]=getattr(r,k,None)
        if k=="department_id":
            if not db.get(Department,int(v)): raise HTTPException(422,"Department not found")
            setattr(r,k,int(v))
        elif k=="benefits": setattr(r,k,json.dumps(v if isinstance(v,list) else []))
        elif k in {"registration_number","student_id","transaction_id"}: setattr(r,k,str(v).strip().upper())
        else: setattr(r,k,str(v).strip())
    audit(db,user.id,"registration_edited","registration",r.id,json.dumps({"before":before,"after":{k:getattr(r,k,None) for k in before},"fields":list(payload.keys())}))
    try: db.commit()
    except Exception: db.rollback(); raise HTTPException(409,"The update conflicts with an existing student or Transaction ID")
    return reg_json(db.query(Registration).options(joinedload(Registration.department)).filter_by(id=rid).first())

@app.post("/api/admin/registrations/{rid}/payment")
def payment(rid: int,payload: dict,db: Session=Depends(get_db),user: Admin=Depends(require(P["payments_verify"])),_: bool=Depends(require_csrf)):
    r=db.get(Registration,rid)
    if not r: raise HTTPException(404,"Registration not found")
    status=payload.get("status")
    if status not in ["Approved","Rejected","Verification Required","Pending Verification"]: raise HTTPException(422,"Invalid payment status")
    if status=="Rejected" and not str(payload.get("reason","")).strip(): raise HTTPException(422,"A rejection reason is required")
    old=r.payment_status; r.payment_status=status; r.payment_rejection_reason=str(payload.get("reason",""))[:1000] if status in ["Rejected","Verification Required"] else None
    method_code=str(payload.get("payment_method") or "").strip().lower()
    if method_code:
        method=db.query(PaymentMethod).filter(func.lower(PaymentMethod.code)==method_code).first()
        if not method: raise HTTPException(422,"Unknown payment method")
        r.payment_method_id=method.id
    # Mirror the workflow onto the append-only ledger; the amount and transaction
    # reference of the submitted payment are never rewritten.
    ledger=db.query(Payment).filter(Payment.registration_id==r.id,Payment.kind=="payment").order_by(Payment.id.desc()).first()
    if ledger:
        ledger.status=status
        if method_code: ledger.payment_method_id=r.payment_method_id
        if status=="Approved":
            ledger.verified_by=user.id; ledger.verified_at=datetime.now(timezone.utc)
            r.payment_verified_by=user.id; r.payment_verified_at=ledger.verified_at
        else:
            ledger.verified_by=None; ledger.verified_at=None
            r.payment_verified_by=None; r.payment_verified_at=None
    elif status=="Approved":
        r.payment_verified_by=user.id; r.payment_verified_at=datetime.now(timezone.utc)
    audit(db,user.id,"payment_status_changed","registration",r.id,f"{old} -> {status}; method={r.payment_method_id}; {r.payment_rejection_reason or ''}")
    if status in {"Rejected","Verification Required"}:
        kind="payment_rejected" if status=="Rejected" else "payment_correction"
        for channel in ("email","whatsapp"):
            key=f"{kind}:{r.id}:{channel}"
            if not db.query(NotificationLog).filter_by(idempotency_key=key).first(): dispatch(db,r,channel,kind)
    db.commit(); return {"payment_status":r.payment_status}

@app.post("/api/admin/registrations/{rid}/decision")
def decision(rid: int,payload: dict,db: Session=Depends(get_db),user: Admin=Depends(require(P["registrations_decide"])),_: bool=Depends(require_csrf)):
    # Lock the registration row on its own: with an eager outer join PostgreSQL
    # refuses the FOR UPDATE clause (0A000), which broke registration approval
    # for the same reason it broke profile approval.
    r=_lock_registration(db,rid)
    if not r: raise HTTPException(404,"Registration not found")
    status=payload.get("status")
    if status not in ["Approved","Rejected"]: raise HTTPException(422,"Invalid registration decision")
    if status=="Approved" and r.payment_status!="Approved": raise HTTPException(409,"Payment must be manually verified and approved before registration approval")
    if status=="Rejected" and not str(payload.get("reason","")).strip(): raise HTTPException(422,"A rejection reason is required")
    if status=="Approved" and r.registration_status=="Approved": return reg_json(r)
    if status=="Approved":
        grant_approval(db,r,user)
    else:
        r.registration_status="Rejected"; r.rejection_reason=str(payload.get("reason",""))[:1000]
        audit(db,user.id,"registration_rejected","registration",r.id,r.rejection_reason)
        # Rejection notification attempts are keyed separately and are not confused with approval.
        for channel in ("email","whatsapp"):
            if not db.query(NotificationLog).filter_by(idempotency_key=f"rejection:{r.id}:{channel}").first(): dispatch(db,r,channel,"rejection")
    try: db.commit()
    except Exception as exc:
        db.rollback()
        if "seat" in str(exc).lower() or "unique" in str(exc).lower(): raise HTTPException(409,"Seat allocation conflicted with another assignment; retry the operation")
        raise
    return reg_json(db.query(Registration).options(joinedload(Registration.department)).filter_by(id=rid).first())

SEAT_FORMATS=("serial","prefix")

def seat_settings(db):
    values={s.key:s.value for s in db.query(Setting).all()}
    def number(key, fallback):
        try: return int(str(values.get(key) or fallback))
        except ValueError: raise HTTPException(500,f"Setting {key} must be a whole number")
    return {
        "format": (values.get("seat_format") or BASE_SETTINGS["seat_format"]).strip().lower(),
        "prefixes": [x.strip() for x in (values.get("seat_prefixes") or BASE_SETTINGS["seat_prefixes"]).split(",") if x.strip()],
        "start": number("seat_start", BASE_SETTINGS["seat_start"]),
        "capacity": number("seats_per_prefix", BASE_SETTINGS["seats_per_prefix"]),
    }

def next_seat(db):
    """Return the next free seat/serial number, in the configured format.

    Serial mode produces 01, 02, 03 …; prefix mode produces A-01 or SL-001 from
    the configured prefixes. Numbers already taken are skipped, and the unique
    constraint on registrations.seat_number backs this up in the database, so two
    approved students can never share a number.
    """
    cfg=seat_settings(db)
    if cfg["capacity"]<1 or cfg["capacity"]>10000: raise HTTPException(409,"Configure a seat capacity between 1 and 10000")
    if cfg["format"] not in SEAT_FORMATS: raise HTTPException(409,"Seat format must be 'serial' or 'prefix'")
    used={x[0] for x in db.query(Registration.seat_number).filter(Registration.seat_number.isnot(None)).all()}
    start=max(cfg["start"],0)
    if cfg["format"]=="serial":
        width=max(2,len(str(start+cfg["capacity"]-1)))
        for n in range(start,start+cfg["capacity"]):
            seat=f"{n:0{width}d}"
            if seat not in used: return seat
        raise HTTPException(409,"All configured serial numbers are in use; raise the capacity in the dashboard")
    if not cfg["prefixes"]: raise HTTPException(409,"Configure at least one seat prefix")
    for prefix in cfg["prefixes"]:
        for n in range(start,start+cfg["capacity"]):
            seat=f"{prefix}-{n:02d}"
            if seat not in used: return seat
    raise HTTPException(409,"All configured seats have been allocated")

@app.post("/api/admin/registrations/{rid}/seat")
def assign_seat(rid:int,payload:dict,db:Session=Depends(get_db),user:Admin=Depends(require(P["seats_manage"])),_:bool=Depends(require_csrf)):
    r=db.get(Registration,rid)
    if not r: raise HTTPException(404,"Registration not found")
    seat=str(payload.get("seat_number") or "").strip().upper()
    if payload.get("auto"): seat=next_seat(db)
    # Plain serials ("01") and prefixed labels ("A-01") are both valid now that
    # the auto-generated format is configurable.
    if not re.fullmatch(r"(?:[A-Z0-9]{1,8}-[A-Z0-9]{2,6}|\d{1,6})",seat): raise HTTPException(422,"Use a seat label such as 01 or A-01")
    if db.query(Registration).filter(Registration.seat_number==seat,Registration.id!=rid).first(): raise HTTPException(409,"That seat is already assigned")
    old=r.seat_number; r.seat_number=seat; audit(db,user.id,"seat_assigned","registration",r.id,f"{old or 'none'} -> {seat}")
    try: db.commit()
    except Exception as exc:
        db.rollback()
        if "seat" in str(exc).lower() or "unique" in str(exc).lower(): raise HTTPException(409,"That seat was assigned concurrently; choose another seat")
        raise
    return {"seat_number":seat}

@app.get("/api/admin/seats")
def seats(unallocated:bool=False,search:str="",db:Session=Depends(get_db),user:Admin=Depends(require(P["registrations_view"]))):
    q=db.query(Registration).options(joinedload(Registration.department))
    if unallocated: q=q.filter(Registration.seat_number.is_(None),Registration.registration_status=="Approved")
    if search: q=q.filter(or_(Registration.seat_number.ilike(f"%{search}%"),Registration.student_name.ilike(f"%{search}%")))
    return [reg_json(r) for r in q.order_by(Registration.seat_number,Registration.student_name).all()]

@app.post("/api/admin/upload-banner")
async def upload_banner(file: UploadFile=File(...),db:Session=Depends(get_db),user:Admin=Depends(require(P["content_edit"])),_:bool=Depends(require_csrf)):
    allowed={"image/jpeg":(".jpg",b"\xff\xd8\xff"),"image/png":(".png",b"\x89PNG\r\n\x1a\n"),"image/webp":(".webp",None)}
    if file.content_type not in allowed: raise HTTPException(415,"Upload a JPEG, PNG, or WebP image")
    data=await file.read(5*1024*1024+1)
    if len(data)>5*1024*1024: raise HTTPException(413,"Image must be 5 MB or smaller")
    ext,magic=allowed[file.content_type]
    valid=data.startswith(magic) if magic else (len(data)>12 and data[:4]==b"RIFF" and data[8:12]==b"WEBP")
    if not valid: raise HTTPException(415,"Image content does not match the declared image type")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {"JPEG","PNG","WEBP"} or image.width*image.height>25_000_000: raise HTTPException(415,"Unsupported or oversized image")
            image.verify()
    except HTTPException: raise
    except Exception: raise HTTPException(415,"The uploaded file is not a valid image")
    filename=secrets.token_hex(16)+ext
    if not ensure_dir(UPLOAD_DIR):
        raise HTTPException(503,"File storage is not writable on this server")
    path=os.path.join(UPLOAD_DIR,filename)
    try:
        with open(path,"xb") as out: out.write(data)
    except OSError:
        log.exception("Could not write upload to %s",UPLOAD_DIR)
        raise HTTPException(503,"The file could not be stored")
    url=f"/uploads/{filename}"; row=db.get(Setting,"event_banner_url")
    if row: row.value=url
    else: db.add(Setting(key="event_banner_url",value=url))
    audit(db,user.id,"event_banner_uploaded","settings",filename,f"{file.content_type}; {len(data)} bytes"); db.commit()
    return {"url":url}

@app.get("/api/admin/settings")
def get_settings(db:Session=Depends(get_db),user:Admin=Depends(require(P["settings_edit"]))):
    values={s.key:s.value for s in db.query(Setting).all()}; return {**BASE_SETTINGS,**values}

@app.patch("/api/admin/settings")
def update_settings(payload:dict,db:Session=Depends(get_db),user:Admin=Depends(require(P["settings_edit"])),_:bool=Depends(require_csrf)):
    allowed=set(BASE_SETTINGS)
    for k,v in payload.items():
        if k not in allowed: continue
        if k=="seat_format" and str(v).strip().lower() not in SEAT_FORMATS:
            raise HTTPException(422,"Seat format must be 'serial' or 'prefix'")
        if k=="seat_format": v=str(v).strip().lower()
        row=db.get(Setting,k)
        if row: row.value=str(v)
        else: db.add(Setting(key=k,value=str(v)))
    audit(db,user.id,"settings_updated","settings","global",json.dumps(list(payload.keys())))
    db.commit(); return {**BASE_SETTINGS,**{s.key:s.value for s in db.query(Setting).all()}}

@app.get("/api/admin/departments")
def get_departments(db:Session=Depends(get_db),user:Admin=Depends(require(P["registrations_view"]))):
    return [{"id":d.id,"name":d.name,"active":d.active} for d in db.query(Department).order_by(Department.name).all()]

@app.post("/api/admin/departments")
def add_department(payload:dict,db:Session=Depends(get_db),user:Admin=Depends(require(P["departments_manage"])),_:bool=Depends(require_csrf)):
    name=str(payload.get("name","")).strip()
    if not name or len(name)>120: raise HTTPException(422,"Department name required (max 120 chars)")
    if db.query(Department).filter(func.lower(Department.name)==name.lower()).first(): raise HTTPException(409,"Department already exists")
    d=Department(name=name); db.add(d); audit(db,user.id,"department_added","department",name); db.commit(); return {"id":d.id,"name":d.name,"active":d.active}

@app.patch("/api/admin/departments/{did}")
def edit_department(did:int,payload:dict,db:Session=Depends(get_db),user:Admin=Depends(require(P["departments_manage"])),_:bool=Depends(require_csrf)):
    d=db.get(Department,did)
    if not d: raise HTTPException(404,"Department not found")
    if "name" in payload: d.name=str(payload["name"]).strip()
    if "active" in payload: d.active=bool(payload["active"])
    audit(db,user.id,"department_updated","department",did); db.commit(); return {"id":d.id,"name":d.name,"active":d.active}

@app.get("/api/admin/notifications")
def notifications(db:Session=Depends(get_db),user:Admin=Depends(require(P["notifications_manage"]))):
    rows=db.query(NotificationLog).order_by(NotificationLog.created_at.desc()).limit(500).all()
    return [{"id":n.id,"registration_id":n.registration_id,"student":db.get(Registration,n.registration_id).student_name if db.get(Registration,n.registration_id) else "","channel":n.channel,"kind":n.kind,"status":n.status,"recipient":n.recipient,"error":n.error,"attempt_count":n.attempt_count,"created_at":n.created_at.isoformat()} for n in rows]

@app.post("/api/admin/notifications/{nid}/retry")
def retry_notification(nid:int,db:Session=Depends(get_db),user:Admin=Depends(require(P["notifications_manage"])),_:bool=Depends(require_csrf)):
    n=db.get(NotificationLog,nid)
    if not n: raise HTTPException(404,"Notification not found")
    r=db.query(Registration).options(joinedload(Registration.department)).filter_by(id=n.registration_id).first()
    if n.status=="sent":
        # Explicit operator resend is a new, auditable attempt; automatic approval remains idempotent.
        fresh=NotificationLog(registration_id=n.registration_id,channel=n.channel,kind=n.kind,status="pending",idempotency_key=f"manual-resend:{n.id}:{int(time.time()*1000)}",recipient=n.recipient,message=n.message)
        db.add(fresh); db.flush(); dispatch(db,r,n.channel,n.kind,retry_log=fresh)
        target=fresh
    else:
        dispatch(db,r,n.channel,n.kind,retry_log=n); target=n
    audit(db,user.id,"notification_manual_resend" if n.status=="sent" else "notification_retry","notification",nid,n.channel); db.commit()
    return {"status":target.status,"error":target.error}

@app.get("/api/admin/audit")
def audit_list(db:Session=Depends(get_db),user:Admin=Depends(require(P["audit_view"]))):
    return [{"id":a.id,"admin":db.get(Admin,a.admin_id).username if a.admin_id and db.get(Admin,a.admin_id) else "system","action":a.action,"entity_type":a.entity_type,"entity_id":a.entity_id,"details":a.details,"created_at":a.created_at.isoformat()} for a in db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(300).all()]

@app.get("/api/admin/export")
def export(format:str="csv",status:str="",department:str="",view:str="all",db:Session=Depends(get_db),user:Admin=Depends(require(P["registrations_view"]))):
    q=db.query(Registration).options(joinedload(Registration.department))
    if status: q=q.filter(Registration.registration_status==status)
    if department: q=q.join(Department).filter(Department.name==department)
    rows=q.order_by(Registration.created_at.desc()).all()
    columns=(["registration_id","student_name","department","email","mobile"] if view=="contacts" else ["registration_id","student_name","department","registration_status","seat_number"] if view=="seats" else ["registration_id","student_name","registration_number","session","student_id","department","transaction_id","payment_amount","email","mobile","payment_status","registration_status","seat_number","created_at"])
    def safe_cell(value):
        text=str(value or "")
        return "'"+text if text.startswith(("=","+","-","@","\t","\r")) else text
    data=[[safe_cell(reg_json(r).get(c,"")) for c in columns] for r in rows]
    if format.lower()=="xlsx":
        from openpyxl import Workbook
        wb=Workbook(); ws=wb.active; ws.title="Registrations"; ws.append(columns)
        for row in data: ws.append(row)
        bio=io.BytesIO(); wb.save(bio); bio.seek(0)
        return StreamingResponse(bio,media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":"attachment; filename=registrations.xlsx"})
    out=io.StringIO(); writer=csv.writer(out); writer.writerow(columns); writer.writerows(data); out.seek(0)
    return StreamingResponse(iter([out.getvalue()]),media_type="text/csv",headers={"Content-Disposition":"attachment; filename=registrations.csv"})

@app.get("/api/admin/template-preview/{rid}")
def template_preview(rid:int,db:Session=Depends(get_db),user:Admin=Depends(require(P["notifications_manage"]))):
    r=db.query(Registration).options(joinedload(Registration.department)).filter_by(id=rid).first()
    if not r: raise HTTPException(404,"Registration not found")
    return {"message":render(db,r)}

# ---------------------------------------------------------------------------
# Payment methods (§3): the committee configures channels without code changes.
# ---------------------------------------------------------------------------

def method_json(m: PaymentMethod, public: bool = False) -> dict:
    data = {"id": m.id, "code": m.code, "display_name": m.display_name, "account_type": m.account_type,
            "instructions": m.instructions, "logo_url": m.logo_url, "active": m.active, "display_order": m.display_order}
    if public:
        # Public visitors need the number to pay, never the audit details.
        data.update({"account_number": m.account_number, "account_name": m.account_name})
    else:
        data.update({"account_number": m.account_number, "account_name": m.account_name,
                     "created_at": m.created_at.isoformat() if m.created_at else "",
                     "updated_at": m.updated_at.isoformat() if m.updated_at else ""})
    return data

@app.get("/api/payment-methods")
def public_payment_methods(db: Session = Depends(get_db)):
    rows = db.query(PaymentMethod).filter(PaymentMethod.active == True).order_by(PaymentMethod.display_order, PaymentMethod.id).all()
    return [method_json(m, public=True) for m in rows]

@app.get("/api/admin/payment-methods")
def list_payment_methods(db: Session = Depends(get_db), user: Admin = Depends(require(P["payments_view"]))):
    rows = db.query(PaymentMethod).order_by(PaymentMethod.display_order, PaymentMethod.id).all()
    return [method_json(m) for m in rows]

@app.post("/api/admin/payment-methods")
def create_payment_method(payload: dict, db: Session = Depends(get_db),
                          user: Admin = Depends(require(P["payments_configure"])), _: bool = Depends(require_csrf)):
    code = str(payload.get("code") or "").strip().lower()
    name = str(payload.get("display_name") or "").strip()
    if not re.fullmatch(r"[a-z0-9_]{2,30}", code): raise HTTPException(422, "Use a code such as bkash or bank_transfer")
    if len(name) < 2 or len(name) > 80: raise HTTPException(422, "A display name of 2-80 characters is required")
    if db.query(PaymentMethod).filter(func.lower(PaymentMethod.code) == code).first(): raise HTTPException(409, "That payment method code already exists")
    method = PaymentMethod(code=code, display_name=name,
                           account_number=str(payload.get("account_number") or "")[:60],
                           account_name=str(payload.get("account_name") or "")[:120],
                           account_type=str(payload.get("account_type") or "Personal")[:30],
                           instructions=str(payload.get("instructions") or "")[:4000],
                           logo_url=str(payload.get("logo_url") or "")[:300],
                           active=bool(payload.get("active", True)),
                           display_order=int(payload.get("display_order") or 0))
    db.add(method); db.flush()
    audit(db, user.id, "payment_method_created", "payment_method", method.id, f"{code} / {name}")
    db.commit()
    return method_json(method)

@app.patch("/api/admin/payment-methods/{mid}")
def update_payment_method(mid: int, payload: dict, db: Session = Depends(get_db),
                          user: Admin = Depends(require(P["payments_configure"])), _: bool = Depends(require_csrf)):
    method = db.get(PaymentMethod, mid)
    if not method: raise HTTPException(404, "Payment method not found")
    before = method_json(method)
    editable = {"display_name": 80, "account_number": 60, "account_name": 120, "account_type": 30, "instructions": 4000, "logo_url": 300}
    for field, limit in editable.items():
        if field in payload: setattr(method, field, str(payload[field] or "")[:limit])
    if "active" in payload: method.active = bool(payload["active"])
    if "display_order" in payload: method.display_order = int(payload["display_order"] or 0)
    after = method_json(method)
    changed = {k: [before.get(k), after.get(k)] for k in after if before.get(k) != after.get(k)}
    audit(db, user.id, "payment_method_updated", "payment_method", method.id, json.dumps(changed)[:4000])
    db.commit()
    return after

@app.get("/api/admin/payments")
def payments_list(method: str = "", status: str = "", kind: str = "", date_from: str = "", date_to: str = "",
                  page: int = 1, per_page: int = 25, db: Session = Depends(get_db),
                  user: Admin = Depends(require(P["payments_view"]))):
    q = db.query(Payment).join(Registration, Payment.registration_id == Registration.id)
    if method: q = q.join(PaymentMethod, Payment.payment_method_id == PaymentMethod.id).filter(PaymentMethod.code == method.lower())
    if status: q = q.filter(Payment.status == status)
    if kind: q = q.filter(Payment.kind == kind)
    if date_from: q = q.filter(Payment.created_at >= datetime.fromisoformat(date_from[:10]))
    if date_to: q = q.filter(Payment.created_at < datetime.fromisoformat(date_to[:10]) + timedelta(days=1))
    total = q.count()
    rows = q.order_by(Payment.created_at.desc()).offset(max(page - 1, 0) * per_page).limit(min(per_page, 100)).all()
    methods = {m.id: m for m in db.query(PaymentMethod).all()}
    admins = {a.id: a.username for a in db.query(Admin).all()}
    regs = {r.id: r for r in db.query(Registration).options(joinedload(Registration.department))
            .filter(Registration.id.in_([p.registration_id for p in rows])).all()} if rows else {}
    items = []
    for p in rows:
        reg = regs.get(p.registration_id); m = methods.get(p.payment_method_id)
        items.append({"id": p.id, "registration_id": p.registration_id,
                      "student_name": reg.student_name if reg else "", "registration_number": reg.registration_number if reg else "",
                      "department": reg.department.name if reg and reg.department else "",
                      "method": m.code if m else "", "method_name": m.display_name if m else "",
                      "transaction_id": p.transaction_id, "amount": float(p.amount or 0), "status": p.status, "kind": p.kind,
                      "verified_by": admins.get(p.verified_by, ""), "verified_at": p.verified_at.isoformat() if p.verified_at else "",
                      "created_at": p.created_at.isoformat() if p.created_at else ""})
    return {"total": total, "page": page, "per_page": per_page, "items": items}

@app.post("/api/admin/registrations/{rid}/refund")
def refund(rid: int, payload: dict, db: Session = Depends(get_db),
           user: Admin = Depends(require(P["payments_refund"])), _: bool = Depends(require_csrf)):
    r = db.get(Registration, rid)
    if not r: raise HTTPException(404, "Registration not found")
    try: amount = Decimal(str(payload.get("amount")))
    except (InvalidOperation, TypeError): raise HTTPException(422, "Enter a valid refund amount")
    reason = str(payload.get("reason") or "").strip()
    if amount <= 0: raise HTTPException(422, "Refund amount must be greater than zero")
    if not reason: raise HTTPException(422, "A refund reason is required")
    paid = Decimal(str(r.payment_amount or 0)); already = Decimal(str(r.refunded_amount or 0))
    if amount > paid - already: raise HTTPException(422, "Refund exceeds the verified amount for this registration")
    entry = Payment(registration_id=r.id, payment_method_id=r.payment_method_id, transaction_id=r.transaction_id,
                    amount=-amount, status="Refunded", kind="refund", verified_by=user.id,
                    verified_at=datetime.now(timezone.utc), note=reason[:1000])
    db.add(entry); db.flush()
    r.refunded_amount = already + amount
    audit(db, user.id, "refund_recorded", "registration", r.id, f"{amount} for {reason[:500]}")
    db.commit()
    return {"refund_id": entry.id, "refunded_amount": float(r.refunded_amount), "note": reason}

@app.get("/api/admin/roles")
def roles(user: Admin = Depends(require(P["admins_manage"]))):
    return {"roles": list(ROLES), "matrix": role_summary()}

# --- Student portal: registration-number entry ------------------------------
# No password, OTP or e-mail verification: the registration number is the key.

@app.post("/api/student/entry")
def student_entry(request: Request, payload: dict, db: Session=Depends(get_db)):
    """Open (or create) the profile tied to a registration number."""
    limited("entry:"+(request.client.host if request.client else "unknown"),40,900)
    regno = normalize_regno(payload.get("registration_number"))
    query = lambda: (db.query(StudentProfile)
                       .options(joinedload(StudentProfile.registration).joinedload(Registration.department))
                       .filter(func.lower(StudentProfile.registration_number)==regno.lower()))
    profile = query().first()
    if not profile:
        profile = StudentProfile(registration_number=regno)
        # Submissions made before the portal existed still belong to this number.
        legacy = db.query(Registration).filter(func.lower(Registration.registration_number)==regno.lower()).first()
        if legacy: profile.registration_id = legacy.id
        db.add(profile); db.flush()
    profile.entry_count = (profile.entry_count or 0) + 1
    profile.last_entry_at = datetime.now(timezone.utc)
    db.commit()
    return profile_state(db, query().first())

@app.get("/api/student/status")
def student_status(registration_number: str, request: Request, db: Session=Depends(get_db)):
    """Read-only status lookup used when a student returns to the portal."""
    limited("entry:"+(request.client.host if request.client else "unknown"),40,900)
    regno = normalize_regno(registration_number)
    profile = (db.query(StudentProfile)
                 .options(joinedload(StudentProfile.registration).joinedload(Registration.department))
                 .filter(func.lower(StudentProfile.registration_number)==regno.lower()).first())
    if not profile: raise HTTPException(404,"No profile exists for this registration number yet")
    return profile_state(db, profile)

def qr_data_uri(text):
    """QR code as a PNG data URI, generated locally (no third-party service).

    The entrance desk scans the stub; only the registration id/number travels in
    the QR payload, and it is rendered on our own server.
    """
    try:
        import segno
    except Exception:
        log.warning("segno is not installed; invitation cards are served without a QR code")
        return ""
    buffer = io.BytesIO()
    segno.make(text, error="m").save(buffer, kind="png", scale=12, border=2)
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")

def card_payment(db, reg, settings):
    """The amount the invitation card's PAID stamp prints.

    An amount typed into the admin panel's boarding-pass settings wins, because
    the committee may charge a different fee than the ledger shows. Otherwise the
    truth order is: the verified payment row → the amount captured on the
    registration → the configured registration fee → the BDT default. Refunds are
    netted out, so a refunded registration is never stamped as fully paid.
    """
    override = None
    try:
        typed = Decimal(str(settings.get("card_paid_amount") or "").replace(",", "").strip())
        if typed > 0:
            override = typed
    except (InvalidOperation, ValueError):
        override = None

    verified = (db.query(Payment)
                  .filter(Payment.registration_id == reg.id,
                          Payment.kind == "payment",
                          Payment.status == "Approved")
                  .order_by(Payment.id.desc()).first())
    candidates = [verified.amount if verified else None, reg.payment_amount]
    try:
        candidates.append(Decimal(str(settings.get("registration_fee") or "")))
    except (InvalidOperation, ValueError):
        pass
    amount = None
    for candidate in candidates:
        if candidate is None:
            continue
        try:
            value = Decimal(str(candidate))
        except (InvalidOperation, ValueError):
            continue
        if value > 0:
            amount = value
            break
    if amount is None:
        amount = DEFAULT_PAYMENT_AMOUNT

    refunded = Decimal(str(reg.refunded_amount or 0))
    if override is not None:
        amount, source, refunded = override, "admin", Decimal("0")
    else:
        source = "ledger"
    net = max(amount - refunded, Decimal("0"))
    return {
        "paid": bool(reg.payment_status == "Approved" and net > 0),
        "amount": float(net if net > 0 else amount),
        "refunded": float(refunded),
        "currency": "BDT",
        "symbol": "৳",
        "method": reg.payment_method.display_name if reg.payment_method else "",
        "status": reg.payment_status,
        "source": source,
    }

@app.get("/api/student/card/{registration_number:path}")
def student_card(registration_number: str, request: Request, db: Session=Depends(get_db)):
    """Data for the invitation card — refused unless the committee approved it."""
    limited("card:"+(request.client.host if request.client else "unknown"),60,900)
    regno = normalize_regno(registration_number)
    profile = (db.query(StudentProfile)
                 .options(joinedload(StudentProfile.registration).joinedload(Registration.department))
                 .filter(func.lower(StudentProfile.registration_number)==regno.lower()).first())
    if not profile or not profile.registration:
        raise HTTPException(404,"No submitted registration was found for this registration number")
    reg = profile.registration
    if reg.registration_status != "Approved":
        raise HTTPException(403,"The invitation card unlocks after the committee approves your registration")
    settings = {s.key: s.value for s in db.query(Setting).all()}
    return {
        "registration_id": reg.registration_id,
        "seat_number": reg.seat_number or "",
        "qr": qr_data_uri(f"{reg.registration_id} | {reg.registration_number}"),
        "payment": card_payment(db, reg, settings),
        "event": public_event(settings),
        "student": {
            "name": reg.student_name,
            "registration_number": reg.registration_number,
            "student_id": reg.student_id,
            "department": reg.department.name if reg.department else "",
            "session": reg.session,
            "seat_number": reg.seat_number or "",
        },
        "approved_at": reg.approved_at.isoformat() if reg.approved_at else "",
    }

# --- Committee side: student profiles and one-click approval ----------------

def profile_admin_row(profile):
    reg = profile.registration
    status = reg.registration_status if reg else "Draft"
    return {
        "id": profile.id,
        "registration_number": profile.registration_number,
        "status": status,
        "student_name": reg.student_name if reg else "",
        "student_id": reg.student_id if reg else "",
        "department": reg.department.name if reg and reg.department else "",
        "session": reg.session if reg else "",
        "transaction_id": reg.transaction_id if reg else "",
        "payment_status": reg.payment_status if reg else "",
        "seat_number": (reg.seat_number or "") if reg else "",
        "rejection_reason": (reg.rejection_reason or "") if reg else "",
        "entry_count": profile.entry_count or 0,
        "submitted_at": reg.created_at.isoformat() if reg and reg.created_at else "",
        "approved_at": reg.approved_at.isoformat() if reg and reg.approved_at else "",
        "last_entry_at": profile.last_entry_at.isoformat() if profile.last_entry_at else "",
    }

@app.get("/api/admin/profiles")
def admin_profiles(status: str="", search: str="", db: Session=Depends(get_db), user: Admin=Depends(require(P["registrations_view"]))):
    rows = (db.query(StudentProfile)
              .options(joinedload(StudentProfile.registration).joinedload(Registration.department))
              .order_by(StudentProfile.created_at.desc(), StudentProfile.id.desc()).all())
    items = [profile_admin_row(p) for p in rows]
    counts = {"Draft":0,"Pending":0,"Approved":0,"Rejected":0}
    for item in items: counts[item["status"]] = counts.get(item["status"],0)+1
    counts["all"] = len(items)
    if status: items = [i for i in items if i["status"]==status]
    needle = str(search or "").strip().lower()
    if needle:
        items = [i for i in items if needle in " ".join([i["registration_number"],i["student_name"],i["student_id"],i["transaction_id"]]).lower()]
    return {"total": len(items), "counts": counts, "items": items}

def _lock_profile(db, pid):
    """Row-lock a profile WITHOUT eager joins.

    PostgreSQL rejects ``FOR UPDATE`` on the nullable side of an outer join
    (SQLSTATE 0A000), and an eager ``joinedload`` turns the profile query into
    exactly such an outer join. SQLite ignores the clause, which is why this
    shape has to stay join-free: the statement must remain valid on PostgreSQL
    (production) as well as on the disposable test database.
    """
    profile = db.query(StudentProfile).filter_by(id=pid).with_for_update().first()
    if not profile: raise HTTPException(404,"Student profile not found")
    return profile

def _lock_registration(db, rid):
    """Same reasoning as _lock_profile: lock the row on its own, join later."""
    return db.query(Registration).filter_by(id=rid).with_for_update().first()

def _profile_view(db, pid):
    """Read the profile with the joins needed to render it (no lock involved)."""
    profile = (db.query(StudentProfile)
                 .options(joinedload(StudentProfile.registration).joinedload(Registration.department))
                 .filter_by(id=pid).first())
    if not profile: raise HTTPException(404,"Student profile not found")
    return profile

@app.post("/api/admin/profiles/{pid}/approve")
def approve_profile(pid: int, payload: dict, db: Session=Depends(get_db),
                    user: Admin=Depends(require(P["registrations_decide"])), _: bool=Depends(require_csrf)):
    """One click: confirm the submitted transaction and approve the registration."""
    profile = _lock_profile(db,pid)
    if not profile.registration_id:
        raise HTTPException(409,"This student has not submitted the registration form yet")
    reg = _lock_registration(db,profile.registration_id)
    if not reg: raise HTTPException(409,"This student has not submitted the registration form yet")
    verify_payment_for_approval(db,reg,user)
    grant_approval(db,reg,user)
    try: db.commit()
    except Exception as exc:
        db.rollback()
        if "seat" in str(exc).lower() or "unique" in str(exc).lower():
            raise HTTPException(409,"Seat allocation conflicted with another assignment; retry the operation")
        raise
    return profile_admin_row(_profile_view(db,pid))

@app.post("/api/admin/profiles/{pid}/reject")
def reject_profile(pid: int, payload: dict, db: Session=Depends(get_db),
                   user: Admin=Depends(require(P["registrations_decide"])), _: bool=Depends(require_csrf)):
    reason = str(payload.get("reason") or "").strip()
    if not reason: raise HTTPException(422,"A rejection reason is required")
    profile = _lock_profile(db,pid)
    if not profile.registration_id:
        raise HTTPException(409,"This student has not submitted the registration form yet")
    reg = _lock_registration(db,profile.registration_id)
    if not reg: raise HTTPException(409,"This student has not submitted the registration form yet")
    reg.registration_status = "Rejected"
    reg.rejection_reason = reason[:1000]
    audit(db,user.id,"registration_rejected","registration",reg.id,reg.rejection_reason)
    for channel in ("email","whatsapp"):
        if not db.query(NotificationLog).filter_by(idempotency_key=f"rejection:{reg.id}:{channel}").first():
            dispatch(db,reg,channel,"rejection")
    db.commit()
    return profile_admin_row(_profile_view(db,pid))
