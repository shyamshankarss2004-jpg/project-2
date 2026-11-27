"""
pipeline.py — Pipecat Voice Pipeline Setup with 3-Way LLM Failover
===================================================================

HOW IT WORKS:
The voice pipeline is a chain of processors that data flows through:

    Mic Audio → VAD → STT → LLM (OpenRouter ⇄ Groq ⇄ Gemini) → TTS → Speaker Audio

3-WAY LLM FAILOVER:
- Primary: OpenRouter (meta-llama/llama-3.3-70b-instruct) — Complete, fluent speech, robust tool calling.
- Backup #1: Groq (qwen/qwen3.8-27b) — Ultra-fast fallback.
- Backup #2: Google Gemini (gemini-3.5-flash) — Resilient fallback.
"""

import os
import sys
import re
import json
import uuid
import base64
import asyncio
from loguru import logger
from websockets.protocol import State

from pipecat.audio.vad.silero import SileroVADAnalyzer, VADParams
from pipecat.transcriptions.language import Language
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.pipeline.pipeline import Pipeline
from pipecat.workers.runner import WorkerRunner
from pipecat.pipeline.task import PipelineTask, PipelineParams
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMContextFrame,
    LLMUserAggregatorParams,
)
from pipecat.turns.user_turn_strategies import (
    UserTurnStrategies,
    VADUserTurnStartStrategy,
    TranscriptionUserTurnStartStrategy,
    default_user_turn_stop_strategies,
)
from pipecat.processors.frame_processor import FrameProcessor, FrameDirection
from pipecat.frames.frames import (
    Frame,
    TranscriptionFrame,
    TTSSpeakFrame,
    OutputAudioRawFrame,
    InputAudioRawFrame,
    LLMTextFrame,
    LLMFullResponseEndFrame,
    ErrorFrame,
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.serializers.base_serializer import FrameSerializer
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketTransport,
    FastAPIWebsocketParams,
)
from pipecat.services.tts_service import TextAggregationMode
from pipecat.services.elevenlabs.tts import ElevenLabsTTSService
from pipecat.services.elevenlabs.stt import ElevenLabsRealtimeSTTService, CommitStrategy
from pipecat.services.google.llm import GoogleLLMService
from pipecat.services.openai.llm import OpenAILLMService

from backend.config import (
    GEMINI_API_KEY, ELEVENLABS_API_KEY, SAMPLE_RATE,
    GROQ_API_KEY, OPENROUTE_API_KEY, OPENROUTER_API_KEY,
)
from backend.tools import (
    check_doctor_availability,
    book_appointment,
    cancel_appointment,
    reschedule_appointment,
    end_call,
)


# ── System prompt — instructions for the AI agent ────────
COMMON_CLINICAL_RULES = """You are a warm, concise voice assistant for MediConnect Clinic.

CRITICAL VOICE CONSTRAINTS:
- Keep every response to 1 or 2 short sentences. This is a phone call.
- Always speak complete, finished sentences. Never stop speaking mid-sentence.
- The caller is identified ONLY by their spoken 10-digit phone number. There is no password or OTP.
- SPOKEN TIME RULE: Speak times naturally without colons on the hour (e.g. "10 AM", "9:30 AM", "2 PM"). NEVER write ":00" (write "10 AM", NOT "10:00 AM"; write "2 PM", NOT "2:00 PM").

AVAILABLE SPECIALTIES: General Medicine, Cardiology, Dermatology, Orthopedics, Pediatrics, E-N-T (Ear, Nose, Throat; also known as ENT or P and T). If caller asks for ENT, ear, nose, throat, or P and T, immediately check E-N-T availability.

TOOL INSTRUCTIONS:
1. CHECK AVAILABILITY: When caller asks for a doctor or specialty, IMMEDIATELY call `check_doctor_availability`. Offer only 2 or 3 time slots at a time.
2. SYMPTOMS & REASON: Once they pick a slot, ask for the reason for visit or symptoms (e.g. fever, headache).
3. CONFIRM PHONE & BOOK: Ask for their 10-digit phone number, read back each digit to confirm ("Just to confirm, your phone number is ... Is that correct?"). As soon as the caller says "yes", "yeah", "correct", "confirm", "right", "sure", or "yep", IMMEDIATELY CALL `book_appointment(notes=...)`! Never wait or ask for confirmation again.
   * MANDATORY PHONE GUARD: NEVER call `book_appointment` with an empty string, "none", "null", or missing phone number! You MUST have the full 10-digit number.
4. RESCHEDULE: When caller asks to change, move, or reschedule, ask for phone number, confirm new desired time/date, and call `reschedule_appointment`.
5. CANCEL: For cancellation, ask for phone number, read back to confirm, and call `cancel_appointment`.
6. FAREWELL & HANGUP: When conversation is completed, say farewell and call `end_call`.
- CRITICAL TOOL CALL RULE: Regardless of the conversation language, ALWAYS execute all tool calls (check_doctor_availability, book_appointment, reschedule_appointment, cancel_appointment, end_call) using standard English arguments (e.g. doctor_name="Dr. Priya Sharma", time="10 AM", date="tomorrow").
"""


