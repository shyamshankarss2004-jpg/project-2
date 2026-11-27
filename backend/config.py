"""
config.py — Loads API keys and settings from the .env file
==========================================================

HOW IT WORKS:
- Loads API keys from .env
- Primary Voice LLM: Groq API (qwen/qwen3.8-27b, 0.3s ultra-fast response)
- Backup Voice LLM: OpenRouter API (meta-llama/llama-3.3-70b-instruct)
- Gemini: Currently capped by Google Free Tier daily limit of 20 requests
- Voice STT & TTS: ElevenLabs API (sk_...)
"""

import os
from dotenv import load_dotenv

# Load the .env file
load_dotenv(override=True)

# ── Voice LLM API Keys ────────────────────────────────────
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
OPENROUTE_API_KEY = (os.getenv("OPENROUTE_API_KEY") or os.getenv("OPENROUTER_API_KEY", "")).strip()
OPENROUTER_API_KEY = OPENROUTE_API_KEY
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

# ── Voice Services (ElevenLabs) ───────────────────────────
def resolve_elevenlabs_key() -> str:
    """Select the active ElevenLabs key. Supports keeping both old and new keys in .env."""
    import requests
    candidates = []
    # Check in order: ELEVENLABS_API_KEY_2, ELEVENLABS_API_KEY_NEW, ELEVENLABS_API_KEY, ELEVENLABS_API_KEY_OLD
    for var in ["ELEVENLABS_API_KEY_2", "ELEVENLABS_API_KEY_NEW", "ELEVENLABS_API_KEY", "ELEVENLABS_API_KEY_OLD"]:
        val = os.getenv(var, "").strip()
        if val and val not in candidates:
            candidates.append(val)
    
    if not candidates:
        return ""
    if len(candidates) == 1:
        return candidates[0]
    
    # If multiple keys are configured, check quota and select the key with remaining characters
    for k in candidates:
        try:
            r = requests.get("https://api.elevenlabs.io/v1/user/subscription", headers={"xi-api-key": k}, timeout=2.5)
            if r.status_code == 200:
                data = r.json()
                used = data.get("character_count", 0)
                limit = data.get("character_limit", 0)
                if limit > 0 and used < limit:
                    prefix = k[:8] + "..." + k[-4:]
                    print(f"🎙️ ElevenLabs key selected ({prefix}): {limit - used:,} characters remaining")
                    return k
        except Exception:
            pass
    
    return candidates[0]

ELEVENLABS_API_KEY = resolve_elevenlabs_key()

# ── Server Settings ──────────────────────────────────────
HOST = "0.0.0.0"       # Listen on all network interfaces
PORT = 8000             # The port number for the server
DEBUG = True            # Show detailed logs

# ── Audio Settings ───────────────────────────────────────
SAMPLE_RATE = 16000     # 16kHz — standard for speech recognition
CHANNELS = 1            # Mono audio (single microphone)

# ── Validate that keys exist ─────────────────────────────
def validate_keys():
    """Check that all required API keys are set. Called when server starts."""
    missing = []
    if not GROQ_API_KEY and not OPENROUTE_API_KEY and not GEMINI_API_KEY:
        missing.append("At least one LLM key (GROQ_API_KEY or OPENROUTE_API_KEY)")
    if not ELEVENLABS_API_KEY:
        missing.append("ELEVENLABS_API_KEY")
    
    if missing:
        raise ValueError(
            f"Missing required API keys in .env file: {', '.join(missing)}\n"
            f"Please add them to your .env file in the project root."
        )
    
    print("✅ Core API keys loaded successfully")
    
    # Active providers summary
    providers = []
    if GROQ_API_KEY:
        providers.append("1. Groq (Primary — 0.3s ultra-fast)")
    if OPENROUTE_API_KEY:
        providers.append("2. OpenRouter (Backup)")
    if GEMINI_API_KEY:
        providers.append("3. Gemini (Fallback)")
    
    print("🔗 LLM Provider Chain: " + " → ".join(providers))
