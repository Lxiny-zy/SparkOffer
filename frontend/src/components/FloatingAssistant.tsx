import { lazy, Suspense, useState, useRef, useEffect, useCallback } from "react";
import { createPortal } from "react-dom";
import { useLocation } from "react-router-dom";
import { Loader2, X } from "lucide-react";
import { cn, safeStorageGet, safeStorageSet } from "@/lib/utils";
import CatAvatar from "./CatAvatar";

const FloatingAssistantPanel = lazy(() => import("./assistant/FloatingAssistantPanel"));

const SNAP_THRESHOLD = 40;
const DRAG_THRESHOLD = 5;
const BTN_SIZE = 64;
const STORAGE_KEY = "sparkoffer.assistant.position";

interface SavedPosition {
  x: number;
  y: number;
  peeking: boolean;
}

function loadSavedPosition(): SavedPosition {
  if (typeof window === "undefined") return { x: 20, y: 0, peeking: false };
  try {
    const raw = safeStorageGet(STORAGE_KEY);
    if (!raw) return { x: 20, y: 0, peeking: false };
    const p = JSON.parse(raw);
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    return {
      x: typeof p.x === "number" ? Math.max(0, Math.min(vw - BTN_SIZE, p.x)) : 20,
      y: typeof p.y === "number" ? Math.max(0, Math.min(vh - BTN_SIZE - 60, p.y)) : 0,
      peeking: !!p.peeking,
    };
  } catch {
    return { x: 20, y: 0, peeking: false };
  }
}

function savePosition(pos: SavedPosition) {
  safeStorageSet(STORAGE_KEY, JSON.stringify(pos));
}

