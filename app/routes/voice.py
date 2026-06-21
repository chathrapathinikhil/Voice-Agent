import uuid
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response
from twilio.twiml.voice_response import Gather, VoiceResponse

from app.config import (
	TWILIO_WHATSAPP_NUMBER,
	VOICE_GATHER_TIMEOUT_SECONDS,
	UPLOAD_LINK_TTL_MINUTES,
	VOICE_MAX_RETRIES_PER_QUESTION,
	VOICE_MIN_CONFIDENCE,
	VOICE_NO_RESPONSE_WAIT_SECONDS,
	VOICE_SPEECH_HINTS,
	VOICE_SPEECH_MODEL,
	VOICE_SPEECH_TIMEOUT,
	VOICE_WELCOME_MESSAGE,
)
from app.services.ai_service import analyze_case_with_ai
from app.services.audit_service import log_audit_event
from app.services.follow_up_service import schedule_follow_ups
from app.services.intake_questions import INTAKE_QUESTIONS
from app.services.secure_links import generate_secure_upload_link
from app.services.twilio_service import send_whatsapp_upload_link, send_sms
from app.storage.json_store import (
	get_lead,
	get_open_lead_by_phone,
	get_session,
	upsert_lead,
	upsert_session,
)

router = APIRouter(prefix="/voice", tags=["voice"])


def _finalize_completed_intake(session: dict, request_origin: str) -> None:
	analysis_input = session["answers"][3:] if len(session["answers"]) > 3 else session["answers"]
	analysis = analyze_case_with_ai(analysis_input)
	session["analysis"] = analysis
	upsert_session(session.get("call_sid", ""), session)

	call_duration_seconds = 0
	try:
		created = datetime.fromisoformat(session.get("created_at"))
		completed = datetime.fromisoformat(session.get("completed_at"))
		call_duration_seconds = int((completed - created).total_seconds())
	except Exception:
		call_duration_seconds = 0

	lead_id = session.get("lead_id")
	existing_lead = get_lead(lead_id) if session.get("mode") == "update" else None
	documents = []
	created_at_value = session.get("created_at")
	call_records = []
	new_snapshot = _build_call_snapshot(session, analysis, call_duration_seconds)
	if existing_lead:
		documents = existing_lead.get("documents") or []
		created_at_value = existing_lead.get("created_at") or created_at_value
		call_records = list(existing_lead.get("call_records") or [])
		if not call_records and ((existing_lead.get("answers") or []) or (existing_lead.get("analysis") or {})):
			call_records.append(_legacy_snapshot_from_lead(existing_lead))
	call_records.append(new_snapshot)

	lead = {
		"id": lead_id,
		"call_sid": session.get("call_sid"),
		"phone_number": session.get("phone_number"),
		"status": "Intake Complete" if session.get("mode") == "new" else "Intake Updated",
		"first_name": session.get("first_name") or (existing_lead.get("first_name") if existing_lead else None),
		"last_name": session.get("last_name") or (existing_lead.get("last_name") if existing_lead else None),
		"answers": session.get("answers") or [],
		"analysis": analysis,
		"documents": documents,
		"call_duration_seconds": call_duration_seconds,
		"case_mode": session.get("mode", "new"),
		"call_records": call_records,
		"created_at": created_at_value,
		"updated_at": datetime.utcnow().isoformat(),
	}
	upsert_lead(lead)

	if session.get("mode") != "update":
		lead = schedule_follow_ups(lead)
		upsert_lead(lead)

	upload_link = generate_secure_upload_link(lead_id, base_url=request_origin)
	log_audit_event(
		event_type="secure_upload_link_generated",
		lead_id=lead_id,
		actor="voice_intake",
		metadata={
			"channel": "whatsapp",
			"ttl_minutes": UPLOAD_LINK_TTL_MINUTES,
			"call_sid": session.get("call_sid"),
		},
	)
	if session.get("phone_number"):
		try:
			message_sid = None
			channel_used = "sms"
			if TWILIO_WHATSAPP_NUMBER:
				try:
					message_sid = send_whatsapp_upload_link(session["phone_number"], upload_link)
					channel_used = "whatsapp"
				except Exception as wa_exc:
					print("WhatsApp failed, falling back to SMS:", wa_exc)
					log_audit_event(
						event_type="whatsapp_notification_failed",
						lead_id=lead_id,
						actor="voice_intake",
						status="error",
						metadata={"channel": "whatsapp", "error": str(wa_exc), "fallback": "sms"},
					)
			if channel_used == "sms":
				sms_body = (
					"Thank you for contacting our intake team. "
					"For this demo, you can reply to this message with accident photos, PDFs, medical bills, "
					f"or insurance images. Backup upload link: {upload_link}"
				)
				message_sid = send_sms(session["phone_number"], sms_body)
			log_audit_event(
				event_type="notification_sent",
				lead_id=lead_id,
				actor="voice_intake",
				metadata={"channel": channel_used, "message_sid": message_sid},
			)
		except Exception as exc:
			log_audit_event(
				event_type="notification_failed",
				lead_id=lead_id,
				actor="voice_intake",
				status="error",
				metadata={"channel": "whatsapp/sms", "error": str(exc)},
			)
			print("Notification send failed:", exc)


