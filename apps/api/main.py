from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import text, func
import uuid
from livekit import api as lk_api
from packages.core.config import settings
from packages.core.database import Base, engine, get_db
from packages.core.models import Property, Lead, Appointment, CallRecord, KnowledgeChunk, Document, KnowledgeGap
from packages.core.schemas import PropertyCreate, KnowledgeIngest, LeadCreate, AppointmentCreate, CallCreate, KnowledgeGapCreate, KnowledgeGapAnswer
from packages.core.rag import (
    ingest,
    ingest_document,
    reindex_document,
    extract_text_from_file,
    retrieve_with_sources,
    answer_with_rag,
    record_knowledge_gap,
    analyze_call_transcript,
)
from pydantic import BaseModel

class ChatRequest(BaseModel):
    message: str

app = FastAPI(title="VoxEstate AI API", version="1.0.0", description="Real-estate voice agent CRM and RAG API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:3000", "http://localhost:3003", "http://127.0.0.1:3003"],
    allow_origin_regex=r"https://.*\.onrender\.com",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
def startup():
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS document_id INTEGER REFERENCES documents(id) ON DELETE CASCADE"))
        conn.execute(text("ALTER TABLE call_records ADD COLUMN IF NOT EXISTS verdict VARCHAR(40) DEFAULT 'Warm'"))
        conn.execute(text("ALTER TABLE call_records ADD COLUMN IF NOT EXISTS next_step TEXT DEFAULT ''"))
        conn.execute(text("ALTER TABLE call_records ADD COLUMN IF NOT EXISTS duration_sec INTEGER DEFAULT 0"))
        conn.execute(text("ALTER TABLE call_records ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now()"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS temperature VARCHAR(32) DEFAULT 'Warm'"))
        conn.execute(text("ALTER TABLE leads ADD COLUMN IF NOT EXISTS source VARCHAR(60) DEFAULT 'Manual'"))
    db = next(get_db())
    try:
        if db.query(Property).count() == 0:
            samples = [
                Property(name="Skyline Heights", city="Pune", locality="Hinjawadi", property_type="Apartment", bedrooms=2, price_inr=7800000, available_units=4, description="Modern 2 BHK homes with gym, covered parking, clubhouse and 24-hour security."),
                Property(name="Aarunya Residences", city="Pune", locality="Baner", property_type="Apartment", bedrooms=3, price_inr=12500000, available_units=2, description="Spacious 3 BHK apartments with balcony, landscaped garden, gym and swimming pool."),
                Property(name="Greenview Enclave", city="Pune", locality="Wakad", property_type="Apartment", bedrooms=2, price_inr=6900000, available_units=7, description="Family-friendly 2 BHK homes close to schools, shops and public transport."),
                Property(name="Orchid County", city="Pune", locality="Kharadi", property_type="Villa", bedrooms=4, price_inr=24500000, available_units=1, description="Independent 4 BHK villa with private garden, two-car parking and premium fittings."),
            ]
            db.add_all(samples); db.commit()
    finally:
        db.close()

@app.get("/health")
def health(): return {"status": "ok", "service": "callestate-api"}

@app.get("/dashboard/stats")
def dashboard_stats(db: Session = Depends(get_db)):
    return {
        "properties": db.query(Property).count(),
        "active_leads": db.query(Lead).filter(Lead.status != "Closed").count(),
        "appointments": db.query(Appointment).filter(Appointment.status == "Scheduled").count(),
        "calls": db.query(CallRecord).count(),
        "available_units": db.query(func.coalesce(func.sum(Property.available_units), 0)).scalar() or 0,
        "open_gaps": db.query(KnowledgeGap).filter(KnowledgeGap.status == "open").count(),
    }

@app.get("/properties")
def list_properties(city: str | None = None, locality: str | None = None, q: str | None = None, db: Session = Depends(get_db)):
    query = db.query(Property)
    if city: query = query.filter(Property.city.ilike(f"%{city}%"))
    if locality: query = query.filter(Property.locality.ilike(f"%{locality}%"))
    if q: query = query.filter((Property.name.ilike(f"%{q}%")) | (Property.description.ilike(f"%{q}%")) | (Property.locality.ilike(f"%{q}%")))
    return [{"id":p.id,"name":p.name,"city":p.city,"locality":p.locality,"property_type":p.property_type,"bedrooms":p.bedrooms,"price_inr":p.price_inr,"available_units":p.available_units,"description":p.description} for p in query.order_by(Property.id.desc()).all()]

@app.post("/properties")
def create_property(payload: PropertyCreate, db: Session = Depends(get_db)):
    item = Property(**payload.model_dump()); db.add(item); db.commit(); db.refresh(item)
    return {"id":item.id, **payload.model_dump()}

@app.delete("/properties/{property_id}")
def delete_property(property_id: int, db: Session = Depends(get_db)):
    item = db.get(Property, property_id)
    if not item: raise HTTPException(404, "Property not found")
    db.delete(item); db.commit(); return {"deleted": True}

@app.get("/leads")
def list_leads(db: Session = Depends(get_db)):
    return [{"id":x.id,"name":x.name,"phone":x.phone,"email":x.email,"budget_inr":x.budget_inr,"preferred_location":x.preferred_location,"bedrooms":x.bedrooms,"status":x.status,"temperature":x.temperature,"source":x.source,"notes":x.notes,"created_at":str(x.created_at or "")} for x in db.query(Lead).order_by(Lead.id.desc()).all()]

@app.post("/leads")
def create_lead(payload: LeadCreate, db: Session = Depends(get_db)):
    item=Lead(**payload.model_dump()); db.add(item); db.commit(); db.refresh(item)
    return {"id":item.id, **payload.model_dump()}

@app.patch("/leads/{lead_id}/status")
def update_lead_status(lead_id: int, status: str, db: Session = Depends(get_db)):
    item=db.get(Lead, lead_id)
    if not item: raise HTTPException(404,"Lead not found")
    item.status=status; db.commit(); return {"id":item.id,"status":item.status}

@app.get("/appointments")
def list_appointments(db: Session = Depends(get_db)):
    return [{"id":x.id,"lead_id":x.lead_id,"property_id":x.property_id,"customer_name":x.customer_name,"phone":x.phone,"scheduled_at":x.scheduled_at,"status":x.status,"notes":x.notes} for x in db.query(Appointment).order_by(Appointment.id.desc()).all()]

@app.post("/appointments")
def create_appointment(payload: AppointmentCreate, db: Session = Depends(get_db)):
    item=Appointment(**payload.model_dump()); db.add(item); db.commit(); db.refresh(item)
    return {"id":item.id, **payload.model_dump()}

@app.get("/calls")
def list_calls(db: Session = Depends(get_db)):
    return [{"id":x.id,"room_name":x.room_name,"caller_number":x.caller_number,"status":x.status,"verdict":x.verdict,"summary":x.summary,"next_step":x.next_step,"duration_sec":x.duration_sec,"transcript":x.transcript,"created_at":str(x.created_at or "")} for x in db.query(CallRecord).order_by(CallRecord.id.desc()).all()]

@app.post("/calls")
def create_call(payload: CallCreate, db: Session = Depends(get_db)):
    data = payload.model_dump()
    if payload.transcript.strip() and (not payload.verdict or not payload.next_step):
        analysis = analyze_call_transcript(payload.transcript)
        data["verdict"] = payload.verdict or analysis["verdict"]
        data["summary"] = analysis["summary"] if not payload.summary or payload.summary.startswith("Voice call (") else payload.summary
        data["next_step"] = payload.next_step or analysis["next_step"]
    else:
        data["verdict"] = payload.verdict or "Warm"
    item = CallRecord(**data)
    db.add(item); db.commit(); db.refresh(item)
    return {"id": item.id, **data}

@app.get("/knowledge/gaps")
def list_knowledge_gaps(status: str | None = None, db: Session = Depends(get_db)):
    q = db.query(KnowledgeGap)
    if status:
        q = q.filter(KnowledgeGap.status == status)
    rows = q.order_by(KnowledgeGap.asked_count.desc(), KnowledgeGap.id.desc()).all()
    return [
        {
            "id": g.id,
            "question": g.question,
            "category": g.category,
            "asked_count": g.asked_count,
            "status": g.status,
            "answer_text": g.answer_text,
            "source": g.source,
            "created_at": str(g.created_at or ""),
        }
        for g in rows
    ]

@app.post("/knowledge/gaps")
def create_knowledge_gap(payload: KnowledgeGapCreate, db: Session = Depends(get_db)):
    gap = record_knowledge_gap(db, question=payload.question, category=payload.category, source=payload.source)
    return {"id": gap.id, "question": gap.question, "asked_count": gap.asked_count, "status": gap.status}

@app.post("/knowledge/gaps/{gap_id}/answer")
def answer_knowledge_gap(gap_id: int, payload: KnowledgeGapAnswer, db: Session = Depends(get_db)):
    gap = db.get(KnowledgeGap, gap_id)
    if not gap:
        raise HTTPException(status_code=404, detail="Knowledge gap not found")
    gap.answer_text = payload.answer_text.strip()
    gap.category = payload.category or gap.category
    gap.status = "answered"
    qa_text = f"Question: {gap.question}\nCategory: {gap.category}\nApproved Answer: {gap.answer_text}"
    try:
        doc, _ = ingest_document(
            db,
            filename=f"faq-gap-{gap.id}.txt",
            doc_type="faq",
            text=qa_text,
            force_reindex=True,
        )
        chunks_added = doc.chunk_count
    except Exception:
        chunks_added = 0
        db.commit()
    return {"id": gap.id, "status": gap.status, "answer_text": gap.answer_text, "chunks_added": chunks_added}

@app.patch("/knowledge/gaps/{gap_id}/status")
def update_knowledge_gap_status(gap_id: int, status: str, db: Session = Depends(get_db)):
    gap = db.get(KnowledgeGap, gap_id)
    if not gap:
        raise HTTPException(status_code=404, detail="Knowledge gap not found")
    gap.status = status
    db.commit()
    return {"id": gap.id, "status": gap.status}

def _serialize_doc(d: Document) -> dict:
    return {
        "id": d.id,
        "filename": d.filename,
        "doc_type": d.doc_type,
        "version": d.version,
        "status": d.status,
        "chunk_count": d.chunk_count,
        "embedding_model": d.embedding_model,
        "error_message": d.error_message,
        "preview": (d.raw_text or "")[:600],
        "created_at": str(d.created_at or ""),
    }

@app.post("/knowledge/ingest")
def ingest_knowledge(payload: KnowledgeIngest, db: Session = Depends(get_db)):
    try:
        return {"chunks_added": ingest(db, payload.source, payload.text), "source": payload.source}
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=str(exc))

@app.post("/knowledge/upload")
async def upload_knowledge(
    file: UploadFile = File(...),
    force: bool = Form(False),
    db: Session = Depends(get_db),
):
    raw = await file.read()
    try:
        doc_type, text_content = extract_text_from_file(file.filename or "document.txt", raw)
        doc, duplicate = ingest_document(
            db,
            filename=file.filename or "document.txt",
            doc_type=doc_type,
            text=text_content,
            force_reindex=force,
        )
        return {"document": _serialize_doc(doc), "duplicate": duplicate}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))

