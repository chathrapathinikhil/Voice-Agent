import os
from dotenv import load_dotenv

load_dotenv(override=True)

APP_NAME = os.getenv("APP_NAME", "Injury Intake AI")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local").lower()
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_LEADS_TABLE = os.getenv("SUPABASE_LEADS_TABLE", "leads")
SUPABASE_SESSIONS_TABLE = os.getenv("SUPABASE_SESSIONS_TABLE", "intake_sessions")
SUPABASE_POTENTIAL_LEADS_TABLE = os.getenv("SUPABASE_POTENTIAL_LEADS_TABLE", "potential_lead_phone_numbers")
SUPABASE_STORAGE_BUCKET = os.getenv("SUPABASE_STORAGE_BUCKET", "lead-documents")
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_PHONE_NUMBER = os.getenv("TWILIO_PHONE_NUMBER", "")
TWILIO_WHATSAPP_NUMBER = os.getenv("TWILIO_WHATSAPP_NUMBER", "")
TWILIO_WHATSAPP_CONTENT_SID = os.getenv("TWILIO_WHATSAPP_CONTENT_SID", "")
TWILIO_WHATSAPP_UPLOAD_LINK_VAR = os.getenv("TWILIO_WHATSAPP_UPLOAD_LINK_VAR", "1")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
UPLOAD_LINK_SECRET = os.getenv("UPLOAD_LINK_SECRET", "")
UPLOAD_LINK_TTL_MINUTES = int(os.getenv("UPLOAD_LINK_TTL_MINUTES", "60"))
UPLOAD_LINK_MAX_USES = int(os.getenv("UPLOAD_LINK_MAX_USES", "3"))
UPLOAD_OTP_TTL_MINUTES = int(os.getenv("UPLOAD_OTP_TTL_MINUTES", "10"))
UPLOAD_OTP_MAX_ATTEMPTS = int(os.getenv("UPLOAD_OTP_MAX_ATTEMPTS", "5"))
UPLOAD_MAX_FILE_SIZE_MB = int(os.getenv("UPLOAD_MAX_FILE_SIZE_MB", "25"))
UPLOAD_ALLOWED_CONTENT_TYPES = [
    item.strip().lower()
    for item in os.getenv(
        "UPLOAD_ALLOWED_CONTENT_TYPES",
        "application/pdf,image/jpeg,image/png,image/heic,image/heif",
    ).split(",")
    if item.strip()
]
ACCESS_CONTROL_ENABLED = os.getenv("ACCESS_CONTROL_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
ACCESS_CONTROL_TOKENS = os.getenv("ACCESS_CONTROL_TOKENS", "")
VOICE_WELCOME_MESSAGE = os.getenv(
	"VOICE_WELCOME_MESSAGE",
	"Hi, this is Injury Intake AI. I will ask a few quick questions about your accident.",
)
VOICE_NO_RESPONSE_WAIT_SECONDS = int(os.getenv("VOICE_NO_RESPONSE_WAIT_SECONDS", "5"))
VOICE_MAX_RETRIES_PER_QUESTION = int(os.getenv("VOICE_MAX_RETRIES_PER_QUESTION", "1"))
VOICE_GATHER_TIMEOUT_SECONDS = int(os.getenv("VOICE_GATHER_TIMEOUT_SECONDS", "12"))
VOICE_SPEECH_TIMEOUT = os.getenv("VOICE_SPEECH_TIMEOUT", "auto")
VOICE_SPEECH_MODEL = os.getenv("VOICE_SPEECH_MODEL", "phone_call")
VOICE_MIN_CONFIDENCE = float(os.getenv("VOICE_MIN_CONFIDENCE", "0.25"))
VOICE_SPEECH_HINTS = os.getenv(
    "VOICE_SPEECH_HINTS",
    "car accident, auto accident, rear-ended, police report, incident report, urgent care, emergency room, hospital, doctor, physical therapy, neck pain, back pain, insurance, attorney, lawyer, medical bills, repair estimate",
)
FOLLOW_UP_ENABLED = os.getenv("FOLLOW_UP_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
OUTBOUND_RETRY_DELAY_MINUTES = int(os.getenv("OUTBOUND_RETRY_DELAY_MINUTES", "60"))
OUTBOUND_MAX_ATTEMPTS = int(os.getenv("OUTBOUND_MAX_ATTEMPTS", "3"))
FOLLOW_UP_SCHEDULE_DAYS = [
    int(x.strip())
    for x in os.getenv("FOLLOW_UP_SCHEDULE_DAYS", "1,3,7").split(",")
    if x.strip().isdigit()
]