def _legacy_snapshot_from_lead(lead: dict) -> dict:
	return {
		"record_id": str(uuid.uuid4()),
		"call_sid": lead.get("call_sid"),
		"called_at": lead.get("created_at") or lead.get("updated_at") or datetime.utcnow().isoformat(),
		"completed_at": lead.get("updated_at") or lead.get("created_at") or datetime.utcnow().isoformat(),
		"status": lead.get("status") or "Intake Complete",
		"case_mode": lead.get("case_mode") or "new",
		"answers": lead.get("answers") or [],
		"analysis": lead.get("analysis") or {},
		"call_duration_seconds": lead.get("call_duration_seconds", 0),
	}


def _build_call_snapshot(session: dict, analysis: dict, call_duration_seconds: int) -> dict:
	return {
		"record_id": str(uuid.uuid4()),
		"call_sid": session.get("call_sid"),
		"called_at": session.get("created_at") or datetime.utcnow().isoformat(),
		"completed_at": session.get("completed_at") or datetime.utcnow().isoformat(),
		"status": "Intake Complete" if session.get("mode") == "new" else "Intake Updated",
		"case_mode": session.get("mode", "new"),
		"answers": session.get("answers") or [],
		"analysis": analysis,
		"call_duration_seconds": call_duration_seconds,
	}


def _upsert_partial_intake_lead(session: dict) -> None:
	lead_id = session.get("lead_id")
	if not lead_id:
		return

	existing_lead = get_lead(lead_id) or {}
	now = datetime.utcnow().isoformat()
	answers = session.get("answers") or []
	lead = {
		"id": lead_id,
		"call_sid": session.get("call_sid"),
		"phone_number": session.get("phone_number"),
		"status": "Intake In Progress",
		"first_name": session.get("first_name") or existing_lead.get("first_name"),
		"last_name": session.get("last_name") or existing_lead.get("last_name"),
		"answers": answers,
		"analysis": existing_lead.get("analysis") or {},
		"documents": existing_lead.get("documents") or [],
		"case_mode": session.get("mode", "new"),
		"direction": session.get("direction", "inbound"),
		"call_records": existing_lead.get("call_records") or [],
		"created_at": existing_lead.get("created_at") or session.get("created_at") or now,
		"updated_at": now,
	}
	upsert_lead(lead)


def make_gather(question: str) -> Gather:
	gather = Gather(
		input="speech",
		action="/voice/gather",
		method="POST",
		timeout=VOICE_GATHER_TIMEOUT_SECONDS,
		speech_timeout=VOICE_SPEECH_TIMEOUT,
		speech_model=VOICE_SPEECH_MODEL,
		action_on_empty_result=True,
		language="en-US",
		hints=VOICE_SPEECH_HINTS,
	)
	gather.say(question, voice="alice")
	return gather


