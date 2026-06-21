# Injury Intake AI Project Flow

Built by Chathrapathi Nikhil Kandagatla.

This document explains the architecture, technologies, data model, and end-to-end flows for the Injury Intake AI demo application.

## 1. Purpose

Injury Intake AI is a FastAPI application that automates personal injury lead intake. It can:

- Receive inbound calls through Twilio Voice.
- Place outbound AI intake calls to potential leads stored in Supabase.
- Ask structured injury intake questions using Twilio speech gathering.
- Store partial and completed lead data.
- Analyze completed intake answers with Gemini.
- Send secure document upload links.
- Gate uploads behind phone number + WhatsApp OTP verification.
- Store uploaded documents in Supabase Storage or local fallback storage.
- Show leads, call history, answers, documents, follow-ups, and case summaries in a staff dashboard.

This is a demo system. It is not legal advice and should not be treated as a production legal intake or retainer system without additional security, compliance, and attorney review.

## 2. Technology Stack

| Layer | Technology | Role |
|---|---|---|
| Backend API | Python FastAPI | Main web server, Twilio webhooks, dashboard, upload pages, API routes |
| Voice calls | Twilio Voice | Inbound and outbound phone calls |
| Speech capture | Twilio `<Gather input="speech">` | Converts caller speech into text and posts it to FastAPI |
| Messaging | Twilio SMS / WhatsApp | Upload links, OTP delivery, follow-up messages |
| AI analysis | Google Gemini | Case qualification, lead score, missing documents, summary, settlement estimate |
| Database | Supabase Postgres | Leads, intake sessions, upload tokens, potential phone numbers |
| File storage | Supabase Storage | Secure document storage in `lead-documents` bucket |
| Local fallback | JSON files + local uploads | Development fallback when Supabase is unavailable |
| Scheduler | APScheduler | Hourly follow-up processing and outbound retry processing |
| Public tunnel | ngrok | Exposes local FastAPI to Twilio |
| Dashboard UI | Server-rendered HTML + Tailwind CDN | Staff command center |

## 3. Main Components

### FastAPI Entry Point

- `app/main.py`
- Creates the FastAPI app.
- Registers route modules.
- Starts the scheduler.
- Renders the staff dashboard at `/`.

Registered routers:

- `app/routes/voice.py`: inbound/outbound voice intake.
- `app/routes/outbound.py`: potential lead outbound calling.
- `app/routes/leads.py`: lead APIs, staff upload page, secure client upload flow.
- `app/routes/sms.py`: inbound SMS and media attachments.
- `app/routes/follow_ups.py`: scheduled/manual follow-ups.
- `app/routes/retainer.py`: demo retainer preview/signing.

### Services

- `app/services/twilio_service.py`: Twilio SMS, WhatsApp, and outbound voice call helpers.
- `app/services/outbound_call_service.py`: potential lead call orchestration and retry logic.
- `app/services/secure_links.py`: secure upload tokens, OTP generation, OTP verification.
- `app/services/ai_service.py`: Gemini case analysis with fallback rule-based analysis.
- `app/services/follow_up_service.py`: follow-up scheduling and message sending.
- `app/services/access_control.py`: role/token based dashboard/API access.
- `app/services/audit_service.py`: JSONL audit logging.

### Storage Layer

- `app/storage/json_store.py`
- Uses Supabase when `STORAGE_BACKEND=supabase`.
- Falls back to local JSON files when Supabase calls fail or local mode is configured.

Supabase-backed data:

- `leads`
- `intake_sessions`
- `upload_tokens`
- `potential_lead_phone_numbers`
- `lead-documents` storage bucket

## 4. Supabase Schema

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

Storage bucket:

```text
lead-documents
```

## 5. High-Level Architecture

```mermaid
flowchart LR
    Staff[Staff Dashboard] --> FastAPI[FastAPI App]
    Lead[Caller or Potential Lead] --> TwilioVoice[Twilio Voice]
    TwilioVoice --> FastAPI
    FastAPI --> Supabase[(Supabase Postgres)]
    FastAPI --> Storage[(Supabase Storage)]
    FastAPI --> Gemini[Google Gemini]
    FastAPI --> TwilioMsg[Twilio SMS / WhatsApp]
    TwilioMsg --> Lead
    ngrok[ngrok Public URL] --> FastAPI
    TwilioVoice -. webhooks .-> ngrok
    TwilioMsg -. webhooks .-> ngrok
```

