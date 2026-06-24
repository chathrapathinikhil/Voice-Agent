import html
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import quote

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from app.config import APP_NAME, FOLLOW_UP_ENABLED
from app.routes.voice import router as voice_router
from app.routes.sms import router as sms_router
from app.routes.leads import router as leads_router
from app.routes.retainer import router as retainer_router
from app.routes.follow_ups import router as follow_ups_router
from app.routes.outbound import router as outbound_router
from app.services.access_control import AccessConfigError, AccessDeniedError, authorize_request
from app.storage.json_store import get_leads

_scheduler = BackgroundScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if FOLLOW_UP_ENABLED:
        from app.services.follow_up_service import process_pending_follow_ups
        from app.services.outbound_call_service import process_due_outbound_retries
        _scheduler.add_job(process_pending_follow_ups, "interval", hours=1, id="follow_up_processor", replace_existing=True)
        _scheduler.add_job(process_due_outbound_retries, "interval", hours=1, id="outbound_retry_processor", replace_existing=True)
        _scheduler.start()
        print("[Follow-ups] Background scheduler started — running every hour.")
    yield
    if _scheduler.running:
        _scheduler.shutdown(wait=False)


app = FastAPI(title=APP_NAME, lifespan=lifespan)

app.include_router(voice_router)
app.include_router(sms_router)
app.include_router(leads_router)
app.include_router(retainer_router)
app.include_router(follow_ups_router)
app.include_router(outbound_router)


