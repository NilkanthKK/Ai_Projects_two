"""Structured LLM outputs (pydantic)."""
from typing import List, Optional

from pydantic import BaseModel, Field


class AssistantDecision(BaseModel):
    intent: Optional[str] = Field(default="question", description="question | issue | small_talk | spam | out_of_office | injection")
    category: Optional[str] = Field(default=None, description="Billing, Technical, Account, Sales, Complaint, Other, or Spam/Other. null for small talk / vague messages.")
    priority: Optional[str] = Field(default=None, description="High, Medium, or Low.")
    sentiment: Optional[str] = Field(default="Neutral", description="Positive, Neutral, or Negative.")
    create_ticket: bool = Field(default=False, description="True only if a human from the team must act.")
    action: Optional[str] = Field(default="reply", description="reply, auto_reply, forward, escalate, or ignore.")
    team: Optional[str] = Field(default=None, description="Finance, Tech, Support, Sales, or Manager (only when create_ticket is true).")
    summary: Optional[str] = Field(default="", description="One-line summary of the customer's issue.")
    reason: Optional[str] = Field(default="", description="Why this decision was made (cite the business rule).")
    customer_reply: Optional[str] = Field(default="", description="Reply shown/sent to the customer.")
    suggested_reply: Optional[str] = Field(default="", description="Draft reply for the human agent (required when create_ticket is true).")
    kb_sources: Optional[List[str]] = Field(default_factory=list, description="KB file names actually used for the answer.")
    chat_title: Optional[str] = Field(default="", description="3-6 word title for this conversation, in the customer's language.")


class RouteDecision(BaseModel):
    route: str = Field(default="kb_answer", description="kb_answer | direct")
    reason: str = Field(default="", description="One short sentence.")
