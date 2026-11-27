/*
  app.js — Main Application Logic
  =================================
  
  HOW IT WORKS:
  This is the "brain" of the frontend. It:
  1. Loads data from the server (doctors, slots, appointments)
  2. Manages the call state (idle → ringing → connected → ended)
  3. Handles WebSocket connection for voice calls
  4. Updates the UI when things change
  
  CALL STATES:
  "idle" → "ringing" → "connected" → "ended" → "idle"
*/

// ═══════════════════════════════════════════════════════════
// GLOBAL STATE — variables that track what's happening
// ═══════════════════════════════════════════════════════════

let callState = "idle";
let callSocket = null;
let eventsSocket = null;
let callTimerInterval = null;
let callSeconds = 0;
let doctors = [];
let appointments = [];


// ═══════════════════════════════════════════════════════════
// INITIALIZATION — runs when the page loads
// ═══════════════════════════════════════════════════════════

document.addEventListener("DOMContentLoaded", () => {
    // Set today's date in the header
    const dateEl = document.getElementById("current-date");
    const now = new Date();
    dateEl.textContent = now.toLocaleDateString("en-US", {
        weekday: "long", year: "numeric", month: "long", day: "numeric"
    });

    // Load data from the server
    loadDoctors();
    loadAppointments();

    // Connect to the events WebSocket for real-time updates
    connectEventsSocket();

    // Refresh data every 10 seconds
    setInterval(() => {
        loadAppointments();
        loadDoctors();
    }, 10000);
});


// ═══════════════════════════════════════════════════════════
// DATA LOADING — fetch data from the server
// ═══════════════════════════════════════════════════════════

async function loadDoctors() {
    try {
        const response = await fetch("/api/doctors");
        doctors = await response.json();
        
        const slotsResponse = await fetch("/api/slots");
        const allSlots = await slotsResponse.json();
        
        const slotCounts = {};
        allSlots.forEach(slot => {
            slotCounts[slot.doctor_id] = (slotCounts[slot.doctor_id] || 0) + 1;
        });

        document.getElementById("stat-doctors").textContent = doctors.length;
        document.getElementById("stat-slots").textContent = allSlots.length;

        renderDoctors(doctors, slotCounts);
        
    } catch (error) {
        console.error("Failed to load doctors:", error);
    }
}


async function loadAppointments() {
    try {
        const response = await fetch("/api/appointments");
        appointments = await response.json();

        const confirmed = appointments.filter(a => a.status === "confirmed").length;
        document.getElementById("stat-appointments").textContent = confirmed;

        renderAppointments(appointments);
        
    } catch (error) {
        console.error("Failed to load appointments:", error);
    }
}


// ═══════════════════════════════════════════════════════════
// RENDERING — display data in the HTML
// ═══════════════════════════════════════════════════════════

function renderDoctors(doctors, slotCounts) {
    const container = document.getElementById("doctors-list");
    
    if (doctors.length === 0) {
        container.innerHTML = '<div class="loading-placeholder">No doctors found</div>';
        return;
    }

    container.innerHTML = doctors.map(doc => {
        const initials = doc.name.replace("Dr. ", "").split(" ").map(n => n[0]).join("");
        const slots = slotCounts[doc.id] || 0;

        return `
            <div class="doctor-card" id="doctor-card-${doc.id}" data-doctor-id="${doc.id}">
                <div class="doctor-avatar">${initials}</div>
                <div class="doctor-info">
                    <div class="doctor-name">${doc.name}</div>
                    <div class="doctor-specialty">${doc.specialty}</div>
                </div>
                <div class="doctor-slots-badge">${slots} slots</div>
            </div>
        `;
    }).join("");
}


