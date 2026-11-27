"""
database.py — SQLite database setup and seed data
==================================================

HOW IT WORKS:
- SQLite is a simple database stored in a single file (clinic.db)
- We create 3 tables: doctors, slots, appointments
- We seed it with fake doctors and time slots for the next 7 days
- Other files import functions from here to query/update the database

WHAT YOU NEED TO KNOW:
- SQL = Structured Query Language (you already know this!)
- sqlite3 is built into Python — no installation needed
- The database is created fresh every time the server starts (for demo purposes)

TABLE STRUCTURE:
- doctors: id, name, specialty
- slots: id, doctor_id, date, start_time, end_time, is_available
- appointments: id, slot_id, doctor_id, patient_phone, patient_name, created_at, status
"""

import sqlite3
import os
import re
from datetime import datetime, timedelta

# ── Database file path ───────────────────────────────────
DB_PATH = os.path.join(os.path.dirname(__file__), "clinic.db")

# Spoken word mappings for English, Hindi/Hinglish, and Tamil/Tanglish (Latin + Native Scripts)
SPOKEN_WORD_TO_DIGIT = {
    # English
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    # Hindi / Hinglish (Latin)
    "shunya": "0", "sunya": "0", "ek": "1", "do": "2", "teen": "3", "chaar": "4", "char": "4",
    "paanch": "5", "panch": "5", "chheh": "6", "chhah": "6", "che": "6", "saat": "7", "sat": "7",
    "aath": "8", "ath": "8", "nau": "9", "no": "9",
    # Hindi Devanagari script & numerals
    "शून्य": "0", "एक": "1", "दो": "2", "तीन": "3", "चार": "4",
    "पांच": "5", "पाँच": "5", "छह": "6", "छः": "6", "सात": "7", "आठ": "8", "नौ": "9",
    "०": "0", "१": "1", "२": "2", "३": "3", "४": "4", "५": "5", "६": "6", "७": "7", "८": "8", "९": "9",
    # Tamil / Tanglish (Latin)
    "saibar": "0", "poojyam": "0", "poojiyam": "0", "onnu": "1", "onru": "1", "oru": "1",
    "rendu": "2", "irandu": "2", "moonu": "3", "moondru": "3", "naalu": "4", "naangu": "4",
    "anju": "5", "aindhu": "5", "aaru": "6", "yezhu": "7", "elu": "7", "ettu": "8",
    "onbodu": "9", "onbadhu": "9", "ombodhu": "9", "pathu": "10",
    # Tamil Script & numerals
    "சைபர்": "0", "பூஜ்ஜியம்": "0", "பூச்சியம்": "0",
    "ஒன்று": "1", "ஒன்னு": "1", "ஒரு": "1",
    "இரண்டு": "2", "ரெண்டு": "2",
    "மூன்று": "3", "மூணு": "3",
    "நான்கு": "4", "நாலு": "4",
    "ஐந்து": "5", "அஞ்சு": "5",
    "ஆறு": "6",
    "ஏழு": "7",
    "எட்டு": "8",
    "ஒன்பது": "9", "ஒம்போது": "9", "ஒம்பது": "9",
    "௦": "0", "௧": "1", "௨": "2", "௩": "3", "௪": "4", "௫": "5", "௬": "6", "௭": "7", "௮": "8", "௯": "9",
}