def retry_reply(prompt: str, reason: str = "Sorry, I did not get that clearly.") -> VoiceResponse:
	response = VoiceResponse()
	response.say(reason, voice="alice")
	response.pause(length=max(1, VOICE_NO_RESPONSE_WAIT_SECONDS))
	response.append(make_gather(prompt))
	return response


def _speech_confidence(form) -> float | None:
	raw = form.get("Confidence")
	if raw is None or raw == "":
		return None
	try:
		return float(raw)
	except Exception:
		return None


def _speech_is_uncertain(form, speech_result: str, session: dict | None = None) -> bool:
	if session and session.get("direction") == "outbound":
		return False
	confidence = _speech_confidence(form)
	return bool(speech_result) and confidence is not None and confidence < VOICE_MIN_CONFIDENCE


def _question_prompt(question: str) -> str:
	return f"{question} You can answer in one or two sentences."


def _initialize_voice_session(call_sid: str, phone_number: str, *, direction: str = "inbound") -> dict:
	lead_id = str(uuid.uuid4())
	existing_open_case = get_open_lead_by_phone(phone_number)
	awaiting_case_choice = existing_open_case is not None

	session = {
		"lead_id": lead_id,
		"call_sid": call_sid,
		"phone_number": phone_number,
		"direction": direction,
		"question_index": 0,
		"retry_count": 0,
		"awaiting_case_choice": awaiting_case_choice,
		"existing_lead_id": existing_open_case.get("id") if existing_open_case else None,
		"mode": "new",
		"answers": [],
		"complete": False,
		"created_at": datetime.utcnow().isoformat(),
		"updated_at": datetime.utcnow().isoformat(),
	}
	upsert_session(call_sid, session)
	return session


def _initial_voice_response(session: dict, opening_message: str) -> Response:
	response = VoiceResponse()
	if session.get("awaiting_case_choice"):
		first_prompt = (
			f"{opening_message} We found an existing open case for this phone number. "
			"Say update existing case to continue that case, or say open new case to create a new one."
		)
	else:
		first_prompt = f"{opening_message} {_question_prompt(INTAKE_QUESTIONS[0])}"

	response.append(make_gather(first_prompt))
	return Response(content=str(response), media_type="application/xml")


@router.post("/start")
async def voice_start(request: Request):
	form = await request.form()
	call_sid = form.get("CallSid", str(uuid.uuid4()))
	from_number = form.get("From", "")

	session = _initialize_voice_session(call_sid, from_number, direction="inbound")
	return _initial_voice_response(session, VOICE_WELCOME_MESSAGE)


@router.post("/outbound-start")
async def voice_outbound_start(request: Request):
	form = await request.form()
	call_sid = form.get("CallSid", str(uuid.uuid4()))
	to_number = form.get("To", "")
	session = get_session(call_sid)
	if not session or not session.get("question_index"):
		session = _initialize_voice_session(call_sid, to_number, direction="outbound")
		session["source"] = session.get("source") or "potential_leads"
		upsert_session(call_sid, session)

	opening = (
		"Hi, this is Injury Intake AI calling on behalf of the intake team. "
		"Built by Chathrapathi Nikhil Kandagatla. "
		"I will ask a few quick questions about your accident."
	)
	return _initial_voice_response(session, opening)


