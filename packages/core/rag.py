import hashlib
from io import BytesIO
from openai import OpenAI
from pypdf import PdfReader
from docx import Document as DocxDocument
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from .config import settings
from .models import Document, KnowledgeChunk, KnowledgeGap


def _client():
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured")
    kwargs = {"api_key": settings.openai_api_key}
    if settings.openai_base_url:
        kwargs["base_url"] = settings.openai_base_url
    return OpenAI(**kwargs)


def embed_text(text: str) -> list[float]:
    kwargs = {"model": settings.openai_embedding_model, "input": text}
    if settings.openai_embedding_dimensions > 0:
        kwargs["dimensions"] = settings.openai_embedding_dimensions
    result = _client().embeddings.create(**kwargs)
    return result.data[0].embedding


def extract_text_from_file(filename: str, content: bytes) -> tuple[str, str]:
    """Extract plain text from uploaded PDF, DOCX, or TXT/MD bytes."""
    lower = (filename or "").lower()
    if lower.endswith(".pdf"):
        reader = PdfReader(BytesIO(content))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        text = "\n\n".join(p for p in pages if p)
        return "pdf", text
    if lower.endswith(".docx"):
        doc = DocxDocument(BytesIO(content))
        parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        return "docx", "\n".join(parts)
    if lower.endswith(".txt") or lower.endswith(".md"):
        return "txt", content.decode("utf-8", errors="replace").strip()
    raise ValueError("Unsupported file type. Upload a PDF, DOCX, or TXT file.")


def split_text(text: str, size: int = 900, overlap: int = 120) -> list[str]:
    words = text.split()
    chunks, start = [], 0
    while start < len(words):
        end = min(start + size, len(words))
        chunks.append(" ".join(words[start:end]))
        if end == len(words):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _embed_and_store_chunks(db: Session, doc: Document, text: str) -> int:
    chunks = split_text(text)
    if not chunks:
        raise ValueError("Document contains no readable text.")
    source_label = f"{doc.filename} (v{doc.version})"
    for chunk in chunks:
        db.add(
            KnowledgeChunk(
                document_id=doc.id,
                source=source_label,
                content=chunk,
                embedding=embed_text(chunk),
            )
        )
    return len(chunks)


def ingest_document(
    db: Session,
    filename: str,
    doc_type: str,
    text: str,
    force_reindex: bool = False,
) -> tuple[Document, bool]:
    """Ingest a document with SHA-256 deduplication, versioning, and chunk tracking."""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Document contains no readable text.")

    content_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
    existing = db.scalar(
        select(Document)
        .where(Document.content_hash == content_hash, Document.status == "indexed")
        .order_by(Document.id.desc())
    )
    if existing and not force_reindex:
        return existing, True

    max_ver = db.scalar(
        select(func.coalesce(func.max(Document.version), 0)).where(Document.filename == filename)
    )
    version = (max_ver or 0) + 1

    doc = Document(
        filename=filename,
        doc_type=doc_type,
        content_hash=content_hash,
        version=version,
        status="processing",
        embedding_model=settings.openai_embedding_model,
        raw_text=cleaned,
    )
    db.add(doc)
    db.flush()

    try:
        count = _embed_and_store_chunks(db, doc, cleaned)
        doc.status = "indexed"
        doc.chunk_count = count
        doc.error_message = ""
        db.commit()
        db.refresh(doc)
        return doc, False
    except Exception as exc:
        db.rollback()
        failed_doc = Document(
            filename=filename,
            doc_type=doc_type,
            content_hash=content_hash,
            version=version,
            status="failed",
            chunk_count=0,
            embedding_model=settings.openai_embedding_model,
            error_message=str(exc),
            raw_text=cleaned,
        )
        db.add(failed_doc)
        db.commit()
        db.refresh(failed_doc)
        raise


def reindex_document(db: Session, doc_id: int) -> Document:
    """Re-chunk and re-embed an existing document from its stored text."""
    doc = db.get(Document, doc_id)
    if not doc:
        raise ValueError("Document not found")
    if not doc.raw_text.strip():
        raise ValueError("Document has no stored text to re-index")

    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
    doc.status = "processing"
    doc.embedding_model = settings.openai_embedding_model
    db.flush()

    try:
        count = _embed_and_store_chunks(db, doc, doc.raw_text)
        doc.status = "indexed"
        doc.chunk_count = count
        doc.error_message = ""
        db.commit()
        db.refresh(doc)
        return doc
    except Exception as exc:
        db.rollback()
        doc = db.get(Document, doc_id)
        if doc:
            doc.status = "failed"
            doc.error_message = str(exc)
            db.commit()
        raise


def ingest(db: Session, source: str, text: str) -> int:
    doc, _ = ingest_document(db, filename=source, doc_type="text", text=text)
    return doc.chunk_count