@app.get("/health")
async def health():
    return {"status": "ok", "app": APP_NAME}


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    try:
        authorize_request(request, {"admin", "intake", "viewer"})
    except AccessConfigError as exc:
        return HTMLResponse(f"<h2>Access control misconfigured</h2><p>{html.escape(str(exc))}</p>", status_code=503)
    except AccessDeniedError as exc:
        return HTMLResponse(f"<h2>Access denied</h2><p>{html.escape(str(exc))}</p>", status_code=403)

    role = (request.headers.get("X-User-Role") or request.query_params.get("role") or "").strip()
    token = (request.headers.get("X-Access-Token") or request.query_params.get("token") or "").strip()
    auth_query = f"?role={quote(role)}&token={quote(token)}" if role and token else ""
    role_name = role.lower()
    can_upload_documents = role_name in {"admin", "intake", "viewer"}
    can_manage_followups = role_name in {"admin", "intake"}
    can_sign_retainer = role_name == "viewer"
    can_download_retainer = role_name in {"admin", "intake", "viewer"}
    can_manage_outbound = role_name in {"admin", "intake"}
    outbound_action = ""
    if can_manage_outbound:
        separator = "&" if auth_query else "?"
        outbound_query = f"{auth_query}{separator}force=true"
        outbound_action = (
            f"<form class='dashboard-action-form' data-success-message='Potential lead calls started.' method='post' action='/outbound/potential-leads/call{outbound_query}' style='display:inline'>"
            "<button type='submit' class='rounded-full bg-slate-900 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-700'>"
            "Call Potential Leads"
            "</button></form>"
        )

    leads = list(reversed(get_leads()))

    def esc(value: object) -> str:
        return html.escape(str(value if value is not None else "-"))

    def tone_for_score(score: object) -> str:
        try:
            n = int(score)
        except Exception:
            return "bg-slate-200 text-slate-700"
        if n >= 80:
            return "bg-emerald-100 text-emerald-800"
        if n >= 50:
            return "bg-amber-100 text-amber-800"
        return "bg-rose-100 text-rose-800"

    def format_duration(seconds: object) -> str:
        try:
            total_seconds = max(0, int(seconds))
        except Exception:
            total_seconds = 0
        minutes = total_seconds // 60
        rem_seconds = total_seconds % 60
        return f"{minutes}m {rem_seconds:02d}s"

    def format_timestamp(value: object) -> str:
        text = str(value or "").strip()
        if not text:
            return "-"
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
        except Exception:
            return esc(text)

    def format_money(value: object) -> str:
        try:
            amount = int(float(value or 0))
        except Exception:
            amount = 0
        if amount <= 0:
            return "-"
        return f"${amount:,}"

    def format_file_size(size_bytes: object) -> str:
        try:
            size = max(0, int(size_bytes or 0))
        except Exception:
            size = 0
        if size >= 1024 * 1024:
            return f"{size / (1024 * 1024):.1f} MB"
        if size >= 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size} B"

    def _documents_html(lead: dict, esc_fn, fmt_size) -> str:
        documents = lead.get("documents") or []
        if not documents:
            return (
                "<details class='rounded-xl border border-slate-200 bg-white p-4'>"
                "<summary class='cursor-pointer list-none font-semibold text-slate-900'>Uploaded Documents</summary>"
                "<p class='mt-3 text-sm text-slate-600'>No documents uploaded yet.</p>"
                "</details>"
            )

        items_html = ""
        for doc in documents:
            document_type = esc_fn(doc.get("document_type") or "Document")
            filename = esc_fn(doc.get("filename") or "Unnamed file")
            content_type = esc_fn(doc.get("content_type") or "-")
            transport = esc_fn(doc.get("transport") or "upload")
            size = esc_fn(fmt_size(doc.get("size_bytes")))
            uploaded_at = esc_fn(format_timestamp(doc.get("uploaded_at"))) if doc.get("uploaded_at") else "-"
            items_html += (
                "<div class='rounded-lg border border-slate-100 bg-slate-50 px-3 py-2'>"
                f"<div class='flex flex-wrap items-center justify-between gap-2'>"
                f"<p class='font-semibold text-slate-900'>{document_type}</p>"
                f"<span class='rounded-full bg-white px-2 py-0.5 text-xs font-medium text-slate-600'>{size}</span>"
                "</div>"
                f"<p class='mt-1 break-all text-sm text-slate-700'>{filename}</p>"
                f"<p class='mt-1 text-xs text-slate-500'>Type: {content_type} &bull; Source: {transport} &bull; Uploaded: {uploaded_at}</p>"
                "</div>"
            )

        return (
            "<details class='rounded-xl border border-slate-200 bg-white p-4' open>"
            f"<summary class='cursor-pointer list-none font-semibold text-slate-900'>Uploaded Documents ({len(documents)})</summary>"
            f"<div class='mt-3 grid gap-2 md:grid-cols-2'>{items_html}</div>"
            "</details>"
        )

    def _follow_up_timeline_html(group: list, esc_fn, fmt_ts) -> str:
        _status_style = {
            "pending": ("bg-amber-100 text-amber-800", "Pending"),
            "sent": ("bg-emerald-100 text-emerald-800", "Sent"),
            "failed": ("bg-rose-100 text-rose-800", "Failed"),
            "skipped": ("bg-slate-100 text-slate-500", "Skipped"),
        }
        all_fus = []
        for lead in group:
            for fu in lead.get("follow_ups") or []:
                all_fus.append(fu)
        if not all_fus:
            return ""
        items_html = ""
        for fu in all_fus:
            st = str(fu.get("status", "pending")).lower()
            cls, label = _status_style.get(st, ("bg-slate-100 text-slate-600", st.title()))
            fu_type = esc_fn(fu.get("type", "-").replace("day", "Day "))
            sched = fmt_ts(fu.get("scheduled_at"))
            sent = fmt_ts(fu.get("sent_at")) if fu.get("sent_at") else "-"
            channel = esc_fn(fu.get("channel") or "-")
            items_html += (
                f"<div class='flex flex-wrap items-center gap-3 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs'>"
                f"<span class='font-semibold text-slate-700 w-14'>{fu_type}</span>"
                f"<span class='rounded-full px-2 py-0.5 font-medium {cls}'>{label}</span>"
                f"<span class='text-slate-500'>Scheduled: {sched}</span>"
                f"<span class='text-slate-500'>Sent: {sent}</span>"
                f"<span class='text-slate-400 capitalize'>{channel}</span>"
                f"</div>"
            )
        return (
            "<details class='rounded-xl border border-indigo-100 bg-indigo-50/50 p-4'>"
            "<summary class='cursor-pointer list-none font-semibold text-indigo-900'>Follow-up Timeline</summary>"
            f"<div class='mt-3 space-y-2'>{items_html}</div>"
            "</details>"
        )

    def _record_detail_html(
        record: dict,
        lead: dict,
        lead_id: str,
        esc_fn,
        fmt_duration,
        fmt_timestamp,
        tone_fn,
        can_upload_documents: bool,
        can_manage_followups: bool,
        can_sign_retainer: bool,
        can_download_retainer: bool,
        auth_query: str,
    ) -> str:
        analysis = record.get("analysis") or {}
        status = esc_fn(lead.get("status") if lead.get("retainer_signed") else (record.get("status") or lead.get("status") or "New"))
        qualification = esc_fn(analysis.get("qualification_status") or "Unscored")
        score = esc_fn(analysis.get("lead_score", "-"))
        summary = esc_fn(analysis.get("case_summary") or "No case summary available.")
        settlement_low = format_money(analysis.get("settlement_estimate_low"))
        settlement_high = format_money(analysis.get("settlement_estimate_high"))
        cost_low = format_money(analysis.get("cost_estimate_low"))
        cost_high = format_money(analysis.get("cost_estimate_high"))
        cost_notes = esc_fn(analysis.get("cost_estimate_notes") or "No cost estimate notes available.")
        called_at = esc_fn(fmt_timestamp(record.get("called_at") or lead.get("created_at")))
        completed_at = esc_fn(fmt_timestamp(record.get("completed_at") or lead.get("updated_at")))
        call_duration = fmt_duration(record.get("call_duration_seconds", 0))
        case_mode = esc_fn(str(record.get("case_mode") or lead.get("case_mode") or "new").capitalize())
        score_breakdown = analysis.get("score_breakdown") or {}
        score_reasons = analysis.get("score_reasons") or []
        score_tone = tone_fn(analysis.get("lead_score"))

        breakdown_html = ""
        for k, v in score_breakdown.items():
            label = esc_fn(k.replace("_", " ").title())
            value = esc_fn(v)
            breakdown_html += f"<div class='rounded-md bg-slate-50 px-3 py-2 text-xs'><span class='text-slate-500'>{label}</span><div class='font-semibold text-slate-900'>{value}</div></div>"
        reasons_html = "".join([f"<li>{esc_fn(r)}</li>" for r in score_reasons])

        answers_html = ""
        for answer in record.get("answers") or []:
            q = esc_fn(answer.get("question", ""))
            a = esc_fn(answer.get("answer", "-"))
            answers_html += f"<div class='rounded-lg bg-slate-50 p-3'><p class='font-medium text-slate-900'>{q}</p><p class='mt-1 text-slate-700'>{a}</p></div>"

        action_buttons = ""
        if can_upload_documents:
            action_buttons += (
                f"<a class='rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium hover:bg-slate-50' href='/upload/{lead_id}{auth_query}' target='_blank' rel='noreferrer'>Upload Docs</a>"
            )
        if can_sign_retainer and not lead.get("retainer_signed"):
            action_buttons += (
                f"<a class='rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium hover:bg-slate-50' href='/retainer/{lead_id}{auth_query}' target='_blank' rel='noreferrer'>Sign LOR</a>"
            )
        if can_download_retainer and lead.get("retainer_signed"):
            action_buttons += (
                f"<a class='rounded-lg border border-emerald-300 bg-emerald-50 px-3 py-2 text-sm font-medium text-emerald-700 hover:bg-emerald-100' href='/retainer/{lead_id}/download{auth_query}'>Download Signed LOR</a>"
            )
        if can_manage_followups:
            action_buttons += (
                f"<form class='dashboard-action-form' data-success-message='Follow-up sent.' method='post' action='/follow-ups/leads/{lead_id}/follow-up{auth_query}' style='display:inline'><button type='submit' class='rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-2 text-sm font-medium text-indigo-700 hover:bg-indigo-100'>Follow Up Now</button></form>"
            )

        return f"""
        <details class="rounded-2xl border border-slate-200 bg-white p-4">
            <summary class="cursor-pointer list-none">
                <div class="flex flex-wrap items-center gap-2">
                    <span class="rounded-full bg-sky-100 px-3 py-1 text-xs font-semibold text-sky-800">{status}</span>
                    <span class="rounded-full px-3 py-1 text-xs font-semibold {score_tone}">Score: {score}</span>
                    <span class="rounded-full bg-indigo-100 px-3 py-1 text-xs font-semibold text-indigo-800">{qualification}</span>
                    <span class="text-sm font-semibold text-slate-900">Open call snapshot</span>
                </div>
                <p class="mt-2 text-xs text-slate-500">Called at: {called_at} • Completed: {completed_at} • Duration: {call_duration} • Mode: {case_mode}</p>
            </summary>
            <div class="mt-4 space-y-3">
                <details class="rounded-xl border border-slate-200 bg-slate-50 p-4">
                    <summary class="cursor-pointer list-none font-semibold text-slate-900">Case Summary</summary>
                    <p class="mt-2 leading-relaxed text-slate-700">{summary}</p>
                </details>
                <details class="rounded-xl border border-slate-200 bg-white p-4" open>
                    <summary class="cursor-pointer list-none font-semibold text-slate-900">Estimates</summary>
                    <div class="mt-3 grid gap-2 md:grid-cols-2">
                        <div class="rounded-lg bg-emerald-50 px-3 py-2">
                            <p class="text-xs font-medium uppercase text-emerald-700">Settlement Estimate</p>
                            <p class="mt-1 text-lg font-semibold text-emerald-950">{settlement_low} - {settlement_high}</p>
                        </div>
                        <div class="rounded-lg bg-amber-50 px-3 py-2">
                            <p class="text-xs font-medium uppercase text-amber-700">Estimated Case Costs</p>
                            <p class="mt-1 text-lg font-semibold text-amber-950">{cost_low} - {cost_high}</p>
                        </div>
                    </div>
                    <p class="mt-3 text-sm leading-relaxed text-slate-700">{cost_notes}</p>
                </details>
                {_documents_html(lead, esc_fn, format_file_size)}
                <details class="rounded-xl border border-slate-200 bg-white p-4">
                    <summary class="cursor-pointer list-none font-semibold text-slate-900">Intake Answers</summary>
                    <div class="mt-3 space-y-3">{answers_html or '<p class="text-slate-600">No answers recorded.</p>'}</div>
                </details>
                <details class="rounded-xl border border-slate-200 bg-white p-4">
                    <summary class="cursor-pointer list-none font-semibold text-slate-900">Score Breakdown</summary>
                    <div class="mt-3 grid gap-2 md:grid-cols-3">{breakdown_html or '<p class="text-slate-600">No score breakdown available.</p>'}</div>
                    <ul class="mt-3 list-disc pl-5 text-sm text-slate-700">{reasons_html or '<li>No scoring reasons available.</li>'}</ul>
                </details>
                <div class="flex shrink-0 flex-wrap gap-2">{action_buttons}</div>
            </div>
        </details>
        """

    def call_entries_for_lead(lead: dict) -> list:
        records = list(lead.get("call_records") or [])
        if not records:
            records = [{
                "record_id": lead.get("id"),
                "call_sid": lead.get("call_sid"),
                "called_at": lead.get("created_at") or lead.get("updated_at"),
                "completed_at": lead.get("updated_at") or lead.get("created_at"),
                "status": lead.get("status"),
                "case_mode": lead.get("case_mode"),
                "answers": lead.get("answers") or [],
                "analysis": lead.get("analysis") or {},
                "call_duration_seconds": lead.get("call_duration_seconds", 0),
            }]

        entries = []
        for record in records:
            entries.append({
                "lead": lead,
                "lead_id": lead.get("id"),
                "record": record,
                "sort_time": str(record.get("called_at") or record.get("completed_at") or lead.get("updated_at") or ""),
            })
        return entries

    total = len(leads)
    qualified = sum(1 for lead in leads if "qualified" in str((lead.get("analysis") or {}).get("qualification_status", "")).lower())
    signed = sum(1 for lead in leads if "signed" in str(lead.get("status", "")).lower())
    grouped = {}
    for lead in leads:
        key = str(lead.get("phone_number") or "Unknown")
        grouped.setdefault(key, []).append(lead)
    cards = ""
    for phone_key, group in grouped.items():
        latest = group[0]
        phone = esc(phone_key or "Unknown phone")
        first_name = esc(latest.get("first_name") or "")
        last_name = esc(latest.get("last_name") or "")
        caller_name = (f"{first_name} {last_name}").strip()
        all_entries = []
        for lead in group:
            all_entries.extend(call_entries_for_lead(lead))
        all_entries.sort(key=lambda item: item["sort_time"], reverse=True)

        entry_cards = "".join(
            [
                _record_detail_html(
                    item["record"],
                    item["lead"],
                    item["lead_id"],
                    esc,
                    format_duration,
                    format_timestamp,
                    tone_for_score,
                    can_upload_documents,
                    can_manage_followups,
                    can_sign_retainer,
                    can_download_retainer,
                    auth_query,
                )
                for item in all_entries
            ]
        )

        cards += f"""
        <details class="rounded-2xl border border-slate-200 bg-white p-5 transition hover:shadow-lg">
            <summary class="cursor-pointer list-none">
                <div class="flex items-start gap-3">
                    <div class="mt-1 h-3 w-3 rounded-full bg-emerald-400"></div>
                    <div class="w-full">
                        <p class="text-lg font-semibold text-slate-900">{phone}</p>
                        <p class="text-sm text-slate-600">{caller_name or 'Name not captured yet'}</p>
                        <p class="mt-1 text-xs text-slate-500">{len(all_entries)} call snapshot(s) • use this dropdown to expand the lead</p>
                    </div>
                </div>
            </summary>
            <div class="mt-4 space-y-3">
                {_follow_up_timeline_html(group, esc, format_timestamp) if can_manage_followups else ""}
                <div class="space-y-3">{entry_cards}</div>
            </div>
        </details>
        """

    if not cards:
        cards = """
        <div class="rounded-2xl border border-dashed border-slate-300 bg-slate-50 p-8 text-center">
            <h2 class="text-2xl font-bold">No Leads Yet</h2>
            <p class="mt-2 text-slate-600">Call your Twilio number to generate the first intake lead.</p>
        </div>
        """

    page = f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{esc(APP_NAME)}</title>
    <link rel="preconnect" href="https://fonts.googleapis.com" />
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
    <link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=IBM+Plex+Sans:wght@400;500;600&display=swap" rel="stylesheet" />
    <script src="https://cdn.tailwindcss.com"></script>
    <style>
        body {{ font-family: 'IBM Plex Sans', sans-serif; }}
        h1, h2 {{ font-family: 'Space Grotesk', sans-serif; }}
        summary::-webkit-details-marker {{ display: none; }}
    </style>
