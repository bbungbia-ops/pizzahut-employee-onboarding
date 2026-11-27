"""Onboarding & Training Management System (INS3282 final project).

Single-file Flask application. All business rules live on the server:
role-based access, restaurant scoping, quiz grading, station certification,
compliance status and the KPI formulas used in the dashboards.
"""
import csv
import io
import os
import secrets
import smtplib
import sqlite3
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from functools import wraps

from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, session, url_for)
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
MAX_ATTEMPTS = 3          # quiz retry limit per enrolment (FR-07)
GRACE_DAYS = 14           # new staff get 14 days to hand in compliance documents
STAFF_ACCESS = ("crew", "shift_leader", "manager")
DEMO_RESTAURANT_RENAMES = {
    "Demo Outlet A": "Pizza Hut Ba Dinh",
    "Demo Outlet B": "Pizza Hut Cau Giay",
    "Demo Outlet C": "Pizza Hut Hoan Kiem",
    "Demo Outlet D": "Pizza Hut Hai Ba Trung",
}

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
    DATABASE=os.environ.get("DATABASE", os.path.join(BASE, "onboarding.db")),
    DATABASE_URL=os.environ.get("DATABASE_URL"),   # set to use PostgreSQL (Supabase) instead of SQLite
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),   # NFR-01 idle timeout
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    TODAY=None,
)


# ----------------------------------------------------------------- helpers
def today():
    """Current date; can be fixed with TODAY config or APP_TODAY env (demo/tests)."""
    fixed = app.config.get("TODAY") or os.environ.get("APP_TODAY")
    if fixed:
        return date.fromisoformat(fixed) if isinstance(fixed, str) else fixed
    return date.today()


def now_str(when=None):
    when = when or datetime.combine(today(), datetime.now().time().replace(microsecond=0))
    return when.strftime("%Y-%m-%d %H:%M:%S")


def d(value):
    return date.fromisoformat(value[:10])


IntegrityErrors = (sqlite3.IntegrityError,)
try:  # PostgreSQL driver is optional: only needed when DATABASE_URL is set (Supabase)
    import psycopg2
    import psycopg2.extras
    IntegrityErrors = IntegrityErrors + (psycopg2.IntegrityError,)
except ImportError:  # pragma: no cover
    psycopg2 = None


class Row(dict):
    """Row that supports row["name"], row[0], iteration over values and dict(row), like sqlite3.Row."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)

    def __iter__(self):
        return iter(list(self.values()))


class PgCursor:
    def __init__(self, cur):
        self.cur = cur
        self.rowcount = cur.rowcount

    def fetchone(self):
        row = self.cur.fetchone() if self.cur.description else None
        return Row(row) if row is not None else None

    def fetchall(self):
        return [Row(r) for r in self.cur.fetchall()] if self.cur.description else []

    def __iter__(self):
        return iter(self.fetchall())


class PgConn:
    """Small adapter so the same SQL runs on PostgreSQL: ? -> %s and INSERT OR IGNORE -> ON CONFLICT DO NOTHING."""

    def __init__(self, url):
        if psycopg2 is None:
            raise RuntimeError("DATABASE_URL is set but psycopg2 is not installed (pip install psycopg2-binary)")
        self.conn = psycopg2.connect(url)

    @staticmethod
    def translate(sql):
        ignore = sql.lstrip().upper().startswith("INSERT OR IGNORE INTO")
        if ignore:
            sql = sql.replace("INSERT OR IGNORE INTO", "INSERT INTO", 1)
        sql = sql.replace("?", "%s")
        return sql + " ON CONFLICT DO NOTHING" if ignore else sql

    def execute(self, sql, params=()):
        cur = self.conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(self.translate(sql), tuple(params))
        return PgCursor(cur)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


def using_postgres():
    return bool(app.config.get("DATABASE_URL"))


def get_db():
    if "db" not in g:
        if using_postgres():
            g.db = PgConn(app.config["DATABASE_URL"])
        else:
            g.db = sqlite3.connect(app.config["DATABASE"])
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


TABLES = ["audit_log", "survey_response", "notification", "compliance_record", "compliance_type", "station_certification",
          "skill_signoff", "quiz_attempt", "enrolment", "employee_checklist_item", "checklist_template",
          "station_requirement", "role_course", "quiz_question", "course_version", "course", "station", "employee",
          "role", "restaurant"]


def init_db():
    """SQLite: recreate the file. PostgreSQL: create the schema if missing (never drops tables)."""
    if using_postgres():
        db = PgConn(app.config["DATABASE_URL"])
        exists = db.execute("SELECT to_regclass('public.employee') AS t").fetchone()["t"]
        if not exists:
            with open(os.path.join(BASE, "schema_postgres.sql"), encoding="utf-8") as f:
                db.conn.cursor().execute(f.read())
        db.commit()
        db.close()
        return
    path = app.config["DATABASE"]
    if os.path.exists(path):
        os.remove(path)
    db = sqlite3.connect(path)
    with open(os.path.join(BASE, "schema.sql"), encoding="utf-8") as f:
        db.executescript(f.read())
    db.commit()
    db.close()


def reset_data():
    """Empty every table (used by seed.py). SQLite: recreate the file. PostgreSQL: TRUNCATE ... RESTART IDENTITY."""
    init_db()
    if using_postgres():
        db = PgConn(app.config["DATABASE_URL"])
        db.execute("TRUNCATE " + ", ".join(TABLES) + " RESTART IDENTITY CASCADE")
        db.commit()
        db.close()


def audit(db, action, entity, entity_id=None, actor=None):
    if actor is None and getattr(g, "user", None) is not None:
        actor = g.user["employee_id"]
    db.execute(
        "INSERT INTO audit_log (actor_id, action, entity, entity_id, logged_at) VALUES (?,?,?,?,?)",
        (actor, action, entity, str(entity_id) if entity_id is not None else None, now_str()),
    )


def notify(db, employee_id, kind, ref_key, message):
    """One notification per employee, kind and item (NFR/FR-11 acceptance)."""
    cur = db.execute(
        "INSERT OR IGNORE INTO notification (employee_id, kind, ref_key, message, created_at) VALUES (?,?,?,?,?)",
        (employee_id, kind, str(ref_key), message, now_str()),
    )
    if cur.rowcount:
        email = db.execute("SELECT email FROM employee WHERE employee_id=?", (employee_id,)).fetchone()
        send_email(email["email"], "Onboarding reminder", message)
    return bool(cur.rowcount)


def send_email(to, subject, body):
    """Send through SMTP when SMTP_HOST is set; otherwise append to outbox.log."""
    host = os.environ.get("SMTP_HOST")
    if host:
        msg = EmailMessage()
        msg["From"] = os.environ.get("SMTP_FROM", "noreply@example.test")
        msg["To"], msg["Subject"] = to, subject
        msg.set_content(body)
        try:
            with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", 587)), timeout=10) as s:
                s.starttls()
                if os.environ.get("SMTP_USER"):
                    s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
                s.send_message(msg)
            return
        except Exception as exc:  # never break a request because email failed
            app.logger.warning("SMTP failed: %s", exc)
    outbox = os.environ.get("OUTBOX", os.path.join(BASE, "outbox.log"))
    with open(outbox, "a", encoding="utf-8") as f:
        f.write(f"[{now_str()}] To: {to} | {subject} | {body}\n")


# ------------------------------------------------------------ security layer
@app.before_request
def load_user():
    g.user = None
    uid = session.get("uid")
    if uid:
        g.user = get_db().execute(
            "SELECT e.*, r.access, r.name AS role_name FROM employee e "
            "JOIN role r ON r.role_id = e.role_id WHERE e.employee_id=? AND e.status<>'inactive'",
            (uid,),
        ).fetchone()
        if g.user is None:
            session.clear()
    if request.method == "POST":
        token = request.form.get("csrf_token", "")
        if not token or not secrets.compare_digest(token, session.get("csrf", "")):
            abort(400, "Invalid or missing CSRF token")


@app.context_processor
def inject():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    unread = 0
    if g.get("user") is not None:
        unread = get_db().execute(
            "SELECT COUNT(*) c FROM notification WHERE employee_id=? AND is_read=0",
            (g.user["employee_id"],),
        ).fetchone()["c"]
    return {
        "csrf_input": lambda: Markup(f'<input type="hidden" name="csrf_token" value="{session["csrf"]}">'),
        "me": g.get("user"),
        "unread": unread,
        "today": today(),
    }


def access_required(*levels):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if g.user is None:
                return redirect(url_for("login"))
            if g.user["access"] not in levels:
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def employee_in_scope(emp):
    """Server-side restaurant ownership check (NFR-01, FR-04, FR-15)."""
    if emp is None:
        return False
    if g.user["access"] in ("hr", "area"):
        return True
    if g.user["access"] in ("manager", "shift_leader"):
        return emp["restaurant_id"] == g.user["restaurant_id"]
    return emp["employee_id"] == g.user["employee_id"]


def scoped_restaurant(arg_value):
    """Managers and shift leaders always see their own restaurant; HR/area may pick one."""
    if g.user["access"] in ("manager", "shift_leader"):
        return g.user["restaurant_id"]
    if arg_value in (None, "", "all"):
        return None
    try:
        return int(arg_value)
    except ValueError:
        abort(400)


# ----------------------------------------------------------- business rules
def active_version(db, course_id):
    return db.execute(
        "SELECT * FROM course_version WHERE course_id=? AND active=1 ORDER BY version_no DESC LIMIT 1",
        (course_id,),
    ).fetchone()


def enrol_employee(db, employee_id, course_id):
    """Enrol in the active course version; never creates a duplicate (FR-06)."""
    v = active_version(db, course_id)
    if v is None:
        return False
    cur = db.execute(
        "INSERT OR IGNORE INTO enrolment (employee_id, version_id) VALUES (?,?)",
        (employee_id, v["version_id"]),
    )
    return bool(cur.rowcount)


def generate_plan(db, employee_id):
    """FR-02: checklist + role-based enrolments + welcome notification."""
    emp = db.execute("SELECT * FROM employee WHERE employee_id=?", (employee_id,)).fetchone()
    start = d(emp["start_date"])
    for t in db.execute("SELECT * FROM checklist_template WHERE role_id=?", (emp["role_id"],)):
        db.execute(
            "INSERT OR IGNORE INTO employee_checklist_item (employee_id, template_id, due_date) VALUES (?,?,?)",
            (employee_id, t["template_id"], (start + timedelta(days=t["due_days"])).isoformat()),
        )
    for rc in db.execute("SELECT course_id FROM role_course WHERE role_id=?", (emp["role_id"],)):
        enrol_employee(db, employee_id, rc["course_id"])
    notify(db, employee_id, "welcome", "plan",
           f"Welcome {emp['full_name']}: your onboarding checklist and courses are ready.")


def requirement_status(db, employee_id, station_id):
    """Return (met, total, missing) for a station's requirements (FR-08)."""
    reqs = db.execute(
        "SELECT sr.*, c.title FROM station_requirement sr LEFT JOIN course c ON c.course_id=sr.course_id "
        "WHERE sr.station_id=?", (station_id,)).fetchall()
    met, missing = 0, []
    for r in reqs:
        if r["course_id"] is not None:
            ok = db.execute(
                "SELECT 1 FROM enrolment e JOIN course_version v ON v.version_id=e.version_id "
                "WHERE e.employee_id=? AND v.course_id=? AND e.status='completed' LIMIT 1",
                (employee_id, r["course_id"])).fetchone() is not None
            label = f"Course: {r['title']}"
        else:
            last = db.execute(
                "SELECT result FROM skill_signoff WHERE employee_id=? AND station_id=? AND skill_name=? "
                "ORDER BY signed_at DESC, signoff_id DESC LIMIT 1",
                (employee_id, station_id, r["skill_name"])).fetchone()
            ok = last is not None and last["result"] == "pass"
            label = f"Skill sign-off: {r['skill_name']}"
        if ok:
            met += 1
        else:
            missing.append(label)
    return met, len(reqs), missing


