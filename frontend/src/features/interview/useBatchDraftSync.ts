import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { hasMemoryAuthToken } from "../../api/client";
import { saveDrillProgress, type DrillProgressPayload } from "../../api/interview";
import { safeStorageGet, safeStorageRemove, safeStorageSet } from "@/lib/utils";
import type { HintState } from "./interviewStorage";

export type SaveStatus = "idle" | "saving" | "saved" | "error";

export function useBatchDraftSync({ enabled, sessionId, draftKey, currentIndex, answers, hints }: {
  enabled: boolean;
  sessionId: string;
  draftKey: string | null;
  currentIndex: number;
  answers: Record<string | number, string>;
  hints: Record<string | number, HintState>;
}) {
  const [saveStatus, setSaveStatus] = useState<SaveStatus>("idle");
  const [lastSavedAt, setLastSavedAt] = useState<number | null>(null);
  const errorShown = useRef(false);
  const acknowledged = useRef<string | null>(null);
  const lastWrite = useRef<{ body: string } | null>(null);
  const snapshot = useRef<DrillProgressPayload | null>(null);
  const saveTimer = useRef<number | undefined>(undefined);

  const acceptRestored = useCallback((payload: DrillProgressPayload) => {
    acknowledged.current = JSON.stringify(payload);
  }, []);

  const save = useCallback((payload: DrillProgressPayload, keepalive = false) => {
    if (!hasMemoryAuthToken()) return;
    // No baseline until the authoritative GET (and any offline merge) succeeds.
    if (acknowledged.current === null || !draftKey) return;
    const body = JSON.stringify(payload);
    if (lastWrite.current ? lastWrite.current.body === body : acknowledged.current === body) return;
    const write = { body };
    lastWrite.current = write;
    const rawDraft = JSON.stringify({ ...payload, savedAt: Date.now() });
    safeStorageSet(draftKey, rawDraft);
    setSaveStatus("saving");
    void saveDrillProgress(sessionId, payload, { keepalive }).then(() => {
      if (acknowledged.current === null) return;
      acknowledged.current = body;
      if (lastWrite.current !== write) return;
      lastWrite.current = null;
      setSaveStatus("saved");
      setLastSavedAt(Date.now());
      errorShown.current = false;
      if (safeStorageGet(draftKey) === rawDraft) safeStorageRemove(draftKey);
    }, () => {
      if (lastWrite.current !== write) return;
      lastWrite.current = null;
      setSaveStatus("error");
      if (!errorShown.current) {
        errorShown.current = true;
        toast.error("云端保存失败，已在本地缓存，恢复后会自动同步");
      }
    });
  }, [draftKey, sessionId]);

  useEffect(() => {
    snapshot.current = enabled ? { current_index: currentIndex, partial_answers: answers, hints } : null;
    const payload = snapshot.current;
    if (!payload) return;
    saveTimer.current = window.setTimeout(() => save(payload), 400);
    return () => window.clearTimeout(saveTimer.current);
  }, [enabled, currentIndex, answers, hints, save]);

  useEffect(() => {
    const flush = () => { if (snapshot.current) save(snapshot.current, true); };
    const onVisibility = () => { if (document.visibilityState === "hidden") flush(); };
    window.addEventListener("pagehide", flush);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("pagehide", flush);
      document.removeEventListener("visibilitychange", onVisibility);
      flush();
    };
  }, [save]);

  const persistNow = (idx: number, partial_answers: DrillProgressPayload["partial_answers"], hints: DrillProgressPayload["hints"]) => {
    if (enabled) {
      snapshot.current = { current_index: idx, partial_answers, hints };
      save(snapshot.current);
    }
  };

  const disableAndClearDraft = () => {
    snapshot.current = null;
    acknowledged.current = null;
    lastWrite.current = null;
    window.clearTimeout(saveTimer.current);
    if (draftKey) safeStorageRemove(draftKey);
  };
  return { saveStatus, lastSavedAt, persistNow, disableAndClearDraft, acceptRestored };
}
