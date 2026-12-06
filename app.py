"""
Advanced Employee Leave Management System - Prototype backend
Software Engineering (ESC_501) - WCA Assignment
Stack: Python 3 + Flask + SQLite (stdlib sqlite3)

Modules (map to SRS functional requirements):
  FR1  User Authentication & Profile Loading
  FR2  Live Balance Accrual & Quota Management
  FR3  Leave Application Submission Interface
  FR4  Automated Compliance & Restriction Validation
  FR5  Dynamic Multi-Tier Approval Routing
  FR6  Pending Request Escalation Routine (48h)
  FR7  Shift Calendar & Notification Synchronization
  FR8  Analytics & Corporate Liability Reporting
"""
import os, sys, re, csv, io, sqlite3, secrets, threading, time, smtplib
from datetime import date, datetime, timedelta
from functools import wraps
from email.message import EmailMessage

from flask import Flask, request, jsonify, send_from_directory, send_file, Response
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("LMS_DB", os.path.join(BASE, "leave.db"))
UPLOAD_DIR = os.path.join(BASE, "uploads")
ALLOWED_EXT = {"pdf", "png", "jpg", "jpeg", "doc", "docx"}
MAX_FAILED = 3
ESCALATION_HOURS = 48
LEAVE_TYPES = ["Casual", "Sick", "Earned"]
EXEMPT_FROM_RESTRICTIONS = {"Sick"}          # policy: sick leave ignores blackout / coverage rules
SICK_CERT_DAYS = 2                            # sick leave >= 2 working days needs medical certificate

# annual entitlement per employment band  (Casual, Sick, Earned)
BAND_POLICY = {
    "B1": {"Casual": 8,  "Sick": 8,  "Earned": 15},
    "B2": {"Casual": 10, "Sick": 10, "Earned": 18},
    "B3": {"Casual": 12, "Sick": 12, "Earned": 21},
    "B4": {"Casual": 12, "Sick": 12, "Earned": 24},
}
BAND_DAILY_RATE = {"B1": 1500, "B2": 2500, "B3": 4000, "B4": 6000}   # INR per day, for liability