def normalize_phone_number(phone: str) -> str:
    """Extract clean 10-digit phone number from digits or spoken words in EN/HI/TA."""
    raw = str(phone or "").lower().strip()
    
    # 1. Direct ASCII digits check
    direct_digits = re.sub(r"\D", "", raw)
    if len(direct_digits) >= 10:
        return direct_digits[-10:]

    # 2. Parse spoken words, multipliers ('double' / 'triple' / 'dohra' / 'irattai' / 'டபுள்')
    # Delimit by whitespace and punctuation to preserve Indic Unicode words intact
    tokens = [t.strip() for t in re.split(r"[\s,\-\.\?!;:\(\)\[\]]+", raw) if t.strip()]
    parsed = []
    i = 0
    multipliers_2 = {"double", "dohra", "irattai", "டபுள்", "இரட்டை", "डबल"}
    multipliers_3 = {"triple", "tehra", "muppadai", "டிரிபிள்", "ट्रिपल"}

    while i < len(tokens):
        tok = tokens[i]
        if tok.isdigit():
            parsed.append(tok)
            i += 1
            continue
        if tok in multipliers_2 and i + 1 < len(tokens):
            nxt = tokens[i+1]
            val = nxt if nxt.isdigit() else SPOKEN_WORD_TO_DIGIT.get(nxt, "")
            if val:
                parsed.append(val * 2)
                i += 2
                continue
        if tok in multipliers_3 and i + 1 < len(tokens):
            nxt = tokens[i+1]
            val = nxt if nxt.isdigit() else SPOKEN_WORD_TO_DIGIT.get(nxt, "")
            if val:
                parsed.append(val * 3)
                i += 2
                continue
        if tok in SPOKEN_WORD_TO_DIGIT:
            parsed.append(SPOKEN_WORD_TO_DIGIT[tok])
        i += 1

    digits = "".join(parsed)
    if len(digits) >= 10:
        return digits[-10:]
    return digits or direct_digits


def is_valid_phone(phone: str) -> bool:
    """Return True if phone is a valid 10-digit number and not a dummy/none string."""
    if not phone:
        return False
    clean = normalize_phone_number(phone)
    if not clean or len(clean) != 10 or not clean.isdigit():
        return False
    if clean.lower() in ("none", "null", "undefined", "n/a"):
        return False
    return True


def resolve_date_string(date_str: str) -> str:
    """Resolve 'today', 'tomorrow', 'day after tomorrow', Indic words, or 'YYYY-MM-DD' to clean ISO date."""
    if not date_str:
        return ""
    clean = str(date_str).strip().lower()
    today = datetime.now().date()
    
    # Day after tomorrow (EN, HI, TA)
    if any(k in clean for k in ["day after tomorrow", "parso", "parson", "परसों", "நாளை மறுநாள்", "nalai marunal"]):
        return (today + timedelta(days=2)).strftime("%Y-%m-%d")
        
    # Tomorrow (EN, HI, TA)
    elif any(k in clean for k in ["tomorrow", "kal", "कल", "naalai", "naalaiku", "nalai", "nalaiku", "நாளை", "நாளைக்கு"]):
        return (today + timedelta(days=1)).strftime("%Y-%m-%d")
        
    # Today (EN, HI, TA)
    elif any(k in clean for k in ["today", "aaj", "आज", "innaiku", "indru", "inru", "இன்று", "இன்னைக்கு"]):
        return today.strftime("%Y-%m-%d")
        
    m = re.search(r"\d{4}-\d{2}-\d{2}", clean)
    if m:
        return m.group(0)
    return ""


def format_spoken_time(t_str: str) -> str:
    """Convert '09:00' -> '9 AM', '09:30' -> '9:30 AM', '14:00' -> '2 PM', '14:30' -> '2:30 PM'."""
    try:
        raw = str(t_str or "").strip()
        if "-" in raw:
            raw = raw.split("-")[0].strip()
        parts = raw.split(":")
        hr = int(parts[0])
        mn = parts[1][:2] if len(parts) > 1 else "00"
        period = "AM" if hr < 12 else "PM"
        display_hr = hr % 12
        if display_hr == 0:
            display_hr = 12
        # For :00 on-the-hour slots, omit :00 completely so TTS pronounces "10 AM" naturally
        # without ever saying "colon zero zero" or "colon null null"
        if mn == "00":
            return f"{display_hr} {period}"
        # For half-hour slots, use a space instead of colon so TTS never pronounces "colon"
        return f"{display_hr} {mn} {period}"
    except Exception:
        return str(t_str or "")


def cleanup_invalid_appointments():
    """Find any appointments with invalid/missing phone numbers, free their slots, and remove them."""
    conn = get_connection()
    cursor = conn.cursor()
    invalid_rows = cursor.execute(
        """SELECT id, slot_id, patient_phone FROM appointments 
           WHERE patient_phone IS NULL 
              OR LOWER(patient_phone) IN ('none', 'null', '', 'undefined', 'n/a')
              OR LENGTH(patient_phone) != 10"""
    ).fetchall()
    
    for row in invalid_rows:
        cursor.execute("UPDATE slots SET is_available = 1 WHERE id = ?", (row["slot_id"],))
        cursor.execute("DELETE FROM appointments WHERE id = ?", (row["id"],))
        print(f"🧹 Cleaned up invalid appointment #{row['id']} (phone: '{row['patient_phone']}') and restored slot #{row['slot_id']}")
        
    conn.commit()
    conn.close()

