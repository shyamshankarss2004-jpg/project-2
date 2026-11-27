/*
  audio.js — Audio Handling (Microphone + WebSocket Audio)
  =========================================================
  
  HOW IT WORKS:
  1. When the user clicks "Start Call", we ask for microphone permission
  2. We capture audio from the mic using the Web Audio API
  3. We send the raw audio bytes to the server via WebSocket
  4. The server sends back the AI's voice as audio bytes
  5. We play those bytes through the speaker
  
  WHAT YOU NEED TO KNOW:
  - AudioContext = the browser's audio processing engine
  - MediaStream = the audio coming from the microphone
  - PCM = raw audio data (just numbers representing sound waves)
  - 16kHz, 16-bit, mono = the audio format the server expects
  
  This file is loaded before app.js, so app.js can use these functions.
*/

// ── Global variables ────────────────────────────────────
let audioContext = null;        // The browser's audio engine
let mediaStream = null;         // The microphone stream
let sourceNode = null;          // Connects the mic to the audio engine
let processorNode = null;       // Processes mic audio into chunks
let isMuted = false;            // Is the mic muted?
let aiSpeakingUntil = 0;        // Timestamp until which AI is speaking (echo gate)
let isBotSpeaking = false;      // Server-synced state of whether AI assistant is outputting audio
let botSpeakingStoppedTime = 0; // Timestamp when bot stopped speaking

function setBotSpeaking(speaking) {
    isBotSpeaking = !!speaking;
    if (!isBotSpeaking) {
        botSpeakingStoppedTime = Date.now();
    }
    console.log(`🤖 Bot speaking status: ${isBotSpeaking}`);
}

// For playing the AI's voice
let playbackQueue = [];         // Queue of audio chunks to play
let isPlaying = false;          // Is audio currently playing?
let lastAudioReceivedTimestamp = 0; // Timestamp of latest audio chunk from server


let scheduledTime = 0;

/**
 * Start capturing audio from the microphone.
 * Returns true if successful, false if the user denied permission.
 */
async function startAudioCapture(onAudioData) {
    // Check if browser allows mediaDevices (blocked on HTTP on mobile devices)
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        alert(
            "Microphone blocked: Mobile browsers require HTTPS (or localhost) to access the microphone.\n\n" +
            "To test on mobile:\n" +
            "1. Use an HTTPS tunnel (e.g. 'ngrok http 8000'), or\n" +
            "2. Test directly on your computer browser at http://localhost:8000."
        );
        return false;
    }

    try {
        // Step 1: Create the audio processing engine
        // Some mobile browsers (like iOS Safari) reject sampleRate: 16000
        try {
            audioContext = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000 });
        } catch (e) {
            audioContext = new (window.AudioContext || window.webkitAudioContext)();
        }

        if (audioContext.state === "suspended") {
            await audioContext.resume();
        }

        // iOS Audio unlock: play a silent pulse to ensure speaker is unlocked
        try {
            const buffer = audioContext.createBuffer(1, 1, 22050);
            const source = audioContext.createBufferSource();
            source.buffer = buffer;
            source.connect(audioContext.destination);
            source.start(0);
        } catch (e) {}

        scheduledTime = audioContext.currentTime;

        // Step 2: Ask the browser for microphone access
        mediaStream = await navigator.mediaDevices.getUserMedia({
            audio: {
                channelCount: 1,
                echoCancellation: true,
                noiseSuppression: true,
                autoGainControl: true,
            },
        });

        // Step 3: Connect the microphone to the engine
        sourceNode = audioContext.createMediaStreamSource(mediaStream);

        // Step 4: Create a processor that sends audio chunks to the server
        processorNode = audioContext.createScriptProcessor(4096, 1, 1);

        // Dynamic echo gate: Initial small 0.5s buffer until server audio packets arrive and schedule dynamically
        aiSpeakingUntil = audioContext.currentTime + 0.5;

        processorNode.onaudioprocess = (event) => {
            if (isMuted) return;

            // Echo gate: If AI is actively speaking (server signal OR scheduled Web Audio queue),
            // or within 400ms after bot finished speaking, discard mic audio to prevent speaker bleed!
            const now = audioContext ? audioContext.currentTime : 0;
            const timeSinceBotStopped = Date.now() - botSpeakingStoppedTime;
            if (
                isBotSpeaking ||
                timeSinceBotStopped < 400 ||
                (audioContext && (now < aiSpeakingUntil || scheduledTime > now + 0.05))
            ) {
                return;
            }

            const inputData = event.inputBuffer.getChannelData(0);
            const actualSampleRate = event.inputBuffer.sampleRate || audioContext.sampleRate || 16000;

            // Calculate microphone input volume (RMS) to show visual feedback
            let sum = 0;
            for (let i = 0; i < inputData.length; i++) {
                sum += inputData[i] * inputData[i];
            }
            const rms = Math.sqrt(sum / inputData.length);
            if (rms > 0.005 && typeof window.onCallerVoice === "function") {
                window.onCallerVoice(rms);
            }
            
            // Convert and resample to exactly 16kHz PCM Int16
            const pcm16 = resampleTo16k(inputData, actualSampleRate);
            
            // Send to the WebSocket callback
            onAudioData(pcm16.buffer);
        };

        // Step 5: Wire everything together using a muted gain node
        // Keeps the Web Audio processing graph active for Chrome/Safari without audio feedback
        const silentGain = audioContext.createGain();
        silentGain.gain.value = 0;
        sourceNode.connect(processorNode);
        processorNode.connect(silentGain);
        silentGain.connect(audioContext.destination);

        console.log(`🎤 Microphone active (device rate: ${audioContext.sampleRate}Hz -> streamed at 16000Hz)`);
        return true;

    } catch (error) {
        console.error("❌ Microphone error:", error);
        
        if (error.name === "NotAllowedError" || error.name === "PermissionDeniedError") {
            alert("Microphone permission denied. Please allow microphone access in your browser settings to make calls.");
        } else {
            alert("Could not access microphone: " + error.message);
        }
        
        return false;
    }
}