function renderAppointments(appointments) {
    const tbody = document.getElementById("appointments-body");

    if (appointments.length === 0) {
        tbody.innerHTML = `
            <tr class="empty-row">
                <td colspan="8">No appointments yet. Start a call to book one!</td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = appointments.map(appt => {
        const statusClass = appt.status === "confirmed" ? "status-confirmed" : "status-cancelled";
        const rowClass = appt.status === "cancelled" ? "cancelled" : "";
        const notesHtml = appt.notes && String(appt.notes).trim()
            ? `<span class="notes-tag">${appt.notes}</span>`
            : `<span class="notes-empty">General Consultation</span>`;

        const isInvalidPhone = !appt.patient_phone || String(appt.patient_phone).toLowerCase() === "none" || appt.patient_phone === "N/A" || String(appt.patient_phone).replace(/\D/g, '').length !== 10;
        const phoneHtml = isInvalidPhone 
            ? `<span class="status-cancelled" title="Missing or invalid phone number">⚠️ Invalid Phone</span>`
            : appt.patient_phone;

        const timeDisplay = (appt.start_time && appt.end_time)
            ? `${appt.start_time} - ${appt.end_time}`
            : (appt.time || "Scheduled");

        return `
            <tr class="${rowClass}" id="appointment-row-${appt.id}">
                <td>#${appt.id}</td>
                <td>${phoneHtml}</td>
                <td>${appt.doctor_name || "Doctor"}</td>
                <td>${appt.specialty || "General"}</td>
                <td>${notesHtml}</td>
                <td>${appt.date || "Upcoming"}</td>
                <td>${timeDisplay}</td>
                <td><span class="${statusClass}">${appt.status}</span></td>
            </tr>
        `;
    }).join("");
}


// ═══════════════════════════════════════════════════════════
// CALL MANAGEMENT — start, stop, and manage voice calls
// ═══════════════════════════════════════════════════════════

async function toggleCall() {
    if (callState === "idle" || callState === "ended") {
        await startCall();
    } else {
        endCall();
    }
}


async function startCall() {
    setCallState("ringing");
    playRingTone();

    // Clear previous transcript
    const phoneTrans = document.getElementById("phone-transcript");
    if (phoneTrans) phoneTrans.innerHTML = "";

    const micStarted = await startAudioCapture((audioData) => {
        if (callSocket && callSocket.readyState === WebSocket.OPEN) {
            callSocket.send(audioData);
        }
    });

    if (!micStarted) {
        setCallState("idle");
        return;
    }

    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${window.location.host}/ws/call`;
    
    callSocket = new WebSocket(wsUrl);
    callSocket.binaryType = "arraybuffer";

    callSocket.onopen = () => {
        console.log("📞 WebSocket connected — call started");
        setTimeout(() => {
            if (callState === "ringing") {
                setCallState("connected");
            }
        }, 800);
    };

    callSocket.onmessage = (event) => {
        if (event.data instanceof ArrayBuffer) {
            if (callState === "ringing") {
                setCallState("connected");
            }
            playAudioResponse(event.data);
            animateWaveform();
        } else if (event.data instanceof Blob) {
            if (callState === "ringing") {
                setCallState("connected");
            }
            event.data.arrayBuffer().then(buf => {
                playAudioResponse(buf);
                animateWaveform();
            });
        } else {
            try {
                const message = JSON.parse(event.data);
                handleServerMessage(message);
            } catch (e) {
                console.log("Server:", event.data);
            }
        }
    };

    callSocket.onerror = (error) => {
        console.error("❌ WebSocket error:", error);
    };

    callSocket.onclose = () => {
        console.log("📞 WebSocket closed");
        if (callState === "connected" || callState === "ringing") {
            endCall();
        }
    };
}


function endCall() {
    if (window._endCallCheckInterval) {
        clearInterval(window._endCallCheckInterval);
        window._endCallCheckInterval = null;
    }
    playEndTone();
    setCallState("ended");

    if (callSocket) {
        callSocket.close();
        callSocket = null;
    }

    stopAudioCapture();

    if (callTimerInterval) {
        clearInterval(callTimerInterval);
        callTimerInterval = null;
    }

    setTimeout(() => {
        loadDoctors();
        loadAppointments();
        setCallState("idle");
    }, 2000);
}


/**
 * Update the UI based on the current call state.
 * No sidebar references — single-page layout.
 */
function setCallState(state) {
    callState = state;

    const callBtn = document.getElementById("call-btn");
    const callBtnText = document.getElementById("call-btn-text");
    const callHint = document.getElementById("call-hint");
    const callIcon = document.getElementById("call-icon");
    const statusBadge = document.getElementById("connection-status");
    const statCall = document.getElementById("stat-call");
    const phoneOverlay = document.getElementById("phone-overlay");
    const phoneStatus = document.getElementById("phone-call-status");
    const waveform = document.querySelector(".waveform");

    switch (state) {
        case "idle":
            callBtn.classList.remove("active");
            callBtnText.textContent = "Start Call";
            callHint.textContent = "Click to talk with our AI assistant";
            statusBadge.innerHTML = '<span class="status-dot offline"></span><span>Disconnected</span>';
            statCall.textContent = "Idle";
            phoneOverlay.style.display = "none";
            document.body.classList.remove("modal-open");
            callSeconds = 0;
            waveform.classList.remove("active");
            break;

        case "ringing":
            callBtn.classList.add("active");
            callBtnText.textContent = "Connecting...";
            callHint.textContent = "Setting up voice connection";
            statusBadge.innerHTML = '<span class="status-dot calling"></span><span>Connecting</span>';
            statCall.textContent = "Ringing";
            phoneOverlay.style.display = "flex";
            document.body.classList.add("modal-open");
            phoneStatus.textContent = "Connecting...";
            break;

        case "connected":
            callBtnText.textContent = "End Call";
            callHint.textContent = "Call in progress";
            statusBadge.innerHTML = '<span class="status-dot online"></span><span>In Call</span>';
            statCall.textContent = "Connected";
            phoneOverlay.style.display = "flex";
            document.body.classList.add("modal-open");
            phoneStatus.textContent = "Connected";
            waveform.classList.add("active");

            // Start the call timer
            startCallTimer();
            break;

        case "ended":
            callBtnText.textContent = "Call Ended";
            callHint.textContent = "Call has ended";
            statusBadge.innerHTML = '<span class="status-dot offline"></span><span>Disconnected</span>';
            statCall.textContent = "Ended";
            phoneStatus.textContent = "Call Ended";
            waveform.classList.remove("active");

            // Auto-hide modal and reset to idle after 1.8 seconds
            setTimeout(() => {
                if (callState === "ended") {
                    setCallState("idle");
                }
            }, 1800);
            break;
    }

    lucide.createIcons();
}


// ═══════════════════════════════════════════════════════════
// CALL TIMER
// ═══════════════════════════════════════════════════════════

function startCallTimer() {
    callSeconds = 0;
    updateTimerDisplay();

    callTimerInterval = setInterval(() => {
        callSeconds++;
        updateTimerDisplay();
    }, 1000);
}

function updateTimerDisplay() {
    const minutes = Math.floor(callSeconds / 60).toString().padStart(2, "0");
    const seconds = (callSeconds % 60).toString().padStart(2, "0");
    const timeStr = `${minutes}:${seconds}`;

    const phoneTimer = document.getElementById("phone-timer");
    if (phoneTimer) phoneTimer.textContent = timeStr;
}


// ═══════════════════════════════════════════════════════════
// MUTE
// ═══════════════════════════════════════════════════════════

function toggleMute() {
    isMuted = !isMuted;
    setMuted(isMuted);

    const muteBtn = document.getElementById("mute-btn");
    if (isMuted) {
        muteBtn.classList.add("muted");
        muteBtn.querySelector("span").textContent = "Unmute";
    } else {
        muteBtn.classList.remove("muted");
        muteBtn.querySelector("span").textContent = "Mute";
    }
    lucide.createIcons();
}


// ═══════════════════════════════════════════════════════════
// TRANSCRIPT — only the phone transcript (no external one)
// ═══════════════════════════════════════════════════════════

function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
}


