import { useEffect } from "react";
import { API_BASE, authFetch } from "../api/client";

/** Estimate interaction time; never collect keys, text or pointer positions. */
export function useLearningActivity(sessionId: string | undefined, phase: "training" | "review", enabled: boolean) {
  useEffect(() => {
    if (!sessionId || !enabled) return;
    let lastInteraction = -Infinity;
    let lastTick = performance.now();
    let bucket = Math.floor(Date.now() / 15000);
    let activeMs = 0;
    let savedMs = 0;
    const touch = () => { lastInteraction = performance.now(); };
    const flush = () => {
      if (activeMs <= savedMs) return;
      savedMs = activeMs;
      void authFetch(`${API_BASE}/interview/session/${encodeURIComponent(sessionId)}/activity`, {
        method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ phase, bucket, active_ms: Math.min(15000, Math.round(activeMs)) }),
      }).catch(() => {}); // Missing samples stay unmeasured; never block an answer.
    };
    const tick = () => {
      const now = performance.now();
      const nextBucket = Math.floor(Date.now() / 15000);
      if (nextBucket !== bucket) { flush(); bucket = nextBucket; activeMs = 0; savedMs = 0; }
      if (document.visibilityState === "visible" && document.hasFocus() && now - lastInteraction < 60000) {
        activeMs += Math.min(5000, now - lastTick);
      }
      lastTick = now;
    };
    const events = ["pointerdown", "keydown", "scroll"] as const;
    events.forEach(event => window.addEventListener(event, touch, { passive: true, capture: true }));
    const hidden = () => { if (document.visibilityState === "hidden") { flush(); lastInteraction = -Infinity; } };
    document.addEventListener("visibilitychange", hidden);
    const timer = window.setInterval(tick, 5000);
    return () => {
      clearInterval(timer); flush();
      events.forEach(event => window.removeEventListener(event, touch, true));
      document.removeEventListener("visibilitychange", hidden);
    };
  }, [sessionId, phase, enabled]);
}
