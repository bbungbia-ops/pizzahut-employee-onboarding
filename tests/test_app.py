"""Automated tests (unittest + Flask test client). Run:  python -m unittest discover -s tests -v

Each test is named after the report test case it supports (TC-xx) and uses a small
fixed data set with the date frozen at 2026-06-30, so results are repeatable.
"""
import io
import os
import re
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import app as core  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

PW = "pw12345"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["OUTBOX"] = os.path.join(self.tmp, "outbox.log")
        core.app.config.update(DATABASE=os.path.join(self.tmp, "t.db"), TODAY=date(2026, 6, 30), TESTING=True)
        core.init_db()
        with core.app.app_context():
            db = core.get_db()
            h = generate_password_hash(PW)
            db.execute("INSERT INTO restaurant (name) VALUES ('R1'), ('R2')")
            db.execute("INSERT INTO role (name, access) VALUES ('Crew','crew'),('Shift Leader','shift_leader'),"
                       "('Restaurant Manager','manager'),('HR Officer','hr'),('Area Manager','area')")
            db.execute("INSERT INTO station (name) VALUES ('Oven')")
            db.execute("INSERT INTO compliance_type (name, warn_days) VALUES ('Health certificate',30),('Food-safety training',30)")
            for cid, title, pm in ((1, "Food safety", 80), (2, "Oven station", 70)):
                db.execute("INSERT INTO course (course_id, title, category) VALUES (?,?,?)", (cid, title, "x"))
                db.execute("INSERT INTO course_version (version_id, course_id, version_no, pass_mark, content) VALUES (?,?,1,?,?)",
                           (cid, cid, pm, "lesson"))
                for n in range(5):
                    db.execute("INSERT INTO quiz_question (version_id, text, option_a, option_b, option_c, correct) VALUES (?,?,?,?,?,'a')",
                               (cid, f"Q{n}", "right", "wrong", "wrong"))
            db.execute("INSERT INTO role_course VALUES (1,1)")
            db.execute("INSERT INTO station_requirement (station_id, course_id) VALUES (1,1),(1,2)")
            db.execute("INSERT INTO station_requirement (station_id, skill_name) VALUES (1,'Oven practical')")
            db.execute("INSERT INTO checklist_template (role_id, item_text, due_days) VALUES (1,'Sign contract',1),(1,'Safety walk-through',5)")
            users = [("P-HR", "hr@t.test", 4, None, "2025-01-01"), ("P-AREA", "area@t.test", 5, None, "2025-01-01"),
                     ("P-M1", "m1@t.test", 3, 1, "2025-01-01"), ("P-M2", "m2@t.test", 3, 2, "2025-01-01"),
                     ("P-SL1", "sl1@t.test", 2, 1, "2025-01-01"), ("P-C1", "c1@t.test", 1, 1, "2026-06-01"),
                     ("P-C3", "c3@t.test", 1, 1, "2026-06-01"), ("P-C2", "c2@t.test", 1, 2, "2026-06-01")]
            for eid, mail, role, rid, start in users:
                db.execute("INSERT INTO employee VALUES (?,?,?,?,?,?,?,?)",
                           (eid, eid, mail, h, role, rid, start, "active" if role > 2 else "onboarding"))
            for eid in ("P-C1", "P-C3", "P-C2"):
                core.generate_plan(db, eid)
            db.commit()

    def client(self, email=None):
        c = core.app.test_client()
        if email:
            r = c.get("/login")
            tok = re.search(r'name="csrf_token" value="([^"]+)"', r.get_data(as_text=True)).group(1)
            resp = c.post("/login", data={"email": email, "password": PW, "csrf_token": tok})
            self.assertEqual(resp.status_code, 302, "login failed")
        return c

    def post(self, c, url, **data):
        with c.session_transaction() as s:
            s.setdefault("csrf", "tok")
            data["csrf_token"] = s["csrf"]
        return c.post(url, data=data)

    def q(self, sql, *args):
        with core.app.app_context():
            return core.get_db().execute(sql, args).fetchall()

    def answers(self, version_id, right):
        qs = self.q("SELECT question_id FROM quiz_question WHERE version_id=? ORDER BY question_id", version_id)
        return {f"q_{x['question_id']}": ("a" if i < right else "b") for i, x in enumerate(qs)}


