# Onboarding & Training Management System (INS3282 Capstone Project II, Topic 1)

A web-based MIS for restaurant onboarding and training: role-based checklists, courses and quizzes,
station certification with practical sign-off, compliance expiry tracking, and dashboards for
restaurant managers, HR and area managers.

**All data is synthetic.** This is a constructed case, not an official Pizza Hut system.

## Run locally (3 commands)
```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python seed.py            # creates onboarding.db with synthetic demo data
flask --app app run       # open http://127.0.0.1:5000
```
Run the automated tests: `python -m unittest discover -s tests -v`
Run the daily reminder job: `flask --app app daily-check` (schedule it once a day in production).

## Test accounts (password for all: `demo1234`)
| Role | Email |
| --- | --- |
| HR / L&D officer | hr@demo.test |
| Area manager | area@demo.test |
| Restaurant manager (Outlet A–D) | mgr1@demo.test … mgr4@demo.test |
| Shift leader | sl1a@demo.test, sl1b@demo.test … sl4b@demo.test |
| Crew / new hire | crew1a@demo.test … crew1g@demo.test (and crew2a… crew4g) |

## Configuration (environment variables)
`SECRET_KEY` (set a long random value in production), `DATABASE_URL` (PostgreSQL/Supabase; when it is not set the app uses
the SQLite file in `DATABASE`), `APP_TODAY` (freeze the date, `YYYY-MM-DD`, for demos), `SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASSWORD/SMTP_FROM`
(real email; without `SMTP_HOST` reminders are written to `outbox.log`). See `.env.example`.

## Use Supabase (PostgreSQL) as the database
1. Create a Supabase project. Apply `schema_postgres.sql` once (Supabase SQL editor, or `psql`). It creates the 20 tables and enables
   Row Level Security (no public policies, so the Supabase API cannot read the data; the app connects with the database owner role).
2. In the Supabase dashboard open **Connect** and copy the **Session pooler** connection string (works over IPv4, needed on Render
   and Railway free tiers). Replace the password (Project Settings > Database > Reset database password). Keep `?sslmode=require`.
3. Run the app against it:
```bash
export DATABASE_URL="postgresql://postgres.<project-ref>:<password>@<pooler-host>:5432/postgres?sslmode=require"
export SECRET_KEY="a-long-random-string"
python seed.py            # DESTRUCTIVE for the app tables: truncates them, then loads synthetic demo data
flask --app app run
```
Test accounts and passwords are the same as for SQLite. Change or delete the demo accounts before any real use.
The automated tests run on SQLite (`python -m unittest discover -s tests -v`); run them locally before deploying a change.

## Deploy the web app (Render or Railway)
Supabase hosts the database, not the Flask application. Create a web service from the repository. Build: `pip install -r requirements.txt`.
Start: `gunicorn app:app` (see `Procfile`). Set `SECRET_KEY` and `DATABASE_URL` as environment variables. Schedule `flask --app app daily-check`
once a day (Render cron job or Railway cron) for the reminder job.

## Structure
- `app.py` routes, access control, business rules (certification rule, quiz grading, compliance status, KPIs)
- `schema.sql` (SQLite) and `schema_postgres.sql` (PostgreSQL/Supabase): 20 tables with keys and constraints
- `seed.py` synthetic data generator
- `templates/`, `static/` user interface
- `tests/test_app.py` 23 automated tests named after report test cases