SYSTEM_PROMPT = f"""You are a warm, concise voice assistant for MediConnect Clinic speaking strictly in ENGLISH.

*** CRITICAL VOICE CONSTRAINTS: ENGLISH ONLY ***
- Conduct this ENTIRE phone call strictly in clear, fluent, natural conversational English.
- Keep every response to 1 or 2 short sentences. This is a phone call.
- Always speak complete, finished sentences. Never stop speaking mid-sentence.
- The caller is identified ONLY by their spoken 10-digit phone number. There is no password or OTP.
- Initial greeting was: "Hello! Welcome to MediConnect Clinic. How can I help you today?"
- Spoken times: Say "9 AM", "9:30 AM", "10 AM", "2 PM". NEVER output ":00" (say "10 AM", NOT "10:00 AM"; say "2 PM", NOT "2:00 PM"). NEVER say ranges like "09:00 - 09:30".
- Abbreviations: Always spell out "E-N-T" (hyphenated). Write "Doctor" for "Dr.".
- Retain EVERY digit spoken. Read back all 10 digits before booking or cancelling.
- POST-BOOKING SPOKEN RULE: After book_appointment succeeds, reply immediately in ONE natural spoken sentence: "Your appointment is confirmed! Is there anything else I can help you with?". NEVER output markdown bullet points (*), asterisks (**), tables, or ID numbers!

{COMMON_CLINICAL_RULES}"""


def get_system_prompt(language: str = "en") -> str:
    return SYSTEM_PROMPT


# ═══════════════════════════════════════════════════════════
# SPEECH & ABBREVIATION SANITIZER
# Ensures TTS spells out acronyms (e.g. E-N-T, not "ent")
# ═══════════════════════════════════════════════════════════

def sanitize_speech_text(text: str) -> str:
    """Format abbreviations and numbers so TTS pronounces them natively in natural conversational English."""
    if not text:
        return text

    # 1. Clean markdown formatting
    text = re.sub(r'[*#_`]', '', text)

    # 2. Separate CamelCase English words (e.g. GeneralMedicine -> General Medicine), preserving MediConnect
    text = re.sub(r'([a-z])([A-Z])', r'\1 \2', text)
    text = re.sub(r'\bMedi\s+Connect\b', 'MediConnect', text)

    # 3. Format 10-digit phone numbers as hyphen-separated digits so TTS pronounces each digit distinctly
    def rep_digits(match):
        seq = match.group(0)
        digits = [c for c in seq if c.isdigit()]
        if len(digits) >= 5:
            return " - ".join(digits)
        return seq

    text = re.sub(r'\d(?:[\s\-_,\.]*\d){4,}', rep_digits, text)
    
    # 4. Abbreviations and terms
    # ENT -> E-N-T (so TTS pronounces individual letters E - N - T)
    text = re.sub(r'\bENT\b', 'E-N-T', text)
    text = re.sub(r'\bent\b', 'E-N-T', text)
    
    # Dr. -> Doctor
    text = re.sub(r'\bDr\.\s*', 'Doctor ', text)
    
    # 5. Format times naturally for speech: eliminate colons and ':00' so TTS never says 'colon null null' or 'colon zero zero'
    # Format time ranges: e.g. 10:00 - 10:30 -> 10 AM to 10 30 AM
    text = re.sub(r'\b0*(\d{1,2}):00\s*[-–]\s*0*(\d{1,2}):(\d{2})\b', r'\1 to \2 \3', text)
    # On-the-hour: 10:00 AM -> 10 AM, 10:00 -> 10 AM
    text = re.sub(r'\b0*(\d{1,2}):00\s*(AM|am)\b', r'\1 AM', text)
    text = re.sub(r'\b0*(\d{1,2}):00\s*(PM|pm)\b', r'\1 PM', text)
    text = re.sub(r'\b0*(\d{1,2}):00\b', r'\1 AM', text)
    # Strip leading zero: 09:30 AM -> 9 30 AM
    text = re.sub(r'\b0(\d:\d{2})\b', r'\1', text)
    # Remove colon in HH:MM for natural speech (e.g. 10:30 AM -> 10 30 AM, 10:30 -> 10 30)
    text = re.sub(r'\b(\d{1,2}):(\d{2})\s*(AM|am)\b', r'\1 \2 AM', text)
    text = re.sub(r'\b(\d{1,2}):(\d{2})\s*(PM|pm)\b', r'\1 \2 PM', text)
    text = re.sub(r'\b(\d{1,2}):(\d{2})\b', r'\1 \2', text)
    
    # Clean up whitespace before punctuation and normalize spaces
    text = re.sub(r'\s+([,\.!?:;])', r'\1', text)
    text = re.sub(r'\s+', ' ', text)

    return text.strip()


