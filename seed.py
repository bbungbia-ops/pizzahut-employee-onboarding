"""Create the database and fill it with SYNTHETIC demo data (no real people).

Usage:  python seed.py            (creates onboarding.db)
Every account uses the password 'demo1234'. Dates are relative to today so the
dashboards always show a realistic mix of on-time, late and expiring items.
"""
import random
from datetime import datetime, timedelta

from werkzeug.security import generate_password_hash

import app as core

PASSWORD = "demo1234"
RESTAURANTS = ["Pizza Hut Ba Dinh", "Pizza Hut Cau Giay", "Pizza Hut Hoan Kiem", "Pizza Hut Hai Ba Trung"]
ROLES = [("Crew", "crew"), ("Shift Leader", "shift_leader"), ("Restaurant Manager", "manager"),
         ("HR Officer", "hr"), ("Area Manager", "area")]
STATIONS = ["Cashier", "Dough", "Oven", "Delivery", "Dining service"]
COURSES = {  # title: (category, pass_mark, lesson, [(question, a, b, c, correct)])
    "Orientation": ("Onboarding", 70, "Company values, uniform rules, shift basics and who to ask for help.",
        [("Who do you ask first when unsure about a task?", "Your shift leader", "A customer", "Nobody", "a"),
         ("Uniform must be worn:", "Only on busy days", "On every shift", "Only in the kitchen", "b"),
         ("Arriving late should be reported to:", "Your shift leader before the shift", "No one", "A colleague after the shift", "a")]),
    "Food safety": ("Compliance", 80, "Hand washing, cross-contamination, temperature control and allergen handling.",
        [("Hands must be washed:", "Once per shift", "Before food work and after breaks or touching waste", "Only when visibly dirty", "b"),
         ("Raw and cooked food should be:", "Stored together", "Kept separate", "Mixed for speed", "b"),
         ("If you have stomach illness you should:", "Work normally", "Tell your manager and stay away from food", "Wear gloves only", "b")]),
    "Customer service": ("Service", 70, "Greeting guests, handling complaints calmly and confirming orders.",
        [("A guest complains. First step?", "Listen and apologise", "Ignore", "Argue", "a"),
         ("Confirming the order back to the guest:", "Wastes time", "Prevents mistakes", "Is optional", "b"),
         ("Guests should be greeted:", "Within a few seconds, with a smile", "After they ask", "Never", "a")]),
    "Cashier basics": ("Station", 70, "Opening the till, taking payments, refunds and end-of-shift counting.",
        [("Refunds need:", "Manager approval", "Nothing", "A verbal request", "a"),
         ("The till is counted:", "At end of shift with a witness", "Never", "Once a week", "a"),
         ("Card payments are confirmed by:", "The receipt and terminal approval", "Guessing", "Guest word only", "a")]),
    "Dough station": ("Station", 70, "Weighing, proofing times and safe handling of dough.",
        [("Dough is proofed:", "For the time in the recipe", "As long as you like", "Not at all", "a"),
         ("Flour dust is a risk because:", "It is a slip and dust hazard", "It is expensive", "It is cold", "a"),
         ("Dough is weighed:", "To keep portions consistent", "For fun", "Never", "a")]),
    "Oven station": ("Station", 70, "Oven temperatures, timers, peel use and burn prevention.",
        [("Hot trays are handled with:", "Bare hands", "Heat-protective gloves", "A wet cloth", "b"),
         ("A pizza leaves the oven when:", "The timer and visual check agree", "The phone rings", "Anytime", "a"),
         ("Spills near the oven are:", "Cleaned immediately", "Ignored", "Covered", "a")]),
    "Delivery safety": ("Station", 70, "Safe riding, bag hygiene, order checks and handover to guests.",
        [("A helmet is worn:", "Always while riding", "Only on highways", "Never", "a"),
         ("Delivery bags are:", "Cleaned and kept sealed", "Left open", "Shared with personal items", "a"),
         ("On arrival you:", "Check the order and name", "Leave it at the door", "Skip checks", "a")]),
    "Dining service basics": ("Station", 70, "Table service flow, clearing and keeping the dining area safe.",
        [("Wet floors need:", "A warning sign", "Nothing", "A chair", "a"),
         ("Tables are cleared:", "Promptly after guests leave", "At closing only", "Never", "a"),
         ("Allergy questions are:", "Passed to the kitchen exactly", "Guessed", "Ignored", "a")]),
}
ROLE_COURSES = ["Orientation", "Food safety", "Customer service"]
STATION_REQ = {  # station: (courses, skill)
    "Cashier": (["Customer service", "Cashier basics"], "Cashier practical"),
    "Dough": (["Food safety", "Dough station"], "Dough practical"),
    "Oven": (["Food safety", "Oven station"], "Oven practical"),
    "Delivery": (["Delivery safety"], "Delivery practical"),
    "Dining service": (["Customer service", "Dining service basics"], "Service practical"),
}
STATION_COURSE = {"Cashier": "Cashier basics", "Dough": "Dough station", "Oven": "Oven station",
                  "Delivery": "Delivery safety", "Dining service": "Dining service basics"}
