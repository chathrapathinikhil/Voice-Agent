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
ACCESS_CONTROL_ENABLED=true
ACCESS_CONTROL_TOKENS=admin:replace_admin_token,intake:replace_intake_token,viewer:replace_viewer_token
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
python -m uvicorn app.main:app --reload --port 8000
```

Open:

```text
http://localhost:8000/?role=admin&token=replace_admin_token
```

Health check:

```text
http://localhost:8000/health
```

If `ACCESS_CONTROL_ENABLED=true`, dashboard and staff actions require a role/token pair from `ACCESS_CONTROL_TOKENS`.
For local development only, you can set `ACCESS_CONTROL_ENABLED=false` and restart FastAPI to open the dashboard without query parameters.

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

## How scoring and estimates are calculated

The voice route does not calculate scores directly. Its job is to collect answers,
save the call session, and then call the analysis service when the intake is done.

The handoff happens in `app/routes/voice.py`:

```python
analysis = analyze_case_with_ai(analysis_input)
```

The actual scoring and estimate logic lives in `app/services/ai_service.py`.

### Voice intake analysis flow

1. The caller answers each intake question by voice.
2. Twilio sends the speech transcript to `/voice/gather`.
3. `voice.py` stores each answer in the session.
4. When the final question is answered, `_finalize_completed_intake()` runs in the background.
5. The first three answers are treated as contact identity fields and are skipped for case analysis when possible.
6. `analyze_case_with_ai()` analyzes the accident, injuries, treatment, liability, documents, and representation status.
7. The result is saved into the lead as `analysis`.
8. The dashboard reads that `analysis` object and displays the score, qualification, settlement estimate, cost estimate, and case summary.

### AI mode vs fallback mode

The app supports two analysis modes:

- **Gemini mode:** If `GEMINI_API_KEY` is configured, Gemini receives the caller answers and returns structured JSON.
- **Fallback mode:** If no Gemini key is configured, the app uses deterministic rule-based scoring so the demo still works.

Both modes return the same core fields:

```json
{
  "qualification_status": "Qualified",
  "lead_score": 95,
  "settlement_estimate_low": 28500,
  "settlement_estimate_high": 85500,
  "cost_estimate_low": 1150,
  "cost_estimate_high": 5200,
  "cost_estimate_notes": "Medical record and bill collection likely needed.",
  "score_breakdown": {},
  "score_reasons": []
}
```

### Lead score

Fallback scoring starts every case at **20 points**.

The score is then adjusted based on keywords found in the caller's answers:

| Signal | Keywords/examples | Score impact |
| --- | --- | --- |
| Medical treatment | hospital, urgent care, doctor, therapy, ambulance, ER | +20 |
| Injury severity | injured, pain, back, neck, broken, fracture, head, shoulder | +25 |
| Liability clarity | rear-ended, hit me, their fault, red light, stop sign, slip, fall | +20 |
| Police or incident report | police, report, incident | +10 |
| Already represented | attorney, lawyer, represented | -35 |

After adjustments, the score is clamped between **0 and 100**.

Qualification status is assigned from the final score:

| Score range | Status |
| --- | --- |
| 75-100 | Qualified |
| 45-74 | Maybe Qualified |
| 0-44 | Not Qualified |

### Settlement estimate

The fallback settlement estimate is intentionally simple for demo purposes:

```text
settlement_estimate_low = lead_score * 300
settlement_estimate_high = lead_score * 900
```

Example:

```text
Lead score: 95
Low estimate: 95 * 300 = $28,500
High estimate: 95 * 900 = $85,500
```

This is only a rough internal demo estimate. It is not legal advice and should not be shown as a guaranteed case value.

### Case cost estimate

The cost estimate is different from the settlement estimate.

It estimates likely internal or pre-litigation case costs, such as document retrieval,
medical record collection, police report retrieval, records processing, investigation,
and possible expert review. It does **not** estimate client medical bills or attorney fees.

Fallback cost estimation starts with a base range:

```text
cost_estimate_low = $250
cost_estimate_high = $900
```

Then the app adds likely cost drivers:

| Cost driver | Keywords/examples | Low impact | High impact |
| --- | --- | ---: | ---: |
| Medical records/bills | hospital, urgent care, doctor, therapy, ambulance, ER | +$500 | +$2,500 |
| Police or incident report | police, report, incident | +$150 | +$600 |
| Vehicle/repair records | repair, vehicle, car, truck, auto, accident | +$250 | +$1,200 |
| Higher injury severity | severe, surgery, fracture, broken, head, concussion | +$1,000 | +$5,000 |

Example:

```text
Caller says:
"I was rear-ended, went to urgent care for neck pain, and have a police report and repair estimate."

Base cost: $250 - $900
Medical records: +$500 - +$2,500
Police report: +$150 - +$600
Vehicle/repair records: +$250 - +$1,200

Final cost estimate: $1,150 - $5,200
```

### Missing documents

The fallback analyzer also flags missing documents based on what the caller did or did not mention:

| Missing document | Added when |
| --- | --- |
| Police or incident report | The answers do not mention police or report |
| Accident photos | The answers do not mention photo, pictures, or image |
| Medical bills or treatment records | The answers do not mention bill, medical, or hospital |
| Insurance information | The answers do not mention insurance |

Uploaded documents are stored on the lead in the `documents` list and displayed in the dashboard under **Uploaded Documents**.

Viewers sign demo retainers/LORs from the dashboard with **Sign LOR**.
Signing updates the lead status to **Retainer Signed** and generates a PDF stored on the lead as `retainer_pdf`.
After signing, the dashboard shows a **Download Signed LOR** button for `admin`, `intake`, and `viewer` roles.

## Important notes

- Do not put Twilio or Gemini keys in frontend code.
- This project stores lead/session data in Supabase when `STORAGE_BACKEND=supabase`.
- Settlement and cost estimates are rough internal demo estimates.
- Real legal retainers must be reviewed by a licensed attorney.

## Next upgrades

- Add React dashboard
- Replace JSON storage with Supabase PostgreSQL
- Use Supabase Storage or AWS S3 for files
- Add DocuSign or Dropbox Sign
- Add admin login
- Add real-time voice with Twilio Media Streams + Gemini Live API