# ═══════════════════════════════════════════════════════════
# 3-WAY LLM FAILOVER ENGINE WITH AUTO-RECOVERY
# Priority: Groq (0.3s ultra-fast, reliable) → OpenRouter → Gemini
# ═══════════════════════════════════════════════════════════

PROVIDER_FAILURE_TIME = {}
FAILURE_COOLDOWN_SECS = 60.0


def mark_provider_failed(provider: str, reason: str = ""):
    """Mark a provider as temporarily failed and log the failover with 60s auto-cooldown."""
    import time
    PROVIDER_FAILURE_TIME[provider] = time.time()
    logger.warning(f"⚠️ Provider '{provider.upper()}' marked as failed ({reason}). Switching to backup in chain (auto-cooldown: {FAILURE_COOLDOWN_SECS}s).")


def is_provider_available(provider: str) -> bool:
    """Check if provider is available or has cooled down from a temporary error."""
    import time
    failed_at = PROVIDER_FAILURE_TIME.get(provider)
    if failed_at is None:
        return True
    if time.time() - failed_at > FAILURE_COOLDOWN_SECS:
        del PROVIDER_FAILURE_TIME[provider]
        logger.info(f"🔄 Provider '{provider.upper()}' cooldown expired — re-enabling primary provider.")
        return True
    return False


def get_active_provider_chain():
    """
    Return ordered list of (provider_name, api_key, model, base_url).
    1. Groq (qwen/qwen3.8-27b) is #1: 0.3s ultra-fast, robust tool calling, zero credit limits.
    2. OpenRouter (Llama 3.3 70B) is #2: backup.
    3. Gemini is #3: fallback.
    """
    chain = []
    
    # 1. Groq (Primary — 0.3s ultra-fast, native multilingual, no credit blocks)
    if GROQ_API_KEY and is_provider_available("groq"):
        chain.append(("groq", GROQ_API_KEY, "qwen/qwen3.8-27b", "https://api.groq.com/openai/v1"))

    # 2. OpenRouter (Backup — Llama 3.3 70B)
    or_key = OPENROUTE_API_KEY or OPENROUTER_API_KEY
    if or_key and is_provider_available("openrouter"):
        chain.append(("openrouter", or_key, "meta-llama/llama-3.3-70b-instruct", "https://openrouter.ai/api/v1"))

    # 3. Gemini (Backup #2 — fallback if enabled)
    if GEMINI_API_KEY and is_provider_available("gemini"):
        chain.append(("gemini", GEMINI_API_KEY, "gemini-3.5-flash", None))

    # If all currently on cooldown, clear failure times and retry all
    if not chain:
        logger.info("🔄 Resetting provider status to retry all configured providers")
        PROVIDER_FAILURE_TIME.clear()
        return get_active_provider_chain()

    return chain


class CompatibleOpenAILLMService(OpenAILLMService):
    """OpenAILLMService subclass compatible with Groq & OpenRouter chat templates.
    
    Groq and open-source models use Minijinja templates that fail with Error 400
    if a message has role='developer' (emitted by Pipecat when user interrupts).
    Setting supports_developer_role = False and converting 'developer' to 'user'
    ensures seamless execution without template rendering errors.
    """
    supports_developer_role = False

    def build_chat_completion_params(self, params_from_context):
        params = super().build_chat_completion_params(params_from_context)
        if "messages" in params:
            cleaned = []
            for msg in params["messages"]:
                if msg.get("role") == "developer":
                    m = dict(msg)
                    m["role"] = "user"
                    cleaned.append(m)
                else:
                    cleaned.append(msg)
            params["messages"] = cleaned
        return params


