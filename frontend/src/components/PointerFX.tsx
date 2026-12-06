import { useEffect, useRef, useState } from "react";
import { pointer } from "@/lib/pointer";

/**
 * Global Kinetic Blueprint pointer layer.
 *
 * Powers three coordinated effects from a single passive listener + rAF loop:
 *  1. Blueprint Telemetry Reticle (`.cursor-glow`) — spring-smoothed CAD crosshair
 *     that tightens onto interactive controls and pulses on click.
 *  2. Dual-Layer Card Spotlight (`[data-spotlight]`) — updates `--mx` / `--my`
 *     so `.spotlight` illuminates both the card surface and its 1px border edge.
 *  3. Magnetic Pull (`[data-magnetic]`) — subtly attracts CTAs toward the cursor.
 *
 * Disabled automatically on coarse pointers (touch/mobile) and `prefers-reduced-motion`.
 */

const MAGNET_STRENGTH = 0.28;
const MAGNET_MAX = 6;
const LERP = 0.32;

const clamp = (v: number, max: number) => Math.max(-max, Math.min(max, v));

export default function PointerFX() {
  const glowRef = useRef<HTMLDivElement>(null);
  const [enabled, setEnabled] = useState(() => {
    if (typeof window === "undefined") return false;
    return (
      window.matchMedia("(pointer: fine)").matches &&
      !window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  });

  useEffect(() => {
    const fineMq = window.matchMedia("(pointer: fine)");
    const reducedMq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setEnabled(fineMq.matches && !reducedMq.matches);
    sync();
    fineMq.addEventListener("change", sync);
    reducedMq.addEventListener("change", sync);
    return () => {
      fineMq.removeEventListener("change", sync);
      reducedMq.removeEventListener("change", sync);
    };
  }, []);

  useEffect(() => {
    const glow = glowRef.current;
    if (!enabled) {
      pointer.active = false;
      glow?.classList.remove("is-active", "is-interactive", "is-pressed");
      return;
    }

    let rafId = 0;
    let running = false;
    let x = -9999;
    let y = -9999;
    let rx = -9999;
    let ry = -9999;
    let initialized = false;
    let spotlightEl: HTMLElement | null = null;
    let magnetEl: HTMLElement | null = null;

    const tick = () => {
      if (!pointer.active) {
        running = false;
        return;
      }

      if (!initialized) {
        rx = x;
        ry = y;
        initialized = true;
      } else {
        rx += (x - rx) * LERP;
        ry += (y - ry) * LERP;
      }

      if (glow) {
        glow.style.setProperty("--cursor-x", `${rx.toFixed(1)}px`);
        glow.style.setProperty("--cursor-y", `${ry.toFixed(1)}px`);
      }

      if (spotlightEl) {
        const r = spotlightEl.getBoundingClientRect();
        if (r.width && r.height) {
          spotlightEl.style.setProperty("--mx", `${((x - r.left) / r.width) * 100}%`);
          spotlightEl.style.setProperty("--my", `${((y - r.top) / r.height) * 100}%`);
        }
      }

      if (magnetEl) {
        const r = magnetEl.getBoundingClientRect();
        const dx = clamp((x - (r.left + r.width / 2)) * MAGNET_STRENGTH, MAGNET_MAX);
        const dy = clamp((y - (r.top + r.height / 2)) * MAGNET_STRENGTH, MAGNET_MAX);
        magnetEl.style.translate = `${dx.toFixed(2)}px ${dy.toFixed(2)}px`;
      }

      if (Math.abs(x - rx) > 0.15 || Math.abs(y - ry) > 0.15) {
        rafId = requestAnimationFrame(tick);
      } else {
        running = false;
      }
    };

    const schedule = () => {
      if (!running) {
        running = true;
        rafId = requestAnimationFrame(tick);
      }
    };

    const onMove = (e: PointerEvent) => {
      x = e.clientX;
      y = e.clientY;
      pointer.x = x;
      pointer.y = y;
      pointer.active = true;

      const target = e.target as Element | null;
      spotlightEl = (target?.closest?.("[data-spotlight]") as HTMLElement) ?? null;

      const mg = (target?.closest?.("[data-magnetic]") as HTMLElement) ?? null;
      if (mg !== magnetEl) {
        if (magnetEl) magnetEl.style.translate = "";
        magnetEl = mg;
      }

      if (glow) {
        glow.classList.add("is-active");
        const isInteractive = Boolean(
          target?.closest?.(
            "button, a, summary, [role='button'], [role='tab'], [role='switch'], [role='checkbox'], input, select, textarea, [data-magnetic]"
          )
        );
        glow.classList.toggle("is-interactive", isInteractive);
      }

      schedule();
    };

    const onDown = (e: PointerEvent) => {
      onMove(e);
      glow?.classList.add("is-pressed");
    };

    const onUp = () => {
      glow?.classList.remove("is-pressed");
    };

    const hide = () => {
      pointer.active = false;
      initialized = false;
      if (glow) {
        glow.classList.remove("is-active", "is-interactive", "is-pressed");
      }
      if (magnetEl) {
        magnetEl.style.translate = "";
        magnetEl = null;
      }
      spotlightEl = null;
    };

    window.addEventListener("pointermove", onMove, { passive: true });
    window.addEventListener("pointerdown", onDown, { passive: true });
    window.addEventListener("pointerup", onUp, { passive: true });
    document.addEventListener("pointerleave", hide);
    window.addEventListener("blur", hide);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerdown", onDown);
      window.removeEventListener("pointerup", onUp);
      document.removeEventListener("pointerleave", hide);
      window.removeEventListener("blur", hide);
      hide();
    };
  }, [enabled]);

  return <div ref={glowRef} className="cursor-glow" aria-hidden="true" />;
}