def evaluate_certifications(db, employee_id):
    """Award a station certification only when every requirement is met (FR-08)."""
    awarded = []
    for s in db.execute("SELECT * FROM station"):
        met, total, _ = requirement_status(db, employee_id, s["station_id"])
        if total > 0 and met == total:
            cur = db.execute(
                "INSERT OR IGNORE INTO station_certification (employee_id, station_id, awarded_at) VALUES (?,?,?)",
                (employee_id, s["station_id"], now_str()))
            if cur.rowcount:
                awarded.append(s["name"])
                audit(db, "certification_awarded", "station_certification",
                      f"{employee_id}:{s['station_id']}", actor="system")
                notify(db, employee_id, "certified", s["station_id"],
                       f"You are now certified for station {s['name']}.")
    return awarded


def grade_quiz(db, enrol, answers):
    """Server-side grading; returns dict(score, passed, attempts_left) or raises ValueError."""
    if enrol["status"] == "completed":
        raise ValueError("This course is already completed.")
    used = db.execute("SELECT COUNT(*) c FROM quiz_attempt WHERE enrol_id=?", (enrol["enrol_id"],)).fetchone()["c"]
    if used >= MAX_ATTEMPTS:
        raise ValueError("No attempts left for this course. Ask HR to reset it.")
    qs = db.execute("SELECT * FROM quiz_question WHERE version_id=?", (enrol["version_id"],)).fetchall()
    if not qs:
        raise ValueError("This course has no quiz yet.")
    correct = sum(1 for q in qs if answers.get(str(q["question_id"])) == q["correct"])
    score = round(100 * correct / len(qs))
    pass_mark = db.execute("SELECT pass_mark FROM course_version WHERE version_id=?", (enrol["version_id"],)).fetchone()["pass_mark"]
    passed = score >= pass_mark
    db.execute("INSERT INTO quiz_attempt (enrol_id, score, passed, attempted_at) VALUES (?,?,?,?)",
               (enrol["enrol_id"], score, int(passed), now_str()))
    if passed:
        db.execute("UPDATE enrolment SET status='completed', completed_at=? WHERE enrol_id=?",
                   (now_str(), enrol["enrol_id"]))
        evaluate_certifications(db, enrol["employee_id"])
    else:
        db.execute("UPDATE enrolment SET status='in_progress' WHERE enrol_id=? AND status='not_started'",
                   (enrol["enrol_id"],))
    return {"score": score, "passed": passed, "attempts_left": MAX_ATTEMPTS - used - 1, "pass_mark": pass_mark}


def compliance_rows(db, restaurant_id=None):
    """Latest record per employee and type with status valid/due_soon/overdue/missing (FR-10)."""
    t = today()
    sql = ("SELECT e.employee_id, e.full_name, e.start_date, e.restaurant_id, rs.name AS restaurant "
           "FROM employee e JOIN role r ON r.role_id=e.role_id LEFT JOIN restaurant rs ON rs.restaurant_id=e.restaurant_id "
           "WHERE e.status<>'inactive' AND r.access IN ('crew','shift_leader','manager')")
    args = []
    if restaurant_id:
        sql += " AND e.restaurant_id=?"
        args.append(restaurant_id)
    people = db.execute(sql + " ORDER BY e.full_name", args).fetchall()
    types = db.execute("SELECT * FROM compliance_type ORDER BY type_id").fetchall()
    rows = []
    for p in people:
        for ct in types:
            rec = db.execute(
                "SELECT * FROM compliance_record WHERE employee_id=? AND type_id=? ORDER BY expires_on DESC LIMIT 1",
                (p["employee_id"], ct["type_id"])).fetchone()
            if rec is None:
                if (t - d(p["start_date"])).days > GRACE_DAYS:
                    status, exp, days = "missing", None, None
                else:
                    continue
            else:
                exp = rec["expires_on"]
                days = (d(exp) - t).days
                status = "overdue" if days < 0 else ("due_soon" if days <= ct["warn_days"] else "valid")
            rows.append({"employee_id": p["employee_id"], "full_name": p["full_name"],
                         "restaurant": p["restaurant"], "type": ct["name"], "status": status,
                         "expires_on": exp, "days": days})
    return rows


