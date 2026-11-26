# TrackMate

TrackMate is a React + Vite frontend with a FastAPI backend and PostgreSQL database.

## Prerequisites

- Python 3.10+
- Node.js 18+
- PostgreSQL 14+
- Git

## 1. Clone the Project

```bash
git clone <your-github-repo-url>
cd trackmate
```

## 2. Set Up PostgreSQL

Create an empty database:

```sql
CREATE DATABASE trackmate_db;
```

The app does not directly read files from a `Database` folder. It connects to PostgreSQL using `DATABASE_URL` from `backend/.env`.

For the current codebase, restoring the backup is recommended for the full app because some AI/schedule/history tables and columns are used by raw SQL in the backend. An empty database may let the backend start, but some features can fail until the full schema exists.

Restore the PostgreSQL backup manually:

```bash
pg_restore -U postgres -d trackmate_db --clean --if-exists path/to/trackmate__DB.backup
```

Example if the backup is placed at `Database/trackmate__DB.backup`:

```bash
pg_restore -U postgres -d trackmate_db --clean --if-exists Database/trackmate__DB.backup
```

Do not commit a real production database backup if it contains private user data.

If your `Database` folder is outside this Git repo, it will not be cloned by another person. Either share the backup file separately or place a safe sample backup inside the repo before committing.

## 3. Set Up the Backend

```bash
cd backend
python -m venv venv
```

Activate the virtual environment.

Windows PowerShell:

```powershell
.\venv\Scripts\Activate.ps1
```

Windows CMD:

```cmd
venv\Scripts\activate
```

macOS/Linux:

```bash
source venv/bin/activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Create the backend environment file:

```bash
cp .env.example .env
```

On Windows PowerShell, use:

```powershell
Copy-Item .env.example .env
```

Then update `backend/.env` with your PostgreSQL password and optional API keys:

```env
DATABASE_URL=postgresql://postgres:your_password@localhost:5432/trackmate_db
SECRET_KEY=change_this_to_a_long_random_secret
ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=1440
OTP_EXPIRE_MINUTES=5
MAIL_USERNAME=your_email@gmail.com
MAIL_APP_PASSWORD=your_gmail_app_password
OPENAI_API_KEY=your_openai_api_key
OPENAI_MODEL=gpt-4o-mini
```

Start the backend:

```bash
python -m uvicorn main:app --reload
```

Backend URLs:

- API: http://127.0.0.1:8000
- Swagger docs: http://127.0.0.1:8000/docs

## 4. Set Up the Frontend

Open a second terminal from the project root:

```bash
cd frontend
npm install
npm run dev
```

Frontend URL:

- http://127.0.0.1:5173

## Useful Commands

Backend:

```bash
cd backend
.\venv\Scripts\Activate.ps1
python -m uvicorn main:app --reload
```

Frontend:

```bash
cd frontend
npm run dev
```

Build frontend:

```bash
cd frontend
npm run build
```

Preview frontend build:

```bash
cd frontend
npm run preview
```
