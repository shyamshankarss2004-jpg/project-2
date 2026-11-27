"""
tools.py — The 3 LLM Tool Functions (check, book, cancel, end_call)
====================================================================

HOW IT WORKS:
- These are the functions that the AI agent calls during a conversation
- Pipecat calls handler(params) with a single FunctionCallParams object
- The LLM's arguments are stored in params.arguments
- To ensure compatibility, every function extracts arguments from both
  params.arguments and explicit kwargs, with safe default fallbacks.
"""

from typing import Optional
from pipecat.services.llm_service import FunctionCallParams
from backend.database import (
    get_all_doctors,
    get_doctors_by_specialty,
    get_available_slots,
    book_slot,
    book_slot_flexible,
    cancel_appointment_by_phone,
    reschedule_appointment_by_phone,
    is_valid_phone,
    normalize_phone_number,
    format_spoken_time,
)
from loguru import logger


def clean_tool_arg(val) -> str:
    """Strip out string representations of null/none passed by LLMs."""
    s = str(val or "").strip()
    if s.lower() in ("null", "none", "undefined", "n/a", "nil", "false"):
        return ""
    return s


async def check_doctor_availability(
    params: Optional[FunctionCallParams] = None,
    doctor_name: str = "",
    specialty: str = "",
    date: str = "",
    *args,
    **kwargs,
):
    """Check available appointment slots for a doctor.

    Use this when the caller wants to know which time slots are open.
    You can filter by doctor name, specialty, and/or date.

    Args:
        doctor_name: The doctor's name or partial name (e.g., "Sharma" or "Priya").
        specialty: The medical specialty (e.g., "cardiology", "dermatology").
        date: The date to check in YYYY-MM-DD format (e.g., "2026-11-25").
    """
    args_dict = getattr(params, "arguments", {}) or {}
    doctor_name = clean_tool_arg(doctor_name or args_dict.get("doctor_name", "") or kwargs.get("doctor_name", ""))
    specialty = clean_tool_arg(specialty or args_dict.get("specialty", "") or kwargs.get("specialty", ""))
    date = clean_tool_arg(date or args_dict.get("date", "") or kwargs.get("date", ""))

    # Normalize ENT queries (e.g. E-N-T, e-n-t, E.N.T., ear nose throat, P and T, P&T)
    norm_spec = specialty.lower().replace("-", "").replace(".", "").replace(" ", "").replace("&", "and")
    if norm_spec in ("ent", "earnosethroat", "ear", "nose", "throat", "pandt", "pt", "pandd", "bandt", "eandt", "pnt", "pmt"):
        specialty = "ENT"

    logger.info(f"🔍 Checking availability: doctor={doctor_name}, specialty={specialty}, date={date}")

    # If the caller asked for a specialty, first find matching doctors
    if specialty and not doctor_name:
        doctors = get_doctors_by_specialty(specialty)
        if not doctors:
            result = {
                "available": False,
                "message": f"No doctors found for specialty: {specialty}. "
                           f"Available specialties: General Medicine, Cardiology, Dermatology, Orthopedics, Pediatrics, E-N-T."
            }
            if params and hasattr(params, "result_callback") and params.result_callback:
                await params.result_callback(result)
            return result

    # Get available slots with the provided filters
    slots = get_available_slots(doctor_name=doctor_name if doctor_name else None, date=date if date else None)

    # If specialty filter was given, filter slots by those doctors
    if specialty:
        doctors = get_doctors_by_specialty(specialty)
        doctor_ids = {d["id"] for d in doctors}
        slots = [s for s in slots if s["doctor_id"] in doctor_ids]

    if not slots:
        all_doctors = get_all_doctors()
        doctor_list = ", ".join([f"{d['name']} ({'E-N-T' if d['specialty'] == 'ENT' else d['specialty']})" for d in all_doctors])
        result = {
            "available": False,
            "message": f"No available slots found for the given criteria. "
                       f"Our doctors are: {doctor_list}. "
                       f"Try a different doctor or date."
        }
    else:
        # Group slots by doctor for cleaner presentation (limit to 5 slots per doctor)
        grouped = {}
        for slot in slots:
            doc = slot["doctor_name"]
            spec_display = "E-N-T (Ear, Nose, Throat)" if slot["specialty"] == "ENT" else slot["specialty"]
            if doc not in grouped:
                grouped[doc] = {
                    "doctor_name": doc,
                    "specialty": spec_display,
                    "slots": []
                }
            if len(grouped[doc]["slots"]) < 5:
                natural_time = format_spoken_time(slot["start_time"])
                grouped[doc]["slots"].append({
                    "slot_id": slot["id"],
                    "date": slot["date"],
                    "time": natural_time
                })

        result = {
            "available": True,
            "total_slots": len(slots),
            "showing": "up to 5 slots per doctor",
            "doctors": list(grouped.values()),
            "message": f"Found {len(slots)} available slot(s). Here are some options."
        }

    logger.info(f"   → Result: {result['message']}")
    if params and hasattr(params, "result_callback") and params.result_callback:
        await params.result_callback(result)
    return result


