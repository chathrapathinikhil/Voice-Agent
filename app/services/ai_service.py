import json
import re
from typing import List, Dict, Any, Optional
import google.generativeai as genai
from app.config import GEMINI_API_KEY, GEMINI_MODEL
from app.models import CaseAnalysis

# ---------------------------------------------------------------------------
# Industry-standard 4-pillar lead scoring rubric
# Based on: Exclusive Leads Agency PI Scoring Rubric (2026) and AllLaw
# multiplier method for settlement estimation.
#
# SCORING (raw 0–28, normalized to 0–100):
#   Pillar 1 – Injury Severity      0–8 pts
#   Pillar 2 – Liability Strength   0–8 pts  (can be reduced by negative signals)
#   Pillar 3 – Insurance/Coverage   0–5 pts  (can be reduced by negative signals)
#   Pillar 4 – Case Stage           0–7 pts
#
# Qualification thresholds (normalized score):
#   >= 75  → Qualified        (raw >= 21)
#   45–74  → Maybe Qualified  (raw 13–20)
#   < 45   → Not Qualified    (raw < 13)
#
# SETTLEMENT (industry multiplier method):
#   1. Estimate likely medical expenses from injury severity tier.
#   2. Choose a pain-and-suffering multiplier (1.5–5×) based on
#      liability clarity and injury severity.
#   3. Total estimate ≈ medical_estimate × (1 + multiplier)
#      (medicals + pain-and-suffering component)
# ---------------------------------------------------------------------------


def _parse_dollar_amount(text: str) -> Optional[float]:
    """Extract the best single dollar estimate from a free-text answer.

    Handles formats like: "$5,000", "five thousand", "around 3k", "10 to 15 thousand",
    "a few hundred", "not sure", etc.

    Returns None when the caller said they don't know or gave no number.
    When a range is given, returns the midpoint.
    """
    text = text.lower().strip()

    # Explicit "don't know / not sure / none" signals
    if any(p in text for p in ["not sure", "don't know", "no idea", "haven't", "nothing",
                                "none", "zero", "n/a", "not yet", "no bills", "no cost",
                                "no loss", "no damage", "didn't lose"]):
        return None

    # Word-number map for spoken amounts
    word_map = {
        "hundred": 100, "hundreds": 100,
        "thousand": 1_000, "thousands": 1_000,
        "k": 1_000,
        "million": 1_000_000,
    }
    spoken_digits = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
        "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
        "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
        "couple": 2, "few": 3, "several": 4,
    }

    # Replace commas in numbers so regex captures them cleanly
    text_clean = re.sub(r"(\d),(\d)", r"\1\2", text)

    # Find all "number [unit]" tokens in order, e.g. "10 thousand", "15k", "200"
    token_pattern = re.compile(
        r"(\d+(?:\.\d+)?)\s*(k\b|thousand|million|hundred)?", re.IGNORECASE
    )
    # Also detect trailing shared unit: "between 10 and 15 thousand"
    trailing_unit_match = re.search(
        r"\b(\d+)\s+(?:and|to|or)\s+(\d+)\s+(k\b|thousand|million|hundred)", text_clean, re.IGNORECASE
    )
    if trailing_unit_match:
        a_val = float(trailing_unit_match.group(1))
        b_val = float(trailing_unit_match.group(2))
        unit = word_map.get(trailing_unit_match.group(3).lower().rstrip(), 1)
        return ((a_val + b_val) / 2) * unit

    numeric_values = []
    for m in token_pattern.finditer(text_clean):
        val = float(m.group(1))
        unit_str = (m.group(2) or "").lower().rstrip()
        if unit_str:
            val *= word_map.get(unit_str, 1)
        elif val < 10:
            # Small bare integers are ambiguous (could be "3 visits") — skip
            continue
        numeric_values.append(val)

    if numeric_values:
        if len(numeric_values) >= 2:
            return (numeric_values[0] + numeric_values[-1]) / 2  # midpoint of range
        return numeric_values[0]

    # Spoken-word fallback
    for digit_word, digit_val in spoken_digits.items():
        if digit_word in text:
            for unit_word, unit_val in word_map.items():
                if unit_word in text:
                    return digit_val * unit_val

    # Vague qualitative signals → rough midpoint estimates
    if "a few hundred" in text or "few hundred" in text:
        return 300
    if "a couple hundred" in text or "couple hundred" in text:
        return 200
    if "a few thousand" in text or "few thousand" in text:
        return 4_000
    if "a couple thousand" in text or "couple thousand" in text:
        return 2_000
    if "several thousand" in text:
        return 6_000
    if "hundreds" in text:
        return 300
    if "thousands" in text:
        return 5_000

    return None