function addTranscriptMessage(role, text) {
    if (!text || text === "undefined" || String(text).trim() === "") return;
    const cleanRole = role === "user" ? "user" : "assistant";
    const icon = cleanRole === "user" ? "👤" : "🤖";
    let cleanText = String(text).trim();

    const phoneTranscript = document.getElementById("phone-transcript");

    // Client-side acoustic echo safeguard:
    // If user message starts with the trailing question word of the previous assistant message, strip it
    if (cleanRole === "user" && phoneTranscript && phoneTranscript.lastElementChild) {
        const lastMsg = phoneTranscript.lastElementChild;
        if (lastMsg.classList.contains("assistant")) {
            const lastBubble = lastMsg.querySelector(".message-bubble");
            if (lastBubble) {
                const assistantWords = lastBubble.textContent.trim().split(/\s+/);
                const lastAssistantWord = assistantWords.length ? assistantWords[assistantWords.length - 1].replace(/[^a-zA-Z0-9]/g, "").toLowerCase() : "";
                const cleanTextBare = cleanText.replace(/[^a-zA-Z0-9]/g, "").toLowerCase();

                const safeAffirmations = new Set([
                    "yes", "yeah", "yep", "sure", "right", "correct", "confirm", "confirmed",
                    "fine", "ok", "okay", "no", "nope", "tomorrow", "today", "morning", "afternoon",
                    "9", "10", "11", "12", "1", "2", "3", "4", "5"
                ]);

                // If user text is simply the assistant's last word echoing back (e.g. 'today', 'sharma')
                // But NEVER drop valid affirmative or slot choices
                if (lastAssistantWord && lastAssistantWord.length >= 3 && cleanTextBare === lastAssistantWord) {
                    if (!safeAffirmations.has(cleanTextBare)) {
                        return;
                    }
                }

                if (lastAssistantWord && lastAssistantWord.length >= 3) {
                    const echoRegex = new RegExp(`^${lastAssistantWord}[\\?\\.\\!\\,\\:\\;\\s]+`, "i");
                    const match = cleanText.match(echoRegex);
                    if (match) {
                        const remainder = cleanText.slice(match[0].length).trim();
                        if (remainder) {
                            cleanText = remainder.charAt(0).toUpperCase() + remainder.slice(1);
                        } else if (!safeAffirmations.has(cleanTextBare)) {
                            return; // Standalone echo with no remainder -> drop
                        }
                    }
                }
            }
        }
    }

    // Prevent duplicate consecutive messages
    if (phoneTranscript && phoneTranscript.lastElementChild) {
        const lastBubble = phoneTranscript.lastElementChild.querySelector(".message-bubble");
        if (lastBubble && lastBubble.textContent.trim().toLowerCase() === cleanText.toLowerCase()) {
            return;
        }
    }
    
    const messageHtml = `
        <div class="message ${cleanRole}">
            <div class="message-avatar">${icon}</div>
            <div class="message-bubble">${escapeHtml(cleanText)}</div>
        </div>
    `;

    // Add ONLY to phone transcript (no external transcript)
    if (phoneTranscript) {
        phoneTranscript.insertAdjacentHTML("beforeend", messageHtml);
        phoneTranscript.scrollTop = phoneTranscript.scrollHeight;
    }
}


