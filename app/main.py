import os, re, json, csv, io, secrets, logging, time
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from datetime import datetime, timezone
from typing import Optional
from fastapi import FastAPI, Request, Depends, HTTPException, Response, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import select, func, or_
from starlette.middleware.sessions import SessionMiddleware
from .db import Base, engine, SessionLocal
from .models import Admin, Department, Registration, Setting, AuditLog, NotificationLog
from .security import hash_password, verify_password, csrf_token
from .notifications import dispatch, render, DEFAULT_TEMPLATE
from .paths import INDEX_HTML, STATIC_DIR, UPLOAD_DIR, ensure_dir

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

BASE_SETTINGS={"event_name":"University Annual Farewell Ceremony","event_description":"Celebrate the graduating session together.","event_date":"","event_time":"","event_end_time":"","event_venue":"","venue_address":"","registration_start":"","registration_deadline":"","bkash_number":"","registration_fee":"","payment_type":"Send Money","payment_instructions":"Pay the registration fee via bKash, then submit the Transaction ID. Keep your transaction details. Never share your PIN or OTP.","whatsapp_group_link":"","event_banner_url":"","seat_prefixes":"A,B","seat_start":"1","seats_per_prefix":"50","approval_template":DEFAULT_TEMPLATE,"benefit_options":"Farewell Crest / Souvenir,Food Package,Gift Items,Event Kit,Certificate,Photography Access"}

def get_db():
    db=SessionLocal()
    try: yield db
    finally: db.close()

def audit(db, admin_id, action, entity_type, entity_id, details=""):
    db.add(AuditLog(admin_id=admin_id,action=action,entity_type=entity_type,entity_id=str(entity_id),details=details[:4000]))

def admin_user(request: Request, db: Session=Depends(get_db)):
    aid=request.session.get("admin_id")
    if not aid: raise HTTPException(401,"Admin sign-in required")
    user=db.get(Admin,aid)
    if not user: request.session.clear(); raise HTTPException(401,"Session expired")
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
        if db.query(Admin).count()==0:
            username=os.getenv("ADMIN_USERNAME","admin")
            password=os.getenv("ADMIN_PASSWORD") or secrets.token_urlsafe(15)
            db.add(Admin(username=username,password_hash=hash_password(password),role="admin"))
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

@app.get("/health")
def health(): return {"status":"ok"}

@app.get("/api/public-config")
def public_config(db: Session=Depends(get_db)):
    settings={r.key:r.value for r in db.query(Setting).all()}
    depts=[{"id":d.id,"name":d.name} for d in db.query(Department).filter_by(active=True).order_by(Department.name).all()]
    return {"settings":{k:settings.get(k,v) for k,v in BASE_SETTINGS.items() if k!="approval_template"},"departments":depts,"session":"2022-2023"}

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
    for key, message, is_deadline in [("registration_start","Registration has not opened yet.",False),("registration_deadline","The registration deadline has passed.",True)]:
        raw=settings.get(key,"")
        if raw:
            try:
                boundary=datetime.fromisoformat(raw[:10]).date()
                if (not is_deadline and today < boundary) or (is_deadline and today > boundary): raise HTTPException(403,message)
            except ValueError: raise HTTPException(500,"Registration date settings must use YYYY-MM-DD")
    dept=db.get(Department,int(payload["department_id"]))
    if not dept or not dept.active: raise HTTPException(422,"Select an available department")
    if db.query(Registration).filter(or_(func.lower(Registration.registration_number)==regno.lower(),func.lower(Registration.student_id)==sid.lower())).first(): raise HTTPException(409,"A registration already exists for this registration number or student ID")
    if db.query(Registration).filter(func.lower(Registration.transaction_id)==tx.lower()).first(): raise HTTPException(409,"This Transaction ID has already been submitted")
    try: fee=Decimal(settings.get("registration_fee") or "0")
    except InvalidOperation: raise HTTPException(500,"Configured registration fee must be a valid amount")
    if fee < 0: raise HTTPException(500,"Configured registration fee cannot be negative")
    reg=Registration(registration_id="FAR-"+secrets.token_hex(5).upper(),student_name=name,registration_number=regno,session="2022-2023",student_id=sid,department_id=dept.id,transaction_id=tx,payment_amount=fee,email=email,mobile=mobile,consent=True)
    db.add(reg)
    try: db.commit()
    except Exception:
        db.rollback(); raise HTTPException(409,"A duplicate registration or Transaction ID was submitted")
    return {"message":"Registration submitted. It is pending payment verification and committee approval.","registration_id":reg.registration_id,"registration_status":reg.registration_status,"payment_status":reg.payment_status}

