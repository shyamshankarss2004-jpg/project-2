"""
main.py — The Main Server (FastAPI + WebSocket)
================================================

HOW IT WORKS:
This is the entry point — the file you run to start everything.

It does 3 things:
1. Starts a FastAPI web server (like Flask but faster)
2. Serves the frontend dashboard (HTML/CSS/JS files)
3. Handles WebSocket connections for voice calls

WHAT YOU NEED TO KNOW:
- FastAPI is a Python web framework (like Flask or Django, but modern)
- @app.get("/path") = when someone visits that URL, run this function
- @app.websocket("/path") = when someone opens a WebSocket, run this function
- WebSocket = a persistent connection where both sides can send data anytime
  (unlike HTTP where the browser asks and the server responds once)

HOW TO RUN:
    cd "d:\\intern project"
    python -m backend.main

This starts the server at http://localhost:8000
"""

import os
import sys
import json
import asyncio
from contextlib import asynccontextmanager
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

# Our own modules
from backend.config import validate_keys, HOST, PORT
from backend.database import init_database, get_all_doctors, get_available_slots, get_all_appointments
from backend.pipeline import create_pipeline

# ── Setup logging ────────────────────────────────────────
# loguru makes logs colorful and easy to read
try:
    logger.remove()  # Remove all default handlers safely
except Exception:
    pass
logger.add(sys.stderr, level="DEBUG", format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}")

