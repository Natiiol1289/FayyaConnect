FayyaConnect — verification workflow version
=============================================

PUBLICATION WORKFLOW
--------------------
1. A healthcare professional creates an account.
2. The new profile is PRIVATE (Draft).
3. The provider completes all required information:
   - professional photo
   - full name
   - professional title
   - specialty
   - clinic/practice
   - city and state
   - languages
   - biography
   - license state
   - license number
4. The provider clicks Submit for verification.
5. Status becomes Pending. The profile is still PRIVATE.
6. A FayyaConnect admin reviews the submission.
7. Approve -> profile becomes Verified and PUBLIC.
8. Request changes -> profile becomes Rejected/Changes Requested and stays PRIVATE.
9. If an approved provider edits the profile, it becomes private again until re-approved.

This prevents incomplete or unreviewed accounts from appearing in Find Care.

FIRST LOCAL SETUP
-----------------
From the project folder:

Windows PowerShell:

py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt

macOS/Linux:

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

Copy the environment example:

Windows: Copy-Item .env.example .env
macOS/Linux: cp .env.example .env

Open .env in VS Code and change at least:

SECRET_KEY=make-this-a-long-random-value
ADMIN_EMAIL=your-email@example.com
ADMIN_PASSWORD_HASH=generate-this-with-the-command-in-.env.example

Then run:

python app.py

Open:
http://127.0.0.1:5000

ADMIN REVIEW
------------
Go directly to:
http://127.0.0.1:5000/admin/login

Log in using ADMIN_EMAIL and ADMIN_PASSWORD from your .env file.
The admin dashboard shows pending, approved, and returned submissions.

EMAIL NOTIFICATIONS
-------------------
The app supports notification emails for:
- account creation
- profile updates
- verification submission
- approval
- changes requested
- account deletion

Real email delivery starts only after SMTP settings in .env are configured.

EXISTING TEST ACCOUNTS
----------------------
Existing accounts from earlier versions are migrated into the private Draft state.
They should no longer appear in the public directory until completed, submitted,
and approved.

IMPORTANT BEFORE PUBLIC LAUNCH
------------------------------
This version provides an application-level review workflow, but an administrator
must independently verify professional credentials using authoritative licensing
sources before approving a provider.

Also add or confirm before a real public launch:
- production PostgreSQL database
- persistent object/cloud storage for uploaded photos
- HTTPS hosting
- secure production SECRET_KEY
- email verification and password reset
- CSRF protection
- rate limiting / abuse controls
- provider email ownership verification and password reset
- multi-factor authentication for administrators
- durable audit logs for every verification decision
- malware scanning and persistent object storage for uploads
- background email jobs with retry and bounce handling
- database migrations (Alembic/Flask-Migrate), backups, and restore drills
- monitoring, dependency scanning, and incident response
- privacy policy and terms
- professional verification procedures
- audit logging / admin security

PRODUCTION START
----------------
Use a supported WSGI server on Linux (Gunicorn is included):

gunicorn --workers 2 --bind 0.0.0.0:8000 app:app

Set FLASK_ENV=production, SESSION_COOKIE_SECURE=true, a random SECRET_KEY of at
least 32 characters, ADMIN_EMAIL, ADMIN_PASSWORD_HASH, DATABASE_URL, and a
persistent UPLOAD_FOLDER. Put the app behind HTTPS. Do not use `python app.py`
or Flask debug mode in production.
