from pydantic import BaseModel, Field

class PropertyCreate(BaseModel):
    name: str
    city: str
    locality: str
    property_type: str = "Apartment"
    bedrooms: int = 0
    price_inr: int = 0
    available_units: int = 0
    description: str = ""

class KnowledgeIngest(BaseModel):
    source: str = "manual"
    text: str = Field(min_length=20)

class LeadCreate(BaseModel):
    name: str
    phone: str
    email: str | None = None
    budget_inr: int = 0
    preferred_location: str = ""
    bedrooms: int = 0
    status: str = "New"
    temperature: str = "Warm"
    source: str = "Manual"
    notes: str = ""

class AppointmentCreate(BaseModel):
    lead_id: int | None = None
    property_id: int | None = None
    customer_name: str
    phone: str
    scheduled_at: str
    status: str = "Scheduled"
    notes: str = ""

class CallCreate(BaseModel):
    room_name: str
    caller_number: str | None = None
    status: str = "completed"
    verdict: str = ""
    summary: str = ""
    next_step: str = ""
    duration_sec: int = 0
    transcript: str = ""

class KnowledgeGapCreate(BaseModel):
    question: str
    category: str = "General"
    source: str = "voice_agent"

class KnowledgeGapAnswer(BaseModel):
    answer_text: str = Field(min_length=3)
    category: str = "General"