class TestAccess(Base):
    def test_tc01_login_success_and_failure(self):
        c = core.app.test_client()
        tok = re.search(r'value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
        bad = c.post("/login", data={"email": "c1@t.test", "password": "nope", "csrf_token": tok})
        self.assertEqual(bad.status_code, 200)
        self.assertIn("Wrong email or password", bad.get_data(as_text=True))
        self.assertEqual(self.client("c1@t.test").get("/me").status_code, 200)

    def test_tc02_role_pages_blocked(self):
        crew = self.client("c1@t.test")
        for url in ("/hr", "/hr/employees", "/cluster", "/audit", "/dashboard", "/team", "/report/completion"):
            self.assertEqual(crew.get(url).status_code, 403, url)
        area = self.client("area@t.test")
        self.assertEqual(area.get("/cluster").status_code, 200)
        self.assertEqual(self.post(area, "/hr/employees/new", employee_id="X").status_code, 403)
        self.assertEqual(self.client().get("/me").status_code, 302)  # anonymous goes to login

    def test_tc03_restaurant_scoping(self):
        m2 = self.client("m2@t.test")
        self.assertEqual(m2.get("/team/P-C1").status_code, 403)       # store 1 employee, store 2 manager
        self.assertEqual(self.client("m1@t.test").get("/team/P-C1").status_code, 200)
        item = self.q("SELECT item_id FROM employee_checklist_item WHERE employee_id='P-C1' LIMIT 1")[0]["item_id"]
        self.assertEqual(self.post(m2, f"/signoff/item/{item}").status_code, 403)
        self.assertEqual(self.q("SELECT status FROM employee_checklist_item WHERE item_id=?", item)[0]["status"], "pending")

    def test_tc10_csrf_required(self):
        c = self.client("hr@t.test")
        r = c.post("/hr/employees/new", data={"employee_id": "Z"})
        self.assertEqual(r.status_code, 400)

    def test_tc15_inactive_user_cannot_login(self):
        with core.app.app_context():
            db = core.get_db()
            db.execute("UPDATE employee SET status='inactive' WHERE employee_id='P-C1'")
            db.commit()
        c = core.app.test_client()
        tok = re.search(r'value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
        r = c.post("/login", data={"email": "c1@t.test", "password": PW, "csrf_token": tok})
        self.assertEqual(r.status_code, 200)


class TestEmployees(Base):
    def test_tc04_create_generates_plan_and_rejects_duplicates(self):
        hr = self.client("hr@t.test")
        r = self.post(hr, "/hr/employees/new", employee_id="N-1", full_name="New One", email="n1@t.test",
                      role="Crew", restaurant="R1", start_date="2026-06-29")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(len(self.q("SELECT * FROM employee_checklist_item WHERE employee_id='N-1'")), 2)
        dues = [x["due_date"] for x in self.q("SELECT due_date FROM employee_checklist_item WHERE employee_id='N-1' ORDER BY due_date")]
        self.assertEqual(dues, ["2026-06-30", "2026-07-04"])
        self.assertEqual(len(self.q("SELECT * FROM enrolment WHERE employee_id='N-1'")), 1)
        before = self.q("SELECT COUNT(*) c FROM employee")[0]["c"]
        dup = self.post(hr, "/hr/employees/new", employee_id="N-1", full_name="Again", email="n2@t.test",
                        role="Crew", restaurant="R1", start_date="2026-06-29")
        self.assertEqual(dup.status_code, 302)
        self.assertEqual(self.q("SELECT COUNT(*) c FROM employee")[0]["c"], before)
        dup_mail = self.post(hr, "/hr/employees/new", employee_id="N-9", full_name="Mail", email="n1@t.test",
                             role="Crew", restaurant="R1", start_date="2026-06-29")
        self.assertEqual(self.q("SELECT COUNT(*) c FROM employee")[0]["c"], before)

    def test_tc04b_csv_import_reports_row_numbers(self):
        hr = self.client("hr@t.test")
        csv_text = ("employee_id,full_name,email,role,restaurant,start_date\n"
                    "I-1,Good One,i1@t.test,Crew,R1,2026-06-20\n"
                    "I-2,Bad Date,i2@t.test,Crew,R1,20/06/2026\n"
                    "I-3,Bad Role,i3@t.test,Chef,R1,2026-06-20\n"
                    "I-1,Dup,i4@t.test,Crew,R1,2026-06-20\n")
        with hr.session_transaction() as s:
            s.setdefault("csrf", "tok"); tok = s["csrf"]
        r = hr.post("/hr/employees/import", data={"csrf_token": tok, "file": (io.BytesIO(csv_text.encode()), "x.csv")},
                    content_type="multipart/form-data")
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("1 employee(s) created", html)
        self.assertIn("3 row(s) rejected", html)
        for row_no in ("<td>3</td>", "<td>4</td>", "<td>5</td>"):
            self.assertIn(row_no, html)
        self.assertEqual(len(self.q("SELECT * FROM employee WHERE employee_id='I-1'")), 1)

    def test_tc05_no_duplicate_enrolment(self):
        before = len(self.q("SELECT * FROM enrolment WHERE employee_id='P-C1'"))
        hr = self.client("hr@t.test")
        self.post(hr, "/enrol", employee_id="P-C1", course_id="1")  # already auto-enrolled
        self.assertEqual(len(self.q("SELECT * FROM enrolment WHERE employee_id='P-C1'")), before)
        self.post(hr, "/enrol", employee_id="P-C1", course_id="2")
        self.assertEqual(len(self.q("SELECT * FROM enrolment WHERE employee_id='P-C1'")), before + 1)
        self.post(hr, "/enrol", employee_id="P-C1", course_id="2")
        self.assertEqual(len(self.q("SELECT * FROM enrolment WHERE employee_id='P-C1'")), before + 1)


class TestTrainingRules(Base):
    def enrol_id(self, emp, course):
        return self.q("SELECT e.enrol_id FROM enrolment e JOIN course_version v ON v.version_id=e.version_id "
                      "WHERE e.employee_id=? AND v.course_id=?", emp, course)[0]["enrol_id"]

    def test_tc06_quiz_pass_mark_and_attempt_limit(self):
        c = self.client("c1@t.test")
        eid = self.enrol_id("P-C1", 1)                      # Food safety, pass mark 80
        self.post(c, f"/course/{eid}/quiz", **self.answers(1, 3))   # 3/5 = 60
        a = self.q("SELECT score, passed FROM quiz_attempt WHERE enrol_id=?", eid)
        self.assertEqual((a[0]["score"], a[0]["passed"]), (60, 0))
        self.assertNotEqual(self.q("SELECT status FROM enrolment WHERE enrol_id=?", eid)[0]["status"], "completed")
        self.post(c, f"/course/{eid}/quiz", **self.answers(1, 3))
        self.post(c, f"/course/{eid}/quiz", **self.answers(1, 3))
        self.post(c, f"/course/{eid}/quiz", **self.answers(1, 5))   # 4th attempt must be blocked
        self.assertEqual(len(self.q("SELECT * FROM quiz_attempt WHERE enrol_id=?", eid)), core.MAX_ATTEMPTS)
        self.assertNotEqual(self.q("SELECT status FROM enrolment WHERE enrol_id=?", eid)[0]["status"], "completed")

    def test_tc06b_passing_completes_course_and_blocks_retake(self):
        c = self.client("c1@t.test")
        eid = self.enrol_id("P-C1", 1)
        self.post(c, f"/course/{eid}/quiz", **self.answers(1, 4))   # 80 = pass mark
        self.assertEqual(self.q("SELECT status FROM enrolment WHERE enrol_id=?", eid)[0]["status"], "completed")
        self.post(c, f"/course/{eid}/quiz", **self.answers(1, 5))
        self.assertEqual(len(self.q("SELECT * FROM quiz_attempt WHERE enrol_id=?", eid)), 1)

    def test_tc06c_cannot_take_someone_elses_quiz(self):
        eid = self.enrol_id("P-C2", 1)
        r = self.post(self.client("c1@t.test"), f"/course/{eid}/quiz", **self.answers(1, 5))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(self.q("SELECT * FROM quiz_attempt WHERE enrol_id=?", eid)), 0)

    def test_tc07_certification_needs_every_requirement(self):
        hr = self.client("hr@t.test")
        self.post(hr, "/enrol", employee_id="P-C1", course_id="2")
        c = self.client("c1@t.test")
        self.post(c, f"/course/{self.enrol_id('P-C1', 1)}/quiz", **self.answers(1, 5))
        self.post(c, f"/course/{self.enrol_id('P-C1', 2)}/quiz", **self.answers(2, 5))
        self.assertEqual(len(self.q("SELECT * FROM station_certification")), 0)       # courses alone are not enough
        sl = self.client("sl1@t.test")
        self.post(sl, "/signoff/skill", employee_id="P-C1", station_id="1", skill_name="Oven practical", result="more_practice")
        self.assertEqual(len(self.q("SELECT * FROM station_certification")), 0)
        self.post(sl, "/signoff/skill", employee_id="P-C1", station_id="1", skill_name="Oven practical", result="pass")
        self.assertEqual(len(self.q("SELECT * FROM station_certification WHERE employee_id='P-C1'")), 1)
        self.post(sl, "/signoff/skill", employee_id="P-C1", station_id="1", skill_name="Oven practical", result="pass")
        self.assertEqual(len(self.q("SELECT * FROM station_certification WHERE employee_id='P-C1'")), 1)  # still exactly one

    def test_tc07b_skill_signoff_without_courses_gives_no_certificate(self):
        sl = self.client("sl1@t.test")
        self.post(sl, "/signoff/skill", employee_id="P-C1", station_id="1", skill_name="Oven practical", result="pass")
        self.assertEqual(len(self.q("SELECT * FROM station_certification")), 0)

    def test_tc11_signoff_rules(self):
        sl = self.client("sl1@t.test")
        self.assertEqual(self.post(sl, "/signoff/skill", employee_id="P-SL1", station_id="1",
                                   skill_name="Oven practical", result="pass").status_code, 403)   # not for yourself
        self.assertEqual(self.post(sl, "/signoff/skill", employee_id="P-C1", station_id="1",
                                   skill_name="Invented skill", result="pass").status_code, 400)
        self.assertEqual(self.post(sl, "/signoff/skill", employee_id="P-C2", station_id="1",
                                   skill_name="Oven practical", result="pass").status_code, 403)   # other restaurant
        item = self.q("SELECT item_id FROM employee_checklist_item WHERE employee_id='P-C1' LIMIT 1")[0]["item_id"]
        self.assertEqual(self.post(sl, f"/signoff/item/{item}").status_code, 302)
        row = self.q("SELECT status, signed_by FROM employee_checklist_item WHERE item_id=?", item)[0]
        self.assertEqual((row["status"], row["signed_by"]), ("done", "P-SL1"))

    def test_tc12_new_version_keeps_history(self):
        c = self.client("c1@t.test")
        eid = self.enrol_id("P-C1", 1)
        self.post(c, f"/course/{eid}/quiz", **self.answers(1, 5))
        hr = self.client("hr@t.test")
        self.post(hr, "/hr/courses/1/version", pass_mark="90", content="new lesson")
        versions = self.q("SELECT version_no, active FROM course_version WHERE course_id=1 ORDER BY version_no")
        self.assertEqual([(v["version_no"], v["active"]) for v in versions], [(1, 0), (2, 1)])
        self.assertEqual(self.q("SELECT v.version_no FROM enrolment e JOIN course_version v ON v.version_id=e.version_id "
                                "WHERE e.enrol_id=?", eid)[0]["version_no"], 1)      # history keeps v1
        self.post(hr, "/hr/employees/new", employee_id="N-7", full_name="New Seven", email="n7@t.test",
                  role="Crew", restaurant="R1", start_date="2026-06-29")
        self.assertEqual(self.q("SELECT v.version_no FROM enrolment e JOIN course_version v ON v.version_id=e.version_id "
                                "WHERE e.employee_id='N-7'")[0]["version_no"], 2)    # new hires get v2


class TestCompliance(Base):
    def add(self, emp, type_id, issued, expires):
        hr = self.client("hr@t.test")
        return self.post(hr, "/hr/compliance/add", employee_id=emp, type_id=str(type_id), issued_on=issued, expires_on=expires, file_ref="f")

    def status(self, emp, type_name):
        with core.app.app_context():
            rows = core.compliance_rows(core.get_db())
        return next((r["status"] for r in rows if r["employee_id"] == emp and r["type"] == type_name), None)

    def test_tc08_status_rules(self):
        self.add("P-M1", 1, "2025-07-15", "2026-07-15")   # 15 days left -> due soon
        self.add("P-M1", 2, "2025-05-01", "2026-06-15")   # expired
        self.add("P-SL1", 1, "2026-01-01", "2027-01-01")  # valid
        self.assertEqual(self.status("P-M1", "Health certificate"), "due_soon")
        self.assertEqual(self.status("P-M1", "Food-safety training"), "overdue")
        self.assertEqual(self.status("P-SL1", "Health certificate"), "valid")
        self.assertEqual(self.status("P-SL1", "Food-safety training"), "missing")

    def test_tc08b_grace_period_for_new_hires(self):
        with core.app.app_context():
            db = core.get_db()
            db.execute("UPDATE employee SET start_date='2026-06-25' WHERE employee_id='P-C1'")
            db.commit()
        self.assertIsNone(self.status("P-C1", "Health certificate"))     # 5 days in: not yet missing
        self.assertEqual(self.status("P-C3", "Health certificate"), "missing")   # 29 days in

    def test_tc08c_invalid_dates_rejected(self):
        before = len(self.q("SELECT * FROM compliance_record"))
        self.add("P-M1", 1, "2026-06-10", "2026-06-10")
        self.add("P-M1", 1, "not-a-date", "2026-06-10")
        self.add("NOPE", 1, "2026-01-01", "2027-01-01")
        self.assertEqual(len(self.q("SELECT * FROM compliance_record")), before)

    def test_tc09_daily_check_is_idempotent(self):
        self.add("P-M1", 2, "2025-05-01", "2026-06-15")
        with core.app.app_context():
            db = core.get_db()
            first = core.daily_check(db)
            second = core.daily_check(db)
        self.assertGreater(first, 0)
        self.assertEqual(second, 0)
        msgs = self.q("SELECT * FROM notification WHERE kind='compliance_overdue' AND employee_id='P-M1'")
        self.assertEqual(len(msgs), 1)

    def test_tc14_export_matches_screen(self):
        self.add("P-M1", 2, "2025-05-01", "2026-06-15")
        m1 = self.client("m1@t.test")
        csv_rows = m1.get("/export/compliance.csv").get_data(as_text=True).strip().splitlines()
        with core.app.app_context():
            expected = len(core.compliance_rows(core.get_db(), 1))
        self.assertEqual(len(csv_rows) - 1, expected)
        self.assertEqual(self.client("c1@t.test").get("/export/compliance.csv").status_code, 403)


class TestKpis(Base):
    def test_tc13_kpi_formulas(self):
        with core.app.app_context():
            db = core.get_db()
            # C1 finishes the checklist inside 14 days, C3 does not; C1 certified 10 days after start
            db.execute("UPDATE employee_checklist_item SET status='done', signed_by='P-M1', signed_at='2026-06-05 09:00:00' "
                       "WHERE employee_id='P-C1'")
            db.execute("INSERT INTO station_certification (employee_id, station_id, awarded_at) VALUES ('P-C1',1,'2026-06-11 09:00:00')")
            for emp in ("P-M1", "P-SL1", "P-C1"):
                for t in (1, 2):
                    db.execute("INSERT INTO compliance_record (employee_id, type_id, issued_on, expires_on) VALUES (?,?,?,?)",
                               (emp, t, "2026-01-01", "2027-01-01"))
            db.commit()
            k = core.kpis(db, 1)
        self.assertEqual((k["kpi1_n"], k["kpi1_done"]), (2, 1))       # only C1 and C3 have checklists; 1 of 2
        self.assertAlmostEqual(k["kpi1_rate"], 0.5)
        self.assertEqual((k["kpi2_n"], k["kpi2_days"]), (1, 10))
        self.assertEqual((k["kpi3_n"], k["kpi3_flagged"]), (4, 1))     # C3 has no compliance records
        self.assertAlmostEqual(k["kpi3_rate"], 0.25)

    def test_dashboards_load_for_each_role(self):
        for email, urls in {"m1@t.test": ["/dashboard", "/matrix", "/compliance"], "area@t.test": ["/cluster", "/dashboard"],
                            "hr@t.test": ["/hr", "/cluster", "/report/completion", "/audit"], "sl1@t.test": ["/team", "/matrix"]}.items():
            c = self.client(email)
            for u in urls:
                self.assertEqual(c.get(u).status_code, 200, f"{email} {u}")


class TestSurvey(Base):
    def test_tc16_survey_after_day_14_once(self):
        c = self.client("c1@t.test")                                   # start 2026-06-01, today 06-30 -> day 29
        self.assertEqual(c.get("/survey").status_code, 200)
        self.post(c, "/survey", rating="4", comment="ok")
        self.post(c, "/survey", rating="5", comment="again")
        rows = self.q("SELECT rating FROM survey_response WHERE employee_id='P-C1'")
        self.assertEqual([r["rating"] for r in rows], [4])
        with core.app.app_context():
            db = core.get_db()
            db.execute("UPDATE employee SET start_date='2026-06-25' WHERE employee_id='P-C3'")
            db.commit()
        self.assertEqual(self.client("c3@t.test").get("/survey").status_code, 302)


if __name__ == "__main__":
    unittest.main()
