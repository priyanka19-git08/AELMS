import os, sys, io
from datetime import date, timedelta
SP = os.path.dirname(os.path.abspath(__file__))
os.environ["LMS_SEED"] = "1"
os.environ["LMS_DB"] = os.path.join(SP, "test.db")
if os.path.exists(os.environ["LMS_DB"]): os.remove(os.environ["LMS_DB"])
sys.path.insert(0, SP)
import app as A
cl = A.app.test_client()
ok = fail = 0
def check(name, cond, info=""):
    global ok, fail
    if cond: ok += 1; print("PASS", name)
    else: fail += 1; print("FAIL", name, info)

def login(e, p):
    r = cl.post("/api/login", json={"email": e, "password": p}); return r
def H(t): return {"Authorization": "Bearer " + t}
t = date.today()
def nextwd(d):
    while d.weekday() >= 5: d += timedelta(days=1)
    return d

# FR1
r = login("priyanka.das@company.com", "bad"); check("bad login msg", r.status_code == 401 and "Incorrect" in r.json["error"])
for _ in range(3): r = login("neha.gupta@company.com", "bad")
check("lockout after 3", r.status_code == 423, r.json)
check("locked even w/ correct pw", login("neha.gupta@company.com", "Pass@123").status_code == 423)
emp = login("priyanka.das@company.com", "Pass@123").json["token"]
arj = login("arjun.nair@company.com", "Pass@123").json["token"]
mgr = login("rahul.mehta@company.com", "Pass@123").json["token"]
hr = login("hr@company.com", "Admin@123").json["token"]
me = cl.get("/api/me", headers=H(emp)).json
check("profile has manager", me["user"]["manager_name"] == "Rahul Mehta" and len(me["balances"]) == 3, me)
check("hr unlocks", cl.put("/api/employees/6", headers=H(hr), json={"unlock": True}).status_code == 200)
check("unlocked login", login("neha.gupta@company.com", "Pass@123").status_code == 200)

# FR2
bal0 = {b["leave_type"]: b for b in me["balances"]}
r = cl.put("/api/employees/4", headers=H(hr), json={"band": "B4"}); check("band shift recalcs", r.status_code == 200 and r.json["balances"][0]["accrued"] > bal0["Casual"]["accrued"], r.json)
cl.put("/api/employees/4", headers=H(hr), json={"band": "B2"})
r = cl.put("/api/employees/4", headers=H(hr), json={"join_date": "garbage"}); check("corrupt data error", r.status_code == 422 and "Accrual" in r.json["error"], r.json)
cl.put("/api/employees/4", headers=H(hr), json={"join_date": "2022-07-01"})

# FR3 validation
def post(tok, **kw):
    d = dict(leave_type="Casual", start_date=(t+timedelta(days=3)).isoformat(), end_date=(t+timedelta(days=3)).isoformat(), reason="x"); d.update(kw)
    return cl.post("/api/leaves", headers=H(tok), data=d, content_type="multipart/form-data")
check("missing reason", "reason missing" in post(emp, reason="").json["error"])
d0 = nextwd(t + timedelta(days=2))
r = cl.post("/api/leaves", headers=H(emp), content_type="multipart/form-data", data=dict(
    leave_type="Casual", start_date=d0.isoformat(), end_date=d0.isoformat(), reason="r", attachment=(io.BytesIO(b"x"), "evil.exe")))
check("bad file type", "Unsupported" in r.json["error"], r.json)
s = nextwd(t + timedelta(days=2)); e = s
while len([1 for i in range((e - s).days + 1) if (s + timedelta(days=i)).weekday() < 5]) < 3: e += timedelta(days=1)
check("sick 3d needs cert", "medical certificate" in post(emp, leave_type="Sick", start_date=s.isoformat(), end_date=e.isoformat()).json["error"])

# FR4
bs = t + timedelta(days=21)
r = post(emp, start_date=nextwd(bs).isoformat(), end_date=nextwd(bs).isoformat()); check("blackout", "blackout" in r.json["error"], r.json)
r = post(emp, leave_type="Earned", start_date=s.isoformat(), end_date=(s + timedelta(days=120)).isoformat()); check("insufficient balance", "Insufficient" in r.json["error"], r.json)
v = cl.post("/api/leaves/validate", headers=H(emp), json=dict(leave_type="Casual", start_date=s.isoformat(), end_date=s.isoformat())); check("validate endpoint ok", v.json["ok"], v.json)