@app.get("/knowledge/documents")
def list_documents(db: Session = Depends(get_db)):
    docs = db.query(Document).order_by(Document.id.desc()).all()
    return [_serialize_doc(d) for d in docs]

@app.post("/knowledge/documents/{doc_id}/reindex")
def reindex_knowledge_document(doc_id: int, db: Session = Depends(get_db)):
    try:
        doc = reindex_document(db, doc_id)
        return {"document": _serialize_doc(doc)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))

@app.delete("/knowledge/documents/{doc_id}")
def delete_knowledge_document(doc_id: int, db: Session = Depends(get_db)):
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    db.delete(doc)
    db.commit()
    return {"deleted": True, "id": doc_id}

@app.get("/knowledge/search")
def search_knowledge(q: str, db: Session = Depends(get_db)):
    try:
        chunks = retrieve_with_sources(db, q)
    except RuntimeError:
        terms = [t.lower() for t in q.split() if len(t) > 2]
        rows = db.query(KnowledgeChunk).all()
        chunks = [
            {"source": r.source, "document_id": r.document_id, "content": r.content}
            for r in rows if any(t in r.content.lower() for t in terms)
        ][:5]
    return {
        "query": q,
        "contexts": [c["content"] for c in chunks],
        "sources": list(dict.fromkeys(c["source"] for c in chunks if c.get("source"))),
    }