// ═══════════════════════════════════════════════════════════
// SERVER MESSAGES
// ═══════════════════════════════════════════════════════════

function handleServerMessage(message) {
    switch (message.type) {
        case "bot_speaking":
            if (typeof setBotSpeaking === "function") {
                setBotSpeaking(message.speaking);
            }
            break;

        case "transcript": {
            const role = message.role || (message.data && message.data.role) || "assistant";
            const text = message.text || (message.data && message.data.text);
            if (text && text !== "undefined") {
                addTranscriptMessage(role, text);
            }
            break;
        }

        case "appointment_booked":
            loadAppointments();
            loadDoctors();
            if (message.data && message.data.doctor_id) {
                highlightDoctorCard(message.data.doctor_id);
            }
            break;

        case "appointment_cancelled":
            loadAppointments();
            loadDoctors();
            break;

        case "appointment_rescheduled":
            loadAppointments();
            loadDoctors();
            if (message.data && message.data.doctor_name) {
                addTranscriptMessage("assistant", `🔄 Appointment rescheduled to ${message.data.date} at ${message.data.time}`);
            }
            break;

        case "tool_call":
            addTranscriptMessage("assistant", `🔧 ${message.tool}: ${message.summary || "Processing..."}`);
            break;

        case "call_ended":
            console.log("📞 Server signaled call end — starting graceful completion monitor");
            if (window._endCallCheckInterval) {
                clearInterval(window._endCallCheckInterval);
            }
            window._callEndSignaledTime = Date.now();
            window._endCallCheckInterval = setInterval(() => {
                if (callState !== "connected" && callState !== "ringing") {
                    clearInterval(window._endCallCheckInterval);
                    window._endCallCheckInterval = null;
                    return;
                }
                const elapsedSinceSignal = (Date.now() - window._callEndSignaledTime) / 1000;
                const remainingSecs = (typeof getRemainingPlaybackSeconds === "function") 
                    ? getRemainingPlaybackSeconds() 
                    : 0;
                const timeSinceLastAudio = (typeof getLastAudioReceivedElapsed === "function")
                    ? getLastAudioReceivedElapsed()
                    : elapsedSinceSignal;
                
                // End call only when:
                // 1. At least 3.0s has passed since signal (allows farewell TTS chunks to stream across network)
                // 2. Playback queue in Web Audio API is completely finished (remainingSecs <= 0.05)
                // 3. No new audio packets received for at least 1.5s
                if (elapsedSinceSignal >= 3.0 && remainingSecs <= 0.05 && timeSinceLastAudio >= 1.5) {
                    console.log("📞 Conclusion speech complete — ending call now");
                    clearInterval(window._endCallCheckInterval);
                    window._endCallCheckInterval = null;
                    endCall();
                }
            }, 250);
            break;
    }
}