</head>
<body class="min-h-screen bg-[radial-gradient(circle_at_top_right,_#c7f9ff_0%,_#f1f5f9_42%,_#e2e8f0_100%)] p-4 md:p-8 text-slate-900">
    <div class="mx-auto max-w-7xl rounded-3xl border border-white/70 bg-white/90 p-6 shadow-2xl backdrop-blur md:p-8">
        <div class="flex flex-col gap-6 md:flex-row md:items-end md:justify-between">
            <div>
                <p class="inline-flex items-center rounded-full bg-sky-100 px-3 py-1 text-xs font-semibold uppercase tracking-wide text-sky-900">Live Intake Command Center</p>
                <h1 class="mt-3 text-4xl leading-tight md:text-5xl">{esc(APP_NAME)}</h1>
                <p class="mt-3 max-w-2xl text-slate-700">Call-log style intake cockpit with timeline-like entries, full summaries, and answer drilldowns.</p>
            </div>
            <div class="grid grid-cols-3 gap-3 text-center">
                <div class="rounded-xl bg-slate-900 px-4 py-3 text-white"><p class="text-xs uppercase text-slate-300">Total</p><p class="text-2xl font-bold">{total}</p></div>
                <div class="rounded-xl bg-emerald-600 px-4 py-3 text-white"><p class="text-xs uppercase text-emerald-100">Qualified</p><p class="text-2xl font-bold">{qualified}</p></div>
                <div class="rounded-xl bg-indigo-600 px-4 py-3 text-white"><p class="text-xs uppercase text-indigo-100">Signed</p><p class="text-2xl font-bold">{signed}</p></div>
            </div>
        </div>
        <div class="mt-6 flex flex-wrap gap-2 text-sm">
            <span class="rounded-full bg-slate-100 px-3 py-1 text-slate-700">Voice webhook: /voice/start</span>
            <span class="rounded-full bg-slate-100 px-3 py-1 text-slate-700">SMS webhook: /sms</span>
            <span class="rounded-full bg-slate-100 px-3 py-1 text-slate-700">Health: /health</span>
            {outbound_action}
        </div>
        <div class="mt-8 grid gap-4">{cards}</div>
    </div>
    <div id="dashboard-toast" class="fixed bottom-5 right-5 z-50 hidden max-w-sm rounded-lg bg-slate-950 px-4 py-3 text-sm font-semibold text-white shadow-xl"></div>
    <script>
        const toast = document.getElementById("dashboard-toast");
        let toastTimer;

        function showToast(message, isError = false) {{
            toast.textContent = message;
            toast.className = `fixed bottom-5 right-5 z-50 max-w-sm rounded-lg px-4 py-3 text-sm font-semibold text-white shadow-xl ${{isError ? "bg-rose-700" : "bg-slate-950"}}`;
            clearTimeout(toastTimer);
            toastTimer = setTimeout(() => {{
                toast.classList.add("hidden");
            }}, 3500);
        }}

        document.querySelectorAll(".dashboard-action-form").forEach((form) => {{
            form.addEventListener("submit", async (event) => {{
                event.preventDefault();
                const button = form.querySelector("button");
                const originalText = button ? button.textContent : "";
                if (button) {{
                    button.disabled = true;
                    button.textContent = "Sending...";
                }}

                try {{
                    const response = await fetch(form.action, {{
                        method: form.method || "POST",
                        headers: {{"Accept": "application/json"}},
                    }});
                    if (!response.ok) {{
                        throw new Error("Request failed");
                    }}
                    showToast(form.dataset.successMessage || "Sent.");
                }} catch (error) {{
                    showToast("Could not complete that action.", true);
                }} finally {{
                    if (button) {{
                        button.disabled = false;
                        button.textContent = originalText;
                    }}
                }}
            }});
        }});
    </script>
</body>
</html>
"""
    return HTMLResponse(page)
