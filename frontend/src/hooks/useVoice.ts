import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";

// Push-to-talk: record with MediaRecorder, send the clip to /api/voice/transcribe (Groq Whisper),
// and hand back an editable transcript. Nothing is ordered until the user sends the (corrected) text.
const MAX_SECONDS = 60;
const MAX_BYTES = 4_000_000; // the hosting platform refuses request bodies above 4.5 MB

export function useRecorder(onTranscript: (text: string) => void) {
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);

  const supported = typeof window !== "undefined" && !!navigator.mediaDevices && typeof MediaRecorder !== "undefined";

  const start = useCallback(async () => {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mr = new MediaRecorder(stream);
      chunks.current = [];
      mr.ondataavailable = (e) => e.data.size && chunks.current.push(e.data);
      mr.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunks.current, { type: mr.mimeType || "audio/webm" });
        if (blob.size < 1200) {
          setError("That was too short. Hold the mic button while you speak.");
          return;
        }
        if (blob.size > MAX_BYTES) {
          setError("That recording is too long. Please keep it under a minute.");
          return;
        }
        setTranscribing(true);
        try {
          const { text } = await api.transcribe(blob);
          if (text.trim()) onTranscript(text.trim());
          else setError("I didn't catch that. Please try again.");
        } catch (err) {
          setError(err instanceof Error ? err.message : "Transcription failed");
        } finally {
          setTranscribing(false);
        }
      };
      recorder.current = mr;
      mr.start();
      setRecording(true);
      window.setTimeout(() => {
        if (mr.state === "recording") {
          mr.stop();
          setRecording(false);
        }
      }, MAX_SECONDS * 1000);
    } catch {
      setError("Microphone permission was denied.");
    }
  }, [onTranscript]);

  const stop = useCallback(() => {
    if (recorder.current && recorder.current.state !== "inactive") recorder.current.stop();
    setRecording(false);
  }, []);

  return { supported, recording, transcribing, error, start, stop };
}

// Spoken replies with the browser's built-in SpeechSynthesis (free, on-device).
export function useSpeech() {
  const supported = typeof window !== "undefined" && "speechSynthesis" in window;
  const [enabled, setEnabled] = useState(false);

  useEffect(() => () => {
    if (supported) window.speechSynthesis.cancel();
  }, [supported]);

  const speak = useCallback(
    (text: string) => {
      if (!supported || !enabled || !text) return;
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(text.replace(/₹/g, "rupees ").replace(/\n+/g, ". "));
      utterance.lang = "en-IN";
      utterance.rate = 1.05;
      window.speechSynthesis.speak(utterance);
    },
    [supported, enabled],
  );

  return { supported, enabled, setEnabled, speak };
}
