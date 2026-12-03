import asyncio
import json
import logging
import os
import time
import httpx
from dotenv import load_dotenv
from livekit import agents
from livekit.agents import Agent, AgentSession, JobContext, WorkerOptions, cli, inference
from livekit.plugins import openai, silero

load_dotenv()
logging.basicConfig(level=logging.INFO)
API_BASE_URL = os.getenv("CALL_ESTATE_API_URL", "http://localhost:8000")
AGENT_NAME = os.getenv("LIVEKIT_AGENT_NAME", "callestate-agent")


async def _publish(room, payload: dict):
    try:
        data = json.dumps(payload).encode("utf-8")
        await room.local_participant.publish_data(data, reliable=True)
    except Exception:
        logging.debug("Data publish skipped", exc_info=True)


class RealEstateAgent(Agent):
    def __init__(self, room):
        self._room = room
        super().__init__(
            instructions=(
                "You are VoxEstate, a polite, helpful real-estate voice assistant for Horizon Properties. "
                "Speak naturally and concisely, and ask one question at a time. "
                "Never invent prices, unit availability, amenities, addresses, or policies. "
                "Always call property_search before answering property, pricing, availability, or amenity questions. "
                "When a caller shares their name and phone number with interest, call create_lead. "
                "When a caller wants to book a site visit and provides name, phone, and preferred date/time, call schedule_visit. "
                "If information is missing from tool results, call log_knowledge_gap with the caller's exact question, say you cannot confirm it, and offer a callback."
            )
        )

    @agents.function_tool
    async def property_search(self, query: str) -> str:
        """Search verified property listings (live inventory/prices) and RAG brochure knowledge."""
        async with httpx.AsyncClient(timeout=12) as client:
            try:
                rag_resp = await client.get(f"{API_BASE_URL}/knowledge/search", params={"q": query})
                rag_resp.raise_for_status()
                rag_data = rag_resp.json()
                contexts = rag_data.get("contexts", [])
                sources = rag_data.get("sources", [])

                props_resp = await client.get(f"{API_BASE_URL}/properties")
                props_resp.raise_for_status()
                listings = props_resp.json()
                terms = [t.lower() for t in query.split() if len(t) > 2]
                matches = [
                    p
                    for p in listings
                    if not terms
                    or any(
                        t in f"{p['name']} {p['locality']} {p['city']} {p['bedrooms']} {p['description']}".lower()
                        for t in terms
                    )
                ][:6]
                await _publish(
                    self._room,
                    {
                        "type": "search",
                        "query": query,
                        "results": [
                            {
                                "name": m["name"],
                                "locality": m["locality"],
                                "bedrooms": m["bedrooms"],
                                "price_inr": m["price_inr"],
                                "available_units": m["available_units"],
                            }
                            for m in matches[:3]
                        ],
                    },
                )
                return f"LIVE_INVENTORY: {matches}\nRAG_SOURCES: {sources}\nRAG_KNOWLEDGE: {contexts}"
            except Exception:
                logging.exception("Property search failed")
                return "Property data is temporarily unavailable. Do not guess; offer a callback."

    @agents.function_tool
    async def create_lead(
        self,
        name: str,
        phone: str,
        preferred_location: str = "",
        bedrooms: int = 0,
        budget_inr: int = 0,
        notes: str = "",
    ) -> str:
        """Save a qualified real-estate lead into the CRM."""
        async with httpx.AsyncClient(timeout=10) as client:
            try:
                resp = await client.post(
                    f"{API_BASE_URL}/leads",
                    json={
                        "name": name,
                        "phone": phone,
                        "preferred_location": preferred_location,
                        "bedrooms": bedrooms,
                        "budget_inr": budget_inr,
                        "status": "New",
                        "temperature": "Hot",
                        "source": "Voice Call",
                        "notes": notes,
                    },
                )
                resp.raise_for_status()
                return f"Lead saved successfully (ID: {resp.json().get('id')})."
            except Exception:
                logging.exception("Lead creation failed")
                return "Could not save lead right now; reassure the caller an agent will follow up."

    @agents.function_tool
    async def schedule_visit(
        self,
        customer_name: str,
        phone: str,
        scheduled_at: str,
        property_id: int | None = None,
        notes: str = "",
    ) -> str:
        """Schedule a property site visit appointment in the CRM."""
        async with httpx.AsyncClient(timeout=10) as client:
            try:
                resp = await client.post(
                    f"{API_BASE_URL}/appointments",
                    json={
                        "customer_name": customer_name,
                        "phone": phone,
                        "property_id": property_id,
                        "scheduled_at": scheduled_at,
                        "status": "Scheduled",
                        "notes": notes,
                    },
                )
                resp.raise_for_status()
                return f"Site visit scheduled for {scheduled_at} (ID: {resp.json().get('id')})."
            except Exception:
                logging.exception("Visit scheduling failed")
                return "Could not schedule the visit right now; offer a callback to confirm."


    @agents.function_tool
    async def log_knowledge_gap(self, question: str, category: str = "General") -> str:
        """Log an unanswered question so the team can add the approved answer to the Knowledge Base."""
        async with httpx.AsyncClient(timeout=8) as client:
            try:
                await client.post(
                    f"{API_BASE_URL}/knowledge/gaps",
                    json={"question": question, "category": category, "source": "voice_agent"},
                )
                return "Question logged for the team."
            except Exception:
                logging.exception("Knowledge gap logging failed")
                return "Could not log question."


