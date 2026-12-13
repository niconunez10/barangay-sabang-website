# Barangay Sabang Web-Based Resident Services

Flask web application for announcements, events, service guides, resident submissions, media, and administration.

## Technology Stack

- Frontend: HTML, CSS, and JavaScript
- Backend: Python and Flask
- Artificial intelligence: locally developed NLP, TF-IDF, cosine similarity, Multinomial Naive Bayes, and Levenshtein distance
- Data: existing local SQLite and JSON storage
- Platform: desktop and mobile browsers

The chatbot is retrieval-based and uses predefined response templates. It does not require or call OpenAI, Facebook Messenger APIs, Supabase, Gemini, Claude, or other external generative AI services.

## Install and Run on Windows

```powershell
py -m venv venv
.\venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py app.py
```

Optional environment configuration:

```powershell
Copy-Item .env.example .env
```

Set a persistent `SECRET_KEY` for a deployment. `DEV_WEBHOOK_URL` is optional for developer problem-report notifications.

### Initial administrator setup

Before the first login, create the initial account locally:

```powershell
flask --app app create-admin
```

The command securely prompts for full name, username, password, and password confirmation. It refuses to run when an administrator account already exists. There are no default administrator passwords.

For local development only, the four named developer accounts can instead be provisioned by running:

```powershell
flask --app app setup-dev-admins
```

This command requires explicit confirmation, refuses production environments and any database that already contains an administrator, and securely prompts for each temporary password without echoing it. Passwords are not embedded in source or configuration. These accounts must change their temporary passwords before using the dashboard and before public deployment.

Additional administrators can be created from **Account Management** in the administrative dashboard. Every account has the same permissions. Temporary passwords require a password change at the next login. Account deactivation preserves audit history and managed records.

### Database-Driven Multi-Administrator Account Management

Administrator accounts and activity logs are stored in `instance/barangay.db`, the same SQLite database used by the local website data index. The system creates these tables:

- `admin_users`: individual administrator identity, secure password hash, active status, temporary-password state, creation history, last login, and session version.
- `audit_logs`: administrator-attributed actions and affected-record history.

No role or permission column is used because every authorized administrator has equal access to the same dashboard. Protected routes validate the account ID, active status, and session version against SQLite. Password changes and resets increment `session_version`, invalidating only that administrator's previous sessions.

Then open http://127.0.0.1:5000. For a phone on the same network:

```powershell
$env:HOST = "0.0.0.0"
py app.py
```

Open `http://YOUR-PC-IP:5000`.

## Project Structure

```text
app.py                 Flask routes and resident/admin features
ai_engine.py           Local preprocessing, TF-IDF, cosine retrieval, and intent classification
chatbot.py             Local dialogue, follow-ups, emergency replies, and templates
database.py            Local SQLite content records and session context
intents.json           Local intent training phrases
synonyms.json          Local English/Tagalog synonyms and typo mappings
templates/             Resident, admin, and login pages
static/                CSS, JavaScript, images, and web manifest
tests/                 Flask and local chatbot regression tests
instance/              Ignored runtime data, database files, and uploads
```

## Data and Security

- Existing files in `instance/` are preserved and are ignored by Git.
- Only published local records enter chatbot retrieval.
- The similarity threshold is 0.35. Below that threshold, the chatbot uses a fallback rather than inventing an answer.
- Browser speech recognition is optional and is handled by the browser. Chat text remains local to the Flask backend.
- Change the demo admin credentials before deployment.

## Tests

```powershell
py -m unittest discover -s tests -v
```