## 6. Inbound Call Flow

Inbound calls start when a person calls the Twilio phone number.

```mermaid
sequenceDiagram
    participant Caller
    participant Twilio
    participant API as FastAPI
    participant DB as Supabase
    participant AI as Gemini
    participant WA as WhatsApp/SMS

    Caller->>Twilio: Calls Twilio number
    Twilio->>API: POST /voice/start
    API->>DB: Create intake session
    API-->>Twilio: TwiML with Gather question
    Twilio->>Caller: Speaks question
    Caller->>Twilio: Speaks answer
    Twilio->>API: POST /voice/gather with SpeechResult
    API->>DB: Save answer to session
    API->>DB: Upsert partial lead as Intake In Progress
    API-->>Twilio: Next Gather question
    loop Until all questions are complete
        Twilio->>Caller: Speaks next question
        Caller->>Twilio: Speaks answer
        Twilio->>API: POST /voice/gather
        API->>DB: Save answer and update partial lead
    end
    API->>AI: Analyze completed answers
    AI-->>API: Case summary, score, missing docs
    API->>DB: Save completed lead
    API->>WA: Send secure upload link
    API-->>Twilio: Thank you and hang up
```

Important behavior:

- Each answer is stored immediately.
- Partial calls appear on the dashboard as `Intake In Progress`.
- Completed calls become `Intake Complete`.
- Low Twilio confidence is accepted for outbound calls so the caller is not trapped in repeated retry prompts.

## 7. Outbound Potential Lead Flow

Potential leads come from external sources such as police stations, hospitals, or online forms. Their phone numbers are stored in:

```text
potential_lead_phone_numbers
```

Staff can trigger calls from the dashboard button:

```text
Call Potential Leads
```

or via API:

```text
POST /outbound/potential-leads/call?limit=10&force=true
```

```mermaid
sequenceDiagram
    participant Staff
    participant API as FastAPI
    participant DB as Supabase
    participant Twilio
    participant Lead

    Staff->>API: POST /outbound/potential-leads/call
    API->>DB: Read potential_lead_phone_numbers
    API->>Twilio: Create outbound voice calls
    API->>DB: Store call sessions
    Twilio->>Lead: Places phone call
    Lead->>Twilio: Answers call
    Twilio->>API: POST /voice/outbound-start
    API-->>Twilio: TwiML opening + first Gather
    Twilio->>Lead: Speaks AI intro and question
    Lead->>Twilio: Answers by voice
    Twilio->>API: POST /voice/gather
    API->>DB: Save answer to session and lead
```

Outbound opening message:

```text
Hi, this is Injury Intake AI calling on behalf of the intake team. Built by Chathrapathi Nikhil Kandagatla. I will ask a few quick questions about your accident.
```

### Outbound Retry Logic

Twilio sends call status events to:

```text
POST /outbound/call-status
```

```mermaid
flowchart TD
    A[Outbound call started] --> B{Twilio call status}
    B -->|in-progress / answered / completed| C[Mark as answered]
    C --> D[Do not redial automatically]
    B -->|no-answer / busy / failed / canceled| E[Schedule retry]
    E --> F[Wait OUTBOUND_RETRY_DELAY_MINUTES]
    F --> G[Hourly scheduler runs]
    G --> H{Attempt count < max?}
    H -->|Yes| I[Place retry call]
    H -->|No| J[Stop retrying]
```

Defaults:

```env
OUTBOUND_RETRY_DELAY_MINUTES=60
OUTBOUND_MAX_ATTEMPTS=3
```

Manual dashboard calls use `force=true`, so clicking `Call Potential Leads` can place calls even if a number was contacted earlier. Automatic retries still respect answered/completed status.

## 8. Voice Intake State Machine

```mermaid
stateDiagram-v2
    [*] --> StartCall
    StartCall --> AskQuestion
    AskQuestion --> CaptureSpeech
    CaptureSpeech --> SaveAnswer
    SaveAnswer --> PartialLeadUpdated
    PartialLeadUpdated --> MoreQuestions
    MoreQuestions --> AskQuestion: yes
    MoreQuestions --> AnalyzeCase: no
    AnalyzeCase --> SaveCompletedLead
    SaveCompletedLead --> SendUploadLink
    SendUploadLink --> Hangup
    Hangup --> [*]
```