/**
 * Resample any audio buffer (e.g. 48kHz or 44.1kHz from mobile/laptop) to 16kHz Int16 PCM.
 * This guarantees ElevenLabs STT receives perfect 16kHz speech without chipmunk distortion.
 */
function resampleTo16k(inputData, inputSampleRate) {
    if (inputSampleRate === 16000) {
        return float32ToInt16(inputData);
    }
    const ratio = inputSampleRate / 16000;
    const newLength = Math.round(inputData.length / ratio);
    const result = new Int16Array(newLength);
    for (let i = 0; i < newLength; i++) {
        const originIndex = i * ratio;
        const index = Math.floor(originIndex);
        const nextIndex = Math.min(index + 1, inputData.length - 1);
        const fraction = originIndex - index;
        const sample = inputData[index] * (1 - fraction) + inputData[nextIndex] * fraction;
        const s = Math.max(-1, Math.min(1, sample));
        result[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
    }
    return result;
}


/**
 * Stop capturing audio and clean up.
 */
function stopAudioCapture() {
    if (processorNode) {
        processorNode.disconnect();
        processorNode = null;
    }
    if (sourceNode) {
        sourceNode.disconnect();
        sourceNode = null;
    }
    if (mediaStream) {
        // Stop all tracks (releases the microphone)
        mediaStream.getTracks().forEach(track => track.stop());
        mediaStream = null;
    }
    if (audioContext) {
        audioContext.close();
        audioContext = null;
    }
    
    playbackQueue = [];
    isPlaying = false;
    scheduledTime = 0;
    aiSpeakingUntil = 0;
    isBotSpeaking = false;
    botSpeakingStoppedTime = 0;
    lastAudioReceivedTimestamp = 0;
    
    console.log("🎤 Microphone stopped");
}


/**
 * Play audio data received from the server (the AI's voice).
 * 
 * The server sends raw 24kHz PCM bytes from ElevenLabs TTS.
 * We schedule them seamlessly so words don't stutter or overlap.
 */
function playAudioResponse(pcmData) {
    if (!audioContext || audioContext.state === "closed") {
        audioContext = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (audioContext.state === "suspended") {
        audioContext.resume();
    }

    if (!pcmData || pcmData.byteLength < 2) return;
    lastAudioReceivedTimestamp = Date.now();

    // Convert the raw bytes to Int16 array safely
    let int16Array;
    try {
        const length = Math.floor(pcmData.byteLength / 2);
        int16Array = new Int16Array(pcmData, 0, length);
    } catch (e) {
        console.error("Audio decoding error:", e);
        return;
    }

    if (int16Array.length === 0) return;
    
    // Convert Int16 to Float32 (browser's internal format)
    const float32Array = new Float32Array(int16Array.length);
    for (let i = 0; i < int16Array.length; i++) {
        float32Array[i] = int16Array[i] / 32768.0;  // Normalize to -1.0 to 1.0
    }

    // ElevenLabs TTS audio is synthesized at 24000 Hz
    const audioBuffer = audioContext.createBuffer(1, float32Array.length, 24000);
    audioBuffer.getChannelData(0).set(float32Array);

    // Create a source node to play the buffer
    const playbackSource = audioContext.createBufferSource();
    playbackSource.buffer = audioBuffer;
    playbackSource.connect(audioContext.destination);

    // Schedule seamlessly in queue
    const now = audioContext.currentTime;
    if (scheduledTime < now) {
        scheduledTime = now;
    }
    playbackSource.start(scheduledTime);
    scheduledTime += audioBuffer.duration;
    // Echo gate: Keep closed while AI is speaking + 350ms margin for room reverb and speaker bleed
    aiSpeakingUntil = scheduledTime + 0.35;
    console.log(`🔊 Playing AI voice chunk (${int16Array.length} samples at 24kHz)`);
}


/**
 * Return seconds of AI speech audio remaining in the queue to be played.
 * Used to ensure we never hang up while AI is speaking its conclusion.
 */
function getRemainingPlaybackSeconds() {
    if (!audioContext) return 0;
    return Math.max(0, scheduledTime - audioContext.currentTime);
}


/**
 * Return seconds elapsed since the most recent audio chunk was received.
 */
function getLastAudioReceivedElapsed() {
    if (!lastAudioReceivedTimestamp) return 999;
    return (Date.now() - lastAudioReceivedTimestamp) / 1000;
}


/**
 * Convert Float32 audio data to Int16 PCM.
 * 
 * Why: Microphones give us Float32 (-1.0 to 1.0),
 * but the server wants Int16 (-32768 to 32767).
 * This is just a math conversion.
 */
function float32ToInt16(float32Array) {
    const int16Array = new Int16Array(float32Array.length);
    for (let i = 0; i < float32Array.length; i++) {
        // Clamp the value between -1 and 1, then scale to Int16 range
        const s = Math.max(-1, Math.min(1, float32Array[i]));
        int16Array[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
    }
    return int16Array;
}


/**
 * Toggle mute on/off.
 */
function setMuted(muted) {
    isMuted = muted;
}


/**
 * Generate a simple ring tone using the Web Audio API.
 * No external sound files needed!
 */
function playRingTone() {
    const ctx = new AudioContext();
    const oscillator = ctx.createOscillator();
    const gainNode = ctx.createGain();
    
    oscillator.type = "sine";
    oscillator.frequency.value = 440;  // A4 note
    gainNode.gain.value = 0.1;         // Quiet
    
    oscillator.connect(gainNode);
    gainNode.connect(ctx.destination);
    
    oscillator.start();
    
    // Ring pattern: on-off-on-off
    setTimeout(() => { gainNode.gain.value = 0; }, 400);
    setTimeout(() => { gainNode.gain.value = 0.1; }, 600);
    setTimeout(() => { gainNode.gain.value = 0; }, 1000);
    setTimeout(() => { 
        oscillator.stop(); 
        ctx.close(); 
    }, 1200);
}


/**
 * Generate an end-call tone.
 */
function playEndTone() {
    const ctx = new AudioContext();
    const oscillator = ctx.createOscillator();
    const gainNode = ctx.createGain();
    
    oscillator.type = "sine";
    oscillator.frequency.value = 480;
    gainNode.gain.value = 0.1;
    
    oscillator.connect(gainNode);
    gainNode.connect(ctx.destination);
    
    oscillator.start();
    
    // Descending tone
    oscillator.frequency.setValueAtTime(480, ctx.currentTime);
    oscillator.frequency.linearRampToValueAtTime(320, ctx.currentTime + 0.5);
    
    setTimeout(() => { 
        oscillator.stop(); 
        ctx.close(); 
    }, 600);
}
