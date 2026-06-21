# Injury Intake AI

AI-powered voice intake layer for personal injury leads using Python FastAPI, Twilio Voice/SMS, Gemini, Supabase storage, document upload, lead scoring, settlement estimation, and demo retainer closing.

## What this project does

When someone calls your Twilio number:

1. Twilio answers the call.
2. The AI asks personal injury intake questions using Twilio `<Gather>` speech input.
3. Twilio transcribes the caller's voice and sends text to FastAPI.
4. FastAPI saves the answers.
5. After the final question, Gemini analyzes the case.
6. The system creates:
   - case summary
   - qualification status
   - lead score
   - rough settlement estimate
   - missing document list
7. The app sends an SMS upload link.
8. The lead appears in the dashboard.
9. The user can upload documents and sign a demo retainer/LOR.

> This is a hackathon demo. It is not legal advice and not a production legal system.

For the full architecture, flow charts, data model, and operational flow, see [PROJECT_FLOW.md](PROJECT_FLOW.md).

## Tech stack

- Python FastAPI
- Twilio Voice + SMS
- Google Gemini API
- Supabase Postgres + Supabase Storage
- HTML dashboard
- File upload page
- Demo retainer/LOR page

## Folder structure

```text
injury-intake-ai/
  app/
    main.py
    config.py
    models.py
    routes/
      voice.py
      sms.py
      leads.py
      retainer.py
    services/
      ai_service.py
      intake_questions.py
      twilio_service.py
    storage/
      leads.json        created automatically
      sessions.json     created automatically
      uploads/          created automatically
  requirements.txt
  .env.example
  README.md
```

## Setup in VS Code

### 1. Open folder

Open this folder in VS Code.

### 2. Create virtual environment

Windows PowerShell:

```bash
python -m venv .venv
.venv\Scripts\activate
```

Mac/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Create `.env`

Copy `.env.example` to `.env`.

```bash
cp .env.example .env
```

On Windows, you can manually duplicate `.env.example` and rename it to `.env`.

Fill in:

```env
GEMINI_API_KEY=your_google_ai_studio_or_vertex_api_key_here
GEMINI_MODEL=gemini-2.5-flash
TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_AUTH_TOKEN=your_twilio_auth_token_here
TWILIO_PHONE_NUMBER=+1xxxxxxxxxx
STORAGE_BACKEND=supabase
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_SERVICE_ROLE_KEY=your_supabase_service_role_key_here
SUPABASE_LEADS_TABLE=leads
SUPABASE_SESSIONS_TABLE=intake_sessions
SUPABASE_POTENTIAL_LEADS_TABLE=potential_lead_phone_numbers
SUPABASE_STORAGE_BUCKET=lead-documents
PUBLIC_BASE_URL=https://your-ngrok-url.ngrok-free.app
UPLOAD_OTP_TTL_MINUTES=10
UPLOAD_OTP_MAX_ATTEMPTS=5
APP_NAME=Injury Intake AI
```

If you do not add a Gemini key, the app still works using fallback rule-based scoring.

### 4.1 Create Supabase schema

Run this SQL in Supabase SQL editor:

```sql
create table if not exists public.leads (
  id text primary key,
  lead jsonb not null,
  updated_at timestamptz default now()
);

create table if not exists public.intake_sessions (
  call_sid text primary key,
  session jsonb not null,
  updated_at timestamptz default now()
);

create table if not exists public.upload_tokens (
  id text primary key,
  token_hash text unique not null,
  lead_id text not null,
  token jsonb not null,
  updated_at timestamptz default now()
);

create table if not exists public.potential_lead_phone_numbers (
  phone_number text primary key
);
```

Create a storage bucket named `lead-documents` (or change `SUPABASE_STORAGE_BUCKET`).
The secure upload OTP state is stored inside the existing `upload_tokens.token` JSONB record.
Potential lead phone numbers imported from police stations, online forms, hospitals, or other lead sources go into `potential_lead_phone_numbers`.

### 4.2 Potential lead outbound calls