// ═══════════════════════════════════════════════════════════
// EVENTS WEBSOCKET — real-time dashboard updates
// ═══════════════════════════════════════════════════════════

function connectEventsSocket() {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${window.location.host}/ws/events`;

    eventsSocket = new WebSocket(wsUrl);

    eventsSocket.onopen = () => {
        console.log("📊 Events WebSocket connected");
    };

    eventsSocket.onmessage = (event) => {
        try {
            const message = JSON.parse(event.data);
            // callSocket handles transcripts for the active voice call directly; ignore duplicate transcripts from eventsSocket
            if (message.type === "transcript") {
                return;
            }
            handleServerMessage(message);
        } catch (e) {
            console.log("Events:", event.data);
        }
    };

    eventsSocket.onclose = () => {
        console.log("📊 Events WebSocket closed — reconnecting in 3s");
        setTimeout(connectEventsSocket, 3000);
    };

    eventsSocket.onerror = (error) => {
        console.error("Events WebSocket error:", error);
    };
}


// ═══════════════════════════════════════════════════════════
// UI EFFECTS
// ═══════════════════════════════════════════════════════════

window.onCallerVoice = function(rms) {
    const bars = document.querySelectorAll(".wave-bar");
    const dot = document.getElementById("mic-indicator-dot");
    const label = document.getElementById("mic-status-label");
    if (!bars.length) return;

    if (dot) dot.classList.add("active");
    if (label) label.textContent = "🎙️ Hearing your voice...";

    bars.forEach((bar, idx) => {
        bar.classList.add("voice-active");
        const spread = Math.sin((idx / 12) * Math.PI);
        const factor = Math.min(1.0, rms * 25);
        const height = Math.max(6, Math.round(factor * 38 * spread * (0.7 + Math.random() * 0.6)));
        bar.style.height = `${height}px`;
    });

    clearTimeout(window._waveTimeout);
    window._waveTimeout = setTimeout(() => {
        bars.forEach(bar => {
            bar.style.height = "6px";
            bar.classList.remove("voice-active");
        });
        if (dot) dot.classList.remove("active");
        if (label) label.textContent = "Mic Active — Listening";
    }, 250);
};

function highlightDoctorCard(doctorId) {
    const card = document.getElementById(`doctor-card-${doctorId}`);
    if (card) {
        card.classList.add("highlighted");
        setTimeout(() => card.classList.remove("highlighted"), 2000);
    }
}


function highlightAppointmentRow(appointmentId) {
    const row = document.getElementById(`appointment-row-${appointmentId}`);
    if (row) {
        row.classList.add("highlighted");
        setTimeout(() => row.classList.remove("highlighted"), 2000);
    }
}


function animateWaveform() {
    const bars = document.querySelectorAll(".wave-bar");
    bars.forEach(bar => {
        const height = Math.random() * 32 + 8;
        bar.style.height = `${height}px`;
    });

    setTimeout(() => {
        bars.forEach(bar => {
            bar.style.height = "8px";
        });
    }, 300);
}
