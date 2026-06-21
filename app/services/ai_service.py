import json
from typing import List, Dict, Any
import google.generativeai as genai
from app.config import GEMINI_API_KEY, GEMINI_MODEL
from app.models import CaseAnalysis


def fallback_rule_based_analysis(answers: List[Dict[str, str]]) -> Dict[str, Any]:
    combined = " ".join([a.get("answer", "") for a in answers]).lower()
    score = 20
    breakdown = {
        "base": 20,
        "medical_treatment": 0,
        "injury_severity": 0,
        "liability_clarity": 0,
        "police_report": 0,
        "already_represented": 0,
    }
    reasons: List[str] = []

    if any(word in combined for word in ["hospital", "urgent care", "doctor", "therapy", "ambulance", "er"]):
        score += 20
        breakdown["medical_treatment"] = 20
        reasons.append("Medical treatment mentioned (+20).")
    if any(word in combined for word in ["injured", "pain", "back", "neck", "broken", "fracture", "head", "shoulder"]):
        score += 25
        breakdown["injury_severity"] = 25
        reasons.append("Injury symptoms reported (+25).")
    if any(word in combined for word in ["rear", "hit me", "their fault", "red light", "stop sign", "slip", "fall"]):
        score += 20
        breakdown["liability_clarity"] = 20
        reasons.append("Clear liability indicators found (+20).")
    if any(word in combined for word in ["police", "report", "incident"]):
        score += 10
        breakdown["police_report"] = 10
        reasons.append("Police/incident report referenced (+10).")
    if any(word in combined for word in ["attorney", "lawyer", "represented"]):
        score -= 35
        breakdown["already_represented"] = -35
        reasons.append("Caller appears already represented (-35).")

    score = max(0, min(100, score))

    if score >= 75:
        status = "Qualified"
    elif score >= 45:
        status = "Maybe Qualified"
    else:
        status = "Not Qualified"

    missing_documents = []
    if "police" not in combined and "report" not in combined:
        missing_documents.append("Police or incident report")
    if not any(word in combined for word in ["photo", "pictures", "image"]):
        missing_documents.append("Accident photos")
    if not any(word in combined for word in ["bill", "medical", "hospital"]):
        missing_documents.append("Medical bills or treatment records")
    if "insurance" not in combined:
        missing_documents.append("Insurance information")

    low = score * 300
    high = score * 900

    result = CaseAnalysis(
        case_type="Personal Injury",
        injury_summary="Caller reported possible accident-related injuries. Manual review recommended.",
        liability_summary="Liability should be reviewed based on the caller narrative and available documents.",
        missing_documents=missing_documents,
        qualification_status=status,
        lead_score=score,
        settlement_estimate_low=low,
        settlement_estimate_high=high,
        recommended_next_action="Send SMS document upload link and route high-score leads to intake staff.",
        case_summary="Personal injury intake completed by phone. Review answers, documents, liability, and treatment details.",
    ).model_dump()
    result["score_breakdown"] = breakdown
    result["score_reasons"] = reasons
    return result


def analyze_case_with_ai(answers: List[Dict[str, str]]) -> Dict[str, Any]:
    if not GEMINI_API_KEY or GEMINI_API_KEY in {
        "your_google_ai_studio_or_vertex_api_key_here",
    }:
        return fallback_rule_based_analysis(answers)

    genai.configure(api_key=GEMINI_API_KEY)
    model = genai.GenerativeModel(GEMINI_MODEL)

    prompt = f"""
You are an AI intake assistant for a personal injury law firm.
Analyze the caller's intake answers and return JSON only.

Return this exact JSON shape:
{{
  "case_type": "Auto accident, premises liability, dog bite, workplace injury, or unknown",
  "injury_summary": "short summary",
  "liability_summary": "short summary",
  "missing_documents": ["document 1", "document 2"],
  "qualification_status": "Qualified, Maybe Qualified, or Not Qualified",
  "lead_score": 0,
  "settlement_estimate_low": 0,
  "settlement_estimate_high": 0,
  "recommended_next_action": "short next action",
  "case_summary": "plain English case summary",
    "disclaimer": "This is an internal estimate only, not legal advice.",
    "score_breakdown": {{
        "base": 0,
        "medical_treatment": 0,
        "injury_severity": 0,
        "liability_clarity": 0,
        "police_report": 0,
        "already_represented": 0
    }},
    "score_reasons": ["short reason 1", "short reason 2"]
}}

Scoring guidance:
- Injury + medical treatment increases score.
- Clear third-party fault increases score.
- Recent accident increases score.
- Existing attorney lowers score.
- No injury or no liability lowers score.

Caller answers:
{json.dumps(answers, indent=2)}
"""

    try:
        result = model.generate_content(
            prompt + "\n\nReturn valid JSON only. Do not include markdown.",
            generation_config={"temperature": 0.2},
        )
        content = (getattr(result, "text", None) or "{}").strip()
        if content.startswith("```"):
            content = content.strip("`")
            if content.lower().startswith("json"):
                content = content[4:].strip()
        data = json.loads(content)
        parsed = CaseAnalysis(**data).model_dump()

        # Keep Gemini's narrative, but backfill deterministic scoring details when missing.
        fallback = fallback_rule_based_analysis(answers)
        parsed["score_breakdown"] = data.get("score_breakdown") or fallback.get("score_breakdown") or {}
        parsed["score_reasons"] = data.get("score_reasons") or fallback.get("score_reasons") or []
        return parsed
    except Exception as exc:
        fallback = fallback_rule_based_analysis(answers)
        fallback["case_summary"] += f" AI fallback used because of error: {str(exc)}"
        return fallback