def _extract_economic_damages(answers: List[Dict[str, str]]) -> Dict[str, Optional[float]]:
    """Pull medical bills, lost wages, and property damage from intake answers.

    Looks for the three economic damage questions by matching keywords in the
    question text, then parses dollar amounts from the corresponding answer.
    """
    medical_bills: Optional[float] = None
    lost_wages: Optional[float] = None
    property_damage: Optional[float] = None

    for item in answers:
        q = item.get("question", "").lower()
        a = item.get("answer", "")

        if any(kw in q for kw in ["billed", "medical treatment", "medical cost", "paid for medical"]):
            medical_bills = _parse_dollar_amount(a)
        elif any(kw in q for kw in ["missed any work", "income", "lost wages", "lost so far"]):
            lost_wages = _parse_dollar_amount(a)
        elif any(kw in q for kw in ["repair", "property damage", "out-of-pocket", "vehicle"]):
            property_damage = _parse_dollar_amount(a)

    return {
        "medical_bills": medical_bills,
        "lost_wages": lost_wages,
        "property_damage": property_damage,
    }


def _normalize_score(raw: int) -> int:
    """Map raw 0-28 score to 0-100 display score preserving 75/45 thresholds.

    Rubric bands (Exclusive Leads Agency 2026):
      Green  (15–28 raw) → Qualified      → 75–100
      Yellow  (8–14 raw) → Maybe Qualified → 45–74
      Red     (0–7  raw) → Not Qualified   → 0–44
    """
    raw = max(0, min(28, raw))
    if raw >= 15:          # Qualified band (15–28 → 75–100)
        return round(75 + (raw - 15) / 13 * 25)
    elif raw >= 8:         # Maybe Qualified band (8–14 → 45–74)
        return round(45 + (raw - 8) / 7 * 30)
    else:                  # Not Qualified band (0–7 → 0–44)
        return round(raw / 7 * 44) if raw > 0 else 0