def retrieve_with_sources(db: Session, query: str, limit: int = 5) -> list[dict]:
    vector = embed_text(query)
    stmt = (
        select(KnowledgeChunk)
        .order_by(KnowledgeChunk.embedding.cosine_distance(vector))
        .limit(limit)
    )
    return [
        {"source": row.source, "document_id": row.document_id, "content": row.content}
        for row in db.scalars(stmt).all()
    ]


def retrieve(db: Session, query: str, limit: int = 5) -> list[str]:
    return [item["content"] for item in retrieve_with_sources(db, query, limit=limit)]


def answer_with_rag(db: Session, question: str, listings: list[dict]) -> dict:
    """Answer a user question grounded in structured property records and RAG chunks."""
    try:
        chunks = retrieve_with_sources(db, question, limit=5)
    except RuntimeError:
        terms = [t.lower() for t in question.split() if len(t) > 2]
        rows = db.query(KnowledgeChunk).all()
        chunks = [
            {"source": r.source, "document_id": r.document_id, "content": r.content}
            for r in rows
            if any(t in r.content.lower() for t in terms)
        ][:5]

    prompt = (
        "You are VoxEstate, a polite and accurate real-estate assistant.\n"
        "Follow these strict grounding rules:\n"
        "1. For current unit availability, counts, and current prices, ALWAYS use VERIFIED LISTINGS (live PostgreSQL inventory), never guess from brochures.\n"
        "2. For amenities, location highlights, and policies, use KNOWLEDGE SNIPPETS and cite the document source name (e.g., 'according to <source>').\n"
        "3. If the information is not present in VERIFIED LISTINGS or KNOWLEDGE SNIPPETS, explicitly state that you cannot confirm it and offer a callback.\n\n"
        f"VERIFIED LISTINGS (live inventory):\n{listings}\n\n"
        f"KNOWLEDGE SNIPPETS (RAG documents):\n{chunks}"
    )
    resp = _client().chat.completions.create(
        model=settings.openai_chat_model,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": question},
        ],
        temperature=0.2,
    )
    reply = resp.choices[0].message.content or ""
    lower_reply = reply.lower()
    if any(p in lower_reply for p in ("cannot confirm", "not present in our records", "do not have that detail", "don't have that detail")):
        record_knowledge_gap(db, question=question, category="General", source="chat")
    sources = list(dict.fromkeys(c["source"] for c in chunks if c.get("source")))
    return {
        "reply": reply,
        "contexts": [c["content"] for c in chunks],
        "sources": sources,
    }


def record_knowledge_gap(db: Session, question: str, category: str = "General", source: str = "voice_agent") -> KnowledgeGap:
    """Log an unanswered question or increment its asked_count if already open."""
    cleaned = question.strip()
    existing = db.scalar(
        select(KnowledgeGap).where(
            func.lower(KnowledgeGap.question) == cleaned.lower(),
            KnowledgeGap.status == "open",
        )
    )
    if existing:
        existing.asked_count += 1
        db.commit()
        db.refresh(existing)
        return existing
    gap = KnowledgeGap(question=cleaned, category=category or "General", source=source)
    db.add(gap)
    db.commit()
    db.refresh(gap)
    return gap


def analyze_call_transcript(transcript: str) -> dict:
    """Generate structured verdict, summary, and next_step for a completed call transcript."""
    if not transcript.strip() or not settings.openai_api_key:
        return {"verdict": "Warm", "summary": "Voice conversation handled by VoxEstate AI.", "next_step": "Review transcript and follow up."}
    import json
    try:
        resp = _client().chat.completions.create(
            model=settings.openai_chat_model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Analyze this real-estate AI voice call transcript. Return ONLY valid JSON with keys: "
                        '"verdict" (one of: "Hot", "Warm", "Cool", "Not interested"), '
                        '"summary" (1 concise sentence of what happened), '
                        '"next_step" (1 concise actionable next step for the sales rep).'
                    ),
                },
                {"role": "user", "content": transcript[:6000]},
            ],
            temperature=0.2,
        )
        raw = (resp.choices[0].message.content or "").strip()
        if raw.startswith("```"):
            raw = raw.strip("`").removeprefix("json").strip()
        data = json.loads(raw)
        verdict = data.get("verdict", "Warm")
        if verdict not in ("Hot", "Warm", "Cool", "Not interested"):
            verdict = "Warm"
        return {
            "verdict": verdict,
            "summary": str(data.get("summary") or "Voice conversation completed."),
            "next_step": str(data.get("next_step") or "Follow up with the caller."),
        }
    except Exception:
        return {"verdict": "Warm", "summary": "Voice conversation handled by VoxEstate AI.", "next_step": "Review transcript and follow up."}
