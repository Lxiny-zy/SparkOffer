import { safeStorageGet, safeStorageRemove, safeStorageSet } from "@/lib/utils";

export interface HintState {
  stage: "none" | "hint" | "full";
  hint?: string;
  full?: string;
}

export interface ResumePendingTurn {
  version: 1;
  message: string;
  transcriptLength: number | null;
  createdAt: number;
}

export function readResumePendingTurn(key: string | null): ResumePendingTurn | null {
  if (!key) return null;
  try {
    const raw = safeStorageGet(key);
    if (!raw) return null;
    try {
      const parsed = JSON.parse(raw);
      if (parsed?.version === 1 && typeof parsed.message === "string") {
        return {
          version: 1,
          message: parsed.message,
          transcriptLength: Number.isInteger(parsed.transcriptLength) ? parsed.transcriptLength : null,
          createdAt: typeof parsed.createdAt === "number" ? parsed.createdAt : 0,
        };
      }
    } catch {
      // Legacy entries stored the answer as a plain string.
    }
    return { version: 1, message: raw, transcriptLength: null, createdAt: 0 };
  } catch {
    return null;
  }
}

export function writeResumePendingTurn(
  key: string | null,
  message: string,
  transcriptLength: number | null
): void {
  if (!key) return;
  try {
    safeStorageSet(
      key,
      JSON.stringify({
        version: 1,
        message,
        transcriptLength,
        createdAt: Date.now(),
      } satisfies ResumePendingTurn)
    );
  } catch {
    // Storage may be unavailable; the durable transcript remains the fallback.
  }
}

export function clearResumePendingTurn(key: string | null): void {
  if (!key) return;
  safeStorageRemove(key);
}