def fallback_rule_based_analysis(answers: List[Dict[str, str]]) -> Dict[str, Any]:
    combined = " ".join([a.get("answer", "") for a in answers]).lower()
    reasons: List[str] = []

    # ------------------------------------------------------------------
    # PILLAR 1: Injury Severity (0–8 pts)
    # ------------------------------------------------------------------
    injury_raw = 0

    # ER / hospital stay (most severe treatment signal)
    if any(w in combined for w in ["hospital", "admitted", "emergency room", "ambulance", "icu"]):
        injury_raw += 2
        reasons.append("Hospital/ER visit indicates significant injury (+2 injury).")
    elif any(w in combined for w in ["urgent care", "doctor", "clinic", "physician"]):
        injury_raw += 1
        reasons.append("Medical visit to urgent care or doctor (+1 injury).")

    # Imaging ordered
    if any(w in combined for w in ["mri", "x-ray", "xray", "x ray", "ct scan", "imaging", "scan"]):
        injury_raw += 2
        reasons.append("Diagnostic imaging ordered or received (+2 injury).")

    # Surgery or injections
    if any(w in combined for w in ["surgery", "surgical", "operation", "injection", "steroid", "epidural"]):
        injury_raw += 3
        reasons.append("Surgery or injections involved (+3 injury).")

    # Missed work
    if any(w in combined for w in ["week", "weeks", "month", "months"]) and any(w in combined for w in ["work", "job", "missed"]):
        injury_raw += 2
        reasons.append("Extended time missed from work (+2 injury).")
    elif any(w in combined for w in ["missed work", "miss work", "couldn't work", "days off"]):
        injury_raw += 1
        reasons.append("Missed some work due to injury (+1 injury).")

    injury_raw = min(8, injury_raw)

    # ------------------------------------------------------------------
    # PILLAR 2: Liability Strength (0–8 pts, floor at 0)
    # ------------------------------------------------------------------
    liability_raw = 0

    # Police report / incident report
    if any(w in combined for w in ["police report", "incident report", "filed a report", "officer came"]):
        liability_raw += 3
        reasons.append("Police or incident report filed (+3 liability).")
    elif any(w in combined for w in ["police", "officer", "report", "citation"]):
        liability_raw += 1
        reasons.append("Police or report referenced (+1 liability).")

    # Traffic citation / ticket to other party
    if any(w in combined for w in ["ticket", "citation", "cited", "charged", "fault"]) and \
       any(w in combined for w in ["other", "they", "them", "driver", "person"]):
        liability_raw += 2
        reasons.append("Other party cited or at fault (+2 liability).")

    # Witnesses or video evidence
    if any(w in combined for w in ["witness", "witnesses", "camera", "dashcam", "video", "footage", "surveillance"]):
        liability_raw += 2
        reasons.append("Witnesses or video evidence present (+2 liability).")

    # Clear fault narrative (rear-end, red light, slip/fall)
    if any(w in combined for w in ["rear", "rear-ended", "hit from behind", "ran a red", "red light",
                                    "stop sign", "slipped", "fell", "slip and fall", "their fault",
                                    "hit me", "ran into me", "struck me"]):
        liability_raw += 1
        reasons.append("Clear fault narrative in caller's account (+1 liability).")

    # Negative: caller admits fault
    if any(w in combined for w in ["my fault", "i caused", "i ran", "i wasn't paying"]):
        liability_raw -= 2
        reasons.append("Caller admits partial fault (-2 liability).")

    liability_raw = max(0, min(8, liability_raw))

    # ------------------------------------------------------------------
    # PILLAR 3: Insurance & Coverage (0–5 pts, floor at 0)
    # ------------------------------------------------------------------
    coverage_raw = 0

    # Commercial vehicle or business policy (highest coverage potential)
    if any(w in combined for w in ["truck", "delivery", "commercial", "company car", "company vehicle",
                                    "work truck", "semi", "rideshare", "uber", "lyft", "bus"]):
        coverage_raw += 3
        reasons.append("Commercial vehicle or employer liability likely (+3 coverage).")
    # Known personal auto insurance
    elif any(w in combined for w in ["insurance", "insured", "policy", "adjuster", "claim"]):
        coverage_raw += 2
        reasons.append("Insurance or claim information mentioned (+2 coverage).")

    # Caller has UM/UIM (underinsured motorist) coverage
    if any(w in combined for w in ["um", "uim", "uninsured", "underinsured", "my own insurance"]):
        coverage_raw += 1
        reasons.append("Caller's own UM/UIM coverage mentioned (+1 coverage).")

    # Negative: no insurance or hit-and-run
    if any(w in combined for w in ["no insurance", "uninsured", "hit and run", "fled", "drove off",
                                    "didn't have insurance", "no coverage"]):
        coverage_raw -= 2
        reasons.append("No insurance or hit-and-run flagged (-2 coverage).")

    coverage_raw = max(0, min(5, coverage_raw))

    # ------------------------------------------------------------------
    # PILLAR 4: Case Stage & Client Reliability (0–7 pts)
    # ------------------------------------------------------------------
    stage_raw = 0

    # Time since incident (recency)
    if any(w in combined for w in ["today", "yesterday", "this morning", "last night",
                                    "couple days", "few days", "this week", "just happened"]):
        stage_raw += 3
        reasons.append("Very recent incident — high urgency (+3 stage).")
    elif any(w in combined for w in ["last week", "few weeks", "couple weeks", "last month",
                                      "a month", "two months", "three months"]):
        stage_raw += 2
        reasons.append("Incident within past few months (+2 stage).")
    elif any(w in combined for w in ["six months", "half a year", "several months"]):
        stage_raw += 1
        reasons.append("Incident 3–6 months ago (+1 stage).")
    # Older or unknown = 0 pts; near SOL is a red flag handled below

    # Currently in treatment
    if any(w in combined for w in ["still treating", "going to therapy", "in physical therapy",
                                    "still seeing", "ongoing treatment", "follow-up", "follow up"]):
        stage_raw += 2
        reasons.append("Actively receiving treatment (+2 stage).")
    elif any(w in combined for w in ["therapy", "physical therapy", "treatment", "doctor visits"]):
        stage_raw += 1
        reasons.append("Some ongoing treatment mentioned (+1 stage).")

    # No prior attorneys (clean slate = more reliable)
    if any(w in combined for w in ["attorney", "lawyer", "represented", "law firm"]):
        stage_raw += 0
        reasons.append("Already represented — stage score reduced (0 stage).")
    else:
        stage_raw += 2
        reasons.append("No prior attorney mentioned (+2 stage).")

    stage_raw = min(7, stage_raw)

    # ------------------------------------------------------------------
    # Hard disqualifiers
    # ------------------------------------------------------------------
    if any(w in combined for w in ["attorney", "lawyer", "represented", "law firm"]):
        # Already represented: strong negative, cap stage contribution
        stage_raw = 0
        if "Already represented" not in " ".join(reasons):
            reasons.append("Caller appears already represented — strong negative signal.")

    # ------------------------------------------------------------------
    # Aggregate and normalize
    # ------------------------------------------------------------------
    raw_total = injury_raw + liability_raw + coverage_raw + stage_raw
    lead_score = _normalize_score(raw_total)

    breakdown = {
        "injury_severity": injury_raw,
        "liability_strength": liability_raw,
        "insurance_coverage": coverage_raw,
        "case_stage": stage_raw,
        "raw_total": raw_total,
        "normalized_score": lead_score,
    }

    if lead_score >= 75:
        status = "Qualified"
    elif lead_score >= 45:
        status = "Maybe Qualified"
    else:
        status = "Not Qualified"

    # ------------------------------------------------------------------
    # Settlement estimate — industry multiplier method
    #
    # Formula: Total ≈ economic_damages × (1 + pain_and_suffering_multiplier)
    #   Economic damages = medical bills + lost wages + property damage
    #   Multiplier 1.5–5× depending on injury severity and liability clarity
    #
    # When the caller gives actual dollar amounts (from intake questions),
    # those are used directly. When not provided, we fall back to tier-based
    # estimates so the dashboard always shows a ballpark range.
    # Reference: AllLaw / Nolo multiplier method
    # ------------------------------------------------------------------

    economic = _extract_economic_damages(answers)
    medical_bills = economic["medical_bills"]
    lost_wages = economic["lost_wages"] or 0.0
    property_damage = economic["property_damage"] or 0.0

    known_economic = (medical_bills or 0.0) + lost_wages + property_damage
    using_actual_damages = known_economic > 0

    injury_tier_rules = [
        ("severe", [
            "permanent", "disability", "paralysis", "spinal cord", "tbi",
            "traumatic brain", "brain injury", "amputation", "disfigurement",
            "hospitalized", "icu",
        ], (4.0, 5.0), (75_000, 300_000)),
        ("significant", [
            "surgery", "surgical", "operation", "injection", "epidural",
            "steroid", "herniated", "herniation", "fracture", "broken bone",
        ], (2.5, 3.5), (25_000, 100_000)),
        ("moderate", [
            "mri", "x-ray", "xray", "x ray", "ct scan", "imaging", "scan",
            "missed work", "miss work", "physical therapy", "orthopedic",
            "neurologist",
        ], (2.0, 3.0), (8_000, 40_000)),
        ("minor", [
            "urgent care", "doctor", "clinic", "physician", "sore", "pain",
            "bruise", "sprain", "strain",
        ], (1.5, 2.0), (2_000, 8_000)),
    ]

    injury_tier = "unknown"
    mult_low, mult_high = 1.5, 2.0
    economic_low, economic_high = 1_000, 5_000
    for tier_name, keywords, multiplier_range, economic_range in injury_tier_rules:
        if any(keyword in combined for keyword in keywords):
            injury_tier = tier_name
            mult_low, mult_high = multiplier_range
            economic_low, economic_high = economic_range
            break

    if any(keyword in combined for keyword in ["police report", "citation", "witnesses", "video", "rear-ended", "hit from behind"]):
        mult_low += 0.5
        mult_high += 0.5
    if any(keyword in combined for keyword in ["truck", "delivery", "rideshare", "uber", "lyft", "company vehicle", "employer"]):
        mult_low += 0.5
        mult_high += 0.5
    if any(keyword in combined for keyword in ["my fault", "i caused", "partial fault", "disputed"]):
        mult_low -= 0.5
        mult_high -= 0.5

    mult_low = max(1.5, mult_low)
    mult_high = min(5.0, mult_high)

    if using_actual_damages:
        economic_low = known_economic
        economic_high = known_economic * 1.2

    # Total = economic damages + pain-and-suffering = economic × (1 + multiplier)
    settlement_low = round(economic_low * (1 + mult_low))
    settlement_high = round(economic_high * (1 + mult_high))

    # ------------------------------------------------------------------
    # Pre-litigation cost estimate (document retrieval, records, etc.)
    # ------------------------------------------------------------------
    cost_low = 250
    cost_high = 900
    cost_notes_parts = ["Base intake review and document handling."]

    if any(w in combined for w in ["hospital", "urgent care", "doctor", "therapy", "ambulance", "er"]):
        cost_low += 500
        cost_high += 2_500
        cost_notes_parts.append("Medical record and bill collection likely needed.")
    if any(w in combined for w in ["police", "report", "incident"]):
        cost_low += 150
        cost_high += 600
        cost_notes_parts.append("Police or incident report retrieval may apply.")
    if any(w in combined for w in ["repair", "vehicle", "car", "truck", "auto", "accident"]):
        cost_low += 250
        cost_high += 1_200
        cost_notes_parts.append("Vehicle damage records or repair estimates may apply.")
    if any(w in combined for w in ["surgery", "fracture", "broken", "head", "concussion", "severe"]):
        cost_low += 1_000
        cost_high += 5_000
        cost_notes_parts.append("Higher injury severity may require specialist review or expert consultation.")

    # ------------------------------------------------------------------
    # Missing documents checklist
    # ------------------------------------------------------------------
    missing_documents = []
    if not any(w in combined for w in ["police", "report", "incident report"]):
        missing_documents.append("Police or incident report")
    if not any(w in combined for w in ["photo", "photos", "pictures", "image"]):
        missing_documents.append("Accident photos")
    if not any(w in combined for w in ["bill", "medical bill", "hospital bill", "medical records"]):
        missing_documents.append("Medical bills or treatment records")
    if "insurance" not in combined:
        missing_documents.append("Insurance information")

    result = CaseAnalysis(
        case_type="Personal Injury",
        injury_summary=(
            f"Caller reported {injury_tier} injuries. "
            "Manual review of medical records recommended."
        ),
        liability_summary=(
            "Liability assessment based on caller narrative. "
            "Police report and documentation review required."
        ),
        missing_documents=missing_documents,
        qualification_status=status,
        lead_score=lead_score,
        settlement_estimate_low=settlement_low,
        settlement_estimate_high=settlement_high,
        cost_estimate_low=cost_low,
        cost_estimate_high=cost_high,
        cost_estimate_notes=" ".join(cost_notes_parts),
        recommended_next_action=(
            "Send SMS document upload link. "
            "Route Qualified leads to an attorney within 5 minutes. "
            "Schedule follow-up for Maybe Qualified leads."
        ),
        case_summary=(
            f"Personal injury intake completed by phone. Injury tier: {injury_tier}. "
            f"Raw pillar scores — Injury: {injury_raw}/8, Liability: {liability_raw}/8, "
            f"Coverage: {coverage_raw}/5, Stage: {stage_raw}/7. "
            + (
                f"Reported economic damages — Medical: ${medical_bills:,.0f}" +
                (f", Lost wages: ${lost_wages:,.0f}" if lost_wages else "") +
                (f", Property damage: ${property_damage:,.0f}" if property_damage else "") +
                f". Settlement estimate based on actual reported figures. "
                if using_actual_damages else
                "No dollar amounts provided — settlement estimate based on injury tier. "
            ) +
            "Review answers, documents, liability, and treatment details."
        ),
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
You are an AI intake analyst for a personal injury law firm.
Score this lead using the industry-standard 4-pillar rubric and return JSON only.

=== SCORING RUBRIC (raw 0–28, then normalize to 0–100) ===

PILLAR 1 — Injury Severity (0–8 pts):
  +2  ER, hospital admission, ambulance
  +1  Urgent care, doctor visit, clinic
  +2  Diagnostic imaging (MRI, X-ray, CT scan)
  +3  Surgery, injections, or ongoing surgical treatment
  +2  Missed a week or more of work due to injury
  +1  Missed a few days of work

PILLAR 2 — Liability Strength (0–8 pts, floor 0):
  +3  Police or incident report filed
  +2  Other party cited, ticketed, or clearly at fault
  +2  Witnesses or video/dashcam footage
  +1  Clear fault narrative (rear-end, red light, slip-and-fall)
  -2  Caller admits partial fault

PILLAR 3 — Insurance & Coverage (0–5 pts, floor 0):
  +3  Commercial vehicle, employer vehicle, rideshare
  +2  Other party's insurance known / adjuster contacted
  +1  Caller has UM/UIM coverage on own policy
  -2  No insurance, hit-and-run, or uninsured driver

PILLAR 4 — Case Stage & Reliability (0–7 pts):
  +3  Incident within the past week
  +2  Incident within the past 1–3 months
  +1  Incident 3–6 months ago
  +2  Currently in active treatment
  +1  Treatment started, some ongoing care
  +2  No prior attorney on this case
  0   Already represented (also sets stage = 0)

NORMALIZATION:
  Normalize raw (0–28) to lead_score (0–100) such that:
    raw >= 21 → score 75–100  (Qualified)
    raw 13–20 → score 45–74  (Maybe Qualified)
    raw 0–12  → score 0–44   (Not Qualified)

=== SETTLEMENT ESTIMATE (industry multiplier method) ===

Formula: Total = economic_damages x (1 + pain_and_suffering_multiplier)
  Economic damages = medical bills + lost wages + property damage

Step 1 - Injury Tier:
  Determine injury tier from keywords in the combined answer string.
  Use these exact tiers in order, most severe first, and stop at first match:
    severe: permanent, disability, paralysis, spinal cord, tbi, traumatic brain, brain injury, amputation, disfigurement, hospitalized, icu
    significant: surgery, surgical, operation, injection, epidural, steroid, herniated, herniation, fracture, broken bone
    moderate: mri, x-ray, xray, x ray, ct scan, imaging, scan, missed work, miss work, physical therapy, orthopedic, neurologist
    minor: urgent care, doctor, clinic, physician, sore, pain, bruise, sprain, strain
    unknown: fallback if none match

Step 2 - Base multiplier range per tier:
  severe: 4.0-5.0
  significant: 2.5-3.5
  moderate: 2.0-3.0
  minor: 1.5-2.0
  unknown: 1.5-2.0

Step 3 - Adjustments to multiplier:
  Clear liability keywords (police report, citation, witnesses, video, rear-ended, hit from behind): multiplier_low += 0.5 and multiplier_high += 0.5
  Commercial vehicle keywords (truck, delivery, rideshare, uber, lyft, company vehicle, employer): multiplier_low += 0.5 and multiplier_high += 0.5
  Disputed or partial fault keywords (my fault, i caused, partial fault, disputed): multiplier_low -= 0.5 and multiplier_high -= 0.5
  Cap both values: multiplier_low = max(1.5, multiplier_low), multiplier_high = min(5.0, multiplier_high)

Step 4 - Final settlement calculation:
  Use actual economic damages if available. If actual economic damages were reported by the caller:
    economic_low = known_economic
    economic_high = known_economic * 1.2
  Otherwise use these tier-based estimates:
    severe: $75,000-$300,000
    significant: $25,000-$100,000
    moderate: $8,000-$40,000
    minor: $2,000-$8,000
    unknown: $1,000-$5,000
  settlement_low = economic_low x (1 + multiplier_low)
  settlement_high = economic_high x (1 + multiplier_high)

=== COST ESTIMATE ===
Estimate internal pre-litigation costs only (document retrieval, medical records,
police report fees, expert review). Do NOT include attorney fees or client medical bills.

=== OUTPUT FORMAT ===
Return this exact JSON (no markdown, no extra keys):
{{
  "case_type": "Auto accident | Premises liability | Dog bite | Workplace injury | Unknown",
  "injury_summary": "one sentence",
  "liability_summary": "one sentence",
  "missing_documents": ["doc 1", "doc 2"],
  "qualification_status": "Qualified | Maybe Qualified | Not Qualified",
  "lead_score": 0,
  "settlement_estimate_low": 0,
  "settlement_estimate_high": 0,
  "cost_estimate_low": 0,
  "cost_estimate_high": 0,
  "cost_estimate_notes": "brief explanation of cost drivers",
  "recommended_next_action": "brief next step",
  "case_summary": "2–3 sentence plain-English summary",
  "disclaimer": "This is an internal intake estimate only and is not legal advice.",
  "score_breakdown": {{
    "injury_severity": 0,
    "liability_strength": 0,
    "insurance_coverage": 0,
    "case_stage": 0,
    "raw_total": 0,
    "normalized_score": 0
  }},
  "score_reasons": ["reason 1", "reason 2"]
}}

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

        # Keep Gemini's narrative but backfill missing structured fields from fallback.
        fallback = fallback_rule_based_analysis(answers)
        parsed["score_breakdown"] = data.get("score_breakdown") or fallback.get("score_breakdown") or {}
        parsed["score_reasons"] = data.get("score_reasons") or fallback.get("score_reasons") or []
        parsed["cost_estimate_low"] = parsed.get("cost_estimate_low") or fallback.get("cost_estimate_low", 0)
        parsed["cost_estimate_high"] = parsed.get("cost_estimate_high") or fallback.get("cost_estimate_high", 0)
        parsed["cost_estimate_notes"] = parsed.get("cost_estimate_notes") or fallback.get("cost_estimate_notes", "")
        return parsed
    except Exception as exc:
        fallback = fallback_rule_based_analysis(answers)
        fallback["case_summary"] += f" AI fallback used due to error: {str(exc)}"
        return fallback