@app.post("/api/admin/login")
def login(request: Request, payload: dict, response: Response, db: Session=Depends(get_db)):
    limited("login:"+(request.client.host if request.client else "unknown"),12,900)
    user=db.query(Admin).filter_by(username=str(payload.get("username",""))).first()
    if not user or not verify_password(str(payload.get("password","")),user.password_hash): raise HTTPException(401,"Invalid username or password")
    request.session.clear(); request.session["admin_id"]=user.id; request.session["csrf"]=csrf_token()
    return {"username":user.username,"role":user.role,"csrf":request.session["csrf"]}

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
def summary(db: Session=Depends(get_db), user: Admin=Depends(admin_user)):
    count=lambda **kw: db.query(Registration).filter_by(**kw).count()
    depts=db.query(Department.name,func.count(Registration.id)).outerjoin(Registration,Registration.department_id==Department.id).group_by(Department.id).all()
    amount=float(db.query(func.coalesce(func.sum(Registration.payment_amount),0)).filter(Registration.payment_status=="Approved").scalar() or 0)
    return {"total":db.query(Registration).count(),"pending":count(registration_status="Pending"),"approved":count(registration_status="Approved"),"rejected":count(registration_status="Rejected"),"verified_payments":count(payment_status="Approved"),"collected_amount":amount,"department_counts":[{"department":n,"count":c} for n,c in depts]}

@app.get("/api/admin/registrations")
def registrations(search: str="", department: str="", session: str="", payment_status: str="", registration_status: str="", page: int=1, per_page: int=25, db: Session=Depends(get_db), user: Admin=Depends(admin_user)):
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
    return {"id":r.id,"registration_id":r.registration_id,"student_name":r.student_name,"registration_number":r.registration_number,"session":r.session,"student_id":r.student_id,"department":r.department.name if r.department else "","department_id":r.department_id,"transaction_id":r.transaction_id,"payment_amount":float(r.payment_amount or 0),"email":r.email,"mobile":r.mobile,"consent":r.consent,"registration_status":r.registration_status,"payment_status":r.payment_status,"rejection_reason":r.rejection_reason,"payment_rejection_reason":r.payment_rejection_reason,"seat_number":r.seat_number,"benefits":json.loads(r.benefits or "[]"),"created_at":r.created_at.isoformat() if r.created_at else "","approved_at":r.approved_at.isoformat() if r.approved_at else ""}

@app.get("/api/admin/registrations/{rid}")
def detail(rid: int, db: Session=Depends(get_db), user: Admin=Depends(admin_user)):
    r=db.query(Registration).options(joinedload(Registration.department)).filter_by(id=rid).first()
    if not r: raise HTTPException(404,"Registration not found")
    logs=db.query(NotificationLog).filter_by(registration_id=rid).order_by(NotificationLog.created_at.desc()).all()
    return {**reg_json(r),"approved_by":db.get(Admin,r.approved_by).username if r.approved_by and db.get(Admin,r.approved_by) else "","notifications":[{"id":n.id,"channel":n.channel,"kind":n.kind,"status":n.status,"recipient":n.recipient,"error":n.error,"attempt_count":n.attempt_count,"created_at":n.created_at.isoformat()} for n in logs]}

@app.patch("/api/admin/registrations/{rid}")
def edit_registration(rid: int,payload: dict,request: Request, db: Session=Depends(get_db), user: Admin=Depends(admin_user), _: bool=Depends(require_csrf)):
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
def payment(rid: int,payload: dict,db: Session=Depends(get_db),user: Admin=Depends(admin_user),_: bool=Depends(require_csrf)):
    r=db.get(Registration,rid)
    if not r: raise HTTPException(404,"Registration not found")
    status=payload.get("status")
    if status not in ["Approved","Rejected","Verification Required","Pending Verification"]: raise HTTPException(422,"Invalid payment status")
    if status=="Rejected" and not str(payload.get("reason","")).strip(): raise HTTPException(422,"A rejection reason is required")
    old=r.payment_status; r.payment_status=status; r.payment_rejection_reason=str(payload.get("reason",""))[:1000] if status in ["Rejected","Verification Required"] else None
    audit(db,user.id,"payment_status_changed","registration",r.id,f"{old} -> {status}; {r.payment_rejection_reason or ''}")
    if status in {"Rejected","Verification Required"}:
        kind="payment_rejected" if status=="Rejected" else "payment_correction"
        for channel in ("email","whatsapp"):
            key=f"{kind}:{r.id}:{channel}"
            if not db.query(NotificationLog).filter_by(idempotency_key=key).first(): dispatch(db,r,channel,kind)
    db.commit(); return {"payment_status":r.payment_status}