Add phone numbers to `potential_lead_phone_numbers`:

```sql
insert into public.potential_lead_phone_numbers (phone_number)
values ('+15551234567')
on conflict (phone_number) do nothing;
```

List callable potential leads:

```text
GET /outbound/potential-leads?role=intake&token=YOUR_INTAKE_TOKEN
```

Start outbound AI intake calls:

```text
POST /outbound/potential-leads/call?limit=10&role=intake&token=YOUR_INTAKE_TOKEN
```

The outbound call uses Twilio Voice and points the call to `/voice/outbound-start`, which reuses the same AI intake questions as inbound calls. The app skips numbers that already have an existing lead or call session.
Twilio call status callbacks are sent to `/outbound/call-status`. If a call ends as `no-answer`, `busy`, `failed`, or `canceled`, the app schedules a retry after `OUTBOUND_RETRY_DELAY_MINUTES` and the hourly scheduler places the retry call. Answered/completed calls are not redialed.

Optional outbound retry settings:

```env
OUTBOUND_RETRY_DELAY_MINUTES=60
OUTBOUND_MAX_ATTEMPTS=3
```

### 5. Run FastAPI

```bash
uvicorn app.main:app --reload --port 8000
```

Open:

```text
http://localhost:8000
```

Health check:

```text
http://localhost:8000/health
```

## Expose local app with ngrok

Install ngrok, then run:

```bash
ngrok http 8000
```

If you run FastAPI on port `8001`, expose that port instead:

```bash
ngrok http 8001
```

Copy the HTTPS forwarding URL, for example:

```text
https://abc123.ngrok-free.app
```

For this project setup, ngrok's local inspection API is configured at:

```text
http://127.0.0.1:4041
```

You can verify the active tunnel with:

```powershell
Invoke-RestMethod http://127.0.0.1:4041/api/tunnels
```

Put it inside `.env`:

```env
PUBLIC_BASE_URL=https://abc123.ngrok-free.app
```

Restart FastAPI after changing `.env`.

## Twilio configuration

In Twilio Console:

```text
Phone Numbers
→ Manage
→ Active Numbers
→ Click your Twilio number
```

Set Voice webhook:

```text
A call comes in: Webhook
URL: https://abc123.ngrok-free.app/voice/start
Method: POST
```

Set SMS webhook:

```text
A message comes in: Webhook
URL: https://abc123.ngrok-free.app/sms
Method: POST
```

Save.

## Test the app

1. Run FastAPI.
2. Run ngrok.
3. Update Twilio webhooks.
4. Call your Twilio number.
5. Answer the questions out loud.
6. After the final answer, check the dashboard at:

```text
http://localhost:8000
```

You should see a new lead.

## Demo script

Use this sample call flow:

```text
AI: Can you briefly tell me what happened in the accident?
You: I was rear-ended yesterday while stopped at a red light.

AI: When did the accident happen?
You: Yesterday afternoon.

AI: Where did it happen?
You: In Atlanta near Peachtree Street.

AI: Were you injured?
You: Yes, my neck and back are hurting.

AI: Did you receive medical treatment?
You: I went to urgent care last night.

AI: Was a police report filed?
You: Yes, the police came and made a report.

AI: Do you believe someone else was at fault?
You: Yes, the other driver hit me from behind.

AI: Do you have insurance information, photos, medical bills, or repair estimates?
You: I have photos and insurance information.

AI: Are you already represented by another attorney?
You: No.
```

Then the dashboard should show a strong lead score and case summary.

## Important notes

- Do not put Twilio or Gemini keys in frontend code.
- This project stores lead/session data in Supabase when `STORAGE_BACKEND=supabase`.
- Settlement estimate is only a rough internal demo estimate.
- Real legal retainers must be reviewed by a licensed attorney.

## Next upgrades

- Add React dashboard
- Replace JSON storage with Supabase PostgreSQL
- Use Supabase Storage or AWS S3 for files
- Add DocuSign or Dropbox Sign
- Add admin login
- Add real-time voice with Twilio Media Streams + Gemini Live API