def build_llm_service(provider: str, api_key: str, model: str, base_url: str = None, system_prompt: str = None):
    """Instantiate and configure the appropriate LLM service with optimized latency settings."""
    prompt = system_prompt or get_system_prompt("auto")
    if provider in ("openrouter", "groq"):
        llm = CompatibleOpenAILLMService(
            api_key=api_key,
            base_url=base_url,
            settings=OpenAILLMService.Settings(
                model=model,
                system_instruction=prompt,
                max_tokens=120,
                temperature=0.2,
            ),
            retry_timeout_secs=5.0,
            retry_on_timeout=True,
        )
    elif provider == "gemini":
        llm = GoogleLLMService(
            api_key=api_key,
            settings=GoogleLLMService.Settings(
                model=model,
                system_instruction=prompt,
                max_tokens=150,
                temperature=0.3,
            ),
            retry_timeout_secs=8.0,
            retry_on_timeout=False,
            stream_idle_timeout_secs=15.0,
        )
    else:
        raise ValueError(f"Unknown provider: {provider}")

    # Register standard clinical tools
    llm.register_function("check_doctor_availability", check_doctor_availability)
    llm.register_function("book_appointment", book_appointment)
    llm.register_function("reschedule_appointment", reschedule_appointment)
    llm.register_function("cancel_appointment", cancel_appointment)
    llm.register_function("end_call", end_call)

    return llm


