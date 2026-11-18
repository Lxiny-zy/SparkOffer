import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { saveDrillProgress, type DrillProgressPayload } from "../../api/interview";
import { safeStorageRemove, safeStorageSet } from "@/lib/utils";
import type { HintState } from "./interviewStorage";

export type SaveStatus = "idle" | "saving" | "saved" | "error";

export function useBatchDraftSync({
  isBatchMode,
  sessionId,
  restoring,
  finished,
  draftKey,
  currentIndex,
  answers,
  hints,
}: {
  isBatchMode: boolean;
  sessionId: string | undefined;
  restoring: boolean;
  finished: boolean;
  draftKey: string | null;
  currentIndex: number;
  answers: Record<string | number, string>;
  hints: Record<string | number, HintState>;
}) {
  const [saveStatus, setSaveStatus] = useState<SaveStatus>("idle");
  const [lastSavedAt, setLastSavedAt] = useState<number | null>(null);
  const saveTimerRef = useRef<number | null>(null);
  const saveErrorShownRef = useRef(false);

  const saveSnapshotRef = useRef<{ enabled: boolean; payload: DrillProgressPayload | null }>({
    enabled: false,
    payload: null,
  });

  useEffect(() => {
    saveSnapshotRef.current = {
      enabled: isBatchMode && !!sessionId && !restoring && !finished,
      payload: { current_index: currentIndex, partial_answers: answers, hints },
    };
  }, [isBatchMode, sessionId, restoring, finished, currentIndex, answers, hints]);

  useEffect(() => {
    if (!isBatchMode || !sessionId || restoring || finished) return;
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
    saveTimerRef.current = window.setTimeout(() => {
      const payload = {
        current_index: currentIndex,
        partial_answers: answers,
        hints,
      };
      if (draftKey) {
        try {
          safeStorageSet(draftKey, JSON.stringify({ ...payload, savedAt: Date.now() }));
        } catch {
          /* quota / private mode */
        }
      }
      setSaveStatus("saving");
      saveDrillProgress(sessionId, payload)
        .then(() => {
          setSaveStatus("saved");
          setLastSavedAt(Date.now());
          saveErrorShownRef.current = false;
          if (draftKey) safeStorageRemove(draftKey);
        })
        .catch((err: unknown) => {
          console.warn("保存进度失败:", err);
          setSaveStatus("error");
          if (!saveErrorShownRef.current) {
            saveErrorShownRef.current = true;
            toast.error("云端保存失败，已在本地缓存，恢复后会自动同步");
          }
        });
    }, 400);
    return () => {
      if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
    };
  }, [currentIndex, answers, hints, sessionId, isBatchMode, restoring, finished, draftKey]);

  const flushProgress = useCallback(() => {
    const snap = saveSnapshotRef.current;
    if (!snap.enabled || !snap.payload || !sessionId) return;
    if (draftKey) {
      try {
        safeStorageSet(draftKey, JSON.stringify({ ...snap.payload, savedAt: Date.now() }));
      } catch {
        /* quota / private mode */
      }
    }
    saveDrillProgress(sessionId, snap.payload, { keepalive: true }).catch(() => {
      /* localStorage still holds it */
    });
  }, [sessionId, draftKey]);

  useEffect(() => {
    const onVisibility = () => {
      if (document.visibilityState === "hidden") flushProgress();
    };
    window.addEventListener("pagehide", flushProgress);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("pagehide", flushProgress);
      document.removeEventListener("visibilitychange", onVisibility);
      flushProgress();
    };
  }, [flushProgress]);

  const persistNow = useCallback(
    (
      idx: number,
      answersObj: Record<string | number, string>,
      hintsObj: Record<string | number, HintState>
    ) => {
      if (!isBatchMode || !sessionId || restoring || finished) return;
      const payload = { current_index: idx, partial_answers: answersObj, hints: hintsObj };
      if (draftKey) {
        try {
          safeStorageSet(draftKey, JSON.stringify({ ...payload, savedAt: Date.now() }));
        } catch {
          /* ignore */
        }
      }
      setSaveStatus("saving");
      saveDrillProgress(sessionId, payload)
        .then(() => {
          setSaveStatus("saved");
          setLastSavedAt(Date.now());
          saveErrorShownRef.current = false;
          if (draftKey) safeStorageRemove(draftKey);
        })
        .catch(() => {
          setSaveStatus("error");
          if (!saveErrorShownRef.current) {
            saveErrorShownRef.current = true;
            toast.error("云端保存失败，已在本地缓存，恢复后会自动同步");
          }
        });
    },
    [isBatchMode, sessionId, restoring, finished, draftKey]
  );

  const disableAndClearDraft = useCallback(() => {
    saveSnapshotRef.current.enabled = false;
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    if (draftKey) safeStorageRemove(draftKey);
  }, [draftKey]);

  return { saveStatus, lastSavedAt, persistNow, disableAndClearDraft };
}
