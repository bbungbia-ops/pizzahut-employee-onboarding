PRAGMA foreign_keys = ON;

CREATE TABLE restaurant (
  restaurant_id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  area TEXT
);

CREATE TABLE role (
  role_id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  access TEXT NOT NULL CHECK (access IN ('crew','shift_leader','manager','hr','area'))
);

CREATE TABLE employee (
  employee_id TEXT PRIMARY KEY,
  full_name TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role_id INTEGER NOT NULL REFERENCES role(role_id),
  restaurant_id INTEGER REFERENCES restaurant(restaurant_id),
  start_date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'onboarding' CHECK (status IN ('onboarding','active','inactive'))
);

CREATE TABLE station (
  station_id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE
);

CREATE TABLE course (
  course_id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL UNIQUE,
  category TEXT NOT NULL
);

CREATE TABLE course_version (
  version_id INTEGER PRIMARY KEY AUTOINCREMENT,
  course_id INTEGER NOT NULL REFERENCES course(course_id),
  version_no INTEGER NOT NULL,
  pass_mark INTEGER NOT NULL CHECK (pass_mark BETWEEN 0 AND 100),
  content TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  UNIQUE (course_id, version_no)
);

CREATE TABLE quiz_question (
  question_id INTEGER PRIMARY KEY AUTOINCREMENT,
  version_id INTEGER NOT NULL REFERENCES course_version(version_id),
  text TEXT NOT NULL,
  option_a TEXT NOT NULL,
  option_b TEXT NOT NULL,
  option_c TEXT NOT NULL,
  correct TEXT NOT NULL CHECK (correct IN ('a','b','c'))
);

CREATE TABLE role_course (
  role_id INTEGER NOT NULL REFERENCES role(role_id),
  course_id INTEGER NOT NULL REFERENCES course(course_id),
  PRIMARY KEY (role_id, course_id)
);

CREATE TABLE station_requirement (
  req_id INTEGER PRIMARY KEY AUTOINCREMENT,
  station_id INTEGER NOT NULL REFERENCES station(station_id),
  course_id INTEGER REFERENCES course(course_id),
  skill_name TEXT,
  CHECK (course_id IS NOT NULL OR skill_name IS NOT NULL)
);

CREATE TABLE checklist_template (
  template_id INTEGER PRIMARY KEY AUTOINCREMENT,
  role_id INTEGER NOT NULL REFERENCES role(role_id),
  item_text TEXT NOT NULL,
  due_days INTEGER NOT NULL CHECK (due_days >= 0)
);

CREATE TABLE employee_checklist_item (
  item_id INTEGER PRIMARY KEY AUTOINCREMENT,
  employee_id TEXT NOT NULL REFERENCES employee(employee_id),
  template_id INTEGER NOT NULL REFERENCES checklist_template(template_id),
  due_date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done')),
  signed_by TEXT REFERENCES employee(employee_id),
  signed_at TEXT,
  UNIQUE (employee_id, template_id),
  CHECK (signed_by IS NULL OR signed_by <> employee_id)
);

CREATE TABLE enrolment (
  enrol_id INTEGER PRIMARY KEY AUTOINCREMENT,
  employee_id TEXT NOT NULL REFERENCES employee(employee_id),
  version_id INTEGER NOT NULL REFERENCES course_version(version_id),
  status TEXT NOT NULL DEFAULT 'not_started' CHECK (status IN ('not_started','in_progress','completed')),
  completed_at TEXT,
  UNIQUE (employee_id, version_id)
);

CREATE TABLE quiz_attempt (
  attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
  enrol_id INTEGER NOT NULL REFERENCES enrolment(enrol_id),
  score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
  passed INTEGER NOT NULL,
  attempted_at TEXT NOT NULL
);

CREATE TABLE skill_signoff (
  signoff_id INTEGER PRIMARY KEY AUTOINCREMENT,
  employee_id TEXT NOT NULL REFERENCES employee(employee_id),
  station_id INTEGER NOT NULL REFERENCES station(station_id),
  skill_name TEXT NOT NULL,
  result TEXT NOT NULL CHECK (result IN ('pass','more_practice')),
  signed_by TEXT NOT NULL REFERENCES employee(employee_id),
  signed_at TEXT NOT NULL,
  CHECK (signed_by <> employee_id)
);

CREATE TABLE station_certification (
  cert_id INTEGER PRIMARY KEY AUTOINCREMENT,
  employee_id TEXT NOT NULL REFERENCES employee(employee_id),
  station_id INTEGER NOT NULL REFERENCES station(station_id),
  awarded_at TEXT NOT NULL,
  UNIQUE (employee_id, station_id)
);

CREATE TABLE compliance_type (
  type_id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  warn_days INTEGER NOT NULL DEFAULT 30
);

CREATE TABLE compliance_record (
  record_id INTEGER PRIMARY KEY AUTOINCREMENT,
  employee_id TEXT NOT NULL REFERENCES employee(employee_id),
  type_id INTEGER NOT NULL REFERENCES compliance_type(type_id),
  issued_on TEXT NOT NULL,
  expires_on TEXT NOT NULL,
  file_ref TEXT,
  CHECK (expires_on > issued_on)
);

CREATE TABLE notification (
  notif_id INTEGER PRIMARY KEY AUTOINCREMENT,
  employee_id TEXT NOT NULL REFERENCES employee(employee_id),
  kind TEXT NOT NULL,
  ref_key TEXT NOT NULL,
  message TEXT NOT NULL,
  created_at TEXT NOT NULL,
  is_read INTEGER NOT NULL DEFAULT 0,
  UNIQUE (employee_id, kind, ref_key)
);

CREATE TABLE survey_response (
  response_id INTEGER PRIMARY KEY AUTOINCREMENT,
  employee_id TEXT NOT NULL UNIQUE REFERENCES employee(employee_id),
  rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
  comment TEXT,
  submitted_at TEXT NOT NULL
);

CREATE TABLE audit_log (
  log_id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_id TEXT,
  action TEXT NOT NULL,
  entity TEXT NOT NULL,
  entity_id TEXT,
  logged_at TEXT NOT NULL
);

CREATE INDEX idx_emp_restaurant ON employee(restaurant_id);
CREATE INDEX idx_item_emp ON employee_checklist_item(employee_id);
CREATE INDEX idx_enrol_emp ON enrolment(employee_id);
CREATE INDEX idx_comp_emp ON compliance_record(employee_id, type_id);