export default function FloatingAssistant() {
  const [isOpen, setIsOpen] = useState(false);
  const [hasActivated, setHasActivated] = useState(false);
  const [isHovered, setIsHovered] = useState(false);
  const [isMobile, setIsMobile] = useState(
    () => typeof window !== "undefined" && (window.matchMedia?.("(max-width: 767px)").matches ?? window.innerWidth < 768),
  );
  const [mobileSlot, setMobileSlot] = useState<HTMLElement | null>(() =>
    typeof document !== "undefined" ? document.getElementById("sig-mobile-assistant-slot") : null,
  );
  const [isDragging, setIsDragging] = useState(false);
  const [isPeekHovered, setIsPeekHovered] = useState(false);
  const [isPeeking, setIsPeeking] = useState(() => loadSavedPosition().peeking);
  const [btnPos, setBtnPos] = useState(() => {
    const p = loadSavedPosition();
    return { x: p.x, y: p.y };
  });
  const [pendingPrompt, setPendingPrompt] = useState<{ id: number; text: string } | null>(null);
  const promptSeqRef = useRef(0);

  const dragStartRef = useRef<{ x: number; y: number; px: number; py: number } | null>(null);
  const didDragRef = useRef(false);
  const [userMoved, setUserMoved] = useState(false);
  const location = useLocation();

  const isAnswerRoute = /^\/(interview|review|qa-arena|knowledge-training|knowledge|algorithm)(?:\/|$)/.test(location.pathname);
  const hasBottomBarRoute = /^\/(interview|qa-arena|knowledge|algorithm)(?:\/|$)/.test(location.pathname);
  const minBottomClearance = hasBottomBarRoute && !userMoved ? 92 : 16;
  const effectivePeeking = isPeeking || (isMobile && isAnswerRoute && !userMoved);

  useEffect(() => {
    const check = () => setIsMobile(window.innerWidth < 768);
    const mq = window.matchMedia?.("(max-width: 767px)");
    const onMq = (e: MediaQueryListEvent) => setIsMobile(e.matches);
    mq?.addEventListener?.("change", onMq);
    window.addEventListener("resize", check);
    return () => {
      mq?.removeEventListener?.("change", onMq);
      window.removeEventListener("resize", check);
    };
  }, []);

  useEffect(() => {
    if (!isMobile || typeof document === "undefined") return;
    const syncSlot = () => {
      const el = document.getElementById("sig-mobile-assistant-slot");
      setMobileSlot((prev) => (prev === el ? prev : el));
    };
    queueMicrotask(syncSlot);
    const observer = new MutationObserver(syncSlot);
    observer.observe(document.body, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [isMobile, location.pathname]);

  useEffect(() => {
    if (isDragging) return;
    savePosition({ x: btnPos.x, y: btnPos.y, peeking: isPeeking });
  }, [btnPos, isPeeking, isDragging]);

  useEffect(() => {
    const handle = () => {
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      setBtnPos((prev) => ({
        x: Math.max(0, Math.min(vw - BTN_SIZE, prev.x)),
        y: Math.max(0, Math.min(vh - BTN_SIZE - 60, prev.y)),
      }));
    };
    window.addEventListener("resize", handle);
    return () => window.removeEventListener("resize", handle);
  }, []);

  const openPanel = useCallback(() => {
    setHasActivated(true);
    setIsOpen(true);
  }, []);

  const closePanel = useCallback(() => {
    setIsOpen(false);
    setIsPeeking(false);
  }, []);

  const consumePendingPrompt = useCallback(() => {
    setPendingPrompt(null);
  }, []);

  useEffect(() => {
    const handleOpenEvent = (event: Event) => {
      const detail = (event as CustomEvent<{ prompt?: string }>).detail;
      const promptText = typeof detail?.prompt === "string" ? detail.prompt.trim() : "";
      setIsPeeking(false);
      setHasActivated(true);
      setIsOpen(true);
      if (promptText) {
        promptSeqRef.current += 1;
        setPendingPrompt({ id: promptSeqRef.current, text: promptText });
      }
    };
    window.addEventListener("sparkoffer:open-assistant", handleOpenEvent);
    return () => window.removeEventListener("sparkoffer:open-assistant", handleOpenEvent);
  }, []);

  const handlePointerDown = useCallback(
    (e: React.PointerEvent) => {
      (e.currentTarget as Element).setPointerCapture?.(e.pointerId);
      const startY = Math.max(minBottomClearance - 16, btnPos.y);
      dragStartRef.current = { x: btnPos.x, y: startY, px: e.clientX, py: e.clientY };
      didDragRef.current = false;
    },
    [btnPos, minBottomClearance]
  );

  const handlePointerMove = useCallback((e: React.PointerEvent) => {
    const start = dragStartRef.current;
    if (!start) return;
    const dx = e.clientX - start.px;
    const dy = e.clientY - start.py;

    if (!didDragRef.current) {
      if (Math.abs(dx) < DRAG_THRESHOLD && Math.abs(dy) < DRAG_THRESHOLD) return;
      didDragRef.current = true;
      setIsDragging(true);
    }
    e.preventDefault();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    setBtnPos({
      x: Math.max(0, Math.min(vw - BTN_SIZE, start.x - dx)),
      y: Math.max(0, Math.min(vh - BTN_SIZE - 60, start.y - dy)),
    });
  }, []);

  const handlePointerUp = useCallback((e: React.PointerEvent) => {
    const start = dragStartRef.current;
    if (!start) return;
    (e.currentTarget as Element).releasePointerCapture?.(e.pointerId);
    dragStartRef.current = null;
    const wasDrag = didDragRef.current;
    setIsDragging(false);

    if (wasDrag) {
      setUserMoved(true);
      setBtnPos((prev) => {
        if (prev.x < SNAP_THRESHOLD) {
          setIsPeeking(true);
          return { ...prev, x: 0 };
        }
        return prev;
      });
    }
  }, []);

  const handleButtonClick = useCallback(() => {
    if (didDragRef.current) {
      didDragRef.current = false;
      return;
    }
    openPanel();
  }, [openPanel]);

  const handlePeekClick = useCallback(() => {
    setIsPeeking(false);
    openPanel();
  }, [openPanel]);

  return (
    <>
      {hasActivated && (
        <Suspense
          fallback={
            isOpen ? (
              <div className="sig-root sig-card fixed inset-x-3 bottom-3 sm:left-auto sm:bottom-6 sm:right-6 z-[55] sm:w-[360px] p-4 flex items-center justify-between">
                <div className="flex items-center gap-2 text-xs text-dim">
                  <Loader2 size={14} className="animate-spin text-primary" />
                  <span>正在唤醒小鱼学姐…</span>
                </div>
                <button type="button" onClick={closePanel} className="sig-iconbtn w-7 h-7" aria-label="Close assistant">
                  <X size={14} />
                </button>
              </div>
            ) : null
          }
        >
          <FloatingAssistantPanel
            isOpen={isOpen}
            isMobile={isMobile}
            onClose={closePanel}
            pendingPrompt={pendingPrompt}
            onConsumePendingPrompt={consumePendingPrompt}
          />
        </Suspense>
      )}

      {!isOpen && isMobile && mobileSlot &&
        createPortal(
          <button
            type="button"
            onClick={handleButtonClick}
            aria-label="Open assistant"
            title="拖动我或点我聊聊～（小鱼学姐）"
            className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-full border border-[color:var(--sig-line-2)] bg-card text-xs font-medium text-text active:scale-[0.95] transition-colors hover:border-[color:var(--sig-accent)] cursor-pointer"
          >
            <CatAvatar size={20} mood="idle" className="shrink-0" />
            <span>小鱼</span>
            <span className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse-dot" />
          </button>,
          mobileSlot,
        )}

      {!isOpen && isMobile && !mobileSlot && (
        <button
          type="button"
          onClick={handlePeekClick}
          className="fixed right-0 z-40 flex items-center justify-center w-[34px] h-[48px] bg-card rounded-l-md border cursor-pointer active:scale-[0.95]"
          aria-label="Open assistant"
          title="拖动我或点我聊聊～（小鱼学姐）"
          style={{
            bottom: hasBottomBarRoute
              ? "calc(env(safe-area-inset-bottom, 0px) + 84px)"
              : "calc(env(safe-area-inset-bottom, 0px) + 20px)",
            borderColor: "var(--sig-line-2)",
            boxShadow: "0 4px 16px rgba(0,0,0,0.16)",
          }}
        >
          <CatAvatar size={26} mood="static" />
        </button>
      )}

      {!isMobile && effectivePeeking && !isOpen && (() => {
        const vh = typeof window !== "undefined" ? window.innerHeight : 800;
        const peekBottom = Math.max(0, Math.min(vh - 80, Math.max(minBottomClearance, btnPos.y + 16)));
        return (
          <button
            type="button"
            onClick={handlePeekClick}
            onMouseEnter={() => setIsPeekHovered(true)}
            onMouseLeave={() => setIsPeekHovered(false)}
            className="fixed right-0 z-40 flex items-end overflow-x-clip cursor-pointer group transition-[bottom] duration-200"
            aria-label="Open assistant"
            style={{ height: "80px", bottom: peekBottom }}
          >
            <div className="relative animate-cat-peek">
              <div
                className={cn(
                  "relative transition-all duration-300",
                  isPeekHovered ? "w-[72px] opacity-100" : "w-[48px] opacity-90"
                )}
                style={{ height: "72px" }}
              >
                {isPeekHovered && (
                  <div className="absolute -top-8 left-1/2 -translate-x-1/2 whitespace-nowrap px-2 py-1 rounded bg-primary text-primary-foreground text-[11px] font-medium animate-fade-in-up z-10">
                    点我聊聊
                  </div>
                )}
                <div
                  className="absolute inset-0 bg-card rounded-l-md border flex items-center justify-center overflow-hidden"
                  style={{ borderColor: "var(--sig-line-2)", boxShadow: "0 6px 24px rgba(0,0,0,0.16)" }}
                >
                  <div className={isPeekHovered ? "" : "animate-cat-peek-sway"}>
                    <CatAvatar
                      size={isPeekHovered ? 52 : 44}
                      mood={isPeekHovered ? "curious" : "idle"}
                      className="transition-all duration-300"
                    />
                  </div>
                </div>
              </div>
            </div>
          </button>
        );
      })()}

      {!isMobile && !isOpen && !effectivePeeking && (() => {
        const vh = typeof window !== "undefined" ? window.innerHeight : 800;
        const triggerBottom = Math.max(16, Math.min(vh - BTN_SIZE - 16, Math.max(minBottomClearance, btnPos.y + 16)));
        return (
        <button
          type="button"
          onClick={handleButtonClick}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerUp}
          onMouseEnter={() => setIsHovered(true)}
          onMouseLeave={() => setIsHovered(false)}
          className={cn(
            "fixed z-40 w-16 h-16 rounded-full",
            "flex items-center justify-center group bg-card border",
            "hover:border-[color:var(--sig-fg)]",
            isDragging ? "cursor-grabbing scale-105" : "cursor-grab",
            isMobile && "active:scale-[0.92]"
          )}
          style={{
            right: btnPos.x,
            bottom: triggerBottom,
            borderColor: "var(--sig-line-2)",
            boxShadow: isHovered ? "var(--sig-hard-shadow)" : "0 6px 20px rgba(0,0,0,0.14)",
            transition: isDragging
              ? "none"
              : "right 0.25s cubic-bezier(0.2,0,0,1), bottom 0.25s cubic-bezier(0.2,0,0,1), box-shadow 0.2s, transform 0.2s, border-color 0.2s",
            touchAction: "none",
          }}
          aria-label="Open assistant"
          title="拖动我或点我聊聊～（拖到右边缘会收起为偷看状态）"
        >
          <CatAvatar
            size={52}
            mood={isDragging ? "curious" : isHovered ? "curious" : "idle"}
            className={cn("transition-transform duration-300", isHovered ? "scale-105 -translate-y-0.5" : "")}
          />
          <span className="absolute -top-0.5 -right-0.5 w-3.5 h-3.5 rounded-full bg-primary border-2 border-card animate-pulse-dot" />
        </button>
        );
      })()}
    </>
  );
}