Questions are defined in:

```text
app/services/intake_questions.py
```

Twilio speech recognition posts transcripts to:

```text
POST /voice/gather
```

## 9. Secure Document Upload Flow

After a completed intake, the app generates a secure upload token and sends a link through WhatsApp or SMS.

Example:

```text
https://your-ngrok-url.ngrok-free.dev/secure-upload?t=TOKEN
```

The link is:

- Time-limited.
- Limited-use.
- Stored as a hash in `upload_tokens`.
- Gated by phone number and WhatsApp OTP.

```mermaid
sequenceDiagram
    participant Lead
    participant API as FastAPI
    participant DB as Supabase
    participant WA as WhatsApp
    participant Storage as Supabase Storage

    Lead->>API: GET /secure-upload?t=TOKEN
    API->>DB: Validate token
    API-->>Lead: Phone verification page
    Lead->>API: Submit phone number
    API->>DB: Match phone to lead
    API->>WA: Send OTP via WhatsApp
    Lead->>API: Submit OTP
    API->>DB: Mark token OTP verified
    API-->>Lead: Secure upload form
    Lead->>API: Upload one or more files
    API->>Storage: Store files
    API->>DB: Attach document metadata to lead
    API-->>Lead: Upload success
```

Upload form behavior:

- Requires at least one file before consent can be checked.
- Supports multiple document rows.
- Removes already selected document types from later dropdowns.
- Allows deleting a row, which restores that document type to remaining dropdowns.
- Stores each file as its own document entry.

Allowed content types are configured by:

```env
UPLOAD_ALLOWED_CONTENT_TYPES=application/pdf,image/jpeg,image/png,image/heic,image/heif
UPLOAD_MAX_FILE_SIZE_MB=25
```

## 10. Dashboard Flow

The dashboard is served from:

```text
GET /
```

It shows:

- Total leads.
- Qualified leads.
- Signed retainers.
- Phone-grouped call history.
- Intake answers.
- AI analysis.
- Documents.
- Follow-up timeline.
- Staff actions.

Staff actions include:

- Upload Docs.
- Follow Up Now.
- Call Potential Leads.
- Retainer preview/signing.

Access is controlled by role/token query params or headers when `ACCESS_CONTROL_ENABLED=true`.

## 11. Data Lifecycle

```mermaid
flowchart TD
    A[Potential phone number] --> B[Outbound call session]
    B --> C[Partial lead: Intake In Progress]
    C --> D{All questions answered?}
    D -->|No| E[Visible on dashboard as partial lead]
    D -->|Yes| F[Gemini analysis]
    F --> G[Completed lead: Intake Complete]
    G --> H[Secure upload link]
    H --> I[OTP verified upload]
    I --> J[Documents Received]
    J --> K[Follow-ups / retainer workflow]
```

## 12. Storage Behavior

### Supabase Mode

When `STORAGE_BACKEND=supabase`:

- Sessions are stored in `intake_sessions`.
- Leads are stored in `leads`.
- Upload tokens are stored in `upload_tokens`.
- Potential lead numbers are stored in `potential_lead_phone_numbers`.
- Files are stored in the `lead-documents` bucket.

### Local Fallback Mode

If Supabase is unavailable or local mode is used:

- Leads: `app/storage/leads.json`
- Sessions: `app/storage/sessions.json`
- Upload tokens: `app/storage/upload_tokens.json`
- Files: `app/storage/uploads/`
- Audit log: `app/storage/audit_log.jsonl`