@app.post("/api/admin/registrations/{rid}/decision")
def decision(rid: int,payload: dict,db: Session=Depends(get_db),user: Admin=Depends(admin_user),_: bool=Depends(require_csrf)):
    r=db.query(Registration).options(joinedload(Registration.department)).filter_by(id=rid).with_for_update().first()
    if not r: raise HTTPException(404,"Registration not found")
    status=payload.get("status")
    if status not in ["Approved","Rejected"]: raise HTTPException(422,"Invalid registration decision")
    if status=="Approved" and r.payment_status!="Approved": raise HTTPException(409,"Payment must be manually verified and approved before registration approval")
    if status=="Rejected" and not str(payload.get("reason","")).strip(): raise HTTPException(422,"A rejection reason is required")
    if status=="Approved" and r.registration_status=="Approved": return reg_json(r)
    if status=="Approved" and r.registration_status!="Approved":
        if not r.seat_number: r.seat_number=next_seat(db)
        r.registration_status="Approved"; r.approved_by=user.id; r.approved_at=datetime.now(timezone.utc); r.rejection_reason=None
        audit(db,user.id,"registration_approved","registration",r.id,f"seat={r.seat_number}")
        for channel in ("email","whatsapp"):
            existing=db.query(NotificationLog).filter_by(idempotency_key=f"approval:{r.id}:{channel}").first()
            if not existing: dispatch(db,r,channel,"approval")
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

def next_seat(db):
    settings={s.key:s.value for s in db.query(Setting).all()}; prefixes=[x.strip() for x in settings.get("seat_prefixes","A,B").split(",") if x.strip()]; start=int(settings.get("seat_start","1") or 1); capacity=int(settings.get("seats_per_prefix","50") or 50)
    if not prefixes or capacity<1 or capacity>10000: raise HTTPException(409,"Configure valid seat prefixes and capacity")
    used={x[0] for x in db.query(Registration.seat_number).filter(Registration.seat_number.isnot(None)).all()}
    for prefix in prefixes:
        for n in range(start,start+capacity):
            seat=f"{prefix}-{n:02d}"
            if seat not in used: return seat
    raise HTTPException(409,"All configured seats have been allocated")

@app.post("/api/admin/registrations/{rid}/seat")
def assign_seat(rid:int,payload:dict,db:Session=Depends(get_db),user:Admin=Depends(admin_user),_:bool=Depends(require_csrf)):
    r=db.get(Registration,rid)
    if not r: raise HTTPException(404,"Registration not found")
    seat=str(payload.get("seat_number") or "").strip().upper()
    if payload.get("auto"): seat=next_seat(db)
    if not re.fullmatch(r"[A-Z0-9]+-[A-Z0-9]{2,6}",seat): raise HTTPException(422,"Use a seat label such as A-01")
    if db.query(Registration).filter(Registration.seat_number==seat,Registration.id!=rid).first(): raise HTTPException(409,"That seat is already assigned")
    old=r.seat_number; r.seat_number=seat; audit(db,user.id,"seat_assigned","registration",r.id,f"{old or 'none'} -> {seat}")
    try: db.commit()
    except Exception as exc:
        db.rollback()
        if "seat" in str(exc).lower() or "unique" in str(exc).lower(): raise HTTPException(409,"That seat was assigned concurrently; choose another seat")
        raise
    return {"seat_number":seat}

@app.get("/api/admin/seats")
def seats(unallocated:bool=False,search:str="",db:Session=Depends(get_db),user:Admin=Depends(admin_user)):
    q=db.query(Registration).options(joinedload(Registration.department))
    if unallocated: q=q.filter(Registration.seat_number.is_(None),Registration.registration_status=="Approved")
    if search: q=q.filter(or_(Registration.seat_number.ilike(f"%{search}%"),Registration.student_name.ilike(f"%{search}%")))
    return [reg_json(r) for r in q.order_by(Registration.seat_number,Registration.student_name).all()]