def staff_for_kpi(db, restaurant_id=None):
    sql = ("SELECT e.* FROM employee e JOIN role r ON r.role_id=e.role_id "
           "WHERE e.status<>'inactive' AND r.access IN ('crew','shift_leader','manager')")
    args = []
    if restaurant_id:
        sql += " AND e.restaurant_id=?"
        args.append(restaurant_id)
    return db.execute(sql, args).fetchall()


def kpis(db, restaurant_id=None):
    """KPI-1..KPI-3 exactly as defined in Section 8.1 of the report."""
    t = today()
    staff = staff_for_kpi(db, restaurant_id)
    # KPI-1: share of staff past day 14 whose whole checklist was signed within 14 days of start
    cohort = completed = 0
    for e in staff:
        if (t - d(e["start_date"])).days < 14:
            continue
        items = db.execute("SELECT * FROM employee_checklist_item WHERE employee_id=?", (e["employee_id"],)).fetchall()
        if not items:
            continue
        cohort += 1
        limit = d(e["start_date"]) + timedelta(days=14)
        if all(i["status"] == "done" and d(i["signed_at"]) <= limit for i in items):
            completed += 1
    # KPI-2: average days from start date to first station certification
    gaps = []
    for e in staff:
        first = db.execute("SELECT MIN(awarded_at) m FROM station_certification WHERE employee_id=?",
                           (e["employee_id"],)).fetchone()["m"]
        if first:
            gaps.append((d(first) - d(e["start_date"])).days)
    # KPI-3: share of staff (past grace period) with an expired or missing compliance item
    flagged = set()
    for row in compliance_rows(db, restaurant_id):
        if row["status"] in ("overdue", "missing"):
            flagged.add(row["employee_id"])
    eligible = [e for e in staff if (t - d(e["start_date"])).days > GRACE_DAYS]
    return {
        "kpi1_rate": (completed / cohort) if cohort else None, "kpi1_n": cohort, "kpi1_done": completed,
        "kpi2_days": (sum(gaps) / len(gaps)) if gaps else None, "kpi2_n": len(gaps),
        "kpi3_rate": (len([e for e in eligible if e["employee_id"] in flagged]) / len(eligible)) if eligible else None,
        "kpi3_n": len(eligible), "kpi3_flagged": len([e for e in eligible if e["employee_id"] in flagged]),
    }


def daily_check(db):
    """Daily job (FR-10/FR-11): reminders for overdue tasks and expiring compliance items."""
    t = today()
    created = 0
    for r in compliance_rows(db):
        if r["status"] not in ("due_soon", "overdue", "missing"):
            continue
        emp = db.execute("SELECT * FROM employee WHERE employee_id=?", (r["employee_id"],)).fetchone()
        key = f"{r['employee_id']}:{r['type']}:{r['expires_on']}"
        msg = (f"{r['full_name']}: {r['type']} is {r['status'].replace('_', ' ')}"
               + (f" (expires {r['expires_on']})" if r["expires_on"] else ""))
        created += notify(db, r["employee_id"], "compliance_" + r["status"], key, msg)
        for m in db.execute("SELECT e.employee_id FROM employee e JOIN role r ON r.role_id=e.role_id "
                            "WHERE r.access='manager' AND e.restaurant_id=? AND e.status<>'inactive'",
                            (emp["restaurant_id"],)):
            created += notify(db, m["employee_id"], "compliance_" + r["status"], key, msg)
    for i in db.execute(
            "SELECT i.*, e.full_name, e.restaurant_id, ct.item_text FROM employee_checklist_item i "
            "JOIN employee e ON e.employee_id=i.employee_id JOIN checklist_template ct ON ct.template_id=i.template_id "
            "WHERE i.status='pending' AND i.due_date < ? AND e.status<>'inactive'", (t.isoformat(),)).fetchall():
        msg = f"Overdue task for {i['full_name']}: {i['item_text']} (due {i['due_date']})"
        created += notify(db, i["employee_id"], "task_overdue", i["item_id"], msg)
    db.commit()
    return created


@app.cli.command("init-db")
def cli_init_db():
    init_db()
    print("Database created.")


@app.cli.command("daily-check")
def cli_daily():
    with app.app_context():
        print("Notifications created:", daily_check(get_db()))




# ================================================================== routes
def home_for(access):
    return {"crew": "me", "shift_leader": "team", "manager": "dashboard",
            "hr": "hr_home", "area": "cluster"}[access]


