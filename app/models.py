from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
from datetime import datetime


class IntakeAnswer(BaseModel):
    question: str
    answer: str


class CaseAnalysis(BaseModel):
    case_type: str = "Unknown"
    injury_summary: str = "Not enough information yet."
    liability_summary: str = "Not enough information yet."
    missing_documents: List[str] = Field(default_factory=list)
    qualification_status: str = "Maybe Qualified"
    lead_score: int = 0
    settlement_estimate_low: int = 0
    settlement_estimate_high: int = 0
    recommended_next_action: str = "Review lead manually."
    case_summary: str = "No summary available."
    disclaimer: str = "This is an internal estimate only, not legal advice."


class Lead(BaseModel):
    id: str
    call_sid: Optional[str] = None
    phone_number: Optional[str] = None
    status: str = "New Lead"
    answers: List[IntakeAnswer] = Field(default_factory=list)
    analysis: Optional[CaseAnalysis] = None
    created_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())
    documents: List[Dict[str, Any]] = Field(default_factory=list)