async def entrypoint(ctx: JobContext):
    await ctx.connect()
    room_name = ctx.room.name
    call_start_ts = time.monotonic()
    transcript_lines: list[str] = []
    state = {"last_user_ts": time.monotonic(), "warned": False, "ended": False}

    async def log_call_on_shutdown():
        async with httpx.AsyncClient(timeout=12) as client:
            try:
                await client.post(
                    f"{API_BASE_URL}/calls",
                    json={
                        "room_name": room_name,
                        "caller_number": "Web caller",
                        "status": "completed",
                        "duration_sec": max(1, int(time.monotonic() - call_start_ts)),
                        "summary": f"Voice call ({len(transcript_lines)} turns)",
                        "transcript": "\n".join(transcript_lines),
                    },
                )
            except Exception:
                logging.exception("Failed to log call record")

    ctx.add_shutdown_callback(log_call_on_shutdown)

    openai_key = os.getenv("OPENAI_API_KEY", "")
    if openai_key.startswith("sk-"):
        session = AgentSession(
            stt=openai.STT(),
            llm=openai.LLM(),
            tts=openai.TTS(),
            vad=silero.VAD.load(),
        )
    else:
        session = AgentSession(
            stt=inference.STT(model="deepgram/nova-3"),
            llm=inference.LLM(model="openai/gpt-4o-mini"),
            tts=inference.TTS(model="cartesia/sonic-3"),
            vad=silero.VAD.load(),
        )

    @session.on("conversation_item_added")
    def on_item(ev):
        item = getattr(ev, "item", None)
        if not item:
            return
        role = getattr(item, "role", "")
        text = getattr(item, "text_content", "") or ""
        if not text.strip():
            return
        speaker = "CALLER" if role == "user" else "VOXESTATE"
        if role == "user":
            state["last_user_ts"] = time.monotonic()
            state["warned"] = False
        transcript_lines.append(f"{speaker}: {text.strip()}")
        asyncio.create_task(
            _publish(ctx.room, {"type": "transcript", "speaker": speaker, "text": text.strip()})
        )

    async def silence_watchdog():
        await asyncio.sleep(3)
        while not state["ended"]:
            await asyncio.sleep(2)
            idle = time.monotonic() - state["last_user_ts"]
            if not state["warned"] and idle >= 15:
                state["warned"] = True
                try:
                    await session.say("Hello, are you still there?", allow_interruptions=True)
                except Exception:
                    break
            elif state["warned"] and idle >= 27:
                state["ended"] = True
                try:
                    await session.say("Thank you for your time. Have a great day.", allow_interruptions=False)
                    await asyncio.sleep(1.5)
                except Exception:
                    pass
                await _publish(ctx.room, {"type": "call_ended", "reason": "inactivity"})
                ctx.shutdown()
                break

    await session.start(room=ctx.room, agent=RealEstateAgent(ctx.room))
    await session.say(
        "Hi, this is VoxEstate from Horizon Properties. How can I help with your new home today?",
        allow_interruptions=True,
    )
    state["last_user_ts"] = time.monotonic()
    asyncio.create_task(silence_watchdog())


if __name__ == "__main__":
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, agent_name=AGENT_NAME))