@app.route("/")
def index():
    if g.user is None:
        return redirect(url_for("login"))
    return redirect(url_for(home_for(g.user["access"])))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        db = get_db()
        email = request.form.get("email", "").strip().lower()
        emp = db.execute("SELECT * FROM employee WHERE lower(email)=?", (email,)).fetchone()
        if emp and emp["status"] != "inactive" and check_password_hash(emp["password_hash"], request.form.get("password", "")):
            csrf = session.get("csrf")
            session.clear()
            session["csrf"] = csrf or secrets.token_hex(16)
            session["uid"] = emp["employee_id"]
            session.permanent = True
            audit(db, "login", "employee", emp["employee_id"], actor=emp["employee_id"])
            db.commit()
            return redirect(url_for("index"))
        flash("Wrong email or password.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ------------------------------------------------------------- new hire (S1, S2)
def my_overview(db, emp_id):
    items = db.execute(
        "SELECT i.*, ct.item_text FROM employee_checklist_item i JOIN checklist_template ct ON ct.template_id=i.template_id "
        "WHERE i.employee_id=? ORDER BY i.due_date, i.item_id", (emp_id,)).fetchall()
    enrols = db.execute(
        "SELECT e.*, c.title, c.category, v.version_no, v.pass_mark, "
        "(SELECT COUNT(*) FROM quiz_attempt a WHERE a.enrol_id=e.enrol_id) AS attempts, "
        "(SELECT MAX(score) FROM quiz_attempt a WHERE a.enrol_id=e.enrol_id) AS best "
        "FROM enrolment e JOIN course_version v ON v.version_id=e.version_id JOIN course c ON c.course_id=v.course_id "
        "WHERE e.employee_id=? ORDER BY c.title", (emp_id,)).fetchall()
    certs = db.execute(
        "SELECT sc.awarded_at, s.name FROM station_certification sc JOIN station s ON s.station_id=sc.station_id "
        "WHERE sc.employee_id=? ORDER BY s.name", (emp_id,)).fetchall()
    return items, enrols, certs


@app.route("/me")
def me():
    if g.user is None:
        return redirect(url_for("login"))
    db = get_db()
    items, enrols, certs = my_overview(db, g.user["employee_id"])
    done = sum(1 for i in items if i["status"] == "done")
    mine = [r for r in compliance_rows(db, g.user["restaurant_id"]) if r["employee_id"] == g.user["employee_id"]] \
        if g.user["restaurant_id"] else []
    days = (today() - d(g.user["start_date"])).days
    submitted = db.execute("SELECT 1 FROM survey_response WHERE employee_id=?", (g.user["employee_id"],)).fetchone()
    return render_template("me.html", items=items, enrols=enrols, certs=certs, done=done,
                           pct=round(100 * done / len(items)) if items else 0, comp=mine, days=days,
                           survey_open=(g.user["access"] == "crew" and days >= 14 and not submitted))



@app.route("/course/<int:enrol_id>")
def course_page(enrol_id):
    if g.user is None:
        return redirect(url_for("login"))
    db = get_db()
    en = db.execute(
        "SELECT e.*, c.title, v.content, v.pass_mark, v.version_no FROM enrolment e "
        "JOIN course_version v ON v.version_id=e.version_id JOIN course c ON c.course_id=v.course_id "
        "WHERE e.enrol_id=?", (enrol_id,)).fetchone()
    if en is None or en["employee_id"] != g.user["employee_id"]:
        abort(403 if en else 404)
    if en["status"] == "not_started":
        db.execute("UPDATE enrolment SET status='in_progress' WHERE enrol_id=?", (enrol_id,))
        db.commit()
    qs = db.execute("SELECT * FROM quiz_question WHERE version_id=? ORDER BY question_id", (en["version_id"],)).fetchall()
    used = db.execute("SELECT COUNT(*) c FROM quiz_attempt WHERE enrol_id=?", (enrol_id,)).fetchone()["c"]
    last = db.execute("SELECT * FROM quiz_attempt WHERE enrol_id=? ORDER BY attempt_id DESC LIMIT 1", (enrol_id,)).fetchone()
    return render_template("course.html", en=en, qs=qs, left=MAX_ATTEMPTS - used, last=last)


@app.route("/course/<int:enrol_id>/quiz", methods=["POST"])
def submit_quiz(enrol_id):
    if g.user is None:
        return redirect(url_for("login"))
    db = get_db()
    en = db.execute("SELECT * FROM enrolment WHERE enrol_id=?", (enrol_id,)).fetchone()
    if en is None or en["employee_id"] != g.user["employee_id"]:
        abort(403 if en else 404)
    answers = {k[2:]: v for k, v in request.form.items() if k.startswith("q_")}
    try:
        res = grade_quiz(db, en, answers)
        db.commit()
        flash(f"Score {res['score']} (pass mark {res['pass_mark']}): " +
              ("passed." if res["passed"] else f"not passed, {res['attempts_left']} attempt(s) left."),
              "ok" if res["passed"] else "error")
    except ValueError as exc:
        flash(str(exc), "error")
    return redirect(url_for("course_page", enrol_id=enrol_id))


@app.route("/survey", methods=["GET", "POST"])
@access_required("crew")
def survey():
    db = get_db()
    days = (today() - d(g.user["start_date"])).days
    done = db.execute("SELECT 1 FROM survey_response WHERE employee_id=?", (g.user["employee_id"],)).fetchone()
    if days < 14 or done:
        flash("The day-14 survey is not available (too early or already submitted).", "error")
        return redirect(url_for("me"))
    if request.method == "POST":
        try:
            rating = int(request.form.get("rating", ""))
            assert 1 <= rating <= 5
        except (ValueError, AssertionError):
            flash("Choose a rating from 1 to 5.", "error")
            return render_template("survey.html")
        db.execute("INSERT INTO survey_response (employee_id, rating, comment, submitted_at) VALUES (?,?,?,?)",
                   (g.user["employee_id"], rating, request.form.get("comment", "").strip()[:500], now_str()))
        db.commit()
        flash("Thank you for your feedback.", "ok")
        return redirect(url_for("me"))
    return render_template("survey.html")


@app.route("/notifications")
def notifications():
    if g.user is None:
        return redirect(url_for("login"))
    rows = get_db().execute("SELECT * FROM notification WHERE employee_id=? ORDER BY notif_id DESC LIMIT 100",
                            (g.user["employee_id"],)).fetchall()
    return render_template("notifications.html", rows=rows)


@app.route("/notifications/read", methods=["POST"])
def notifications_read():
    if g.user is None:
        return redirect(url_for("login"))
    db = get_db()
    db.execute("UPDATE notification SET is_read=1 WHERE employee_id=?", (g.user["employee_id"],))
    db.commit()
    return redirect(url_for("notifications"))


# ------------------------------------------------- shift leader / manager (S3)
def team_members(db, rid):
    return db.execute(
        "SELECT e.*, r.name AS role_name FROM employee e JOIN role r ON r.role_id=e.role_id "
        "WHERE e.restaurant_id=? AND e.status<>'inactive' AND r.access IN ('crew','shift_leader') "
        "AND e.employee_id<>? ORDER BY e.start_date DESC", (rid, g.user["employee_id"])).fetchall()


@app.route("/team")
@access_required("shift_leader", "manager")
def team():
    db = get_db()
    rows = []
    for m in team_members(db, g.user["restaurant_id"]):
        tot = db.execute("SELECT COUNT(*) c, SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) s FROM employee_checklist_item WHERE employee_id=?",
                         (m["employee_id"],)).fetchone()
        certs = db.execute("SELECT COUNT(*) c FROM station_certification WHERE employee_id=?",
                           (m["employee_id"],)).fetchone()["c"]
        rows.append({"m": m, "done": tot["s"] or 0, "total": tot["c"], "certs": certs})
    return render_template("team.html", rows=rows)


@app.route("/team/<emp_id>")
@access_required("shift_leader", "manager")
def team_member(emp_id):
    db = get_db()
    emp = db.execute("SELECT e.*, r.name AS role_name FROM employee e JOIN role r ON r.role_id=e.role_id "
                     "WHERE e.employee_id=?", (emp_id,)).fetchone()
    if not employee_in_scope(emp):
        abort(403 if emp else 404)
    items, enrols, certs = my_overview(db, emp_id)
    stations = []
    for s in db.execute("SELECT * FROM station ORDER BY name"):
        met, total, missing = requirement_status(db, emp_id, s["station_id"])
        skills = db.execute("SELECT skill_name FROM station_requirement WHERE station_id=? AND skill_name IS NOT NULL",
                            (s["station_id"],)).fetchall()
        certified = db.execute("SELECT 1 FROM station_certification WHERE employee_id=? AND station_id=?",
                               (emp_id, s["station_id"])).fetchone() is not None
        stations.append({"s": s, "met": met, "total": total, "missing": missing,
                         "skills": [x["skill_name"] for x in skills], "certified": certified})
    return render_template("member.html", emp=emp, items=items, enrols=enrols, certs=certs, stations=stations,
                           courses=db.execute("SELECT * FROM course ORDER BY title").fetchall())


@app.route("/signoff/item/<int:item_id>", methods=["POST"])
@access_required("shift_leader", "manager")
def signoff_item(item_id):
    db = get_db()
    it = db.execute("SELECT * FROM employee_checklist_item WHERE item_id=?", (item_id,)).fetchone()
    if it is None:
        abort(404)
    emp = db.execute("SELECT * FROM employee WHERE employee_id=?", (it["employee_id"],)).fetchone()
    if not employee_in_scope(emp) or emp["employee_id"] == g.user["employee_id"]:
        abort(403)
    db.execute("UPDATE employee_checklist_item SET status='done', signed_by=?, signed_at=? WHERE item_id=?",
               (g.user["employee_id"], now_str(), item_id))
    audit(db, "signoff_item", "employee_checklist_item", item_id)
    db.commit()
    flash("Checklist item signed off.", "ok")
    return redirect(url_for("team_member", emp_id=emp["employee_id"]))


@app.route("/signoff/skill", methods=["POST"])
@access_required("shift_leader", "manager")
def signoff_skill():
    db = get_db()
    emp = db.execute("SELECT * FROM employee WHERE employee_id=?", (request.form.get("employee_id", ""),)).fetchone()
    if not employee_in_scope(emp) or emp["employee_id"] == g.user["employee_id"]:
        abort(403)
    try:
        station_id = int(request.form.get("station_id", ""))
    except ValueError:
        abort(400)
    skill = request.form.get("skill_name", "")
    result = request.form.get("result", "")
    valid = db.execute("SELECT 1 FROM station_requirement WHERE station_id=? AND skill_name=?",
                       (station_id, skill)).fetchone()
    if not valid or result not in ("pass", "more_practice"):
        abort(400)
    db.execute("INSERT INTO skill_signoff (employee_id, station_id, skill_name, result, signed_by, signed_at) "
               "VALUES (?,?,?,?,?,?)", (emp["employee_id"], station_id, skill, result, g.user["employee_id"], now_str()))
    audit(db, "signoff_skill_" + result, "skill_signoff", f"{emp['employee_id']}:{station_id}")
    awarded = evaluate_certifications(db, emp["employee_id"]) if result == "pass" else []
    db.commit()
    if awarded:
        flash("Certification awarded: " + ", ".join(awarded), "ok")
    elif result == "pass":
        _, _, missing = requirement_status(db, emp["employee_id"], station_id)
        flash("Skill recorded. Still missing: " + "; ".join(missing), "ok")
    else:
        flash("Recorded: needs more practice.", "ok")
    return redirect(url_for("team_member", emp_id=emp["employee_id"]))


@app.route("/certification/manage", methods=["POST"])
@access_required("shift_leader", "manager", "hr")
def manage_certification():
    """Allow authorised training managers to issue or revoke a station certificate."""
    db = get_db()
    emp_id = request.form.get("employee_id", "")
    action = request.form.get("action", "")
    emp = db.execute("SELECT * FROM employee WHERE employee_id=?", (emp_id,)).fetchone()
    if not employee_in_scope(emp) or emp["employee_id"] == g.user["employee_id"]:
        abort(403)
    try:
        station_id = int(request.form.get("station_id", ""))
    except (TypeError, ValueError):
        abort(400)
    station = db.execute("SELECT * FROM station WHERE station_id=?", (station_id,)).fetchone()
    if station is None:
        abort(404)

    existing = db.execute(
        "SELECT * FROM station_certification WHERE employee_id=? AND station_id=?",
        (emp_id, station_id),
    ).fetchone()
    if action == "issue":
        met, total, missing = requirement_status(db, emp_id, station_id)
        if total == 0 or met != total:
            flash("Cannot issue this certificate yet: " + "; ".join(missing), "error")
        elif existing:
            flash("This employee already has this certificate.", "error")
        else:
            awarded = request.form.get("awarded_at", "").strip()
            if not awarded:
                awarded = now_str()
            else:
                try:
                    awarded = date.fromisoformat(awarded).isoformat()
                except ValueError:
                    flash("Enter a valid issue date.", "error")
                    return redirect(url_for("team_member", emp_id=emp_id))
            db.execute(
                "INSERT INTO station_certification (employee_id, station_id, awarded_at) VALUES (?,?,?)",
                (emp_id, station_id, awarded),
            )
            audit(db, "certification_issued", "station_certification", f"{emp_id}:{station_id}")
            notify(db, emp_id, "certified", station_id,
                   f"You are now certified for station {station['name']}.")
            flash(f"{station['name']} certificate issued.", "ok")
    elif action == "revoke":
        if existing is None:
            flash("This employee does not have that certificate.", "error")
        else:
            db.execute("DELETE FROM station_certification WHERE cert_id=?", (existing["cert_id"],))
            audit(db, "certification_revoked", "station_certification", f"{emp_id}:{station_id}")
            flash(f"{station['name']} certificate revoked.", "ok")
    else:
        abort(400)
    db.commit()
    return redirect(url_for("team_member", emp_id=emp_id))


@app.route("/enrol", methods=["POST"])
@access_required("hr", "manager")
def enrol_manual():
    db = get_db()
    emp = db.execute("SELECT * FROM employee WHERE employee_id=?", (request.form.get("employee_id", ""),)).fetchone()
    if not employee_in_scope(emp):
        abort(403 if emp else 404)
    try:
        course_id = int(request.form.get("course_id", ""))
    except ValueError:
        abort(400)
    if enrol_employee(db, emp["employee_id"], course_id):
        audit(db, "enrol_manual", "enrolment", f"{emp['employee_id']}:{course_id}")
        flash("Enrolled.", "ok")
    else:
        flash("Already enrolled in this course version (or the course has no active version).", "error")
    db.commit()
    return redirect(request.form.get("next") if request.form.get("next", "").startswith("/") else url_for("index"))


# --------------------------------------------- dashboards, matrix, compliance
def restaurants(db):
    # Migrate the original synthetic outlet labels in-place so an existing
    # Supabase demo database matches the Pizza Hut project theme as well.
    existing = {r["name"]: r["restaurant_id"] for r in db.execute("SELECT * FROM restaurant").fetchall()}
    changed = False
    for old, new in DEMO_RESTAURANT_RENAMES.items():
        if old in existing and new not in existing:
            db.execute("UPDATE restaurant SET name=? WHERE restaurant_id=?", (new, existing[old]))
            changed = True
    if changed:
        db.commit()
    return db.execute("SELECT * FROM restaurant ORDER BY name").fetchall()


@app.route("/dashboard")
@access_required("manager", "hr", "area")
def dashboard():
    db = get_db()
    rid = scoped_restaurant(request.args.get("restaurant_id"))
    if rid is None and g.user["access"] != "manager":
        rid = db.execute("SELECT MIN(restaurant_id) m FROM restaurant").fetchone()["m"]
    t = today()
    overdue = [dict(r, days=(t - d(r["due_date"])).days) for r in db.execute(
        "SELECT e.full_name, e.employee_id, ct.item_text, i.due_date FROM employee_checklist_item i "
        "JOIN employee e ON e.employee_id=i.employee_id JOIN checklist_template ct ON ct.template_id=i.template_id "
        "WHERE i.status='pending' AND i.due_date<? AND e.status<>'inactive' AND e.restaurant_id=? "
        "ORDER BY i.due_date", (t.isoformat(), rid))]
    progress = []
    for e in db.execute(
            "SELECT e.* FROM employee e JOIN role r ON r.role_id=e.role_id WHERE e.restaurant_id=? AND e.status='onboarding' "
            "AND r.access IN ('crew','shift_leader') ORDER BY e.start_date DESC", (rid,)):
        c = db.execute("SELECT COUNT(*) c, SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) s FROM employee_checklist_item WHERE employee_id=?",
                       (e["employee_id"],)).fetchone()
        progress.append({"e": e, "done": c["s"] or 0, "total": c["c"]})
    staff = db.execute("SELECT e.employee_id FROM employee e JOIN role r ON r.role_id=e.role_id WHERE e.restaurant_id=? "
                       "AND e.status<>'inactive' AND r.access IN ('crew','shift_leader')", (rid,)).fetchall()
    coverage = []
    for s in db.execute("SELECT * FROM station ORDER BY name"):
        n = db.execute("SELECT COUNT(*) c FROM station_certification sc JOIN employee e ON e.employee_id=sc.employee_id "
                       "JOIN role r ON r.role_id=e.role_id WHERE sc.station_id=? AND e.restaurant_id=? AND e.status<>'inactive' "
                       "AND r.access IN ('crew','shift_leader')", (s["station_id"], rid)).fetchone()["c"]
        coverage.append({"name": s["name"], "certified": n, "staff": len(staff),
                         "pct": round(100 * n / len(staff)) if staff else 0})
    comp = [r for r in compliance_rows(db, rid) if r["status"] != "valid"]
    rest = db.execute("SELECT * FROM restaurant WHERE restaurant_id=?", (rid,)).fetchone()
    return render_template("dashboard.html", rest=rest, overdue=overdue, progress=progress, coverage=coverage,
                           comp=comp, k=kpis(db, rid), restaurants=restaurants(db), rid=rid)


@app.route("/matrix")
@access_required("manager", "shift_leader", "hr", "area")
def matrix():
    db = get_db()
    rid = scoped_restaurant(request.args.get("restaurant_id"))
    if rid is None:
        rid = db.execute("SELECT MIN(restaurant_id) m FROM restaurant").fetchone()["m"]
    stations = db.execute("SELECT * FROM station ORDER BY name").fetchall()
    flt_station = request.args.get("station", "")
    flt_status = request.args.get("status", "")
    rows = []
    for e in db.execute(
            "SELECT e.* FROM employee e JOIN role r ON r.role_id=e.role_id WHERE e.restaurant_id=? AND e.status<>'inactive' "
            "AND r.access IN ('crew','shift_leader') ORDER BY e.full_name", (rid,)):
        cells = {}
        for s in stations:
            cert = db.execute("SELECT 1 FROM station_certification WHERE employee_id=? AND station_id=?",
                              (e["employee_id"], s["station_id"])).fetchone()
            met, total, _ = requirement_status(db, e["employee_id"], s["station_id"])
            cells[s["station_id"]] = "certified" if cert else ("in_progress" if met > 0 else "not_started")
        if flt_station and flt_status:
            if cells.get(int(flt_station)) != flt_status:
                continue
        rows.append({"e": e, "cells": cells})
    cover = {s["station_id"]: (round(100 * sum(1 for r in rows if r["cells"][s["station_id"]] == "certified") / len(rows))
                               if rows else 0) for s in stations}
    return render_template("matrix.html", stations=stations, rows=rows, cover=cover, restaurants=restaurants(db),
                           rid=rid, flt_station=flt_station, flt_status=flt_status)


@app.route("/compliance")
@access_required("manager", "hr", "area")
def compliance():
    db = get_db()
    rid = scoped_restaurant(request.args.get("restaurant_id"))
    rows = [r for r in compliance_rows(db, rid) if r["status"] != "valid"]
    order = {"overdue": 0, "missing": 1, "due_soon": 2}
    rows.sort(key=lambda r: (order[r["status"]], r["days"] if r["days"] is not None else -999))
    types = db.execute("SELECT * FROM compliance_type ORDER BY name").fetchall()
    people = db.execute("SELECT employee_id, full_name FROM employee WHERE status<>'inactive' AND restaurant_id IS NOT NULL "
                        "ORDER BY full_name").fetchall()
    return render_template("compliance.html", rows=rows, rid=rid, restaurants=restaurants(db), types=types, people=people)


@app.route("/hr/compliance/add", methods=["POST"])
@access_required("hr")
def compliance_add():
    db = get_db()
    f = request.form
    try:
        issued, expires = date.fromisoformat(f["issued_on"]), date.fromisoformat(f["expires_on"])
        type_id = int(f["type_id"])
    except (KeyError, ValueError):
        flash("Issue date, expiry date and type are required and must be valid.", "error")
        return redirect(url_for("compliance"))
    if expires <= issued:
        flash("Expiry date must be later than the issue date.", "error")
        return redirect(url_for("compliance"))
    if db.execute("SELECT 1 FROM employee WHERE employee_id=?", (f.get("employee_id", ""),)).fetchone() is None:
        flash("Unknown employee.", "error")
        return redirect(url_for("compliance"))
    db.execute("INSERT INTO compliance_record (employee_id, type_id, issued_on, expires_on, file_ref) VALUES (?,?,?,?,?)",
               (f["employee_id"], type_id, issued.isoformat(), expires.isoformat(), f.get("file_ref", "").strip()[:200]))
    audit(db, "compliance_add", "compliance_record", f["employee_id"])
    db.commit()
    flash("Compliance record saved.", "ok")
    return redirect(url_for("compliance"))


# ----------------------------------------------------------------- HR (S6, S7)
def create_employee(db, employee_id, full_name, email, role_name, restaurant_name, start_date):
    """Validate and create an employee plus onboarding plan. Returns (ok, message, temp_password)."""
    employee_id, full_name, email = (employee_id or "").strip(), (full_name or "").strip(), (email or "").strip().lower()
    if not employee_id or not full_name or not email or not role_name or not start_date:
        return False, "All fields are required.", None
    if "@" not in email or "." not in email.split("@")[-1]:
        return False, "Invalid email address.", None
    try:
        start = date.fromisoformat(start_date.strip())
    except ValueError:
        return False, "Start date must be YYYY-MM-DD.", None
    role = db.execute("SELECT * FROM role WHERE lower(name)=lower(?)", (role_name.strip(),)).fetchone()
    if role is None:
        return False, f"Unknown role '{role_name}'.", None
    rid = None
    if role["access"] in STAFF_ACCESS:
        rest = db.execute("SELECT * FROM restaurant WHERE lower(name)=lower(?)", ((restaurant_name or "").strip(),)).fetchone()
        if rest is None:
            return False, f"Unknown restaurant '{restaurant_name}'.", None
        rid = rest["restaurant_id"]
    temp = secrets.token_urlsafe(8)
    db.execute("SAVEPOINT sp_employee")
    try:
        db.execute("INSERT INTO employee (employee_id, full_name, email, password_hash, role_id, restaurant_id, start_date, status) "
                   "VALUES (?,?,?,?,?,?,?,?)",
                   (employee_id, full_name, email, generate_password_hash(temp), role["role_id"], rid, start.isoformat(),
                    "onboarding" if role["access"] in ("crew", "shift_leader") else "active"))
    except IntegrityErrors:
        db.execute("ROLLBACK TO SAVEPOINT sp_employee")
        return False, f"Employee ID {employee_id} or email {email} already exists.", None
    generate_plan(db, employee_id)
    audit(db, "employee_create", "employee", employee_id)
    return True, "Created", temp


@app.route("/hr")
@access_required("hr")
def hr_home():
    db = get_db()
    stats = {
        "employees": db.execute("SELECT COUNT(*) c FROM employee WHERE status<>'inactive'").fetchone()["c"],
        "onboarding": db.execute("SELECT COUNT(*) c FROM employee WHERE status='onboarding'").fetchone()["c"],
        "courses": db.execute("SELECT COUNT(*) c FROM course").fetchone()["c"],
        "flagged": len([r for r in compliance_rows(db) if r["status"] in ("overdue", "missing")]),
    }
    return render_template("hr_home.html", stats=stats, k=kpis(db))


@app.route("/hr/employees")
@access_required("hr")
def hr_employees():
    db = get_db()
    q = request.args.get("q", "").strip()
    sql = ("SELECT e.*, r.name AS role_name, rs.name AS restaurant FROM employee e JOIN role r ON r.role_id=e.role_id "
           "LEFT JOIN restaurant rs ON rs.restaurant_id=e.restaurant_id")
    args = []
    if q:
        sql += " WHERE lower(e.full_name) LIKE ? OR lower(e.employee_id) LIKE ? OR lower(e.email) LIKE ?"
        args = [f"%{q.lower()}%"] * 3
    rows = db.execute(sql + " ORDER BY e.start_date DESC, e.employee_id LIMIT 300", args).fetchall()
    return render_template("hr_employees.html", rows=rows, q=q, roles=db.execute("SELECT * FROM role ORDER BY name").fetchall(),
                           restaurants=restaurants(db), courses=db.execute("SELECT * FROM course ORDER BY title").fetchall())


@app.route("/hr/employees/new", methods=["POST"])
@access_required("hr")
def hr_employee_new():
    db = get_db()
    f = request.form
    ok, msg, temp = create_employee(db, f.get("employee_id"), f.get("full_name"), f.get("email"),
                                    f.get("role"), f.get("restaurant"), f.get("start_date"))
    if ok:
        db.commit()
        flash(f"Employee {f['employee_id']} created. Temporary password (shown once): {temp}", "ok")
    else:
        db.rollback()
        flash(msg, "error")
    return redirect(url_for("hr_employees"))


@app.route("/hr/employees/<emp_id>/reset-password", methods=["POST"])
@access_required("hr")
def hr_employee_reset_password(emp_id):
    """Issue a new one-time temporary password; existing passwords are never readable."""
    db = get_db()
    emp = db.execute("SELECT * FROM employee WHERE employee_id=?", (emp_id,)).fetchone()
    if emp is None:
        abort(404)
    temp = secrets.token_urlsafe(8)
    db.execute("UPDATE employee SET password_hash=? WHERE employee_id=?",
               (generate_password_hash(temp), emp_id))
    audit(db, "employee_password_reset", "employee", emp_id)
    db.commit()
    flash(f"Temporary password for {emp['email']} (shown once): {temp}", "ok")
    return redirect(url_for("hr_employees"))


@app.route("/hr/employees/import", methods=["POST"])
@access_required("hr")
def hr_employee_import():
    db = get_db()
    file = request.files.get("file")
    if not file or not file.filename:
        flash("Choose a CSV file.", "error")
        return redirect(url_for("hr_employees"))
    text = file.read().decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    needed = {"employee_id", "full_name", "email", "role", "restaurant", "start_date"}
    if not reader.fieldnames or not needed.issubset({h.strip() for h in reader.fieldnames}):
        flash("CSV must have columns: " + ", ".join(sorted(needed)), "error")
        return redirect(url_for("hr_employees"))
    created, errors = [], []
    for line_no, row in enumerate(reader, start=2):
        row = {k.strip(): v for k, v in row.items() if k}
        ok, msg, temp = create_employee(db, row.get("employee_id"), row.get("full_name"), row.get("email"),
                                        row.get("role"), row.get("restaurant"), row.get("start_date"))
        if ok:
            created.append((row["employee_id"], row["full_name"], temp))
        else:
            errors.append((line_no, row.get("employee_id", ""), msg))
    audit(db, "employee_import", "employee", f"{len(created)} rows")
    db.commit()
    return render_template("import_result.html", created=created, errors=errors)


@app.route("/hr/employees/<emp_id>/update", methods=["POST"])
@access_required("hr")
def hr_employee_update(emp_id):
    db = get_db()
    f = request.form
    emp = db.execute("SELECT * FROM employee WHERE employee_id=?", (emp_id,)).fetchone()
    if emp is None:
        abort(404)
    rest = db.execute("SELECT restaurant_id FROM restaurant WHERE lower(name)=lower(?)", (f.get("restaurant", ""),)).fetchone()
    name, email = f.get("full_name", "").strip(), f.get("email", "").strip().lower()
    if not name or "@" not in email:
        flash("Name and a valid email are required.", "error")
        return redirect(url_for("hr_employees"))
    db.execute("SAVEPOINT sp_update")
    try:
        db.execute("UPDATE employee SET full_name=?, email=?, restaurant_id=COALESCE(?, restaurant_id) WHERE employee_id=?",
                   (name, email, rest["restaurant_id"] if rest else None, emp_id))
    except IntegrityErrors:
        db.execute("ROLLBACK TO SAVEPOINT sp_update")
        flash("That email is already used by another employee.", "error")
        return redirect(url_for("hr_employees"))
    audit(db, "employee_update", "employee", emp_id)
    db.commit()
    flash("Employee updated.", "ok")
    return redirect(url_for("hr_employees"))


@app.route("/hr/employees/<emp_id>/status", methods=["POST"])
@access_required("hr")
def hr_employee_status(emp_id):
    db = get_db()
    status = request.form.get("status")
    if status not in ("active", "inactive", "onboarding") or emp_id == g.user["employee_id"]:
        abort(400)
    if db.execute("UPDATE employee SET status=? WHERE employee_id=?", (status, emp_id)).rowcount == 0:
        abort(404)
    audit(db, "employee_status_" + status, "employee", emp_id)
    db.commit()
    flash(f"Status of {emp_id} set to {status}.", "ok")
    return redirect(url_for("hr_employees"))


@app.route("/hr/courses")
@access_required("hr")
def hr_courses():
    db = get_db()
    courses = []
    for c in db.execute("SELECT * FROM course ORDER BY title"):
        versions = db.execute(
            "SELECT v.*, (SELECT COUNT(*) FROM quiz_question q WHERE q.version_id=v.version_id) AS nq, "
            "(SELECT COUNT(*) FROM enrolment e WHERE e.version_id=v.version_id) AS ne "
            "FROM course_version v WHERE v.course_id=? ORDER BY version_no DESC", (c["course_id"],)).fetchall()
        roles = db.execute("SELECT r.name FROM role_course rc JOIN role r ON r.role_id=rc.role_id WHERE rc.course_id=?",
                           (c["course_id"],)).fetchall()
        courses.append({"c": c, "versions": versions, "roles": [r["name"] for r in roles]})
    stations = []
    for s in db.execute("SELECT * FROM station ORDER BY name"):
        reqs = db.execute("SELECT sr.*, c.title FROM station_requirement sr LEFT JOIN course c ON c.course_id=sr.course_id "
                          "WHERE sr.station_id=?", (s["station_id"],)).fetchall()
        stations.append({"s": s, "reqs": reqs})
    return render_template("hr_courses.html", courses=courses, stations=stations,
                           roles=db.execute("SELECT * FROM role ORDER BY name").fetchall(),
                           all_courses=db.execute("SELECT * FROM course ORDER BY title").fetchall())


def _pass_mark(value):
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None
    return v if 0 <= v <= 100 else None


@app.route("/hr/courses/new", methods=["POST"])
@access_required("hr")
def hr_course_new():
    db = get_db()
    f = request.form
    pm = _pass_mark(f.get("pass_mark"))
    if not f.get("title", "").strip() or not f.get("content", "").strip() or pm is None:
        flash("Title, content and a pass mark between 0 and 100 are required.", "error")
        return redirect(url_for("hr_courses"))
    db.execute("SAVEPOINT sp_course")
    try:
        cur = db.execute("INSERT INTO course (title, category) VALUES (?,?) RETURNING course_id",
                         (f["title"].strip(), f.get("category", "General").strip() or "General"))
    except IntegrityErrors:
        db.execute("ROLLBACK TO SAVEPOINT sp_course")
        flash("A course with this title already exists.", "error")
        return redirect(url_for("hr_courses"))
    cid = cur.fetchone()["course_id"]
    db.execute("INSERT INTO course_version (course_id, version_no, pass_mark, content) VALUES (?,?,?,?)",
               (cid, 1, pm, f["content"].strip()))
    for rid in request.form.getlist("role_ids"):
        if rid.isdigit():
            db.execute("INSERT OR IGNORE INTO role_course (role_id, course_id) VALUES (?,?)", (int(rid), cid))
    audit(db, "course_create", "course", cid)
    db.commit()
    flash("Course created (version 1). Add quiz questions below.", "ok")
    return redirect(url_for("hr_courses"))


@app.route("/hr/courses/<int:course_id>/version", methods=["POST"])
@access_required("hr")
def hr_course_version(course_id):
    db = get_db()
    pm = _pass_mark(request.form.get("pass_mark"))
    content = request.form.get("content", "").strip()
    last = db.execute("SELECT MAX(version_no) m FROM course_version WHERE course_id=?", (course_id,)).fetchone()["m"]
    if last is None:
        abort(404)
    if pm is None or not content:
        flash("Content and a pass mark between 0 and 100 are required.", "error")
        return redirect(url_for("hr_courses"))
    db.execute("UPDATE course_version SET active=0 WHERE course_id=?", (course_id,))
    new_version_id = db.execute("INSERT INTO course_version (course_id, version_no, pass_mark, content) VALUES (?,?,?,?) "
                                "RETURNING version_id", (course_id, last + 1, pm, content)).fetchone()["version_id"]
    # copy questions so the new version has a quiz; old enrolments keep the old version
    for q in db.execute("SELECT * FROM quiz_question WHERE version_id=(SELECT version_id FROM course_version "
                        "WHERE course_id=? AND version_no=?)", (course_id, last)).fetchall():
        db.execute("INSERT INTO quiz_question (version_id, text, option_a, option_b, option_c, correct) VALUES (?,?,?,?,?,?)",
                   (new_version_id, q["text"], q["option_a"], q["option_b"], q["option_c"], q["correct"]))
    audit(db, "course_version_create", "course_version", new_version_id)
    db.commit()
    flash(f"Version {last + 1} is now active for new enrolments; completed history keeps the old version.", "ok")
    return redirect(url_for("hr_courses"))


@app.route("/hr/versions/<int:version_id>/question", methods=["POST"])
@access_required("hr")
def hr_question(version_id):
    db = get_db()
    f = request.form
    if db.execute("SELECT 1 FROM course_version WHERE version_id=?", (version_id,)).fetchone() is None:
        abort(404)
    if not all(f.get(k, "").strip() for k in ("text", "option_a", "option_b", "option_c")) or f.get("correct") not in ("a", "b", "c"):
        flash("Question, three options and the correct option are required.", "error")
        return redirect(url_for("hr_courses"))
    db.execute("INSERT INTO quiz_question (version_id, text, option_a, option_b, option_c, correct) VALUES (?,?,?,?,?,?)",
               (version_id, f["text"].strip(), f["option_a"].strip(), f["option_b"].strip(), f["option_c"].strip(), f["correct"]))
    audit(db, "question_add", "course_version", version_id)
    db.commit()
    flash("Question added.", "ok")
    return redirect(url_for("hr_courses"))


@app.route("/hr/stations/<int:station_id>/requirement", methods=["POST"])
@access_required("hr")
def hr_requirement(station_id):
    db = get_db()
    course_id = request.form.get("course_id", "")
    skill = request.form.get("skill_name", "").strip()
    if not course_id.isdigit() and not skill:
        flash("Choose a course or type a practical skill.", "error")
        return redirect(url_for("hr_courses"))
    db.execute("INSERT INTO station_requirement (station_id, course_id, skill_name) VALUES (?,?,?)",
               (station_id, int(course_id) if course_id.isdigit() else None, skill or None))
    audit(db, "requirement_add", "station", station_id)
    db.commit()
    flash("Requirement added. Existing staff are re-checked at their next sign-off or quiz.", "ok")
    return redirect(url_for("hr_courses"))


# --------------------------------------------------- reports (R4, R5, R6), CSV
def completion_report(db):
    courses = []
    for v in db.execute("SELECT v.*, c.title FROM course_version v JOIN course c ON c.course_id=v.course_id "
                        "WHERE v.active=1 ORDER BY c.title"):
        ne = db.execute("SELECT COUNT(*) c, SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) s FROM enrolment WHERE version_id=?", (v["version_id"],)).fetchone()
        at = db.execute("SELECT COUNT(*) c, SUM(passed) p, AVG(score) a FROM quiz_attempt a JOIN enrolment e ON e.enrol_id=a.enrol_id "
                        "WHERE e.version_id=?", (v["version_id"],)).fetchone()
        courses.append({"title": v["title"], "version": v["version_no"], "enrolments": ne["c"], "completed": ne["s"] or 0,
                        "completion": round(100 * (ne["s"] or 0) / ne["c"]) if ne["c"] else None,
                        "attempts": at["c"], "pass_rate": round(100 * (at["p"] or 0) / at["c"]) if at["c"] else None,
                        "avg_score": round(at["a"]) if at["a"] is not None else None})
    late = db.execute(
        "SELECT ct.item_text, COUNT(*) n FROM employee_checklist_item i JOIN checklist_template ct ON ct.template_id=i.template_id "
        "JOIN employee e ON e.employee_id=i.employee_id WHERE i.status='pending' AND i.due_date<? AND e.status<>'inactive' "
        "GROUP BY ct.item_text ORDER BY n DESC LIMIT 5", (today().isoformat(),)).fetchall()
    return courses, late


def cluster_rows(db):
    out = []
    for r in restaurants(db):
        k = kpis(db, r["restaurant_id"])
        sv = db.execute("SELECT COUNT(*) c, AVG(rating) a FROM survey_response s JOIN employee e ON e.employee_id=s.employee_id "
                        "WHERE e.restaurant_id=?", (r["restaurant_id"],)).fetchone()
        out.append({"r": r, "k": k, "survey_n": sv["c"], "survey_avg": sv["a"]})
    return out


@app.route("/report/completion")
@access_required("hr")
def report_completion():
    courses, late = completion_report(get_db())
    return render_template("report_completion.html", courses=courses, late=late)


@app.route("/cluster")
@access_required("hr", "area")
def cluster():
    db = get_db()
    return render_template("cluster.html", rows=cluster_rows(db), total=kpis(db))


def pct(x):
    return "" if x is None else f"{round(100 * x)}%"


@app.template_filter("pct")
def pct_filter(x):
    return pct(x)


@app.route("/export/<name>.csv")
@access_required("hr", "area", "manager")
def export(name):
    db = get_db()
    rid = scoped_restaurant(request.args.get("restaurant_id"))
    if name == "compliance":
        header = ["employee_id", "full_name", "restaurant", "type", "status", "expires_on", "days_left"]
        rows = [[r["employee_id"], r["full_name"], r["restaurant"], r["type"], r["status"], r["expires_on"] or "",
                 "" if r["days"] is None else r["days"]] for r in compliance_rows(db, rid)]
    elif name == "certification":
        header = ["employee_id", "full_name", "restaurant", "station", "awarded_at"]
        sql = ("SELECT e.employee_id, e.full_name, rs.name rn, s.name sn, sc.awarded_at FROM station_certification sc "
               "JOIN employee e ON e.employee_id=sc.employee_id JOIN station s ON s.station_id=sc.station_id "
               "LEFT JOIN restaurant rs ON rs.restaurant_id=e.restaurant_id")
        args = []
        if rid:
            sql += " WHERE e.restaurant_id=?"
            args.append(rid)
        rows = [list(r) for r in db.execute(sql + " ORDER BY e.full_name, s.name", args)]
    elif name == "completion" and g.user["access"] == "hr":
        header = ["course", "version", "enrolments", "completed", "completion_pct", "attempts", "pass_rate_pct", "avg_score"]
        rows = [[c["title"], c["version"], c["enrolments"], c["completed"], c["completion"], c["attempts"],
                 c["pass_rate"], c["avg_score"]] for c in completion_report(db)[0]]
    elif name == "cluster" and g.user["access"] in ("hr", "area"):
        header = ["restaurant", "kpi1_completion_14d_pct", "kpi1_n", "kpi2_avg_days_first_cert", "kpi2_n",
                  "kpi3_noncompliant_pct", "kpi3_n"]
        rows = [[c["r"]["name"], pct(c["k"]["kpi1_rate"]), c["k"]["kpi1_n"],
                 "" if c["k"]["kpi2_days"] is None else round(c["k"]["kpi2_days"], 1), c["k"]["kpi2_n"],
                 pct(c["k"]["kpi3_rate"]), c["k"]["kpi3_n"]] for c in cluster_rows(db)]
    else:
        abort(404)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    audit(db, "export", "report", name)
    db.commit()
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}_{today().isoformat()}.csv"})


@app.route("/audit")
@access_required("hr")
def audit_page():
    rows = get_db().execute("SELECT * FROM audit_log ORDER BY log_id DESC LIMIT 200").fetchall()
    return render_template("audit.html", rows=rows)


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, msg="You do not have access to this page."), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, msg="Page not found."), 404


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400, msg=getattr(e, "description", "Bad request.")), 400


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