CHECKLIST = [("Sign contract and policies", 1), ("Hand in health certificate", 3), ("Uniform and hygiene briefing", 3),
             ("Safety walk-through", 5), ("Shadow shift with trainer", 7), ("Meet team and shift schedule", 10)]
FIRST = ["An", "Binh", "Chi", "Dung", "Giang", "Ha", "Hieu", "Khanh", "Lan", "Minh", "Nam", "Nga", "Phuc", "Quan", "Son", "Thao", "Trang", "Tu", "Vy", "Yen"]
LAST = ["Nguyen", "Tran", "Le", "Pham", "Hoang", "Vu", "Dang", "Bui", "Do", "Ngo"]


def at(day, hour=9):
    return datetime(day.year, day.month, day.day, hour, 0, 0).strftime("%Y-%m-%d %H:%M:%S")


def main():
    rnd = random.Random(42)
    core.reset_data()   # SQLite: new file; PostgreSQL (DATABASE_URL set): TRUNCATE all tables
    with core.app.app_context():
        db = core.get_db()
        t = core.today()
        pw = generate_password_hash(PASSWORD)
        for name in RESTAURANTS:
            db.execute("INSERT INTO restaurant (name, area) VALUES (?, 'Hanoi (synthetic demo)')", (name,))
        for name, access in ROLES:
            db.execute("INSERT INTO role (name, access) VALUES (?,?)", (name, access))
        role_id = {n: i for i, (n, _) in enumerate(ROLES, start=1)}
        for s in STATIONS:
            db.execute("INSERT INTO station (name) VALUES (?)", (s,))
        db.execute("INSERT INTO compliance_type (name, warn_days) VALUES ('Health certificate', 30)")
        db.execute("INSERT INTO compliance_type (name, warn_days) VALUES ('Food-safety training', 30)")
        course_id, version_id = {}, {}
        for title, (cat, pm, lesson, qs) in COURSES.items():
            course_id[title] = db.execute("INSERT INTO course (title, category) VALUES (?,?) RETURNING course_id", (title, cat)).fetchone()["course_id"]
            version_id[title] = db.execute("INSERT INTO course_version (course_id, version_no, pass_mark, content) VALUES (?,1,?,?) "
                                           "RETURNING version_id", (course_id[title], pm, lesson)).fetchone()["version_id"]
            for q in qs:
                db.execute("INSERT INTO quiz_question (version_id, text, option_a, option_b, option_c, correct) VALUES (?,?,?,?,?,?)",
                           (version_id[title], *q))
        for rname in ("Crew", "Shift Leader"):
            for title in ROLE_COURSES:
                db.execute("INSERT INTO role_course (role_id, course_id) VALUES (?,?)", (role_id[rname], course_id[title]))
            for text, due in CHECKLIST:
                db.execute("INSERT INTO checklist_template (role_id, item_text, due_days) VALUES (?,?,?)", (role_id[rname], text, due))
        db.execute("INSERT INTO checklist_template (role_id, item_text, due_days) VALUES (?,?,12)",
                   (role_id["Shift Leader"], "Closing procedure briefing"))
        station_id = {n: i for i, n in enumerate(STATIONS, start=1)}
        for st, (cs, skill) in STATION_REQ.items():
            for c in cs:
                db.execute("INSERT INTO station_requirement (station_id, course_id) VALUES (?,?)", (station_id[st], course_id[c]))
            db.execute("INSERT INTO station_requirement (station_id, skill_name) VALUES (?,?)", (station_id[st], skill))

        seq = [0]

        def add_emp(email, name, role, rid, start, status):
            seq[0] += 1
            eid = f"PH{seq[0]:04d}"
            db.execute("INSERT INTO employee (employee_id, full_name, email, password_hash, role_id, restaurant_id, start_date, status) "
                       "VALUES (?,?,?,?,?,?,?,?)", (eid, name, email, pw, role_id[role], rid, start.isoformat(), status))
            return eid

        def rname():
            return f"{rnd.choice(LAST)} {rnd.choice(FIRST)}"

        add_emp("hr@demo.test", "Demo HR Officer", "HR Officer", None, t - timedelta(days=700), "active")
        add_emp("area@demo.test", "Demo Area Manager", "Area Manager", None, t - timedelta(days=900), "active")
        staff = []  # (eid, rid, role, start)
        managers = {}
        leaders = {}
        for r_index, _ in enumerate(RESTAURANTS, start=1):
            m = add_emp(f"mgr{r_index}@demo.test", rname(), "Restaurant Manager", r_index, t - timedelta(days=rnd.randint(300, 800)), "active")
            managers[r_index] = m
            leaders[r_index] = []
            for tag in ("a", "b"):
                start = t - timedelta(days=rnd.randint(60, 400))
                e = add_emp(f"sl{r_index}{tag}@demo.test", rname(), "Shift Leader", r_index, start, "active")
                leaders[r_index].append(e)
                staff.append((e, r_index, "Shift Leader", start))
            for k in range(7):
                start = t - timedelta(days=rnd.randint(3, 150))
                e = add_emp(f"crew{r_index}{chr(97 + k)}@demo.test", rname(), "Crew", r_index, start,
                            "onboarding" if (t - start).days < 30 else "active")
                staff.append((e, r_index, "Crew", start))
        # onboarding plans (checklist + auto-enrolment) through the real business function
        for eid, *_ in staff:
            core.generate_plan(db, eid)
        db.execute("DELETE FROM notification")  # welcome messages are not part of the demo history

        for eid, rid, role, start in staff:
            diligent = rnd.random() < 0.7
            signers = [managers[rid]] + leaders[rid]
            signers = [s for s in signers if s != eid]
            # checklist sign-offs
            for it in db.execute("SELECT i.*, ct.due_days FROM employee_checklist_item i JOIN checklist_template ct "
                                 "ON ct.template_id=i.template_id WHERE i.employee_id=?", (eid,)).fetchall():
                delay = rnd.randint(0, 3) if diligent else rnd.randint(2, 14)
                done_on = start + timedelta(days=it["due_days"] + delay)
                skip = (not diligent) and rnd.random() < 0.25
                if done_on <= t and not skip:
                    db.execute("UPDATE employee_checklist_item SET status='done', signed_by=?, signed_at=? WHERE item_id=?",
                               (rnd.choice(signers), at(done_on), it["item_id"]))
            # choose station interests and enrol in the station courses
            chosen = rnd.sample(STATIONS, rnd.randint(1, 3))
            for st in chosen:
                core.enrol_employee(db, eid, course_id[STATION_COURSE[st]])
            completed_on = {}
            for en in db.execute("SELECT e.*, v.pass_mark, c.title FROM enrolment e JOIN course_version v ON v.version_id=e.version_id "
                                 "JOIN course c ON c.course_id=v.course_id WHERE e.employee_id=?", (eid,)).fetchall():
                when = start + timedelta(days=rnd.randint(2, 12 if diligent else 35))
                if when <= t and rnd.random() < (0.9 if diligent else 0.55):
                    if rnd.random() < 0.3:  # a failed first attempt
                        db.execute("INSERT INTO quiz_attempt (enrol_id, score, passed, attempted_at) VALUES (?,?,0,?)",
                                   (en["enrol_id"], rnd.choice([33, 50, 60]), at(when - timedelta(days=1))))
                    db.execute("INSERT INTO quiz_attempt (enrol_id, score, passed, attempted_at) VALUES (?,?,1,?)",
                               (en["enrol_id"], rnd.choice([100, 100, 90, 85]), at(when)))
                    db.execute("UPDATE enrolment SET status='completed', completed_at=? WHERE enrol_id=?", (at(when), en["enrol_id"]))
                    completed_on[en["title"]] = when
                elif when <= t and rnd.random() < 0.4:
                    db.execute("INSERT INTO quiz_attempt (enrol_id, score, passed, attempted_at) VALUES (?,?,0,?)",
                               (en["enrol_id"], 50, at(when)))
                    db.execute("UPDATE enrolment SET status='in_progress' WHERE enrol_id=?", (en["enrol_id"],))
            # practical sign-offs and certification through the real rule
            for st in chosen:
                courses_needed, skill = STATION_REQ[st]
                if all(c in completed_on for c in courses_needed) and rnd.random() < 0.75:
                    base = max(completed_on[c] for c in courses_needed)
                    when = base + timedelta(days=rnd.randint(1, 10))
                    if when > t:
                        continue
                    signer = rnd.choice(signers)
                    if rnd.random() < 0.2:
                        db.execute("INSERT INTO skill_signoff (employee_id, station_id, skill_name, result, signed_by, signed_at) "
                                   "VALUES (?,?,?,'more_practice',?,?)", (eid, station_id[st], skill, signer, at(when - timedelta(days=1))))
                    db.execute("INSERT INTO skill_signoff (employee_id, station_id, skill_name, result, signed_by, signed_at) "
                               "VALUES (?,?,?,'pass',?,?)", (eid, station_id[st], skill, signer, at(when)))
                    met, total, _ = core.requirement_status(db, eid, station_id[st])
                    if met == total:
                        db.execute("INSERT OR IGNORE INTO station_certification (employee_id, station_id, awarded_at) VALUES (?,?,?)",
                                   (eid, station_id[st], at(when)))
            # day-14 survey
            if (t - start).days >= 14 and role == "Crew" and rnd.random() < 0.45:
                db.execute("INSERT INTO survey_response (employee_id, rating, comment, submitted_at) VALUES (?,?,?,?)",
                           (eid, rnd.choice([3, 4, 4, 5, 5, 2]), "", at(start + timedelta(days=14))))

        # compliance records for every restaurant employee (some expiring, some expired, a few missing)
        for row in db.execute("SELECT e.employee_id, e.start_date FROM employee e WHERE e.restaurant_id IS NOT NULL").fetchall():
            start = core.d(row["start_date"])
            for type_id in (1, 2):
                roll = rnd.random()
                if roll < 0.07 and (t - start).days > core.GRACE_DAYS:
                    continue  # missing
                if roll < 0.30:  # expiring soon or already expired
                    expires = t + timedelta(days=rnd.randint(-25, 28))
                    issued = expires - timedelta(days=365)
                else:
                    issued = max(start - timedelta(days=rnd.randint(0, 30)), t - timedelta(days=300))
                    expires = issued + timedelta(days=365)
                db.execute("INSERT INTO compliance_record (employee_id, type_id, issued_on, expires_on, file_ref) VALUES (?,?,?,?,?)",
                           (row["employee_id"], type_id, issued.isoformat(), expires.isoformat(), "demo-file"))
        core.audit(db, "seed_database", "system", "synthetic demo data", actor="system")
        db.commit()
        created = core.daily_check(db)
        n = db.execute("SELECT COUNT(*) c FROM employee").fetchone()["c"]
        print(f"Seeded {n} employees, {created} reminders. Log in with any *@demo.test account, password '{PASSWORD}'.")


if __name__ == "__main__":
    main()
