"""Pydantic API schemas."""
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    conversation_id: Optional[str] = None
    # Model provider for this question; None = the server default (LLM_PROVIDER).
    model: Optional[Literal["ollama", "gemini"]] = None


class ClarifyRequest(BaseModel):
    conversation_id: str
    answers: str = Field(..., min_length=1, max_length=2000)
    model: Optional[Literal["ollama", "gemini"]] = None


class ChartSpec(BaseModel):
    type: str = "table"
    x: Optional[str] = None
    y: Optional[str] = None
    ys: List[str] = []              # every measure to plot (y is the first, kept for older clients)
    series: Optional[str] = None    # column whose values become separate lines/bars
    reason: Optional[str] = None


class ChatResponse(BaseModel):
    conversation_id: str
    classification: str
    answer: str
    sql: Optional[str] = None
    columns: List[str] = []
    rows: List[Dict[str, Any]] = []
    row_count: int = 0
    truncated: bool = False
    chart: ChartSpec = ChartSpec()
    clarification_questions: List[str] = []
    selected_tables: List[str] = []
    validation_error: Optional[str] = None
    error_code: Optional[str] = None
    warnings: List[str] = []
    cached: bool = False
    request_id: Optional[str] = None
    model: Optional[str] = None  # provider:model that answered; None when no model was needed
    assistant_message_id: Optional[str] = None
    # Presentation extras for the chat UI (derived, never new claims about the data).
    interpretation: str = ""                     # how the question was read, e.g. "revenue · by year"
    steps: List[Dict[str, Any]] = []             # [{"node", "label", "ms"}] in workflow order
    llm_calls: int = 0
    repaired: bool = False
    follow_ups: List[str] = []
    # Where the SQL came from: "verified" (a curated example), "compiled" (built by code from the
    # governed semantic model), "cached" or "generated" (written by the model).
    answer_source: Optional[str] = None
    verified_example: Optional[str] = None  # the verified example's question, when answer_source is "verified"
    # SQL candidates compared for this answer: {candidates, agree, chosen, alternative:
    # {source, reading, row_count, sql}} when they disagreed; None with a single candidate.
    consensus: Optional[Dict[str, Any]] = None
    # Checks on the result ({code, message}: empty-result diagnosis, impossible values,
    # fewer groups than asked), the assumptions the answer took, and how far to trust it
    # ({level: high|medium|low, reasons}).
    checks: List[Dict[str, str]] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)
    confidence: Optional[Dict[str, Any]] = None
    # How the answering loop got there, in order: {kind: "look_up", note, words} or
    # {kind: "query", note, sql, ok, rows}. Empty when the loop was not used.
    investigation: List[Dict[str, Any]] = Field(default_factory=list)
    # A change to one of the user's own tables: {status: need_info|pending|applied|rejected|failed|replaced,
    # button, danger, result, resolves}. "pending" waits for POST /api/table-changes/{message_id}.
    table_change: Optional[Dict[str, Any]] = None


class TableChangeDecision(BaseModel):
    decision: Literal["approve", "reject"]


class FeedbackRequest(BaseModel):
    message_id: str = Field(..., min_length=1, max_length=40)
    rating: Literal["up", "down"]
    comment: Optional[str] = Field(default=None, max_length=1000)


class HistoryMessage(BaseModel):
    message_id: Optional[str] = None
    role: str
    content: str
    metadata: Optional[Dict[str, Any]] = None


class ConversationHistory(BaseModel):
    conversation_id: str
    messages: List[HistoryMessage]


class MutationPreviewRequest(BaseModel):
    instruction: str = Field(..., min_length=3, max_length=4000)


class MutationPreviewResponse(BaseModel):
    proposal_id: str
    instruction: str
    sql: str
    summary: str
    risk: str
    expires_at: str


class MutationConfirmRequest(BaseModel):
    proposal_id: str
    confirmation: str = Field(..., description="Must exactly equal APPLY")


class MutationConfirmResponse(BaseModel):
    proposal_id: str
    status: str
    rows_affected: Optional[int] = None
    message: str


class ExplainSqlRequest(BaseModel):
    sql: str = Field(..., min_length=1, max_length=8000)
    question: str = Field("", max_length=2000)
    model: Optional[Literal["ollama", "gemini"]] = None


class RenameConversationRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