## 13. Key Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/` | Staff dashboard |
| `GET` | `/health` | Health check |
| `POST` | `/voice/start` | Inbound Twilio voice entry |
| `POST` | `/voice/outbound-start` | Outbound Twilio voice entry |
| `POST` | `/voice/gather` | Receives speech answers |
| `GET` | `/api/leads` | List leads |
| `GET` | `/api/leads/{lead_id}` | Read a lead |
| `GET` | `/secure-upload?t=TOKEN` | Secure upload entry |
| `POST` | `/secure-upload/request-otp` | Send WhatsApp OTP |
| `POST` | `/secure-upload/verify-otp` | Verify OTP |
| `POST` | `/secure-upload` | Submit secure files |
| `POST` | `/sms` | Twilio SMS/media webhook |
| `GET` | `/outbound/potential-leads` | List potential lead call candidates |
| `POST` | `/outbound/potential-leads/call` | Start outbound calls |
| `POST` | `/outbound/call-status` | Twilio call status callback |
| `POST` | `/outbound/potential-leads/retry-due` | Manually process due retries |
| `GET` | `/retainer/{lead_id}` | Demo retainer preview |
| `POST` | `/retainer/{lead_id}/sign` | Demo retainer signing |

## 14. Environment Variables

Core settings:

```env
APP_NAME=Injury Intake AI
PUBLIC_BASE_URL=https://your-ngrok-url.ngrok-free.dev
STORAGE_BACKEND=supabase
```

Twilio:

```env
TWILIO_ACCOUNT_SID=AC...
TWILIO_AUTH_TOKEN=...
TWILIO_PHONE_NUMBER=+1...
TWILIO_WHATSAPP_NUMBER=whatsapp:+1...
TWILIO_WHATSAPP_CONTENT_SID=
TWILIO_WHATSAPP_UPLOAD_LINK_VAR=1
```

Gemini:

```env
GEMINI_API_KEY=...
GEMINI_MODEL=gemini-2.5-flash
```

Supabase:

```env
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SERVICE_ROLE_KEY=...
SUPABASE_LEADS_TABLE=leads
SUPABASE_SESSIONS_TABLE=intake_sessions
SUPABASE_POTENTIAL_LEADS_TABLE=potential_lead_phone_numbers
SUPABASE_STORAGE_BUCKET=lead-documents
```

Secure uploads:

```env
UPLOAD_LINK_SECRET=replace_with_long_secret
UPLOAD_LINK_TTL_MINUTES=60
UPLOAD_LINK_MAX_USES=3
UPLOAD_OTP_TTL_MINUTES=10
UPLOAD_OTP_MAX_ATTEMPTS=5
UPLOAD_MAX_FILE_SIZE_MB=25
UPLOAD_ALLOWED_CONTENT_TYPES=application/pdf,image/jpeg,image/png,image/heic,image/heif
```

Voice:

```env
VOICE_WELCOME_MESSAGE=Hi, this is Injury Intake AI. I will ask a few quick questions about your accident.
VOICE_GATHER_TIMEOUT_SECONDS=12
VOICE_SPEECH_TIMEOUT=auto
VOICE_SPEECH_MODEL=phone_call
VOICE_MIN_CONFIDENCE=0.25
```

Outbound retry:

```env
OUTBOUND_RETRY_DELAY_MINUTES=60
OUTBOUND_MAX_ATTEMPTS=3
```

Access control:

```env
ACCESS_CONTROL_ENABLED=true
ACCESS_CONTROL_TOKENS=admin:ADMIN_TOKEN,intake:INTAKE_TOKEN,viewer:VIEWER_TOKEN
```

## 15. Operational Notes

- Twilio must receive public HTTPS webhook URLs. Do not use `127.0.0.1` or `localhost` for Twilio webhooks.
- `PUBLIC_BASE_URL` should match the current ngrok or deployed backend URL.
- If the app is triggered from localhost, outbound calls still use `PUBLIC_BASE_URL` for Twilio webhooks.
- ngrok inspection for this setup is available at `http://127.0.0.1:4041`.
- U.S. SMS may require Twilio A2P 10DLC registration. WhatsApp OTP is used for the secure upload demo path.
- Partial outbound calls are saved as `Intake In Progress`.
- Completed calls are analyzed and upgraded to `Intake Complete`.

## 16. Suggested Production Hardening

- Add real authentication and user accounts.
- Validate Twilio request signatures.
- Add consent management for outbound calling.
- Add opt-out and do-not-call enforcement.
- Add structured outbound attempt tracking instead of storing attempt state only in sessions.
- Add rate limits and per-campaign call windows.
- Add database migrations.
- Add frontend tests and API tests.
- Add monitoring for Twilio delivery/call failures.
- Replace demo retainer with attorney-approved document workflows.