# ── Modern Lifespan Handler ──────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Runs once when the server starts and cleans up on shutdown.
    - Validates API keys
    - Initializes the database with seed data
    """
    logger.info("🚀 Starting MediConnect AI server...")
    validate_keys()
    init_database()
    logger.info(f"🌐 Server running at http://localhost:{PORT}")
    logger.info(f"📁 Serving frontend from {FRONTEND_DIR}")
    yield


# ── Create the FastAPI app ───────────────────────────────
app = FastAPI(
    title="MediConnect AI",
    description="Voice AI Doctor Appointment Assistant",
    version="1.0.0",
    lifespan=lifespan,
)

# ── CORS Middleware ──────────────────────────────────────
# This allows the frontend (running on a different port during development)
# to make requests to this server. Without this, the browser blocks the requests.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],        # Allow all origins (fine for development)
    allow_credentials=True,
    allow_methods=["*"],        # Allow all HTTP methods (GET, POST, etc.)
    allow_headers=["*"],        # Allow all headers
)

# ── Track connected dashboard clients ───────────────────
# When something changes (new booking, cancellation), we notify all dashboards
dashboard_clients: list[WebSocket] = []


async def notify_dashboards(event_type: str, data: dict):
    """
    Send a real-time event to all connected dashboard WebSockets.
    
    For example, when an appointment is booked, we send:
    {"type": "appointment_booked", "data": {...appointment details...}}
    
    The dashboard JavaScript listens for these and updates the UI live.
    """
    message = json.dumps({"type": event_type, "data": data})
    disconnected = []
    
    for client in dashboard_clients:
        try:
            await client.send_text(message)
        except Exception:
            disconnected.append(client)
    
    # Clean up disconnected clients
    for client in disconnected:
        if client in dashboard_clients:
            dashboard_clients.remove(client)


# ═══════════════════════════════════════════════════════════
# REST API ENDPOINTS — the dashboard calls these to get data
# ═══════════════════════════════════════════════════════════

@app.get("/api/doctors")
async def api_get_doctors():
    """
    GET /api/doctors → returns a list of all doctors
    
    The dashboard calls this when it loads to show the doctor cards.
    Returns JSON like: [{"id": 1, "name": "Dr. Priya Sharma", "specialty": "General Medicine"}, ...]
    """
    doctors = get_all_doctors()
    return JSONResponse(content=doctors)


@app.get("/api/doctors/{doctor_id}/slots")
async def api_get_slots(doctor_id: int, date: str = None):
    """
    GET /api/doctors/1/slots?date=2026-11-25 → returns available slots for that doctor
    
    Parameters (from the URL):
    - doctor_id: which doctor (from the URL path)
    - date: optional date filter (from the query string)
    """
    slots = get_available_slots(doctor_id=doctor_id, date=date)
    return JSONResponse(content=slots)


@app.get("/api/slots")
async def api_get_all_slots(date: str = None):
    """
    GET /api/slots → returns all available slots (optionally filtered by date)
    """
    slots = get_available_slots(date=date)
    return JSONResponse(content=slots)


@app.get("/api/appointments")
async def api_get_appointments():
    """
    GET /api/appointments → returns all appointments
    
    The dashboard calls this to show the appointments table.
    Returns JSON like: [{"id": 1, "doctor_name": "Dr. Sharma", "patient_phone": "98765...", ...}, ...]
    """
    appointments = get_all_appointments()
    return JSONResponse(content=appointments)


# ═══════════════════════════════════════════════════════════
# WEBSOCKET ENDPOINTS — real-time connections
# ═══════════════════════════════════════════════════════════

@app.websocket("/ws/call")
async def websocket_call(websocket: WebSocket):
    """
    WebSocket /ws/call — handles a voice call with the AI agent.
    
    When the user clicks "Start Call" in the dashboard:
    1. Browser opens a WebSocket connection to this endpoint
    2. We create a new Pipecat pipeline for this call
    3. Audio flows back and forth until the call ends
    
    Each call gets its own pipeline instance (so multiple calls don't interfere).
    """
    await websocket.accept()
    logger.info("📞 New voice call WebSocket connected (English)")

    try:
        # Create a fresh pipeline for this call
        task, runner = await create_pipeline(websocket, event_callback=notify_dashboards)
        
        # Run the pipeline — this blocks until the call ends
        await runner.add_workers(task)
        await runner.run()
        
    except WebSocketDisconnect:
        logger.info("📞 Voice call WebSocket disconnected")
    except Exception as e:
        logger.error(f"❌ Pipeline error: {e}")
        import traceback
        traceback.print_exc()
    finally:
        logger.info("📞 Voice call ended")


@app.websocket("/ws/events")
async def websocket_events(websocket: WebSocket):
    """
    WebSocket /ws/events — sends real-time updates to the dashboard.
    
    The dashboard connects here to receive live notifications:
    - New appointment booked
    - Appointment cancelled
    - Transcript updates
    
    This is separate from the voice call WebSocket because the dashboard
    needs to stay connected even when no call is active.
    """
    await websocket.accept()
    dashboard_clients.append(websocket)
    logger.info(f"📊 Dashboard WebSocket connected (total: {len(dashboard_clients)})")

    try:
        # Keep the connection alive — just listen for pings
        while True:
            data = await websocket.receive_text()
            # Dashboard might send ping/pong or commands here
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        if websocket in dashboard_clients:
            dashboard_clients.remove(websocket)
        logger.info(f"📊 Dashboard WebSocket disconnected (total: {len(dashboard_clients)})")


# ═══════════════════════════════════════════════════════════
# SERVE THE FRONTEND — static HTML/CSS/JS files
# ═══════════════════════════════════════════════════════════

# Path to the frontend folder
FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")


@app.get("/")
async def serve_index():
    """Serve the main dashboard page (index.html)."""
    return FileResponse(os.path.join(FRONTEND_DIR, "index.html"))


# Serve all other frontend files (CSS, JS, images)
# This must be AFTER all other routes, or it will catch everything
app.mount("/", StaticFiles(directory=FRONTEND_DIR), name="frontend")


# Startup and shutdown are handled by the lifespan context manager above


# ═══════════════════════════════════════════════════════════
# ENTRY POINT — run this file to start the server
# ═══════════════════════════════════════════════════════════

if __name__ == "__main__":
    # uvicorn is the ASGI server that runs FastAPI
    # It's like the engine that powers the web server
    uvicorn.run(
        "backend.main:app",     # Points to the 'app' variable in this file
        host=HOST,              # 0.0.0.0 = accept connections from anywhere
        port=PORT,              # Port 8000
        reload=False,           # Disable auto-reload to avoid orphaned child processes on Windows
        log_level="info",
    )