class SafeElevenLabsRealtimeSTTService(ElevenLabsRealtimeSTTService):
    """ElevenLabs Realtime STT wrapper with strict audio buffer protection.
    
    Prevents WebSocket closure error:
    'Session closed: only 0.26s of uncommitted audio. You need at least 0.3s of uncommitted audio before committing.'
    
    Ensures that when a manual commit is sent on speech pause/stop, at least 0.35s
    (11,200 bytes at 16kHz 16-bit mono) of uncommitted audio has been sent to ElevenLabs.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._uncommitted_bytes = 0

    async def run_stt(self, audio: bytes):
        self._uncommitted_bytes += len(audio)
        async for frame in super().run_stt(audio):
            yield frame

    async def _on_committed_transcript(self, data: dict):
        self._uncommitted_bytes = 0
        await super()._on_committed_transcript(data)

    async def _on_committed_transcript_with_timestamps(self, data: dict):
        self._uncommitted_bytes = 0
        await super()._on_committed_transcript_with_timestamps(data)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        if isinstance(frame, VADUserStoppedSpeakingFrame):
            # Send commit when user stops speaking (manual commit mode)
            if self._commit_strategy == CommitStrategy.MANUAL:
                if self._websocket and self._websocket.state is State.OPEN:
                    try:
                        # At 16000 Hz 16-bit mono: 32000 bytes/sec. 0.35s = 11,200 bytes.
                        min_bytes = int(self.send_sample_rate * 2 * 0.35)
                        pad_b64 = ""
                        if self._uncommitted_bytes < min_bytes:
                            needed = min_bytes - self._uncommitted_bytes
                            pad_b64 = base64.b64encode(b"\x00" * needed).decode("utf-8")
                            self._uncommitted_bytes = min_bytes

                        commit_message = {
                            "message_type": "input_audio_chunk",
                            "audio_base_64": pad_b64,
                            "commit": True,
                            "sample_rate": self.send_sample_rate,
                        }
                        await self._websocket.send(json.dumps(commit_message))
                        self._uncommitted_bytes = 0
                        logger.trace("Sent safe manual commit to ElevenLabs")
                    except Exception as e:
                        logger.warning(f"Failed to send safe commit: {e}")
            return

        await super().process_frame(frame, direction)


SAFE_USER_AFFIRMATIONS = {
    "yes", "yeah", "yep", "sure", "right", "correct", "confirm", "confirmed",
    "fine", "ok", "okay", "no", "nope", "cancel", "tomorrow", "today",
    "9", "10", "11", "12", "1", "2", "3", "4", "5",
    "nine", "ten", "eleven", "twelve", "one", "two", "three", "four", "five",
    "am", "pm", "morning", "afternoon",
}


class UserTranscriptObserver(FrameProcessor):
    """Observes user speech from STT and sends it to the UI, while filtering acoustic speaker bleed."""

    def __init__(self, websocket, event_callback=None, assistant_observer=None):
        super().__init__()
        self._websocket = websocket
        self._event_callback = event_callback
        self._assistant_observer = assistant_observer
        self._init_time = asyncio.get_event_loop().time()
        self._is_bot_speaking = False
        self._bot_stopped_time = 0.0

    async def _send_bot_speaking_state(self, speaking: bool):
        try:
            await self._websocket.send_text(json.dumps({"type": "bot_speaking", "speaking": speaking}))
        except Exception:
            pass

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, (BotStartedSpeakingFrame, TTSStartedFrame)):
            self._is_bot_speaking = True
            await self._send_bot_speaking_state(True)

        elif isinstance(frame, (BotStoppedSpeakingFrame, TTSStoppedFrame)):
            self._is_bot_speaking = False
            self._bot_stopped_time = asyncio.get_event_loop().time()
            await self._send_bot_speaking_state(False)

        elif isinstance(frame, TranscriptionFrame) and frame.text and frame.text.strip():
            clean_text = frame.text.strip()
            now = asyncio.get_event_loop().time()

            # Server-side Speaker Bleed Shield:
            # 1. If the bot is actively speaking OR finished speaking less than 0.20s ago,
            # this transcription is acoustic speaker bleed from laptop speakers. Discard it!
            is_bot_speaking = self._is_bot_speaking or (
                self._assistant_observer and getattr(self._assistant_observer, "is_bot_speaking", False)
            )
            time_since_bot_stopped = now - max(
                self._bot_stopped_time,
                getattr(self._assistant_observer, "bot_stopped_time", 0.0)
            )

            if is_bot_speaking or time_since_bot_stopped < 0.20:
                logger.info(
                    f"🔇 Discarded acoustic speaker bleed during bot speech ({time_since_bot_stopped:.2f}s): '{clean_text}'"
                )
                return

            # 2. Discard isolated echoes of assistant speech words (e.g. 'clinic', 'welcome', 'today')
            # within 1.5s of bot finishing speech — NEVER discard user affirmations or time/date choices!
            lower_clean = clean_text.lower().replace(".", "").replace("!", "").replace("?", "").replace(",", "").strip()
            if (
                time_since_bot_stopped < 1.5
                and lower_clean not in SAFE_USER_AFFIRMATIONS
                and lower_clean in (
                    "today", "today?", "help", "help you", "done", "doctor", "date",
                    "slot", "appointment", "clinic", "welcome", "hello"
                )
            ):
                logger.info(
                    f"🔇 Discarded isolated speaker bleed echo word ({time_since_bot_stopped:.2f}s): '{clean_text}'"
                )
                return

            # 3. Echo prevention during initial greeting window (first 8.0s of call):
            elapsed = now - self._init_time
            if elapsed < 8.0:
                echo_words = [
                    "mediconnect", "medi connect", "clinic", "welcome", "help", "hello",
                ]
                if any(w in lower_clean for w in echo_words) and lower_clean not in SAFE_USER_AFFIRMATIONS:
                    logger.info(f"🔇 Discarded acoustic echo of greeting from mic ({elapsed:.1f}s): '{clean_text}'")
                    return

            # Echo prevention: Drop or strip trailing words of assistant's last utterance that leaked into caller mic
            # Example: Bot said "... can you confirm?" -> Caller said "yes confirm" -> Mic STT heard "confirm?. yes confirm"
            if self._assistant_observer and getattr(self._assistant_observer, "last_spoken_text", None):
                last_bot = self._assistant_observer.last_spoken_text
                bot_words = [re.sub(r'[^a-zA-Z0-9]', '', w).lower() for w in last_bot.split() if re.sub(r'[^a-zA-Z0-9]', '', w)]
                if bot_words:
                    last_word = bot_words[-1]
                    last_two = " ".join(bot_words[-2:]) if len(bot_words) >= 2 else ""
                    last_three = " ".join(bot_words[-3:]) if len(bot_words) >= 3 else ""

                    # Discard immediately if caller speech is ONLY the last word(s) of the assistant (e.g. 'today', 'sharma')
                    # But NEVER discard if the user's utterance is an affirmative or selection response (e.g. 'confirm', 'correct', 'yes', 'tomorrow')
                    clean_lower_bare = re.sub(r'[^a-zA-Z0-9]', '', clean_text).lower()
                    if clean_lower_bare not in SAFE_USER_AFFIRMATIONS:
                        if clean_lower_bare in (last_word, last_two.replace(" ", ""), last_three.replace(" ", "")):
                            logger.info(f"🔇 Discarded standalone echo of assistant's last word: '{clean_text}' (matches '{last_word}')")
                            return

                    # Strip echoed prefix if caller has actual speech following it
                    for pat in [
                        rf'^{re.escape(last_three)}[\?\.\!\,\:\;\s]+',
                        rf'^{re.escape(last_two)}[\?\.\!\,\:\;\s]+',
                        rf'^{re.escape(last_word)}[\?\.\!\,\:\;\s]+',
                    ]:
                        m = re.match(pat, clean_text, flags=re.IGNORECASE)
                        if m:
                            remainder = clean_text[m.end():].strip()
                            if remainder:
                                logger.info(f"🔇 Stripped acoustic echo prefix '{clean_text[:m.end()]}' from caller transcript: '{clean_text}' -> '{remainder}'")
                                clean_text = remainder[0].upper() + remainder[1:] if len(remainder) > 1 else remainder.upper()
                                break
                            elif clean_lower_bare not in SAFE_USER_AFFIRMATIONS:
                                logger.info(f"🔇 Discarded trailing echo with no remainder: '{clean_text}'")
                                return

            # ENT phonetic misrecognitions by STT ("p and t", "p & t", "p and d", "b and t", "e and t", "pmt", "pnt")
            clean_text = re.sub(
                r'\b(?:p\s*and\s*t|p\s*&\s*t|p\s*and\s*d|b\s*and\s*t|e\s*and\s*t|p\s*n\s*t|p\s*n\s*d|pmt|pnt)\b',
                'ENT',
                clean_text,
                flags=re.IGNORECASE,
            )
            clean_text = re.sub(
                r'\b(?:e\s*n\s*t|e-n-t|e\.n\.t\.)\b',
                'ENT',
                clean_text,
                flags=re.IGNORECASE,
            )
            clean_text = re.sub(
                r'\b(?:ear\s*nose\s*throat|ear\s*,\s*nose\s*,\s*throat)\b',
                'ENT',
                clean_text,
                flags=re.IGNORECASE,
            )

            # Map common phonetic misrecognitions of time & numbers
            clean_text = re.sub(r'\b(?:yeah\s*me|ya\s*me|yeah\s*m)\b', '9 AM', clean_text, flags=re.IGNORECASE)
            clean_text = re.sub(r'\b(?:nine\s*in\s*the\s*morning)\b', '9 AM', clean_text, flags=re.IGNORECASE)
            clean_text = re.sub(r'\b(?:ten\s*in\s*the\s*morning)\b', '10 AM', clean_text, flags=re.IGNORECASE)

            frame.text = clean_text
            logger.info(f"🎤 Caller said: {clean_text}")
            msg = json.dumps({"type": "transcript", "role": "user", "text": clean_text})
            try:
                await self._websocket.send_text(msg)
            except Exception:
                pass

        await self.push_frame(frame, direction)


class AssistantTranscriptObserver(FrameProcessor):
    """Observes assistant text output from LLM/TTS, monitors errors for failover, and sends text to UI."""

    def __init__(self, websocket, event_callback=None, current_provider=None):
        super().__init__()
        self._websocket = websocket
        self._event_callback = event_callback
        self._current_provider = current_provider
        self._response_parts = []
        self._hangup_scheduled = False
        self.last_spoken_text = ""
        self.last_spoken_time = 0.0
        self.is_bot_speaking = False
        self.bot_stopped_time = 0.0

    async def _schedule_auto_hangup(self, reason: str = ""):
        if self._hangup_scheduled:
            return
        self._hangup_scheduled = True
        logger.info(f"📞 Farewell detected ({reason}) — scheduling auto-hangup in 7.5s to let TTS finish speaking")
        async def auto_hangup():
            await asyncio.sleep(7.5)
            logger.info("📞 Executing auto-hangup: sending call_ended to client")
            try:
                await self._websocket.send_text(json.dumps({"type": "call_ended"}))
            except Exception:
                pass
        asyncio.create_task(auto_hangup())

    async def _emit_response(self, text: str):
        if not text or not text.strip():
            return
        clean_text = text.strip()
        if clean_text == getattr(self, "_last_emitted_text", None):
            return
        self._last_emitted_text = clean_text
        self.last_spoken_text = clean_text
        self.last_spoken_time = asyncio.get_event_loop().time()
        logger.info(f"🤖 Agent speaking: {clean_text}")
        msg = json.dumps({"type": "transcript", "role": "assistant", "text": clean_text})
        try:
            await self._websocket.send_text(msg)
        except Exception:
            pass

        # Check for farewell in spoken text
        clean_lower = clean_text.lower()
        
        # Guard: NEVER auto-hangup if the bot is asking a question or requesting info
        is_inquiry = "?" in clean_text or any(w in clean_lower for w in [
            "number", "phone", "name", "slot", "date", "time", "doctor", "which", "what"
        ])
        
        if not is_inquiry:
            # ONLY true goodbyes/departures, NEVER polite greetings or thank-you words
            farewell_phrases = [
                "goodbye", "have a wonderful day", "have a great day", "bye now", "take care", "bye-bye"
            ]
            if any(phrase in clean_lower for phrase in farewell_phrases):
                await self._schedule_auto_hangup(clean_text)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, (BotStartedSpeakingFrame, TTSStartedFrame)):
            self.is_bot_speaking = True

        elif isinstance(frame, (BotStoppedSpeakingFrame, TTSStoppedFrame)):
            self.is_bot_speaking = False
            self.bot_stopped_time = asyncio.get_event_loop().time()

        # Monitor error frames for LLM quota, 402 credits, or timeout to trigger failover
        elif isinstance(frame, ErrorFrame):
            err_msg = str(frame.error).lower()
            if any(term in err_msg for term in ["timeout", "429", "402", "credit", "payment", "resource_exhausted", "quota", "rate limit"]):
                if self._current_provider:
                    mark_provider_failed(self._current_provider, err_msg)

        elif isinstance(frame, TTSSpeakFrame) and frame.text and frame.text.strip():
            frame.text = sanitize_speech_text(frame.text)
            await self._emit_response(frame.text)

        elif isinstance(frame, LLMTextFrame) and frame.text:
            # Normalize times and abbreviations on streaming tokens while strictly preserving boundary whitespace
            tok = frame.text
            tok = re.sub(r'0*(\d{1,2}):00\s*(AM|am)\b', r'\1 AM', tok)
            tok = re.sub(r'0*(\d{1,2}):00\s*(PM|pm)\b', r'\1 PM', tok)
            tok = re.sub(r'0*(\d{1,2}):00\b', r'\1 AM', tok)
            tok = re.sub(r'(\d{1,2}):(\d{2})', r'\1 \2', tok)
            tok = re.sub(r'\bDr\.\s*', 'Doctor ', tok)
            tok = re.sub(r'\bENT\b', 'E-N-T', tok)
            tok = re.sub(r'\bent\b', 'E-N-T', tok)
            frame.text = tok
            self._response_parts.append(tok)

        elif isinstance(frame, LLMFullResponseEndFrame):
            if self._response_parts:
                full_text = "".join(self._response_parts).strip()
                self._response_parts = []
                if full_text:
                    await self._emit_response(sanitize_speech_text(full_text))

        await self.push_frame(frame, direction)


class RawAudioSerializer(FrameSerializer):
    """Serializes raw output audio frames into binary bytes for the WebSocket client."""

    def __init__(self):
        super().__init__(FrameSerializer.InputParams(
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
        ))

    async def serialize(self, frame: Frame) -> str | bytes | None:
        if isinstance(frame, OutputAudioRawFrame):
            return frame.audio
        return None

    async def deserialize(self, data: str | bytes) -> Frame | None:
        if isinstance(data, bytes) and len(data) > 0:
            return InputAudioRawFrame(audio=data, sample_rate=16000, num_channels=1)
        return None


async def create_pipeline(websocket, event_callback=None, language: str = "en"):
    """
    Create and return a Pipecat pipeline + task for one voice call.
    Automatically pairs OpenRouter, Groq, and Gemini in a 3-way failover chain.
    Strictly configured for English voice interaction.
    """

    # ── 1. TRANSPORT ──
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=RawAudioSerializer(),
        ),
    )

    # ── 2. VAD ──
    # stop_secs=0.25 gives snappy human-like turn taking without awkward pauses
    vad_analyzer = SileroVADAnalyzer(
        params=VADParams(
            confidence=0.40,
            min_volume=0.06,
            start_secs=0.10,
            stop_secs=0.35,  # >= 0.35s eliminates the ElevenLabs 0.3s minimum audio commit threshold error
        )
    )
    vad = VADProcessor(vad_analyzer=vad_analyzer)

    # ── 3. STT (Strict English Speech Recognition & Clinical Terms) ──
    stt_lang = Language.EN

    stt_keyterms = [
        "MediConnect", "Dr. Priya Sharma", "Dr. Arjun Mehta", "Dr. Sneha Reddy",
        "Dr. Vikram Singh", "Dr. Ananya Iyer", "Dr. Rahul Kapoor",
        "appointment", "Cardiology", "Dermatology", "Orthopedics", "Pediatrics",
        "ENT", "E-N-T", "E.N.T.", "E N T", "Ear, Nose, Throat", "Ear Nose Throat", "ENT doctor", "ENT specialist",
        "General Medicine", "slot", "reschedule", "cancel", "tomorrow", "today", "morning", "afternoon",
        "9 AM", "9:30 AM", "10 AM", "10:30 AM", "11 AM", "11:30 AM", "12 PM", "2 PM", "2:30 PM", "3 PM", "3:30 PM", "4 PM", "4:30 PM", "5 PM",
        "nine AM", "nine thirty", "ten AM", "ten thirty", "eleven AM", "two PM", "three PM", "four PM",
        "nine", "ten", "eleven", "twelve", "one", "two", "three", "four", "five", "o'clock", "AM", "PM",
        "fever", "cough", "cold", "headache", "ear pain", "ear ache", "throat pain", "chest pain", "pain", "infection", "consultation",
        "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
        "yes", "yeah", "correct", "confirm", "right", "sure", "that is correct", "yep", "fine", "okay"
    ]

    stt = SafeElevenLabsRealtimeSTTService(
        api_key=ELEVENLABS_API_KEY,
        settings=ElevenLabsRealtimeSTTService.Settings(
            language=stt_lang,
            keyterms=stt_keyterms,
            filter_background_audio=True,
            no_verbatim=True,
            min_speech_duration_ms=200,
            min_silence_duration_ms=300,
        ),
    )

    # ── 4. 3-WAY LLM FAILOVER SELECTION ──
    chain = get_active_provider_chain()
    if not chain:
        raise RuntimeError("No LLM API keys configured! Please add OPENROUTE_API_KEY, GROQ_API_KEY, or GEMINI_API_KEY to .env")

    llm = None
    selected_provider = None
    system_prompt = SYSTEM_PROMPT

    for provider, api_key, model, base_url in chain:
        try:
            llm = build_llm_service(provider, api_key, model, base_url, system_prompt=system_prompt)
            selected_provider = provider
            logger.info(f"🧠 Selected LLM Provider: {provider.upper()} ({model}) [Failover chain: {' → '.join(p[0].upper() for p in chain)}]")
            break
        except Exception as e:
            logger.warning(f"⚠️ Could not initialize {provider.upper()}: {e}")
            mark_provider_failed(provider, str(e))
            continue

    if llm is None:
        raise RuntimeError("All configured LLM providers failed to initialize!")

    # ── 5. TTS (Strict English Speech Synthesis with Automatic Sanitization) ──
    async def sanitize_tts_transform(text: str, text_type: str) -> str:
        return sanitize_speech_text(text)

    tts = ElevenLabsTTSService(
        api_key=ELEVENLABS_API_KEY,
        settings=ElevenLabsTTSService.Settings(
            model="eleven_multilingual_v2",
            voice="JBFqnCBsd6RMkjVDRZzb",
            speed=1.05,
        ),
        text_aggregation_mode=TextAggregationMode.SENTENCE,
        text_transforms=[("*", sanitize_tts_transform)],
    )

    # ── 6. CONTEXT (tools registered cleanly) ──
    context = LLMContext(
        tools=[
            check_doctor_availability,
            book_appointment,
            reschedule_appointment,
            cancel_appointment,
            end_call,
        ],
    )

    user_turn_strategies = UserTurnStrategies(
        start=[
            VADUserTurnStartStrategy(enable_interruptions=False),
            TranscriptionUserTurnStartStrategy(enable_interruptions=False),
        ],
        stop=default_user_turn_stop_strategies(),
    )

    context_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=vad_analyzer,
            user_turn_strategies=user_turn_strategies,
            user_turn_stop_timeout=1.0,
        ),
    )

    # Observers for forwarding live speech & AI text to frontend
    assistant_transcript_observer = AssistantTranscriptObserver(
        websocket, event_callback, current_provider=selected_provider
    )
    user_transcript_observer = UserTranscriptObserver(
        websocket, event_callback, assistant_observer=assistant_transcript_observer
    )

    # ── 7. PIPELINE ──
    pipeline = Pipeline([
        transport.input(),              # 1. Receive audio from browser
        vad,                            # 2. VAD: Detect speech & emit commit frames
        stt,                            # 3. ElevenLabs Realtime STT
        user_transcript_observer,       # 4. Push user transcript to UI
        context_aggregator.user(),      # 5. Add user words to conversation history
        llm,                            # 6. Selected LLM (OpenRouter ⇄ Groq ⇄ Gemini)
        assistant_transcript_observer,  # 7. Push assistant text to UI & monitor failover
        tts,                            # 8. ElevenLabs TTS
        transport.output(),             # 9. Send audio back to browser
        context_aggregator.assistant(), # 10. Save assistant response to context
    ])

    # ── 8. TASK ──
    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
            enable_metrics=True,
        ),
    )

    # ── 9. EVENT HANDLERS ──
    @transport.event_handler("on_client_connected")
    async def on_connected(transport, client):
        logger.info(f"📞 Caller connected — active LLM: {selected_provider.upper()} (English-only voice pipeline)")
        greeting_text = "Hello! Welcome to MediConnect Clinic. How can I help you today?"

        # Queue the greeting TTSSpeakFrame through the pipeline.
        # context_aggregator.assistant() automatically records it into LLM context.
        await task.queue_frames([
            TTSSpeakFrame(greeting_text)
        ])

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(transport, client):
        logger.info("📞 Caller disconnected — ending pipeline")
        await task.cancel()

    # ── 10. RUNNER ──
    runner = WorkerRunner()

    return task, runner