def parse_time_string(time_str: str) -> str:
    """Convert '2 PM', '02:00 PM', '14:30', '10 AM', '10:00', Indic time strings to standard 'HH:MM' (24-hour)."""
    if not time_str:
        return ""
    clean = str(time_str).lower().strip()
    is_pm = "pm" in clean or any(term in clean for term in ["மதியம்", "மாலை", "இரவு", "दोपहर", "शाम", "रात", "afternoon", "evening", "night"])
    is_am = "am" in clean or any(term in clean for term in ["காலை", "காலைல", "காலை", "सुबह", "morning"])

    m = re.search(r"(\d{1,2}):(\d{2})", clean)
    if m:
        hr = int(m.group(1))
        mn = m.group(2)
        # In a clinic open 9am to 5pm, hours 1 to 6 default to PM unless explicitly marked AM
        if (is_pm or (hr in range(1, 7) and not is_am)) and hr < 12:
            hr += 12
        elif is_am and hr == 12:
            hr = 0
        return f"{hr:02d}:{mn}"

    m_hr = re.search(r"\d+", clean)
    if m_hr:
        hr = int(m_hr.group(0))
        if (is_pm or (hr in range(1, 7) and not is_am)) and hr < 12:
            hr += 12
        elif is_am and hr == 12:
            hr = 0
        return f"{hr:02d}:00"

    # Match spoken Indic / English numeral words
    for word, digit_str in SPOKEN_WORD_TO_DIGIT.items():
        if len(word) >= 2 and word in clean and digit_str.isdigit():
            hr = int(digit_str)
            if hr > 0:
                if (is_pm or (hr in range(1, 7) and not is_am)) and hr < 12:
                    hr += 12
                elif is_am and hr == 12:
                    hr = 0
                return f"{hr:02d}:00"

    return ""