@router.post("/gather")
async def voice_gather(request: Request, background_tasks: BackgroundTasks):
	form = await request.form()
	call_sid = form.get("CallSid", "")
	speech_result = form.get("SpeechResult", "").strip()

	session = get_session(call_sid)
	if not session:
		response = VoiceResponse()
		response.redirect("/voice/start", method="POST")
		return Response(content=str(response), media_type="application/xml")

	q_index = int(session.get("question_index", 0))
	current_question = INTAKE_QUESTIONS[q_index] if q_index < len(INTAKE_QUESTIONS) else INTAKE_QUESTIONS[-1]

	if session.get("awaiting_case_choice"):
		if not speech_result or _speech_is_uncertain(form, speech_result, session):
			retry_count = int(session.get("retry_count", 0))
			if retry_count < VOICE_MAX_RETRIES_PER_QUESTION:
				session["retry_count"] = retry_count + 1
				upsert_session(call_sid, session)
				reason = "Sorry, I did not hear that." if not speech_result else "Sorry, I am not confident I understood that."
				response = retry_reply("Please say update existing case, or say open new case.", reason)
				return Response(content=str(response), media_type="application/xml")

			response = VoiceResponse()
			response.say("No problem. I will open a new intake for this call.", voice="alice")
			session["mode"] = "new"
			session["awaiting_case_choice"] = False
			session["retry_count"] = 0
			upsert_session(call_sid, session)
			response.append(make_gather(_question_prompt(INTAKE_QUESTIONS[session["question_index"]])))
			return Response(content=str(response), media_type="application/xml")

		choice = speech_result.lower()
		response = VoiceResponse()
		if "update" in choice or "existing" in choice:
			session["mode"] = "update"
			if session.get("existing_lead_id"):
				session["lead_id"] = session["existing_lead_id"]
		elif "new" in choice:
			session["mode"] = "new"
		else:
			retry_count = int(session.get("retry_count", 0))
			if retry_count >= VOICE_MAX_RETRIES_PER_QUESTION:
				session["mode"] = "new"
				session["awaiting_case_choice"] = False
				session["retry_count"] = 0
				upsert_session(call_sid, session)
				response.say("No problem. I will open a new intake for this call.", voice="alice")
				response.append(make_gather(_question_prompt(INTAKE_QUESTIONS[session["question_index"]])))
				return Response(content=str(response), media_type="application/xml")
			session["retry_count"] = retry_count + 1
			upsert_session(call_sid, session)
			response.say("Sorry, I did not understand that choice.", voice="alice")
			response.pause(length=max(1, VOICE_NO_RESPONSE_WAIT_SECONDS))
			response.append(make_gather("Please say update existing case, or say open new case."))
			return Response(content=str(response), media_type="application/xml")

		session["awaiting_case_choice"] = False
		session["retry_count"] = 0
		upsert_session(call_sid, session)
		response.append(make_gather(_question_prompt(INTAKE_QUESTIONS[session["question_index"]])))
		return Response(content=str(response), media_type="application/xml")

	if not speech_result or _speech_is_uncertain(form, speech_result, session):
		retry_count = int(session.get("retry_count", 0))
		if retry_count < VOICE_MAX_RETRIES_PER_QUESTION:
			session["retry_count"] = retry_count + 1
			upsert_session(call_sid, session)
			reason = "Sorry, I did not hear an answer." if not speech_result else "Sorry, I am not confident I understood that."
			response = retry_reply(_question_prompt(current_question), reason)
			return Response(content=str(response), media_type="application/xml")

		speech_result = "[No clear response captured]"

	session["answers"].append({
		"question": current_question,
		"answer": speech_result,
		"speech_confidence": _speech_confidence(form),
	})
	session["retry_count"] = 0

	if q_index == 0:
		session["contact_phone_confirmed"] = speech_result
	elif q_index == 1:
		session["first_name"] = speech_result
	elif q_index == 2:
		session["last_name"] = speech_result

	session["question_index"] = q_index + 1
	upsert_session(call_sid, session)
	_upsert_partial_intake_lead(session)

	response = VoiceResponse()
	if session["question_index"] < len(INTAKE_QUESTIONS):
		next_question = _question_prompt(INTAKE_QUESTIONS[session["question_index"]])
		if speech_result == "[No clear response captured]":
			response.say("No problem. We can come back to that later.", voice="alice")
		response.append(make_gather(next_question))
		return Response(content=str(response), media_type="application/xml")

	session["complete"] = True
	session["completed_at"] = datetime.utcnow().isoformat()
	upsert_session(call_sid, session)
	request_origin = str(request.base_url).rstrip("/")
	background_tasks.add_task(_finalize_completed_intake, dict(session), request_origin)

	response.say(
		"Thank you. Your intake is complete. We will send you a secure document upload link shortly. "
		"A team member can review your case summary shortly.",
		voice="alice",
	)
	response.hangup()
	return Response(content=str(response), media_type="application/xml")