os.makedirs(UPLOAD_DIR, exist_ok=True)
app = Flask(__name__, static_folder=os.path.join(BASE, "static"), static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024

# ----------------------------------------------------------------- helpers
def now_s(): return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
def today(): return date.today()
def pdate(s): return datetime.strptime(s, "%Y-%m-%d").date()

def connect():
    c = sqlite3.connect(DB_PATH, timeout=5, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c

def db():
    return connect()

def q(c, sql, args=(), one=False):
    cur = c.execute(sql, args)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows

def rows(rs): return [dict(r) for r in rs]

class ApiError(Exception):
    def __init__(self, msg, code=400): self.msg, self.code = msg, code

@app.errorhandler(ApiError)
def _api_err(e): return jsonify(error=e.msg), e.code

@app.errorhandler(413)
def _too_big(e): return jsonify(error="File too large (max 5 MB)"), 413

def working_days(start, end):
    d, out = start, []
    while d <= end:
        if d.weekday() < 5: out.append(d)
        d += timedelta(days=1)
    return out

def syslog(c, level, source, msg):
    c.execute("INSERT INTO syslog(ts,level,source,message) VALUES(?,?,?,?)", (now_s(), level, source, msg))

def audit(c, leave_id, actor, action, remarks=""):
    c.execute("INSERT INTO audit(leave_id,actor,action,remarks,ts) VALUES(?,?,?,?,?)",
              (leave_id, actor, action, remarks, now_s()))

# ----------------------------------------------------------------- schema + seed
SCHEMA = """
CREATE TABLE IF NOT EXISTS departments(id INTEGER PRIMARY KEY, name TEXT UNIQUE, min_coverage INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, password_hash TEXT,
  role TEXT, dept_id INTEGER, band TEXT, join_date TEXT, manager_id INTEGER,
  active INTEGER DEFAULT 1, failed_attempts INTEGER DEFAULT 0, locked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS balances(
  user_id INTEGER, leave_type TEXT, accrued REAL DEFAULT 0, used REAL DEFAULT 0, updated_at TEXT,
  PRIMARY KEY(user_id, leave_type));
CREATE TABLE IF NOT EXISTS leaves(
  id INTEGER PRIMARY KEY, user_id INTEGER, leave_type TEXT, start_date TEXT, end_date TEXT, days REAL,
  reason TEXT, attachment TEXT, status TEXT, submitted_at TEXT, manager_id INTEGER,
  decided_by INTEGER, decided_at TEXT, remarks TEXT, escalated_at TEXT);
CREATE TABLE IF NOT EXISTS blackouts(id INTEGER PRIMARY KEY, start_date TEXT, end_date TEXT, reason TEXT, dept_id INTEGER);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, leave_id INTEGER, actor TEXT, action TEXT, remarks TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY, to_email TEXT, subject TEXT, body TEXT, status TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS calendar(id INTEGER PRIMARY KEY, leave_id INTEGER, user_id INTEGER, dept_id INTEGER,
  start_date TEXT, end_date TEXT, title TEXT);
CREATE TABLE IF NOT EXISTS syslog(id INTEGER PRIMARY KEY, ts TEXT, level TEXT, source TEXT, message TEXT);
"""

def init_db():
    c = connect()
    c.executescript(SCHEMA)
    if q(c, "SELECT COUNT(*) n FROM users", one=True)["n"] == 0:
        seed(c)
    c.commit(); c.close()

def seed(c):
    t = today()
    for n, mc in [("Engineering", 2), ("Sales", 2), ("Human Resources", 1)]:
        c.execute("INSERT INTO departments(name,min_coverage) VALUES(?,?)", (n, mc))
    def add(name, email, pw, role, dept, band, jd, mgr):
        c.execute("""INSERT INTO users(name,email,password_hash,role,dept_id,band,join_date,manager_id)
                     VALUES(?,?,?,?,?,?,?,?)""", (name, email, generate_password_hash(pw), role, dept, band, jd, mgr))
        return c.execute("SELECT last_insert_rowid()").fetchone()[0]
    hr  = add("Anita Sharma", "hr@company.com", "Admin@123", "hr", 3, "B4", "2015-04-01", None)
    me  = add("Rahul Mehta", "rahul.mehta@company.com", "Pass@123", "manager", 1, "B4", "2017-06-15", hr)
    ms  = add("Sneha Rao", "sneha.rao@company.com", "Pass@123", "manager", 2, "B3", "2018-09-10", hr)
    e1  = add("Priyanka Das", "priyanka.das@company.com", "Pass@123", "employee", 1, "B2", "2022-07-01", me)
    e2  = add("Arjun Nair", "arjun.nair@company.com", "Pass@123", "employee", 1, "B2", "2021-02-01", me)
    e3  = add("Neha Gupta", "neha.gupta@company.com", "Pass@123", "employee", 1, "B1", "2024-01-08", me)
    e4  = add("Rohit Sen", "rohit.sen@company.com", "Pass@123", "employee", 1, "B3", "2019-11-18", me)
    s1  = add("Karan Verma", "karan.verma@company.com", "Pass@123", "employee", 2, "B2", "2020-03-02", ms)
    s2  = add("Meera Iyer", "meera.iyer@company.com", "Pass@123", "employee", 2, "B1", "2023-05-22", ms)
    for u in q(c, "SELECT * FROM users"):
        compute_accrual(c, u["id"], silent=True)
    # corporate blackout window (company-wide) ~3 weeks away
    c.execute("INSERT INTO blackouts(start_date,end_date,reason,dept_id) VALUES(?,?,?,NULL)",
              ((t + timedelta(days=21)).isoformat(), (t + timedelta(days=25)).isoformat(), "Annual financial audit"))
    # a few historical approved leaves for analytics
    hist = [(e1, "Casual", -40, -39, "Family function"), (e2, "Sick", -30, -29, "Fever"),
            (e3, "Sick", -20, -20, "Migraine"), (s1, "Earned", -50, -46, "Vacation"),
            (e4, "Casual", -15, -14, "Personal work"), (s2, "Sick", -9, -8, "Viral infection")]
    for uid, lt, a, b, why in hist:
        s, e = t + timedelta(days=a), t + timedelta(days=b)
        days = len(working_days(s, e))
        if days == 0: continue
        mgr = q(c, "SELECT manager_id FROM users WHERE id=?", (uid,), one=True)["manager_id"]
        sub = (s - timedelta(days=(0 if lt == "Sick" else 5))).strftime("%Y-%m-%d 10:00:00")
        c.execute("""INSERT INTO leaves(user_id,leave_type,start_date,end_date,days,reason,status,submitted_at,manager_id,decided_by,decided_at,remarks)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (uid, lt, s.isoformat(), e.isoformat(), days, why, "Approved", sub, mgr, mgr, sub, "Pre-loaded sample history"))
        lid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        emp = q(c, "SELECT name,email FROM users WHERE id=?", (uid,), one=True)
        man = q(c, "SELECT name,email FROM users WHERE id=?", (mgr,), one=True)
        for actor, act, rem in [(emp["email"], "SUBMITTED", "%s leave, %g day(s), %s to %s" % (lt, days, s, e)),
                                ("SYSTEM", "ROUTED", "Forwarded to line manager %s" % man["name"]),
                                (man["email"], "APPROVED", "Pre-loaded sample history (approved by %s)" % man["name"]),
                                ("SYSTEM", "CALENDAR_SYNC", "Calendar blocked & team notified")]:
            c.execute("INSERT INTO audit(leave_id,actor,action,remarks,ts) VALUES(?,?,?,?,?)", (lid, actor, act, rem, sub))
        c.execute("INSERT INTO outbox(to_email,subject,body,status,ts) VALUES(?,?,?,?,?)",
                  (man["email"], "Leave request #%d awaiting your approval" % lid, "%s requested %s leave from %s to %s (%g days).\nReason: %s" % (emp["name"], lt, s, e, days, why), "Sent (simulated)", sub))
        c.execute("INSERT INTO outbox(to_email,subject,body,status,ts) VALUES(?,?,?,?,?)",
                  (emp["email"], "Leave request #%d approved" % lid, "Your %s leave from %s to %s has been approved by %s." % (lt, s, e, man["name"]), "Sent (simulated)", sub))
        c.execute("INSERT INTO calendar(leave_id,user_id,dept_id,start_date,end_date,title) VALUES(?,?,(SELECT dept_id FROM users WHERE id=?),?,?,?)",
                  (lid, uid, uid, s.isoformat(), e.isoformat(), "%s - %s Leave" % (emp["name"], lt)))
    for u in q(c, "SELECT id FROM users"): compute_accrual(c, u["id"], silent=True)

# ----------------------------------------------------------------- FR2: accrual engine
class AccrualError(Exception): pass

def compute_accrual(c, uid, silent=False):
    """Recalculate accrued & used quota from tenure, band and policy (FR2)."""
    u = q(c, "SELECT * FROM users WHERE id=?", (uid,), one=True)
    try:
        if not u: raise AccrualError("employee record not found")
        if not u["join_date"]: raise AccrualError("join date missing")
        try: jd = pdate(u["join_date"])
        except ValueError: raise AccrualError("join date corrupt: %r" % u["join_date"])
        if u["band"] not in BAND_POLICY: raise AccrualError("unknown employment band %r" % u["band"])
    except AccrualError as e:
        syslog(c, "ERROR", "AccrualEngine", "Accrual calculation failed for user %s: %s" % (uid, e))
        c.commit()
        if silent: return None
        raise ApiError("Accrual calculation failure: %s" % e, 422)
    t = today()
    year_start, year_end = date(t.year, 1, 1), date(t.year, 12, 31)
    # Monthly accrual: each calendar month (including the current one and the join month) accrues 1/12 of the
    # annual entitlement, so a new joiner has a usable balance from day one.
    start = max(jd, year_start)
    months = 0 if start > t else (t.month - start.month + 1)
    frac = min(1.0, months / 12.0)
    tenure_years = max(0, (t - jd).days // 365)
    for lt in LEAVE_TYPES:
        annual = BAND_POLICY[u["band"]][lt]
        if lt == "Earned": annual += min(5, tenure_years // 2)          # +1 earned/2 yrs, cap 5
        accrued = round(annual * frac * 2) / 2.0
        used = q(c, """SELECT COALESCE(SUM(days),0) s FROM leaves WHERE user_id=? AND leave_type=? AND status='Approved'
                       AND substr(start_date,1,4)=?""", (uid, lt, str(t.year)), one=True)["s"]
        c.execute("""INSERT INTO balances(user_id,leave_type,accrued,used,updated_at) VALUES(?,?,?,?,?)
                     ON CONFLICT(user_id,leave_type) DO UPDATE SET accrued=excluded.accrued, used=excluded.used, updated_at=excluded.updated_at""",
                  (uid, lt, accrued, used, now_s()))
    c.commit()
    return balances_for(c, uid)

def balance_info(c, uid, lt, exclude_leave=None):
    b = q(c, "SELECT * FROM balances WHERE user_id=? AND leave_type=?", (uid, lt), one=True)
    accrued, used = (b["accrued"], b["used"]) if b else (0, 0)
    pend = q(c, """SELECT COALESCE(SUM(days),0) s FROM leaves WHERE user_id=? AND leave_type=?
                   AND status IN ('Submitted','Escalated') AND id != ?""", (uid, lt, exclude_leave or -1), one=True)["s"]
    return dict(leave_type=lt, accrued=accrued, used=used, pending=pend, available=accrued - used - pend)

def balances_for(c, uid):
    return [balance_info(c, uid, lt) for lt in LEAVE_TYPES]

# ----------------------------------------------------------------- notifications (FR7)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
def send_mail(c, to, subject, body):
    status = "Sent (simulated)"
    try:
        if not EMAIL_RE.match(to or ""): raise ValueError("invalid recipient address %r" % to)
        host = os.environ.get("SMTP_HOST")
        if host:
            m = EmailMessage(); m["From"] = os.environ.get("SMTP_FROM", "lms@company.com"); m["To"] = to
            m["Subject"] = subject; m.set_content(body)
            with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", 25)), timeout=5) as s: s.send_message(m)
            status = "Sent (SMTP)"
    except Exception as e:
        status = "Failed: %s" % e
        syslog(c, "ERROR", "MailService", "Mail delivery failure to %s: %s" % (to, e))
    c.execute("INSERT INTO outbox(to_email,subject,body,status,ts) VALUES(?,?,?,?,?)", (to, subject, body, status, now_s()))

# ----------------------------------------------------------------- auth (FR1)
TOKENS = {}   # token -> (user_id, expiry)

def profile(c, uid):
    u = q(c, """SELECT u.id,u.name,u.email,u.role,u.dept_id,d.name dept_name,u.band,u.join_date,u.manager_id,u.active,
                m.name manager_name, m.email manager_email
                FROM users u LEFT JOIN departments d ON d.id=u.dept_id LEFT JOIN users m ON m.id=u.manager_id WHERE u.id=?""",
          (uid,), one=True)
    return dict(u) if u else None

def auth(*roles):
    def deco(fn):
        @wraps(fn)
        def w(*a, **k):
            tok = (request.headers.get("Authorization", "") or "").replace("Bearer ", "")
            ent = TOKENS.get(tok)
            if not ent or ent[1] < time.time(): raise ApiError("Session expired. Please log in again.", 401)
            c = db()
            try:
                me = profile(c, ent[0])
                if not me or not me["active"]: raise ApiError("Account inactive", 403)
                if roles and me["role"] not in roles: raise ApiError("You are not permitted to perform this action", 403)
                return fn(c, me, *a, **k)
            finally:
                c.close()
        return w
    return deco

@app.post("/api/login")
def login():
    d = request.get_json(force=True, silent=True) or {}
    email, pw = (d.get("email") or "").strip().lower(), d.get("password") or ""
    c = db()
    try:
        u = q(c, "SELECT * FROM users WHERE lower(email)=?", (email,), one=True)
        if u and u["locked"]:
            raise ApiError("Account locked after %d failed attempts. Contact the HR Administrator." % MAX_FAILED, 423)
        if not u or not u["active"] or not check_password_hash(u["password_hash"], pw):
            if u:
                n = u["failed_attempts"] + 1
                c.execute("UPDATE users SET failed_attempts=?, locked=? WHERE id=?", (n, 1 if n >= MAX_FAILED else 0, u["id"]))
                c.commit()
                if n >= MAX_FAILED:
                    syslog(c, "WARN", "Auth", "Account locked: %s" % email); c.commit()
                    raise ApiError("Account locked after %d failed attempts. Contact the HR Administrator." % MAX_FAILED, 423)
            raise ApiError("Incorrect username or password", 401)
        c.execute("UPDATE users SET failed_attempts=0 WHERE id=?", (u["id"],)); c.commit()
        tok = secrets.token_hex(24)
        TOKENS[tok] = (u["id"], time.time() + 8 * 3600)
        compute_accrual(c, u["id"], silent=True)
        return jsonify(token=tok, user=profile(c, u["id"]), balances=balances_for(c, u["id"]))
    finally:
        c.close()

@app.get("/api/me")
@auth()
def me(c, me):
    return jsonify(user=me, balances=balances_for(c, me["id"]))

@app.post("/api/logout")
def logout():
    TOKENS.pop((request.headers.get("Authorization", "") or "").replace("Bearer ", ""), None)
    return jsonify(ok=True)

# ----------------------------------------------------------------- FR2 endpoints
@app.post("/api/balances/recompute")
@auth()
def recompute(c, me):
    d = request.get_json(silent=True) or {}
    uid = d.get("user_id") or me["id"]
    if uid != me["id"] and me["role"] != "hr": raise ApiError("Not permitted", 403)
    return jsonify(balances=compute_accrual(c, uid), policy=BAND_POLICY)

@app.get("/api/policy")
@auth()
def policy(c, me):
    return jsonify(bands=BAND_POLICY, rates=BAND_DAILY_RATE, escalation_hours=ESCALATION_HOURS,
                   sick_cert_days=SICK_CERT_DAYS, exempt=sorted(EXEMPT_FROM_RESTRICTIONS))

# ----------------------------------------------------------------- FR4: compliance validation
def check_compliance(c, me_row, lt, start, end, exclude_leave=None):
    """Return (days, error_message_or_None)."""
    days = working_days(start, end)
    n = float(len(days))
    if n == 0: return n, "Selected range contains no working days"
    if lt in EXEMPT_FROM_RESTRICTIONS:
        bal = balance_info(c, me_row["id"], lt, exclude_leave)
        if n > bal["available"]: return n, "Insufficient remaining balance (%s available: %g, requested: %g)" % (lt, bal["available"], n)
        return n, None
    # overlap with the user's own live requests
    ov = q(c, """SELECT id FROM leaves WHERE user_id=? AND status IN ('Submitted','Escalated','Approved')
                 AND start_date<=? AND end_date>=? AND id != ?""", (me_row["id"], end.isoformat(), start.isoformat(), exclude_leave or -1), one=True)
    if ov: return n, "Request overlaps with your existing leave request #%d" % ov["id"]
    # 1. balance
    bal = balance_info(c, me_row["id"], lt, exclude_leave)
    if n > bal["available"]:
        return n, "Insufficient remaining balance (%s available: %g, requested: %g)" % (lt, bal["available"], n)
    # 2. blackout windows
    for b in q(c, "SELECT * FROM blackouts WHERE start_date<=? AND end_date>=? AND (dept_id IS NULL OR dept_id=?)",
               (end.isoformat(), start.isoformat(), me_row["dept_id"])):
        return n, "Request conflicts with a corporate blackout window (%s: %s to %s)" % (b["reason"], b["start_date"], b["end_date"])
    # 3. team operational coverage
    dep = q(c, "SELECT * FROM departments WHERE id=?", (me_row["dept_id"],), one=True)
    total = q(c, "SELECT COUNT(*) n FROM users WHERE dept_id=? AND active=1", (me_row["dept_id"],), one=True)["n"]
    for d in days:
        absent = q(c, """SELECT COUNT(DISTINCT l.user_id) n FROM leaves l JOIN users u ON u.id=l.user_id
                         WHERE u.dept_id=? AND l.status='Approved' AND l.user_id!=? AND l.start_date<=? AND l.end_date>=?""",
                   (me_row["dept_id"], me_row["id"], d.isoformat(), d.isoformat()), one=True)["n"]
        present = total - absent - 1
        if present < dep["min_coverage"]:
            return n, "Team coverage minimum (%d) would be breached on %s (only %d would remain in %s)" % (
                dep["min_coverage"], d.isoformat(), max(present, 0), dep["name"])
    return n, None

def parse_range(d):
    try:
        s, e = pdate(d.get("start_date") or ""), pdate(d.get("end_date") or "")
    except ValueError:
        raise ApiError("Start Date and End Date are required (YYYY-MM-DD)")
    if e < s: raise ApiError("End Date cannot be before Start Date")
    if s < today() - timedelta(days=7): raise ApiError("Leave cannot be back-dated more than 7 days")
    return s, e

@app.post("/api/leaves/validate")
@auth()
def validate_only(c, me):
    d = request.get_json(silent=True) or {}
    lt = d.get("leave_type")
    if lt not in LEAVE_TYPES: raise ApiError("Select a valid leave type")
    s, e = parse_range(d)
    n, err = check_compliance(c, me, lt, s, e)
    return jsonify(ok=err is None, days=n, error=err, message="Compliance checks passed" if not err else err)

# ----------------------------------------------------------------- FR3: submission
@app.post("/api/leaves")
@auth()
def submit_leave(c, me):
    f = request.form
    lt, reason = f.get("leave_type"), (f.get("reason") or "").strip()
    if lt not in LEAVE_TYPES: raise ApiError("Select a valid leave type")
    s, e = parse_range(f)
    if not reason: raise ApiError("Mandatory attachment/reason missing: please enter a justification")
    n = len(working_days(s, e))
    file = request.files.get("attachment")
    saved = None
    if file and file.filename:
        ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
        if ext not in ALLOWED_EXT:
            raise ApiError("Unsupported file format '.%s'. Allowed: %s" % (ext, ", ".join(sorted(ALLOWED_EXT))))
    elif lt == "Sick" and n >= SICK_CERT_DAYS:
        raise ApiError("Mandatory attachment/reason missing: Sick leave of %d+ days needs a medical certificate" % SICK_CERT_DAYS)
    # FR4 gate -------------------------------------------------------------
    n, err = check_compliance(c, me, lt, s, e)
    if err:
        audit(c, None, me["email"], "COMPLIANCE_REJECT", err); c.commit()
        raise ApiError(err, 422)
    if file and file.filename:
        saved = "%s_%s" % (secrets.token_hex(4), secure_filename(file.filename))
        file.save(os.path.join(UPLOAD_DIR, saved))
    cur = c.execute("""INSERT INTO leaves(user_id,leave_type,start_date,end_date,days,reason,attachment,status,submitted_at,manager_id)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (me["id"], lt, s.isoformat(), e.isoformat(), n, reason, saved, "Submitted", now_s(), me["manager_id"]))
    lid = cur.lastrowid
    audit(c, lid, me["email"], "SUBMITTED", "%s leave, %g day(s), %s to %s" % (lt, n, s, e))
    # FR5 routing ----------------------------------------------------------
    mgr = q(c, "SELECT * FROM users WHERE id=?", (me["manager_id"],), one=True) if me["manager_id"] else None
    if not mgr or not mgr["active"]:
        msg = "Routing failure: designated manager for %s (leave #%d) cannot be located or is inactive" % (me["email"], lid)
        syslog(c, "ERROR", "ApprovalRouter", msg)
        c.execute("UPDATE leaves SET status='Escalated', escalated_at=? WHERE id=?", (now_s(), lid))
        audit(c, lid, "SYSTEM", "ROUTING_FAILURE", "Auto-escalated to HR queue")
        notify_hr(c, "Routing failure for leave #%d" % lid, msg)
    else:
        send_mail(c, mgr["email"], "Leave request #%d awaiting your approval" % lid,
                  "%s requested %s leave from %s to %s (%g days).\nReason: %s" % (me["name"], lt, s, e, n, reason))
        audit(c, lid, "SYSTEM", "ROUTED", "Forwarded to line manager %s" % mgr["name"])
    waiting = ("your line manager %s" % mgr["name"]) if (mgr and mgr["active"]) else "HR (no line manager is assigned to you)"
    send_mail(c, me["email"], "Leave request #%d submitted" % lid,
              "Your %s leave from %s to %s (%g day(s)) was submitted and is awaiting approval from %s." % (lt, s, e, n, waiting))
    c.commit()
    return jsonify(id=lid, status=q(c, "SELECT status FROM leaves WHERE id=?", (lid,), one=True)["status"], days=n,
                   message="Leave request #%d submitted" % lid), 201

def notify_hr(c, subject, body):
    for h in q(c, "SELECT email FROM users WHERE role='hr' AND active=1"): send_mail(c, h["email"], subject, body)

LEAVE_SELECT = """SELECT l.*, u.name emp_name, u.email emp_email, d.name dept_name, m.name manager_name
                  FROM leaves l JOIN users u ON u.id=l.user_id LEFT JOIN departments d ON d.id=u.dept_id
                  LEFT JOIN users m ON m.id=l.manager_id """

@app.get("/api/leaves/mine")
@auth()
def my_leaves(c, me):
    rs = q(c, LEAVE_SELECT + "WHERE l.user_id=? ORDER BY l.id DESC", (me["id"],))
    out = []
    for r in rs:
        x = dict(r); x["audit"] = rows(q(c, "SELECT actor,action,remarks,ts FROM audit WHERE leave_id=? ORDER BY id", (r["id"],)))
        out.append(x)
    return jsonify(leaves=out)

@app.post("/api/leaves/<int:lid>/cancel")
@auth()
def cancel(c, me, lid):
    l = q(c, "SELECT * FROM leaves WHERE id=?", (lid,), one=True)
    if not l or l["user_id"] != me["id"]: raise ApiError("Request not found", 404)
    if l["status"] not in ("Submitted", "Escalated"): raise ApiError("Only pending requests can be cancelled")
    c.execute("UPDATE leaves SET status='Cancelled' WHERE id=?", (lid,))
    audit(c, lid, me["email"], "CANCELLED"); c.commit()
    return jsonify(ok=True)

@app.get("/api/leaves/<int:lid>/attachment")
def attachment(lid):
    tok = request.args.get("token") or (request.headers.get("Authorization", "") or "").replace("Bearer ", "")
    ent = TOKENS.get(tok)
    if not ent: return "Unauthorized", 401
    c = db()
    try:
        me = profile(c, ent[0]); l = q(c, "SELECT * FROM leaves WHERE id=?", (lid,), one=True)
        if not l or not l["attachment"]: return "Not found", 404
        if not (me["role"] == "hr" or l["user_id"] == me["id"] or l["manager_id"] == me["id"]): return "Forbidden", 403
        return send_file(os.path.join(UPLOAD_DIR, l["attachment"]))
    finally:
        c.close()

# ----------------------------------------------------------------- FR5: approval workflow
@app.get("/api/approvals")
@auth("manager", "hr")
def approvals(c, me):
    if me["role"] == "hr":
        rs = q(c, LEAVE_SELECT + "WHERE l.status IN ('Escalated','Submitted') ORDER BY (l.status='Escalated') DESC, l.id")
    else:
        rs = q(c, LEAVE_SELECT + "WHERE l.manager_id=? AND l.status='Submitted' ORDER BY l.id", (me["id"],))
    out = []
    for r in rs:
        x = dict(r); x["balance"] = balance_info(c, r["user_id"], r["leave_type"], r["id"])
        x["hours_waiting"] = round((datetime.now() - datetime.strptime(r["submitted_at"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600, 1)
        out.append(x)
    return jsonify(requests=out)

@app.post("/api/leaves/<int:lid>/decision")
@auth("manager", "hr")
def decide(c, me, lid):
    d = request.get_json(silent=True) or {}
    action, remarks = d.get("action"), (d.get("remarks") or "").strip()
    if action not in ("Approve", "Reject"): raise ApiError("Action must be Approve or Reject")
    l = q(c, "SELECT * FROM leaves WHERE id=?", (lid,), one=True)
    if not l: raise ApiError("Request not found", 404)
    if l["user_id"] == me["id"]: raise ApiError("You cannot decide on your own request", 403)
    if me["role"] == "manager" and not (l["manager_id"] == me["id"] and l["status"] == "Submitted"):
        raise ApiError("This request is not in your approval queue", 403)
    if me["role"] == "hr" and l["status"] not in ("Escalated", "Submitted"): raise ApiError("This request is already decided", 403)
    if action == "Reject" and not remarks: raise ApiError("Please enter remarks when rejecting a request")
    emp = q(c, "SELECT * FROM users WHERE id=?", (l["user_id"],), one=True)
    if action == "Approve":
        bal = balance_info(c, l["user_id"], l["leave_type"], lid)
        if l["days"] > bal["available"]: raise ApiError("Cannot approve: employee no longer has sufficient balance", 422)
    status = "Approved" if action == "Approve" else "Rejected"
    c.execute("UPDATE leaves SET status=?, decided_by=?, decided_at=?, remarks=? WHERE id=?", (status, me["id"], now_s(), remarks, lid))
    audit(c, lid, me["email"], status.upper(), remarks); c.commit()
    if status == "Approved":
        compute_accrual(c, l["user_id"])
        sync_calendar(c, l, emp)
    else:
        send_mail(c, emp["email"], "Leave request #%d rejected" % lid, "Your %s leave (%s to %s) was rejected by %s.\nRemarks: %s" % (
            l["leave_type"], l["start_date"], l["end_date"], me["name"], remarks))
    c.commit()
    return jsonify(ok=True, status=status)

# ----------------------------------------------------------------- FR7: calendar + email broadcast
def sync_calendar(c, l, emp):
    title = "%s - %s Leave" % (emp["name"], l["leave_type"])
    c.execute("INSERT INTO calendar(leave_id,user_id,dept_id,start_date,end_date,title) VALUES(?,?,?,?,?,?)",
              (l["id"], emp["id"], emp["dept_id"], l["start_date"], l["end_date"], title))
    send_mail(c, emp["email"], "Leave request #%d approved" % l["id"],
              "Your %s leave from %s to %s has been approved." % (l["leave_type"], l["start_date"], l["end_date"]))
    for m in q(c, "SELECT email FROM users WHERE dept_id=? AND active=1 AND id!=?", (emp["dept_id"], emp["id"])):
        send_mail(c, m["email"], "Team absence: %s" % emp["name"],
                  "%s will be on %s leave from %s to %s." % (emp["name"], l["leave_type"], l["start_date"], l["end_date"]))
    audit(c, l["id"], "SYSTEM", "CALENDAR_SYNC", "Calendar blocked & team notified")

@app.get("/api/calendar")
@auth()
def calendar(c, me):
    month = request.args.get("month") or today().strftime("%Y-%m")
    try: first = datetime.strptime(month + "-01", "%Y-%m-%d").date()
    except ValueError: raise ApiError("Invalid month")
    last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    dept = request.args.get("dept") or ("" if me["role"] == "hr" else me["dept_id"])
    sql = """SELECT cal.*, d.name dept_name FROM calendar cal JOIN departments d ON d.id=cal.dept_id
             WHERE cal.start_date<=? AND cal.end_date>=?"""
    args = [last.isoformat(), first.isoformat()]
    if dept: sql += " AND cal.dept_id=?"; args.append(dept)
    bl = q(c, "SELECT * FROM blackouts WHERE start_date<=? AND end_date>=?", (last.isoformat(), first.isoformat()))
    return jsonify(month=month, entries=rows(q(c, sql, args)), blackouts=rows(bl))

@app.get("/api/notifications")
@auth()
def notifications(c, me):
    if me["role"] == "hr":
        rs = q(c, "SELECT * FROM outbox ORDER BY id DESC LIMIT 100")
    else:
        rs = q(c, "SELECT * FROM outbox WHERE lower(to_email)=lower(?) ORDER BY id DESC LIMIT 50", (me["email"],))
    return jsonify(mails=rows(rs))

# ----------------------------------------------------------------- FR6: escalation engine
ESC_LOCK = threading.Lock()
def run_escalation(c=None):
    own = c is None
    c = c or connect()
    res = dict(escalated=[], error=None)
    try:
        with ESC_LOCK:
            cutoff = (datetime.now() - timedelta(hours=ESCALATION_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
            for l in q(c, "SELECT l.*, u.name FROM leaves l JOIN users u ON u.id=l.user_id WHERE l.status='Submitted' AND l.submitted_at<=?", (cutoff,)):
                c.execute("UPDATE leaves SET status='Escalated', escalated_at=? WHERE id=? AND status='Submitted'", (now_s(), l["id"]))
                audit(c, l["id"], "SYSTEM", "ESCALATED", "No manager action within %dh" % ESCALATION_HOURS)
                notify_hr(c, "Escalated leave request #%d" % l["id"],
                          "%s's %s leave (%s to %s) was not actioned by the line manager within %d hours." % (
                              l["name"], l["leave_type"], l["start_date"], l["end_date"], ESCALATION_HOURS))
                eu = q(c, "SELECT email FROM users WHERE id=?", (l["user_id"],), one=True)
                if eu: send_mail(c, eu["email"], "Leave request #%d escalated to HR" % l["id"],
                                 "Your leave request was not actioned by your manager within %d hours and has been escalated to HR." % ESCALATION_HOURS)
                res["escalated"].append(l["id"])
            syslog(c, "INFO", "EscalationEngine", "Run complete: %d request(s) escalated" % len(res["escalated"]))
            c.commit()
    except sqlite3.OperationalError as e:
        res["error"] = "Escalation routine skipped: database locking conflict (%s)" % e
        try: c.rollback()
        except Exception: pass
    finally:
        if own: c.close()
    return res

def _daily_loop():
    time.sleep(5)
    while True:
        try: run_escalation()
        except Exception: pass
        time.sleep(3600)          # prototype: check hourly (spec: daily engine)

@app.post("/api/escalation/run")
@auth("hr")
def esc_run(c, me):
    r = run_escalation(c)
    if r["error"]: raise ApiError(r["error"], 503)
    return jsonify(r)

@app.post("/api/leaves/<int:lid>/age")
@auth("hr")
def age_request(c, me, lid):
    """DEMO helper: back-date submission time by 49h so escalation can be demonstrated."""
    l = q(c, "SELECT * FROM leaves WHERE id=? AND status='Submitted'", (lid,), one=True)
    if not l: raise ApiError("Only requests in 'Submitted' status can be aged", 404)
    old = (datetime.strptime(l["submitted_at"], "%Y-%m-%d %H:%M:%S") - timedelta(hours=49)).strftime("%Y-%m-%d %H:%M:%S")
    c.execute("UPDATE leaves SET submitted_at=? WHERE id=?", (old, lid))
    audit(c, lid, me["email"], "DEMO_AGED", "Submission time moved back by 49h"); c.commit()
    return jsonify(ok=True)

@app.get("/api/escalation/status")
@auth("hr")
def esc_status(c, me):
    rs = q(c, LEAVE_SELECT + "WHERE l.status IN ('Submitted','Escalated') ORDER BY l.id")
    out = []
    for r in rs:
        x = dict(r)
        x["hours_waiting"] = round((datetime.now() - datetime.strptime(r["submitted_at"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600, 1)
        out.append(x)
    return jsonify(requests=out, threshold=ESCALATION_HOURS)

# ----------------------------------------------------------------- HR administration
@app.get("/api/employees")
@auth("hr", "manager")
def employees(c, me):
    sql = """SELECT u.id,u.name,u.email,u.role,u.dept_id,d.name dept_name,u.band,u.join_date,u.manager_id,m.name manager_name,u.active,u.locked
             FROM users u LEFT JOIN departments d ON d.id=u.dept_id LEFT JOIN users m ON m.id=u.manager_id """
    rs = q(c, sql + ("ORDER BY u.id" if me["role"] == "hr" else "WHERE u.manager_id=? ORDER BY u.id"), () if me["role"] == "hr" else (me["id"],))
    out = []
    for r in rs:
        x = dict(r); x["balances"] = balances_for(c, r["id"]); out.append(x)
    return jsonify(employees=out, departments=rows(q(c, "SELECT * FROM departments")),
                   managers=rows(q(c, "SELECT id,name FROM users WHERE role IN ('manager','hr') AND active=1")))

@app.put("/api/employees/<int:uid>")
@auth("hr")
def update_employee(c, me, uid):
    d = request.get_json(silent=True) or {}
    u = q(c, "SELECT * FROM users WHERE id=?", (uid,), one=True)
    if not u: raise ApiError("Employee not found", 404)
    new = dict(band=d.get("band", u["band"]), join_date=d.get("join_date", u["join_date"]),
               dept_id=d.get("dept_id", u["dept_id"]), manager_id=d.get("manager_id", u["manager_id"]),
               active=int(d.get("active", u["active"])), role=d.get("role", u["role"]))
    if new["manager_id"] in ("", 0): new["manager_id"] = None
    if d.get("unlock"):
        c.execute("UPDATE users SET locked=0, failed_attempts=0 WHERE id=?", (uid,))
    c.execute("UPDATE users SET band=?,join_date=?,dept_id=?,manager_id=?,active=?,role=? WHERE id=?",
              (new["band"], new["join_date"], new["dept_id"], new["manager_id"], new["active"], new["role"], uid))
    c.commit()
    # employment metadata change triggers live accrual recalculation (FR2)
    bal = compute_accrual(c, uid)
    return jsonify(ok=True, balances=bal)

@app.post("/api/employees")
@auth("hr")
def add_employee(c, me):
    d = request.get_json(silent=True) or {}
    for k in ("name", "email", "password", "dept_id", "band", "join_date"):
        if not d.get(k): raise ApiError("Field '%s' is required" % k)
    if not EMAIL_RE.match(d["email"]): raise ApiError("Invalid email address")
    if q(c, "SELECT 1 FROM users WHERE lower(email)=lower(?)", (d["email"],), one=True): raise ApiError("Email already exists")
    cur = c.execute("""INSERT INTO users(name,email,password_hash,role,dept_id,band,join_date,manager_id) VALUES(?,?,?,?,?,?,?,?)""",
                    (d["name"], d["email"], generate_password_hash(d["password"]), d.get("role", "employee"),
                     d["dept_id"], d["band"], d["join_date"], d.get("manager_id") or None))
    c.commit()
    compute_accrual(c, cur.lastrowid, silent=True)
    return jsonify(id=cur.lastrowid), 201

@app.get("/api/blackouts")
@auth()
def blackouts(c, me):
    return jsonify(blackouts=rows(q(c, "SELECT b.*, d.name dept_name FROM blackouts b LEFT JOIN departments d ON d.id=b.dept_id ORDER BY start_date")),
                   departments=rows(q(c, "SELECT * FROM departments")))

@app.post("/api/blackouts")
@auth("hr")
def add_blackout(c, me):
    d = request.get_json(silent=True) or {}
    try: s, e = pdate(d.get("start_date", "")), pdate(d.get("end_date", ""))
    except ValueError: raise ApiError("Valid start and end dates required")
    if e < s: raise ApiError("End date before start date")
    c.execute("INSERT INTO blackouts(start_date,end_date,reason,dept_id) VALUES(?,?,?,?)",
              (s.isoformat(), e.isoformat(), d.get("reason") or "Blackout", d.get("dept_id") or None)); c.commit()
    return jsonify(ok=True), 201

@app.delete("/api/blackouts/<int:bid>")
@auth("hr")
def del_blackout(c, me, bid):
    c.execute("DELETE FROM blackouts WHERE id=?", (bid,)); c.commit(); return jsonify(ok=True)

@app.put("/api/departments/<int:did>")
@auth("hr")
def upd_dept(c, me, did):
    d = request.get_json(silent=True) or {}
    try: mc = int(d.get("min_coverage"))
    except (TypeError, ValueError): raise ApiError("min_coverage must be a number")
    c.execute("UPDATE departments SET min_coverage=? WHERE id=?", (max(0, mc), did)); c.commit(); return jsonify(ok=True)

# ----------------------------------------------------------------- FR8: analytics
def build_report(c, frm, to, dept):
    wd_total = len(working_days(frm, to))
    depts = q(c, "SELECT * FROM departments" + (" WHERE id=?" if dept else ""), (dept,) if dept else ())
    leaves = q(c, LEAVE_SELECT + """WHERE l.status IN ('Approved','Rejected','Escalated','Submitted') AND l.start_date<=? AND l.end_date>=?"""
               + (" AND u.dept_id=?" if dept else ""), (to.isoformat(), frm.isoformat()) + ((dept,) if dept else ()))
    if not leaves: return None
    by_dept, status_ct, type_ct = [], {}, {}
    for r in leaves:
        status_ct[r["status"]] = status_ct.get(r["status"], 0) + 1
    for d in depts:
        head = q(c, "SELECT COUNT(*) n FROM users WHERE dept_id=? AND active=1", (d["id"],), one=True)["n"]
        days = 0.0; unplanned = 0; planned = 0
        for r in leaves:
            if r["dept_name"] != d["name"] or r["status"] != "Approved": continue
            s, e = max(pdate(r["start_date"]), frm), min(pdate(r["end_date"]), to)
            days += len(working_days(s, e))
            type_ct[r["leave_type"]] = type_ct.get(r["leave_type"], 0) + len(working_days(s, e))
            if r["leave_type"] == "Sick" or r["submitted_at"][:10] >= r["start_date"]: unplanned += 1
            else: planned += 1
        rate = round(days / (head * wd_total) * 100, 2) if head and wd_total else 0
        liab, uleave = 0.0, 0.0
        for u in q(c, "SELECT id,band FROM users WHERE dept_id=? AND active=1", (d["id"],)):
            av = max(0.0, balance_info(c, u["id"], "Earned")["available"]); uleave += av
            liab += av * BAND_DAILY_RATE.get(u["band"], 0)
        by_dept.append(dict(dept=d["name"], headcount=head, leave_days=days, absenteeism_rate=rate,
                            unplanned=unplanned, planned=planned, unused_earned_days=round(uleave, 1), liability=round(liab)))
    esc = sum(1 for r in leaves if r["escalated_at"])
    creject = q(c, "SELECT COUNT(*) n FROM audit WHERE action='COMPLIANCE_REJECT' AND substr(ts,1,10)>=? AND substr(ts,1,10)<=?",
                (frm.isoformat(), to.isoformat()), one=True)["n"]
    return dict(range=dict(from_=frm.isoformat(), to=to.isoformat(), working_days=wd_total), by_dept=by_dept,
                status_counts=status_ct, type_days=type_ct,
                compliance=dict(total_requests=len(leaves), escalated=esc,
                                escalation_rate=round(esc / len(leaves) * 100, 1), compliance_rejections=creject),
                totals=dict(liability=sum(x["liability"] for x in by_dept), leave_days=sum(x["leave_days"] for x in by_dept),
                            unplanned=sum(x["unplanned"] for x in by_dept)))

def report_args():
    try:
        to = pdate(request.args.get("to") or today().isoformat())
        frm = pdate(request.args.get("from") or (to - timedelta(days=90)).isoformat())
    except ValueError: raise ApiError("Invalid date range")
    if frm > to: raise ApiError("'From' date is after 'To' date")
    return frm, to, request.args.get("dept") or None

@app.get("/api/analytics")
@auth("hr")
def analytics(c, me):
    frm, to, dept = report_args()
    r = build_report(c, frm, to, dept)
    if r is None: raise ApiError("No data records available matching the selected scope criteria", 404)
    return jsonify(r)

@app.get("/api/analytics/csv")
def analytics_csv():
    tok = request.args.get("token"); ent = TOKENS.get(tok)
    if not ent: return "Unauthorized", 401
    c = db()
    try:
        if profile(c, ent[0])["role"] != "hr": return "Forbidden", 403
        frm, to, dept = report_args()
        r = build_report(c, frm, to, dept)
        if r is None: return "No data records available matching the selected scope criteria", 404
        out = io.StringIO(); w = csv.writer(out)
        w.writerow(["Compliance & Liability Report", frm, to]); w.writerow([])
        w.writerow(["Department", "Headcount", "Leave days", "Absenteeism %", "Unplanned absences", "Planned absences", "Unused earned days", "Liability (INR)"])
        for d in r["by_dept"]:
            w.writerow([d["dept"], d["headcount"], d["leave_days"], d["absenteeism_rate"], d["unplanned"], d["planned"], d["unused_earned_days"], d["liability"]])
        w.writerow([]); w.writerow(["Total requests", r["compliance"]["total_requests"]]); w.writerow(["Escalated", r["compliance"]["escalated"]])
        w.writerow(["Escalation rate %", r["compliance"]["escalation_rate"]]); w.writerow(["Compliance rejections", r["compliance"]["compliance_rejections"]])
        return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=compliance_report.csv"})
    finally:
        c.close()

# ----------------------------------------------------------------- static
@app.get("/")
def index(): return send_from_directory(app.static_folder, "index.html")

init_db()
if __name__ == "__main__":
    threading.Thread(target=_daily_loop, daemon=True).start()
    print("\n  Leave Management System running at http://127.0.0.1:5000\n")
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
@app.route('/')
def home():
    return render_template('index.html')  # Or redirect(url_for('login'))