async def book_appointment(
    params: Optional[FunctionCallParams] = None,
    patient_phone: str = "",
    doctor_name: str = "",
    date: str = "",
    time: str = "",
    slot_id: int = 0,
    patient_name: str = "",
    notes: str = "",
    *args,
    **kwargs,
):
    """Book a doctor appointment for the caller.

    You MUST call this tool whenever the caller confirms they want to book an appointment!
    Calling this function is the ONLY thing that saves the booking to the database.

    Args:
        patient_phone: The caller's 10-digit phone number (spoken by caller).
        doctor_name: The doctor's name (e.g. "Dr. Priya Sharma" or "Priya Sharma").
        date: The appointment date (e.g. "tomorrow" or "2026-11-25").
        time: The chosen slot time (e.g. "10:00 AM" or "10:00").
        slot_id: Optional slot ID if known from checking availability.
        patient_name: Optional caller name.
        notes: Reason for visit or symptoms described by caller (e.g. "Persistent cough", "Fever").
    """
    args_dict = getattr(params, "arguments", {}) or {}
    patient_phone = clean_tool_arg(patient_phone or args_dict.get("patient_phone", "") or kwargs.get("patient_phone", ""))
    doctor_name = clean_tool_arg(doctor_name or args_dict.get("doctor_name", "") or kwargs.get("doctor_name", ""))
    date = clean_tool_arg(date or args_dict.get("date", "") or kwargs.get("date", ""))
    time = clean_tool_arg(time or args_dict.get("time", "") or kwargs.get("time", ""))
    raw_slot = slot_id or args_dict.get("slot_id", 0) or kwargs.get("slot_id", 0)
    try:
        slot_id = int(raw_slot)
    except (ValueError, TypeError):
        slot_id = 0
    patient_name = clean_tool_arg(patient_name or args_dict.get("patient_name", "") or kwargs.get("patient_name", ""))
    notes = clean_tool_arg(notes or args_dict.get("notes", "") or kwargs.get("notes", "") or args_dict.get("reason", "") or kwargs.get("reason", ""))

    clean_phone = normalize_phone_number(patient_phone)
    if not is_valid_phone(clean_phone):
        logger.warning(f"⚠️ Booking attempted without valid 10-digit phone number: raw='{patient_phone}', parsed='{clean_phone}'")
        result = {
            "success": False,
            "requires_phone": True,
            "message": "Cannot book appointment without a valid 10-digit phone number. Please ask the caller to provide their 10-digit phone number and read it back to confirm before booking."
        }
        if params and hasattr(params, "result_callback") and params.result_callback:
            await params.result_callback(result)
        return result

    logger.info(f"📅 Booking appointment: doctor={doctor_name}, time={time}, phone={clean_phone}, notes={notes}")

    result = book_slot_flexible(
        slot_id=slot_id,
        doctor_name=doctor_name,
        date=date,
        time=time,
        patient_phone=clean_phone,
        patient_name=patient_name,
        notes=notes,
    )

    logger.info(f"   → Result: {result['message']}")

    # Broadcast to dashboard so the UI updates in real time
    if result.get("success"):
        try:
            import asyncio
            from backend.main import notify_dashboards
            asyncio.create_task(notify_dashboards("appointment_booked", result))
        except Exception:
            pass

    if params and hasattr(params, "result_callback") and params.result_callback:
        await params.result_callback(result)
    return result


