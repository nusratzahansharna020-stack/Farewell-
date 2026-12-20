import os, json, smtplib, requests
from email.message import EmailMessage
from sqlalchemy.orm import Session
from .models import Registration, Setting, NotificationLog

DEFAULT_TEMPLATE = """Subject: Your University Farewell Registration Has Been Approved!\n\nDear {{student_name}},\n\nCongratulations! Your registration for {{event_name}} has been approved.\n\nName: {{student_name}}\nRegistration Number: {{registration_number}}\nStudent ID: {{student_id}}\nSession: {{session}}\nDepartment: {{department}}\nRegistration ID: {{registration_id}}\nPayment Status: Approved\nSeat Number: {{seat_number}}\n\nEvent: {{event_name}}\nDate: {{event_date}}\nTime: {{event_time}}\nVenue: {{event_venue}}\nBenefits: {{allocated_benefits}}\nWhatsApp Group: {{whatsapp_group_link}}\n\nWe look forward to celebrating with you!\n\nBest Regards,\nFarewell Organizing Committee"""

def render(db: Session, reg: Registration) -> str:
    settings = {x.key: x.value for x in db.query(Setting).all()}
    values = {
        "student_name":reg.student_name,"registration_number":reg.registration_number,"student_id":reg.student_id,
        "session":reg.session,"department":reg.department.name if reg.department else "","registration_id":reg.registration_id,
        "seat_number":reg.seat_number or "To be assigned","event_name":settings.get("event_name","University Annual Farewell Ceremony"),
        "event_date":settings.get("event_date","To be announced"),"event_time":settings.get("event_time","To be announced"),
        "event_venue":settings.get("event_venue","To be announced"),"allocated_benefits":", ".join(json.loads(reg.benefits or "[]")) or "As announced",
        "whatsapp_group_link":settings.get("whatsapp_group_link","")
    }
    template = settings.get("approval_template", DEFAULT_TEMPLATE)
    for key, val in values.items(): template = template.replace("{{"+key+"}}", str(val))
    return template

def send_email(recipient: str, text: str) -> tuple[str,str,str]:
    host=os.getenv("SMTP_HOST"); sender=os.getenv("SMTP_FROM")
    if not host or not sender: return "pending", "", "SMTP is not configured"
    msg=EmailMessage(); lines=text.splitlines(); subject=lines[0].replace("Subject:", "").strip() if lines and lines[0].lower().startswith("subject:") else "Farewell registration update"
    msg["Subject"]=subject; msg["From"]=sender; msg["To"]=recipient; msg.set_content("\n".join(lines[1:]) if lines and lines[0].lower().startswith("subject:") else text)
    try:
        port=int(os.getenv("SMTP_PORT","587")); server=smtplib.SMTP(host,port,timeout=15)
        if os.getenv("SMTP_STARTTLS","true").lower()=="true": server.starttls()
        if os.getenv("SMTP_USERNAME"): server.login(os.getenv("SMTP_USERNAME"),os.getenv("SMTP_PASSWORD",""))
        server.send_message(msg); server.quit(); return "sent","smtp-accepted",""
    except Exception as exc: return "failed","",str(exc)[:500]

def send_whatsapp(recipient: str, text: str) -> tuple[str,str,str]:
    token=os.getenv("WHATSAPP_TOKEN"); phone_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID"); template=os.getenv("WHATSAPP_TEMPLATE_NAME")
    if not token or not phone_id or not template: return "pending", "", "WhatsApp Cloud API is not configured"
    # Cloud API outbound business-initiated messages require an approved template.
    # Template body should be configured with positional placeholders matching this message.
    url=f"https://graph.facebook.com/{os.getenv('WHATSAPP_GRAPH_VERSION','v22.0')}/{phone_id}/messages"
    payload={"messaging_product":"whatsapp","to":recipient,"type":"template","template":{"name":template,"language":{"code":"en"},"components":[{"type":"body","parameters":[{"type":"text","text":text[:1024]}]}]}}
    try:
        r=requests.post(url,headers={"Authorization":f"Bearer {token}"},json=payload,timeout=20)
        if r.ok:
            body=r.json(); return "sent", (body.get("messages") or [{}])[0].get("id","accepted"), ""
        return "failed","",f"HTTP {r.status_code}: {r.text[:400]}"
    except Exception as exc: return "failed","",str(exc)[:500]

def dispatch(db: Session, reg: Registration, channel: str, kind: str="approval", retry_log: NotificationLog|None=None, idempotency_key: str|None=None):
    if kind=="approval": text=render(db,reg)
    elif kind in {"payment_correction","payment_rejected"}:
        text=f"Payment update for farewell registration {reg.registration_id}: we could not verify the submitted bKash Transaction ID. Please review your payment details and contact the Farewell Organizing Committee to correct or resubmit them. Reason: {reg.payment_rejection_reason or 'Please contact the committee.'}"
    else: text=f"Your farewell registration {reg.registration_id} was not approved. Reason: {reg.rejection_reason or 'Please contact the committee.'}"
    recipient=reg.email if channel=="email" else reg.mobile
    log=retry_log or NotificationLog(registration_id=reg.id,channel=channel,kind=kind,status="pending",idempotency_key=idempotency_key or f"{kind}:{reg.id}:{channel}",recipient=recipient,message=text)
    if retry_log is None: db.add(log)
    db.flush(); log.attempt_count += 1; log.recipient=recipient; log.message=text
    if not reg.consent:
        log.status="pending"; log.error="Student has not consented to contact; not sent"; return log
    status, ref, error = send_email(recipient,text) if channel=="email" else send_whatsapp(recipient,text)
    log.status=status; log.provider_reference=ref; log.error=error
    return log