@app.post("/api/admin/upload-banner")
async def upload_banner(file: UploadFile=File(...),db:Session=Depends(get_db),user:Admin=Depends(admin_user),_:bool=Depends(require_csrf)):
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
def get_settings(db:Session=Depends(get_db),user:Admin=Depends(admin_user)):
    values={s.key:s.value for s in db.query(Setting).all()}; return {**BASE_SETTINGS,**values}

@app.patch("/api/admin/settings")
def update_settings(payload:dict,db:Session=Depends(get_db),user:Admin=Depends(admin_user),_:bool=Depends(require_csrf)):
    allowed=set(BASE_SETTINGS)
    for k,v in payload.items():
        if k not in allowed: continue
        row=db.get(Setting,k)
        if row: row.value=str(v)
        else: db.add(Setting(key=k,value=str(v)))
    audit(db,user.id,"settings_updated","settings","global",json.dumps(list(payload.keys())))
    db.commit(); return {**BASE_SETTINGS,**{s.key:s.value for s in db.query(Setting).all()}}

@app.get("/api/admin/departments")
def get_departments(db:Session=Depends(get_db),user:Admin=Depends(admin_user)):
    return [{"id":d.id,"name":d.name,"active":d.active} for d in db.query(Department).order_by(Department.name).all()]

@app.post("/api/admin/departments")
def add_department(payload:dict,db:Session=Depends(get_db),user:Admin=Depends(admin_user),_:bool=Depends(require_csrf)):
    name=str(payload.get("name","")).strip()
    if not name or len(name)>120: raise HTTPException(422,"Department name required (max 120 chars)")
    if db.query(Department).filter(func.lower(Department.name)==name.lower()).first(): raise HTTPException(409,"Department already exists")
    d=Department(name=name); db.add(d); audit(db,user.id,"department_added","department",name); db.commit(); return {"id":d.id,"name":d.name,"active":d.active}

@app.patch("/api/admin/departments/{did}")
def edit_department(did:int,payload:dict,db:Session=Depends(get_db),user:Admin=Depends(admin_user),_:bool=Depends(require_csrf)):
    d=db.get(Department,did)
    if not d: raise HTTPException(404,"Department not found")
    if "name" in payload: d.name=str(payload["name"]).strip()
    if "active" in payload: d.active=bool(payload["active"])
    audit(db,user.id,"department_updated","department",did); db.commit(); return {"id":d.id,"name":d.name,"active":d.active}

@app.get("/api/admin/notifications")
def notifications(db:Session=Depends(get_db),user:Admin=Depends(admin_user)):
    rows=db.query(NotificationLog).order_by(NotificationLog.created_at.desc()).limit(500).all()
    return [{"id":n.id,"registration_id":n.registration_id,"student":db.get(Registration,n.registration_id).student_name if db.get(Registration,n.registration_id) else "","channel":n.channel,"kind":n.kind,"status":n.status,"recipient":n.recipient,"error":n.error,"attempt_count":n.attempt_count,"created_at":n.created_at.isoformat()} for n in rows]

@app.post("/api/admin/notifications/{nid}/retry")
def retry_notification(nid:int,db:Session=Depends(get_db),user:Admin=Depends(admin_user),_:bool=Depends(require_csrf)):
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
def audit_list(db:Session=Depends(get_db),user:Admin=Depends(admin_user)):
    return [{"id":a.id,"admin":db.get(Admin,a.admin_id).username if a.admin_id and db.get(Admin,a.admin_id) else "system","action":a.action,"entity_type":a.entity_type,"entity_id":a.entity_id,"details":a.details,"created_at":a.created_at.isoformat()} for a in db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(300).all()]

@app.get("/api/admin/export")
def export(format:str="csv",status:str="",department:str="",view:str="all",db:Session=Depends(get_db),user:Admin=Depends(admin_user)):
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
def template_preview(rid:int,db:Session=Depends(get_db),user:Admin=Depends(admin_user)):
    r=db.query(Registration).options(joinedload(Registration.department)).filter_by(id=rid).first()
    if not r: raise HTTPException(404,"Registration not found")
    return {"message":render(db,r)}