async def reschedule_appointment(
    params: Optional[FunctionCallParams] = None,
    patient_phone: str = "",
    new_time: str = "",
    new_date: str = "",
    new_doctor_name: str = "",
    new_slot_id: int = 0,
    *args,
    **kwargs,
):
    """Reschedule an existing confirmed appointment to a new date or time.

    Use this when the caller wants to change, move, or reschedule their existing appointment.

    Args:
        patient_phone: The caller's 10-digit phone number.
        new_time: The new preferred time (e.g. "02:00 PM" or "14:00").
        new_date: The new preferred date (e.g. "tomorrow" or "2026-11-26").
        new_doctor_name: Optional new doctor name if switching doctors.
        new_slot_id: Optional slot ID if chosen from availability.
    """
    args_dict = getattr(params, "arguments", {}) or {}
    patient_phone = clean_tool_arg(patient_phone or args_dict.get("patient_phone", "") or kwargs.get("patient_phone", ""))
    new_time = clean_tool_arg(new_time or args_dict.get("new_time", "") or kwargs.get("new_time", ""))
    new_date = clean_tool_arg(new_date or args_dict.get("new_date", "") or kwargs.get("new_date", ""))
    new_doctor_name = clean_tool_arg(new_doctor_name or args_dict.get("new_doctor_name", "") or kwargs.get("new_doctor_name", ""))
    raw_slot = new_slot_id or args_dict.get("new_slot_id", 0) or kwargs.get("new_slot_id", 0)
    try:
        new_slot_id = int(raw_slot)
    except (ValueError, TypeError):
        new_slot_id = 0

    clean_phone = normalize_phone_number(patient_phone)
    if not is_valid_phone(clean_phone):
        logger.warning(f"⚠️ Reschedule attempted without valid phone number: raw='{patient_phone}', parsed='{clean_phone}'")
        result = {
            "success": False,
            "requires_phone": True,
            "message": "A valid 10-digit phone number is required to look up your appointment to reschedule. Please ask the caller for their phone number."
        }
        if params and hasattr(params, "result_callback") and params.result_callback:
            await params.result_callback(result)
        return result

    logger.info(f"🔄 Rescheduling appointment: phone={clean_phone}, new_time={new_time}, new_date={new_date}, new_doc={new_doctor_name}")

    result = reschedule_appointment_by_phone(
        patient_phone=clean_phone,
        new_time=new_time,
        new_date=new_date,
        new_doctor_name=new_doctor_name,
        new_slot_id=new_slot_id,
    )

    logger.info(f"   → Result: {result['message']}")

    # Broadcast to dashboard so the UI updates in real time
    if result.get("success"):
        try:
            import asyncio
            from backend.main import notify_dashboards
            asyncio.create_task(notify_dashboards("appointment_rescheduled", result))
        except Exception:
            pass

    if params and hasattr(params, "result_callback") and params.result_callback:
        await params.result_callback(result)
    return result


async def cancel_appointment(
    params: Optional[FunctionCallParams] = None,
    patient_phone: str = "",
    *args,
    **kwargs,
):
    """Cancel an existing appointment using the caller's phone number.

    IMPORTANT: Before calling this, you MUST:
    1. Have the caller's phone number
    2. Have read the phone number back to the caller and gotten confirmation

    Args:
        patient_phone: The phone number associated with the appointment to cancel.
    """
    args_dict = getattr(params, "arguments", {}) or {}
    patient_phone = clean_tool_arg(patient_phone or args_dict.get("patient_phone", "") or kwargs.get("patient_phone", ""))

    clean_phone = normalize_phone_number(patient_phone)
    if not is_valid_phone(clean_phone):
        logger.warning(f"⚠️ Cancellation attempted without valid phone number: raw='{patient_phone}', parsed='{clean_phone}'")
        result = {
            "success": False,
            "requires_phone": True,
            "message": "A valid 10-digit phone number is required to look up the appointment to cancel. Please ask the caller for their phone number."
        }
        if params and hasattr(params, "result_callback") and params.result_callback:
            await params.result_callback(result)
        return result

    logger.info(f"❌ Cancelling appointment: phone={clean_phone}")

    result = cancel_appointment_by_phone(patient_phone=clean_phone)

    logger.info(f"   → Result: {result['message']}")

    # Broadcast to dashboard so the UI updates in real time
    if result.get("success"):
        try:
            import asyncio
            from backend.main import notify_dashboards
            asyncio.create_task(notify_dashboards("appointment_cancelled", result))
        except Exception:
            pass

    if params and hasattr(params, "result_callback") and params.result_callback:
        await params.result_callback(result)
    return result


async def end_call(
    params: Optional[FunctionCallParams] = None,
    *args,
    **kwargs,
):
    """End and hang up the phone call.

    Call this tool when the conversation is finished, after the caller says goodbye,
    bye, or says they don't need anything else and you have given your parting farewell.
    """
    logger.info("📞 Ending call requested by AI agent tool call")
    result = {"success": True, "message": "Call successfully ended. Goodbye!"}
    try:
        import asyncio
        from backend.main import notify_dashboards
        async def delayed_notify():
            # Allow LLM farewell response tokens to reach TTS and complete streaming to client
            await asyncio.sleep(6.5)
            await notify_dashboards("call_ended", {})
        asyncio.create_task(delayed_notify())
    except Exception:
        pass
    if params and hasattr(params, "result_callback") and params.result_callback:
        await params.result_callback(result)
    return result
