# Advanced Employee Leave Management System (Prototype)

Software Engineering (ESC_501) – WCA Assignment · Priyanka Das · Roll 13000124087

**Stack:** Python 3 + Flask (REST back-end) · SQLite (database, auto-created) · HTML/CSS/JavaScript single-page front-end (no build step).

## Run

```bash
pip install -r requirements.txt
python app.py
# open http://127.0.0.1:5000
```
The database (`leave.db`) is created and seeded with demo data on first run. Delete it to reset.


## Demo accounts
| Role | Email | Password |
|---|---|---|
| Employee | priyanka.das@company.com | Pass@123 |
| Employee | arjun.nair@company.com (also neha.gupta / rohit.sen) | Pass@123 |
| Manager (Engineering) | rahul.mehta@company.com | Pass@123 |
| Manager (Sales) | sneha.rao@company.com | Pass@123 |
| HR Administrator | hr@company.com | Admin@123 |

## SRS coverage (all 8 functional requirements implemented)
| # | SRS requirement | Where to see it |
|---|---|---|
| 1 | User authentication & profile loading (token, lock after 3 failed attempts, dept/band/manager) | Login page, Dashboard → Profile |
| 2 | Live balance accrual & quota management (tenure + band + policy, recalculated on promotion/band change, error on corrupt data) | Dashboard; HR → Employees & Quota |
| 3 | Leave application (type, dates, justification, attachment; validation errors) | Apply for Leave |
| 4 | Automated compliance validation (balance, blackout windows, team coverage, overlap) | "Check compliance" / Submit; HR → Blackouts & Coverage |
| 5 | Multi-tier approval routing (to line manager, approve/reject with remarks, audit log, routing-failure logging) | Manager → Approvals |
| 6 | 48-hour escalation routine (background thread + manual trigger) | HR → Escalation |
| 7 | Shift calendar & e-mail notifications on approval | Team Calendar; Notifications |
| 8 | Analytics & liability reporting (absenteeism, unplanned absence, compliance, ₹ liability, CSV export) | HR → Analytics |

## Suggested demo script (≈ 8 min)
1. Log in as **Priyanka** → show profile, manager, balances.
2. **Apply for Leave**: try an empty reason, an `.exe` file, a Sick leave of 3+ days without a certificate, a date in the blackout window (shown in red on the calendar, ~3 weeks ahead), more days than the balance – each shows the SRS error.
3. Submit a valid Casual leave → status *Submitted*.
4. Log in as **Rahul (manager)** → Approvals → approve it. Log in as **Arjun** → Notifications shows the team-absence email; Team Calendar shows the block.
5. Coverage rule: get two Engineering employees approved for the same day, then a third request that day fails ("Team coverage minimum (2) would be breached").
6. Submit another request, log in as **HR** → Escalation → *Simulate +49h wait* → *Run escalation routine* → request moves to HR queue → HR approves it.
7. HR → Employees: change a band (e.g. B2 → B4) → quotas recalculate instantly. Set an invalid join date to show the accrual-failure error.
8. HR → Analytics: charts, filters, CSV download; choose a date range with no leaves to show the "No data records…" error.

## Notes / assumptions
- Working days exclude Saturdays/Sundays. Leave accrues monthly (1/12 of the annual entitlement per month, current month included). Annual entitlements per band and a tenure bonus for Earned leave are in `BAND_POLICY` (app.py).
- Sick leave is exempt from blackout/coverage rules; Sick leave ≥ 2 working days requires an attachment.
- E-mails are logged to the Notifications outbox (simulated). Set `SMTP_HOST` (and optionally `SMTP_PORT`, `SMTP_FROM`) to send real mail.
- The escalation engine checks hourly in the prototype; the spec's "daily" cadence is a one-line change in `_daily_loop`.
- `python tests_api.py` runs the automated API checks against a temporary database.