@app.get("/property-search")
def property_search(q: str = "", city: str | None = None, locality: str | None = None, bedrooms: int | None = None, max_budget: int | None = None, db: Session = Depends(get_db)):
    query=db.query(Property)
    if city: query=query.filter(Property.city.ilike(f"%{city}%"))
    if locality: query=query.filter(Property.locality.ilike(f"%{locality}%"))
    if bedrooms: query=query.filter(Property.bedrooms == bedrooms)
    if max_budget: query=query.filter(Property.price_inr <= max_budget)
    if q: query=query.filter((Property.name.ilike(f"%{q}%")) | (Property.locality.ilike(f"%{q}%")) | (Property.description.ilike(f"%{q}%")))
    return [{"id":p.id,"name":p.name,"city":p.city,"locality":p.locality,"bedrooms":p.bedrooms,"price_inr":p.price_inr,"available_units":p.available_units,"description":p.description} for p in query.all()]

@app.post("/assistant/chat")
def assistant_chat(payload: ChatRequest, db: Session = Depends(get_db)):
    listings = [
        {"id": p.id, "name": p.name, "city": p.city, "locality": p.locality,
         "bedrooms": p.bedrooms, "price_inr": p.price_inr,
         "available_units": p.available_units, "description": p.description}
        for p in db.query(Property).limit(50).all()
    ]
    try:
        return answer_with_rag(db, payload.message, listings)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))

@app.get("/voice/status")
def voice_status():
    configured = bool(
        settings.livekit_url
        and settings.livekit_api_key
        and settings.livekit_api_secret
        and (settings.google_api_key or settings.openai_api_key)
    )
    return {
        "configured": configured,
        "livekit_url": settings.livekit_url,
        "agent_name": settings.livekit_agent_name,
    }

@app.post("/livekit/token")
def create_livekit_token(participant: str = "Web Caller"):
    if not (settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret):
        raise HTTPException(status_code=503, detail="LiveKit credentials are not configured")
    room_name = f"voxestate-{uuid.uuid4().hex[:8]}"
    token = (
        lk_api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(f"caller-{uuid.uuid4().hex[:6]}")
        .with_name(participant)
        .with_grants(lk_api.VideoGrants(room_join=True, room=room_name))
        .with_room_config(
            lk_api.RoomConfiguration(
                agents=[lk_api.RoomAgentDispatch(agent_name=settings.livekit_agent_name)]
            )
        )
        .to_jwt()
    )
    return {"token": token, "url": settings.livekit_url, "room_name": room_name}