# FR3 + FR5 happy path
r = post(emp, start_date=s.isoformat(), end_date=s.isoformat()); check("submit ok", r.status_code == 201 and r.json["status"] == "Submitted", r.json)
lid = r.json["id"]
check("overlap blocked", "overlaps" in post(emp, start_date=s.isoformat(), end_date=s.isoformat()).json["error"])
q1 = cl.get("/api/approvals", headers=H(mgr)).json["requests"]; check("in mgr queue", any(x["id"] == lid for x in q1))
check("other manager blocked", cl.post(f"/api/leaves/{lid}/decision", headers=H(login("sneha.rao@company.com", "Pass@123").json["token"]), json={"action": "Approve"}).status_code == 403)
check("reject needs remarks", cl.post(f"/api/leaves/{lid}/decision", headers=H(mgr), json={"action": "Reject"}).status_code == 400)
r = cl.post(f"/api/leaves/{lid}/decision", headers=H(mgr), json={"action": "Approve", "remarks": "enjoy"}); check("approve", r.json.get("status") == "Approved", r.json)
cal = cl.get("/api/calendar?month=" + s.strftime("%Y-%m"), headers=H(emp)).json; check("calendar entry", any(x["leave_id"] == lid for x in cal["entries"]))
mails = cl.get("/api/notifications", headers=H(arj)).json["mails"]; check("teammate emailed", any("Team absence" in m["subject"] for m in mails))

# coverage: Eng has 5 people (Rahul, Priyanka, Arjun, Neha, Rohit), min 2. approve 2 absences then 3rd breaches -> need on same day
day = nextwd(t + timedelta(days=10))
for tok, who in [(emp, "p"), (arj, "a")]:
    rr = post(tok, start_date=day.isoformat(), end_date=day.isoformat()); lid2 = rr.json["id"]
    cl.post(f"/api/leaves/{lid2}/decision", headers=H(mgr), json={"action": "Approve"})
neha = login("neha.gupta@company.com", "Pass@123").json["token"]
rohit = login("rohit.sen@company.com", "Pass@123").json["token"]
rr = post(neha, start_date=day.isoformat(), end_date=day.isoformat()); lid3 = rr.json["id"]; cl.post(f"/api/leaves/{lid3}/decision", headers=H(mgr), json={"action": "Approve"})
rr = post(rohit, start_date=day.isoformat(), end_date=day.isoformat()); check("coverage breach", rr.status_code == 422 and "coverage" in rr.json["error"].lower(), rr.json)

# FR6
rr = post(rohit, start_date=nextwd(t + timedelta(days=5)).isoformat(), end_date=nextwd(t + timedelta(days=5)).isoformat()); lid4 = rr.json["id"]
check("age", cl.post(f"/api/leaves/{lid4}/age", headers=H(hr)).status_code == 200)
r = cl.post("/api/escalation/run", headers=H(hr)); check("escalated", lid4 in r.json["escalated"], r.json)
check("hr queue", any(x["id"] == lid4 for x in cl.get("/api/approvals", headers=H(hr)).json["requests"]))
check("manager can't act on escalated", cl.post(f"/api/leaves/{lid4}/decision", headers=H(mgr), json={"action": "Approve"}).status_code == 403)
check("hr approves escalated", cl.post(f"/api/leaves/{lid4}/decision", headers=H(hr), json={"action": "Approve"}).json.get("status") == "Approved")
# routing failure
cl.put("/api/employees/6", headers=H(hr), json={"manager_id": None})
rr = post(neha, start_date=nextwd(t + timedelta(days=30)).isoformat(), end_date=nextwd(t + timedelta(days=30)).isoformat())
check("routing failure -> escalated", rr.json["status"] == "Escalated", rr.json)
check("syslog has routing failure", any("Routing failure" in x["message"] for x in A.rows(A.q(A.db(), "SELECT message FROM syslog"))))

# FR8
r = cl.get("/api/analytics", headers=H(hr)); check("analytics", r.status_code == 200 and len(r.json["by_dept"]) == 3, r.status_code); print(r.json["by_dept"][0], r.json["compliance"])
r = cl.get("/api/analytics?from=2000-01-01&to=2000-02-01", headers=H(hr)); check("no data msg", r.status_code == 404 and "No data records" in r.json["error"])
tok = [k for k, v in A.TOKENS.items() if v[0] == 1][0]
r = cl.get("/api/analytics/csv?token=" + tok); check("csv", r.status_code == 200 and b"Department" in r.data)
check("employee blocked from analytics", cl.get("/api/analytics", headers=H(emp)).status_code == 403)
check("index served", b"Advanced Leave" in cl.get("/").data)

# ---- regression: every Approved leave must have a real approval trail + email
c = A.db()
for l in A.q(c, "SELECT id,user_id FROM leaves WHERE status='Approved'"):
    em = A.q(c, "SELECT email FROM users WHERE id=?", (l["user_id"],), one=True)["email"]
    check("leave #%d has APPROVED audit" % l["id"], A.q(c, "SELECT 1 FROM audit WHERE leave_id=? AND action='APPROVED'", (l["id"],), one=True) is not None)
    check("leave #%d has approval email" % l["id"], A.q(c, "SELECT 1 FROM outbox WHERE to_email=? AND subject LIKE ?", (em, "Leave request #%d approved" % l["id"]), one=True) is not None)
c.close()
print("\n%d passed, %d failed" % (ok, fail))
