# 🏥 MediConnect AI — Multilingual Real-Time Voice Doctor Appointment Assistant

A production-grade, low-latency, real-time voice AI agent that empowers patients to check doctor schedules, book appointments, reschedule, and cancel visits using natural speech in **English**, **Hindi / Hinglish**, and **Tamil / Tanglish**. 

Built with **Pipecat 1.17.0**, **ElevenLabs Realtime STT** (`scribe_v2_realtime`), **ElevenLabs Multilingual TTS** (`eleven_multilingual_v2`), **Silero VAD**, **FastAPI**, and a resilient **3-Way LLM Failover Architecture** (OpenRouter $\rightarrow$ Groq $\rightarrow$ Google Gemini).

---

## 🌟 Key Highlights & Innovations

1. **Multilingual Speech Intelligence (EN, HI, TA, Hinglish, Tanglish):**
   - Native multilingual prompt engineering dynamically locks conversational tone and vocabulary to the caller's chosen language.
   - Zero phonetic drift: Speech-to-Text dynamically binds language codes (`Language.TA` for Tamil, `Language.HI` for Hindi, `Language.EN` for English) to prevent cross-language script pollution (e.g., Devanagari phonetics during Tamil calls).
2. **Resilient 3-Way LLM Failover Chain:**
   - **Primary (#1):** OpenRouter (`meta-llama/llama-3.3-70b-instruct`) for reasoning and nuance.
   - **Backup (#2):** Groq Cloud (`qwen/qwen3.8-27b`) delivering sub-300ms ultra-fast inference.
   - **Fallback (#3):** Google Gemini (`gemini-2.5-flash`) for fallback reliability.
3. **Zero-Drop Phone Number Accumulation & 4-Layer Validation Guard:**
   - Callers are strictly identified by their spoken 10-digit phone number.
   - Handles multi-turn pauses, repeating digits, and multilingual spoken numbers (*"onnu rendu moonu"*, *"ek do teen"*, *"double seven"*).
   - 4-layer validation ensures invalid numbers (`"none"`, partial strings, nulls) are safely intercepted with polite voice reprompting.
4. **Audio Playback Buffer Drain Protection:**
   - Web Audio API `AudioContext` queue drain protection computes `scheduledTime - audioContext.currentTime` so concluding farewell messages (*"நன்றி! உங்கள் அப்பாயின்ட்மென்ட் உறுதி செய்யப்பட்டது..."*) play out 100% through the speaker before hanging up.
5. **Real-Time Live Dashboard:**
   - Instant bi-directional WebSocket syncing updates doctor schedules, booked slots, live call transcripts, and visual indicators without refreshing.

---

## 🏗️ System Architecture

```mermaid
flowchart TD
    subgraph Browser ["🖥️ Web Client / Browser (Vanilla JS + HTML5 Audio)"]
        MIC["🎤 Microphone (PCM 16kHz)"]
        UI["📱 Liquid Glass UI & Live Dashboard"]
        SPK["🔊 Speaker (Web Audio API 24kHz Buffer)"]
    end

    subgraph Server ["⚡ FastAPI Server & Realtime Pipeline"]
        WS_CALL["/ws/call (Voice WebSocket)"]
        WS_EV["/ws/events (Dashboard Sync)"]
        
        subgraph Pipecat ["ᓚᘏᗢ Pipecat Voice Pipeline"]
            VAD["Silero VAD (Voice Activity Detection)"]
            STT["ElevenLabs Realtime STT (scribe_v2_realtime)"]
            CTX["LLM Context Aggregator & Turn Analyzer"]
            TTS["ElevenLabs TTS (eleven_multilingual_v2)"]
        end

        subgraph Failover ["🔗 3-Way LLM Failover Chain"]
            LLM1["Primary: OpenRouter (Llama 3.3 70B)"]
            LLM2["Backup: Groq (Qwen 3.8 27B, 0.3s)"]
            LLM3["Fallback: Gemini 2.5 Flash"]
        end

        subgraph Tools ["🛠️ Function Execution Tools"]
            T_CHK["check_doctor_availability"]
            T_BK["book_appointment"]
            T_RS["reschedule_appointment"]
            T_CL["cancel_appointment"]
            T_END["end_call"]
        end

        DB[("🗄️ SQLite Database (clinic.db)")]
    end

    MIC -->|Binary PCM Audio| WS_CALL
    WS_CALL --> VAD --> STT --> CTX
    CTX --> Failover
    LLM1 -.->|Quota/Failover| LLM2 -.->|Quota/Failover| LLM3
    Failover --> Tools
    Tools <--> DB
    Tools -->|Real-time Events| WS_EV --> UI
    Failover --> TTS
    TTS -->|24kHz Audio Frames| WS_CALL --> SPK
```

---

## 🛠️ The 5 Autonomous Voice Tools

| Tool | Purpose | Phone Verification Required |
|------|---------|:---------------------------:|
| `check_doctor_availability` | Filter available 30-min slots by doctor name, medical specialty, or date. | No |
| `book_appointment` | Confirm and book a slot. Binds appointment to caller's 10-digit phone number. | **Yes (10 digits)** |
| `reschedule_appointment` | Move an existing active booking to a new time, date, or doctor. | **Yes (10 digits)** |
| `cancel_appointment` | Cancel an appointment and immediately release the slot back to the clinic pool. | **Yes (10 digits)** |
| `end_call` | Conclude conversation gracefully after parting pleasantries and trigger graceful hangup. | No |

---

## 🚀 Quick Start Guide

### 1. Prerequisites
- Python 3.10+ (Tested on Python 3.12)
- Modern browser with microphone access (Chrome, Edge, Firefox, Brave)
- API Keys:
  - **ElevenLabs API Key** ([elevenlabs.io](https://elevenlabs.io)) — with Realtime STT + TTS access
  - **OpenRouter API Key** ([openrouter.ai](https://openrouter.ai))
  - **Groq API Key** ([console.groq.com](https://console.groq.com))
  - **Google Gemini API Key** ([aistudio.google.com](https://aistudio.google.com))

### 2. Clone & Setup Environment

```bash
# Clone the repository
git clone https://github.com/YOUR_USERNAME/mediconnect-ai.git
cd mediconnect-ai

# Create and activate virtual environment
python -m venv venv
venv\Scripts\activate       # On Windows
# source venv/bin/activate  # On Linux / macOS

# Install dependencies
pip install -r requirements.txt
```

### 3. Configure `.env`

Copy `.env.example` to `.env` and fill in your keys:

```ini
# Voice Services (ElevenLabs)
ELEVENLABS_API_KEY=sk_...

# LLM Providers (Failover Chain)
OPENROUTE_API_KEY=sk-or-v1-...
GROQ_API_KEY=gsk_...
GEMINI_API_KEY=AIzaSy...

# Server Configuration
HOST=0.0.0.0
PORT=8000
SAMPLE_RATE=16000
```

### 4. Run the Server

```bash
python -m backend.main
```

Open **`http://localhost:8000`** in your browser.

---

## 📂 Project Structure

```
mediconnect-ai/
├── backend/
│   ├── main.py          # FastAPI application, WebSockets & static asset hosting
│   ├── pipeline.py      # Pipecat voice pipeline (Silero VAD, STT, LLM Context, TTS)
│   ├── tools.py         # Autonomous tool definitions (check, book, reschedule, cancel, end)
│   ├── database.py      # SQLite operations, seed data & phone validation sanitizers
│   └── config.py        # Environment variables & failover provider chain configuration
├── frontend/
│   ├── index.html       # Responsive clinic dashboard with Liquid Glass call modal
│   ├── css/
│   │   └── style.css    # Modern dark-mode styling, glassmorphism, responsive grid
│   └── js/
│       ├── app.js       # WebSocket event handlers, language state, UI transitions
│       └── audio.js     # Web Audio API 16kHz microphone recorder & 24kHz player
├── .env.example         # Environment template
├── .gitignore           # Git ignore rules (protects .env, clinic.db, etc.)
├── requirements.txt     # Python package dependencies
└── README.md            # Comprehensive project documentation
```

---

## 🧪 Verification & Automated Testing

A dedicated test suite verifies phone number sanitization, doctor schedule querying, invalid phone number guards, and tool execution:

```bash
python -c "
import asyncio
from backend.database import is_valid_phone
from backend.tools import check_doctor_availability, book_appointment, reschedule_appointment, cancel_appointment, end_call

async def test():
    assert is_valid_phone('9876543210') == True
    assert is_valid_phone('none') == False
    res = await check_doctor_availability(specialty='ENT')
    assert res.get('available') == True
    invalid_bk = await book_appointment(doctor_name='Dr. Priya Sharma', time='09:00', patient_phone='none')
    assert invalid_bk.get('requires_phone') == True
    end = await end_call()
    assert end.get('success') == True
    print('✅ All backend tests passed successfully!')

asyncio.run(test())
"
```

---

## 🔒 Security & Privacy

- **Caller Authentication:** Medical appointments are protected by 10-digit caller phone number validation before any booking, modification, or cancellation occurs.
- **Credential Protection:** `.env` and `clinic.db` are strictly excluded from version control via `.gitignore`.
- **Sanitized SQL:** All database operations utilize parameterized SQLite queries to prevent SQL injection vulnerabilities.

---

## 📄 License

Distributed under the MIT License. See `LICENSE` for more information.