def get_connection():
    """
    Create a connection to the SQLite database.
    
    Think of a 'connection' like opening a door to the database.
    You open it, do your work (read/write data), then close it.
    
    row_factory = sqlite3.Row  makes each row behave like a dictionary
    so you can do row["name"] instead of row[1]
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # Return rows as dictionaries
    conn.execute("PRAGMA journal_mode=WAL")  # Better performance for concurrent reads
    conn.execute("PRAGMA synchronous=NORMAL")  # Fast durability for voice transactions
    return conn


def init_database():
    """
    Create all tables and fill them with seed data.
    Called once when the server starts.
    """
    conn = get_connection()
    cursor = conn.cursor()

    # ── Step 1: Create the tables ────────────────────────
    # IF NOT EXISTS = don't crash if the table already exists

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS doctors (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT NOT NULL,
            specialty   TEXT NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS slots (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_id     INTEGER NOT NULL,
            date          TEXT NOT NULL,
            start_time    TEXT NOT NULL,
            end_time      TEXT NOT NULL,
            is_available  INTEGER DEFAULT 1,
            FOREIGN KEY (doctor_id) REFERENCES doctors(id)
        )
    """)
    # Note: is_available uses INTEGER because SQLite has no BOOLEAN type
    # 1 = available, 0 = already booked

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS appointments (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            slot_id         INTEGER NOT NULL,
            doctor_id       INTEGER NOT NULL,
            patient_phone   TEXT NOT NULL,
            patient_name    TEXT DEFAULT '',
            notes           TEXT DEFAULT '',
            created_at      TEXT NOT NULL,
            status          TEXT DEFAULT 'confirmed',
            FOREIGN KEY (slot_id) REFERENCES slots(id),
            FOREIGN KEY (doctor_id) REFERENCES doctors(id)
        )
    """)

    # Ensure notes column exists in existing database
    try:
        cursor.execute("ALTER TABLE appointments ADD COLUMN notes TEXT DEFAULT ''")
    except Exception:
        pass  # Column already exists

    conn.commit()

    # ── Step 2: Seed data (only if tables are empty) ─────
    count = cursor.execute("SELECT COUNT(*) FROM doctors").fetchone()[0]
    if count == 0:
        _seed_doctors(cursor)
        _seed_slots(cursor)
        conn.commit()
        print("✅ Database seeded with doctors and slots")
    else:
        print("ℹ️  Database already has data, skipping seed")

    conn.close()

    # ── Step 3: Remove any corrupt/none phone appointments and free their slots
    cleanup_invalid_appointments()


def _seed_doctors(cursor):
    """
    Insert mock doctors into the database.
    These are fake names — just for demo purposes.
    """
    doctors = [
        ("Dr. Priya Sharma",    "General Medicine"),
        ("Dr. Arjun Mehta",     "Cardiology"),
        ("Dr. Sneha Reddy",     "Dermatology"),
        ("Dr. Vikram Singh",    "Orthopedics"),
        ("Dr. Ananya Iyer",     "Pediatrics"),
        ("Dr. Rahul Kapoor",    "ENT"),
    ]
    cursor.executemany(
        "INSERT INTO doctors (name, specialty) VALUES (?, ?)",
        doctors
    )
    print(f"   → Inserted {len(doctors)} doctors")


def _seed_slots(cursor):
    """
    Generate time slots for each doctor for the next 7 days.
    
    Each doctor gets slots from 9:00 AM to 5:00 PM, every 30 minutes.
    That's 16 slots per doctor per day = 16 × 6 doctors × 7 days = 672 slots total.
    """
    # Get all doctor IDs
    doctor_ids = [row[0] for row in cursor.execute("SELECT id FROM doctors").fetchall()]
    
    today = datetime.now().date()
    slots = []

    for doctor_id in doctor_ids:
        for day_offset in range(7):  # Next 7 days
            date = today + timedelta(days=day_offset)
            date_str = date.strftime("%Y-%m-%d")  # e.g., "2026-11-25"

            # Generate 30-minute slots from 09:00 to 17:00 (5 PM)
            for hour in range(9, 17):       # 9, 10, 11, ..., 16
                for minute in [0, 30]:      # :00 and :30
                    start = f"{hour:02d}:{minute:02d}"          # e.g., "09:00"
                    # Calculate end time (30 mins later)
                    end_hour = hour if minute == 0 else hour + 1
                    end_minute = 30 if minute == 0 else 0
                    end = f"{end_hour:02d}:{end_minute:02d}"    # e.g., "09:30"

                    slots.append((doctor_id, date_str, start, end, 1))  # 1 = available

    cursor.executemany(
        "INSERT INTO slots (doctor_id, date, start_time, end_time, is_available) VALUES (?, ?, ?, ?, ?)",
        slots
    )
    print(f"   → Inserted {len(slots)} time slots")


# ═══════════════════════════════════════════════════════════
# QUERY FUNCTIONS — used by tools.py and the API endpoints
# ═══════════════════════════════════════════════════════════

def get_all_doctors():
    """Return a list of all doctors as dictionaries."""
    conn = get_connection()
    rows = conn.execute("SELECT * FROM doctors").fetchall()
    conn.close()
    # Convert sqlite3.Row objects to plain dictionaries
    return [dict(row) for row in rows]


def get_doctors_by_specialty(specialty: str):
    """
    Find doctors by specialty (case-insensitive partial match).
    Example: get_doctors_by_specialty("cardio") → finds "Cardiology"
    """
    conn = get_connection()
    raw = str(specialty or "").strip()
    if raw.lower() in ("null", "none", "undefined", ""):
        return []

    # Normalize specialty queries with multilingual token-based synonyms
    tokens = set(re.findall(r"[\w\u0900-\u097f\u0b80-\u0bff]+", raw.lower()))
    
    if any(w in tokens for w in ["heart", "cardio", "cardiology", "cardiologist", "இதயம்", "நெஞ்சு", "दिल"]):
        target = "Cardiology"
    elif any(w in tokens for w in ["ent", "ear", "ears", "nose", "throat", "காது", "மூக்கு", "தொண்டை", "ईएनटी"]):
        target = "ENT"
    elif any(w in tokens for w in ["physician", "general", "fever", "cough", "cold", "பொது", "மருத்துவம்", "बुखार", "दवा"]):
        target = "General Medicine"
    elif any(w in tokens for w in ["skin", "derma", "dermatology", "dermatologist", "தோல்", "त्वचा"]):
        target = "Dermatology"
    elif any(w in tokens for w in ["bone", "bones", "ortho", "orthopedic", "orthopedics", "joint", "joints", "எலும்பு", "மூட்டு", "हड्डी"]):
        target = "Orthopedics"
    elif any(w in tokens for w in ["child", "children", "pediatric", "pediatrics", "pediatrician", "baby", "infant", "குழந்தை", "குழந்தைகள்", "बच्चा"]):
        target = "Pediatrics"
    else:
        target = raw

    rows = conn.execute(
        "SELECT * FROM doctors WHERE LOWER(specialty) LIKE LOWER(?)",
        (f"%{target}%",)
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_available_slots(doctor_id: int = None, date: str = None, doctor_name: str = None):
    """
    Get available (not yet booked) slots, optionally filtered by doctor and/or date.
    
    Parameters:
    - doctor_id: filter by specific doctor ID
    - date: filter by specific date (format: "YYYY-MM-DD")
    - doctor_name: filter by doctor name (partial match)
    """
    conn = get_connection()
    
    # Sanitize null string representations
    if str(date or "").strip().lower() in ("null", "none", "undefined", ""):
        date = None
    if str(doctor_name or "").strip().lower() in ("null", "none", "undefined", ""):
        doctor_name = None
    if str(doctor_id or "").strip().lower() in ("0", "null", "none", "undefined", ""):
        doctor_id = None

    # Build the SQL query dynamically based on which filters are provided
    query = """
        SELECT s.*, d.name as doctor_name, d.specialty
        FROM slots s
        JOIN doctors d ON s.doctor_id = d.id
        WHERE s.is_available = 1
    """
    params = []

    if doctor_id:
        query += " AND s.doctor_id = ?"
        params.append(doctor_id)
    
    if doctor_name:
        query += " AND LOWER(d.name) LIKE LOWER(?)"
        params.append(f"%{doctor_name}%")

    if date:
        resolved = resolve_date_string(date)
        target = resolved if resolved else date
        query += " AND s.date = ?"
        params.append(target)
    else:
        query += " AND s.date >= date('now')"

    query += " ORDER BY s.date, s.start_time"

    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def book_slot(slot_id: int, patient_phone: str, patient_name: str = "", notes: str = ""):
    """
    Book a specific slot for a patient.
    
    Steps:
    1. Validate clean 10-digit phone number (reject None/empty/dummy)
    2. Check if the slot exists and is still available
    3. Mark the slot as unavailable (is_available = 0)
    4. Create an appointment record (with notes/symptoms)
    5. Return the appointment details
    """
    clean_phone = normalize_phone_number(patient_phone)
    if not is_valid_phone(clean_phone):
        return {
            "success": False,
            "requires_phone": True,
            "message": "Cannot book appointment without a valid 10-digit phone number. Please ask the caller to provide their 10-digit phone number."
        }

    conn = get_connection()
    cursor = conn.cursor()

    # Step 1: Check slot availability
    slot = cursor.execute(
        "SELECT s.*, d.name as doctor_name, d.specialty FROM slots s JOIN doctors d ON s.doctor_id = d.id WHERE s.id = ?",
        (slot_id,)
    ).fetchone()

    if not slot:
        conn.close()
        return {"success": False, "message": "Slot not found"}

    if not slot["is_available"]:
        conn.close()
        return {"success": False, "message": "This slot is already booked"}

    # Step 2: Mark slot as booked
    cursor.execute("UPDATE slots SET is_available = 0 WHERE id = ?", (slot_id,))

    # Step 3: Create appointment
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        """INSERT INTO appointments (slot_id, doctor_id, patient_phone, patient_name, notes, created_at, status)
           VALUES (?, ?, ?, ?, ?, ?, 'confirmed')""",
        (slot_id, slot["doctor_id"], clean_phone, patient_name, notes, now)
    )

    appointment_id = cursor.lastrowid
    conn.commit()
    conn.close()

    spoken_time = format_spoken_time(slot["start_time"])
    return {
        "success": True,
        "appointment_id": appointment_id,
        "doctor_name": slot["doctor_name"],
        "specialty": slot["specialty"],
        "date": slot["date"],
        "time": spoken_time,
        "patient_phone": clean_phone,
        "notes": notes,
        "message": f"Appointment booked successfully with {slot['doctor_name']} on {slot['date']} at {spoken_time}"
    }


def book_slot_flexible(
    patient_phone: str,
    slot_id: int = 0,
    doctor_name: str = "",
    date: str = "",
    time: str = "",
    patient_name: str = "",
    notes: str = "",
):
    """
    Book a slot by slot_id if known, OR automatically finds an available slot
    matching doctor_name, date, and/or time.
    """
    clean_phone = normalize_phone_number(patient_phone)
    if not is_valid_phone(clean_phone):
        return {
            "success": False,
            "requires_phone": True,
            "message": "Cannot book appointment without a valid 10-digit phone number. Please ask the caller to provide their 10-digit phone number."
        }

    if slot_id and int(slot_id) > 0:
        return book_slot(int(slot_id), clean_phone, patient_name, notes=notes)

    conn = get_connection()
    cursor = conn.cursor()

    query = """
        SELECT s.id, s.date, s.start_time, s.end_time, d.name as doctor_name, d.specialty
        FROM slots s
        JOIN doctors d ON s.doctor_id = d.id
        WHERE s.is_available = 1
    """
    params = []

    if doctor_name:
        clean_doc = doctor_name.replace("Dr.", "").replace("Dr", "").strip()
        query += " AND LOWER(d.name) LIKE LOWER(?)"
        params.append(f"%{clean_doc}%")

    target_date = resolve_date_string(date)
    if target_date:
        query += " AND s.date = ?"
        params.append(target_date)

    if time:
        target_time = parse_time_string(time)
        if target_time:
            query += " AND s.start_time = ?"
            params.append(target_time)

    query += " ORDER BY s.date, s.start_time LIMIT 1"
    matched = cursor.execute(query, params).fetchone()

    # Fallback 1: match doctor + target_date (if requested time was unavailable)
    if not matched and doctor_name and target_date:
        clean_doc = doctor_name.replace("Dr.", "").replace("Dr", "").strip()
        matched = cursor.execute(
            """SELECT s.id, s.date, s.start_time, s.end_time, d.name as doctor_name, d.specialty
               FROM slots s JOIN doctors d ON s.doctor_id = d.id
               WHERE s.is_available = 1 AND LOWER(d.name) LIKE LOWER(?) AND s.date = ?
               ORDER BY s.date, s.start_time LIMIT 1""",
            (f"%{clean_doc}%", target_date)
        ).fetchone()

    # Fallback 2: match target_date alone (if specific doctor had no slots on that date)
    if not matched and target_date:
        matched = cursor.execute(
            """SELECT s.id, s.date, s.start_time, s.end_time, d.name as doctor_name, d.specialty
               FROM slots s JOIN doctors d ON s.doctor_id = d.id
               WHERE s.is_available = 1 AND s.date = ?
               ORDER BY s.date, s.start_time LIMIT 1""",
            (target_date,)
        ).fetchone()

    # Fallback 3: if time/date was too specific, match by doctor alone
    if not matched and doctor_name:
        clean_doc = doctor_name.replace("Dr.", "").replace("Dr", "").strip()
        matched = cursor.execute(
            """SELECT s.id, s.date, s.start_time, s.end_time, d.name as doctor_name, d.specialty
               FROM slots s JOIN doctors d ON s.doctor_id = d.id
               WHERE s.is_available = 1 AND LOWER(d.name) LIKE LOWER(?)
               ORDER BY s.date, s.start_time LIMIT 1""",
            (f"%{clean_doc}%",)
        ).fetchone()

    # Ultimate fallback: pick any available slot in clinic
    if not matched:
        matched = cursor.execute(
            """SELECT s.id, s.date, s.start_time, s.end_time, d.name as doctor_name, d.specialty
               FROM slots s JOIN doctors d ON s.doctor_id = d.id
               WHERE s.is_available = 1
               ORDER BY s.date, s.start_time LIMIT 1"""
        ).fetchone()

    conn.close()

    if not matched:
        return {"success": False, "message": "No available slots found to book."}

    return book_slot(matched["id"], clean_phone, patient_name, notes=notes)


def cancel_appointment_by_phone(patient_phone: str):
    """
    Cancel all appointments for a given phone number.
    
    Steps:
    1. Validate phone number
    2. Find appointments with this phone number
    3. Free up the slot (is_available = 1)
    4. Mark appointment as cancelled
    """
    clean_phone = normalize_phone_number(patient_phone)
    if not is_valid_phone(clean_phone):
        return {
            "success": False,
            "requires_phone": True,
            "message": "A valid 10-digit phone number is required to cancel an appointment. Please provide your 10-digit phone number."
        }

    conn = get_connection()
    cursor = conn.cursor()

    # Find confirmed appointments for this phone (matching exact clean phone or partial)
    appointments = cursor.execute(
        """SELECT a.*, d.name as doctor_name, s.date, s.start_time, s.end_time
           FROM appointments a
           JOIN doctors d ON a.doctor_id = d.id
           JOIN slots s ON a.slot_id = s.id
           WHERE (
               a.patient_phone = ? 
               OR a.patient_phone = ? 
               OR a.patient_phone LIKE ? 
               OR REPLACE(REPLACE(REPLACE(a.patient_phone, ' ', ''), '-', ''), '+', '') LIKE ?
           ) AND a.status = 'confirmed'""",
        (clean_phone, str(patient_phone).strip(), f"%{clean_phone}%", f"%{clean_phone}%")
    ).fetchall()

    if not appointments:
        conn.close()
        return {
            "success": False,
            "message": f"No confirmed appointments found for phone number {clean_phone}"
        }

    cancelled = []
    for appt in appointments:
        # Free the slot
        cursor.execute("UPDATE slots SET is_available = 1 WHERE id = ?", (appt["slot_id"],))
        # Mark appointment as cancelled
        cursor.execute("UPDATE appointments SET status = 'cancelled' WHERE id = ?", (appt["id"],))
        cancelled.append({
            "appointment_id": appt["id"],
            "doctor_name": appt["doctor_name"],
            "date": appt["date"],
            "time": format_spoken_time(appt["start_time"])
        })

    conn.commit()
    conn.close()

    return {
        "success": True,
        "cancelled_count": len(cancelled),
        "cancelled_appointments": cancelled,
        "message": f"Successfully cancelled {len(cancelled)} appointment(s) for {clean_phone}"
    }


def reschedule_appointment_by_phone(
    patient_phone: str,
    new_time: str = "",
    new_date: str = "",
    new_doctor_name: str = "",
    new_slot_id: int = 0,
):
    """
    Reschedule an existing active appointment for a patient to a new time/date.
    
    Steps:
    1. Find patient's confirmed appointment
    2. Find the requested new slot
    3. Free the previous slot (is_available = 1)
    4. Reserve the new slot (is_available = 0)
    5. Update the appointment record
    """
    clean_phone = normalize_phone_number(patient_phone)
    if not is_valid_phone(clean_phone):
        return {
            "success": False,
            "requires_phone": True,
            "message": "A valid 10-digit phone number is required to reschedule your appointment. Please provide your 10-digit phone number."
        }

    conn = get_connection()
    cursor = conn.cursor()

    # Find the existing confirmed appointment
    existing = cursor.execute(
        """SELECT a.*, d.name as doctor_name, s.date, s.start_time, s.end_time, s.id as old_slot_id
           FROM appointments a
           JOIN doctors d ON a.doctor_id = d.id
           JOIN slots s ON a.slot_id = s.id
           WHERE (
               a.patient_phone = ? 
               OR a.patient_phone = ? 
               OR a.patient_phone LIKE ? 
               OR REPLACE(REPLACE(REPLACE(a.patient_phone, ' ', ''), '-', ''), '+', '') LIKE ?
           ) AND a.status = 'confirmed'
           ORDER BY a.created_at DESC LIMIT 1""",
        (clean_phone, str(patient_phone).strip(), f"%{clean_phone}%", f"%{clean_phone}%")
    ).fetchone()

    if not existing:
        conn.close()
        return {
            "success": False,
            "message": f"No confirmed appointment found for phone {clean_phone} to reschedule."
        }

    # Determine doctor to look for (default to same doctor if not specified)
    target_doc = new_doctor_name or existing["doctor_name"]
    clean_doc = target_doc.replace("Dr.", "").replace("Dr", "").strip()

    # Search for new available slot
    new_slot = None
    if new_slot_id and int(new_slot_id) > 0:
        new_slot = cursor.execute(
            "SELECT s.*, d.name as doctor_name, d.id as doctor_id FROM slots s JOIN doctors d ON s.doctor_id = d.id WHERE s.id = ? AND s.is_available = 1",
            (int(new_slot_id),)
        ).fetchone()

    if not new_slot:
        query = """
            SELECT s.*, d.name as doctor_name, d.id as doctor_id
            FROM slots s
            JOIN doctors d ON s.doctor_id = d.id
            WHERE s.is_available = 1
        """
        params = []
        if clean_doc:
            query += " AND LOWER(d.name) LIKE LOWER(?)"
            params.append(f"%{clean_doc}%")

        target_date = resolve_date_string(new_date)
        if target_date:
            query += " AND s.date = ?"
            params.append(target_date)

        if new_time:
            target_time = parse_time_string(new_time)
            if target_time:
                query += " AND s.start_time = ?"
                params.append(target_time)

        query += " ORDER BY s.date, s.start_time LIMIT 1"
        new_slot = cursor.execute(query, params).fetchone()

    # Fallback 1: match doctor + target_date (if requested time was unavailable)
    if not new_slot and clean_doc and target_date:
        new_slot = cursor.execute(
            """SELECT s.*, d.name as doctor_name, d.id as doctor_id
               FROM slots s JOIN doctors d ON s.doctor_id = d.id
               WHERE s.is_available = 1 AND LOWER(d.name) LIKE LOWER(?) AND s.date = ? AND s.id != ?
               ORDER BY s.date, s.start_time LIMIT 1""",
            (f"%{clean_doc}%", target_date, existing["old_slot_id"])
        ).fetchone()

    # Fallback 2: fallback to any slot for that doctor
    if not new_slot and clean_doc:
        new_slot = cursor.execute(
            """SELECT s.*, d.name as doctor_name, d.id as doctor_id
               FROM slots s JOIN doctors d ON s.doctor_id = d.id
               WHERE s.is_available = 1 AND LOWER(d.name) LIKE LOWER(?) AND s.id != ?
               ORDER BY s.date, s.start_time LIMIT 1""",
            (f"%{clean_doc}%", existing["old_slot_id"])
        ).fetchone()

    if not new_slot:
        conn.close()
        return {
            "success": False,
            "message": f"Sorry, no available slots found to reschedule with {target_doc}."
        }

    # Step 3: Free the old slot
    cursor.execute("UPDATE slots SET is_available = 1 WHERE id = ?", (existing["old_slot_id"],))

    # Step 4: Reserve the new slot
    cursor.execute("UPDATE slots SET is_available = 0 WHERE id = ?", (new_slot["id"],))

    # Step 5: Update the appointment record
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        """UPDATE appointments 
           SET slot_id = ?, doctor_id = ?, created_at = ?
           WHERE id = ?""",
        (new_slot["id"], new_slot["doctor_id"], now, existing["id"])
    )

    conn.commit()
    conn.close()

    spoken_time = format_spoken_time(new_slot["start_time"])
    return {
        "success": True,
        "appointment_id": existing["id"],
        "doctor_name": new_slot["doctor_name"],
        "date": new_slot["date"],
        "time": spoken_time,
        "old_date": existing["date"],
        "old_time": format_spoken_time(existing["start_time"]),
        "patient_phone": clean_phone,
        "message": f"Appointment successfully rescheduled with {new_slot['doctor_name']} to {new_slot['date']} at {spoken_time}"
    }


def get_all_appointments():
    """Return all appointments (for the dashboard display)."""
    conn = get_connection()
    rows = conn.execute(
        """SELECT a.*, d.name as doctor_name, d.specialty, s.date, s.start_time, s.end_time
           FROM appointments a
           JOIN doctors d ON a.doctor_id = d.id
           JOIN slots s ON a.slot_id = s.id
           ORDER BY a.created_at DESC"""
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]
