import { useEffect, useRef } from "react";
import { pointer } from "@/lib/pointer";

interface Node {
  x: number;
  y: number;
  vx: number;
  vy: number;
  hub: boolean;
}

interface SignalPulse {
  from: number;
  to: number;
  t: number;
  speed: number;
}

/**
 * Blueprint Memory Telemetry Network — nodes + distance-faded hairlines +
 * cursor synaptic links + live signal pulses traveling across edges.
 *
 * Theme-aware (`--sig-accent`), pauses when off-screen or tab hidden,
 * and renders a single crisp static frame under `prefers-reduced-motion`.
 */
export default function GeometricNetwork() {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    let reduced = motionQuery.matches;
    const AREA_PER_NODE = 15500;
    const LINK_DIST = 148;
    const CURSOR_DIST = 185;
    const SPEED = 0.24;

    let nodes: Node[] = [];
    let pulses: SignalPulse[] = [];
    let raf = 0;
    let inViewport = true;
    let pageVisible = !document.hidden;
    let rect = canvas.getBoundingClientRect();
    let colors = readColors();

    function readColors() {
      const dark = document.documentElement.classList.contains("dark");
      const scope = canvas!.closest(".sig-root") || document.documentElement;
      const raw = getComputedStyle(scope).getPropertyValue("--sig-accent").trim();
      const accent = toRgb(raw) ?? (dark ? [139, 108, 255] : [109, 59, 255]);
      return {
        node: accent,
        line: accent,
        nodeOpacity: dark ? 0.55 : 0.42,
        lineOpacity: dark ? 0.24 : 0.18,
      };
    }

    function resize() {
      const dpr = window.devicePixelRatio || 1;
      const w = canvas!.clientWidth;
      const h = canvas!.clientHeight;
      canvas!.width = Math.max(1, Math.floor(w * dpr));
      canvas!.height = Math.max(1, Math.floor(h * dpr));
      ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);
      rect = canvas!.getBoundingClientRect();

      const count = Math.min(82, Math.max(22, Math.round((w * h) / AREA_PER_NODE)));
      nodes = Array.from({ length: count }, (_, idx) => {
        const a = Math.random() * Math.PI * 2;
        const s = SPEED * (0.5 + Math.random() * 0.85);
        return {
          x: Math.random() * w,
          y: Math.random() * h,
          vx: Math.cos(a) * s,
          vy: Math.sin(a) * s,
          hub: idx % 7 === 0,
        };
      });
      pulses = [];
    }

    function stop() {
      if (raf !== 0) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
    }

    function schedule() {
      if (reduced || !inViewport || !pageVisible || raf !== 0) return;
      raf = requestAnimationFrame(draw);
    }

    function draw() {
      raf = 0;
      const w = canvas!.clientWidth;
      const h = canvas!.clientHeight;
      if (!w || !h) {
        schedule();
        return;
      }
      ctx!.clearRect(0, 0, w, h);

      if (!reduced) {
        for (const n of nodes) {
          n.x += n.vx;
          n.y += n.vy;
          if (n.x < 0 || n.x > w) n.vx = -n.vx;
          if (n.y < 0 || n.y > h) n.vy = -n.vy;
        }
      }

      const [lr, lg, lb] = colors.line;
      const [nr, ng, nb] = colors.node;
      ctx!.lineWidth = 1;

      const candidateEdges: [number, number][] = [];
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const dx = nodes[i].x - nodes[j].x;
          const dy = nodes[i].y - nodes[j].y;
          const d2 = dx * dx + dy * dy;
          if (d2 < LINK_DIST * LINK_DIST) {
            const d = Math.sqrt(d2);
            const a = (1 - d / LINK_DIST) * colors.lineOpacity;
            ctx!.strokeStyle = `rgba(${lr},${lg},${lb},${a})`;
            ctx!.beginPath();
            ctx!.moveTo(nodes[i].x, nodes[i].y);
            ctx!.lineTo(nodes[j].x, nodes[j].y);
            ctx!.stroke();
            if (d < LINK_DIST * 0.8) candidateEdges.push([i, j]);
          }
        }
      }

      // Spawn & advance subtle telemetry signal pulses along active edges
      if (!reduced && candidateEdges.length > 0 && pulses.length < 4 && Math.random() < 0.045) {
        const [a, b] = candidateEdges[Math.floor(Math.random() * candidateEdges.length)];
        const flip = Math.random() < 0.5;
        pulses.push({
          from: flip ? b : a,
          to: flip ? a : b,
          t: 0,
          speed: 0.012 + Math.random() * 0.014,
        });
      }

      if (!reduced && pulses.length > 0) {
        const alive: SignalPulse[] = [];
        for (const p of pulses) {
          p.t += p.speed;
          const u = nodes[p.from];
          const v = nodes[p.to];
          if (p.t < 1 && u && v) {
            const dx = u.x - v.x;
            const dy = u.y - v.y;
            if (dx * dx + dy * dy < LINK_DIST * LINK_DIST * 1.15) {
              const px = u.x + (v.x - u.x) * p.t;
              const py = u.y + (v.y - u.y) * p.t;
              const alpha = Math.sin(p.t * Math.PI) * 0.85;
              ctx!.fillStyle = `rgba(${nr},${ng},${nb},${alpha})`;
              ctx!.beginPath();
              ctx!.arc(px, py, 2.2, 0, Math.PI * 2);
              ctx!.fill();
              alive.push(p);
            }
          }
        }
        pulses = alive;
      }

      // Cursor synaptic links + proximity brightening
      let cx = -9999;
      let cy = -9999;
      const cursorInside = !reduced && pointer.active;
      if (cursorInside) {
        cx = pointer.x - rect.left;
        cy = pointer.y - rect.top;
        if (cx >= -40 && cx <= w + 40 && cy >= -40 && cy <= h + 40) {
          for (const n of nodes) {
            const dx = n.x - cx;
            const dy = n.y - cy;
            const d2 = dx * dx + dy * dy;
            if (d2 < CURSOR_DIST * CURSOR_DIST) {
              const d = Math.sqrt(d2);
              const t = 1 - d / CURSOR_DIST;
              ctx!.strokeStyle = `rgba(${lr},${lg},${lb},${t * colors.lineOpacity * 2.2})`;
              ctx!.beginPath();
              ctx!.moveTo(cx, cy);
              ctx!.lineTo(n.x, n.y);
              ctx!.stroke();
            }
          }
        }
      }

      // Nodes (hubs get an outer blueprint ring)
      for (const n of nodes) {
        let boost = 0;
        if (cursorInside) {
          const dx = n.x - cx;
          const dy = n.y - cy;
          const d2 = dx * dx + dy * dy;
          if (d2 < CURSOR_DIST * CURSOR_DIST) {
            boost = (1 - Math.sqrt(d2) / CURSOR_DIST) * 0.45;
          }
        }
        const alpha = Math.min(0.95, colors.nodeOpacity + boost);
        ctx!.fillStyle = `rgba(${nr},${ng},${nb},${alpha})`;
        ctx!.beginPath();
        ctx!.arc(n.x, n.y, n.hub ? 2.4 : 1.7, 0, Math.PI * 2);
        ctx!.fill();

        if (n.hub || boost > 0.22) {
          ctx!.strokeStyle = `rgba(${nr},${ng},${nb},${alpha * 0.42})`;
          ctx!.beginPath();
          ctx!.arc(n.x, n.y, n.hub ? 5.5 : 4.2, 0, Math.PI * 2);
          ctx!.stroke();
        }
      }

      schedule();
    }

    resize();
    draw();

    let resizeTimer: number | null = null;
    const onResize = () => {
      if (resizeTimer !== null) window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(() => {
        resize();
        draw();
        resizeTimer = null;
      }, 150);
    };
    window.addEventListener("resize", onResize);

    const observer = new MutationObserver(() => {
      colors = readColors();
      if (reduced || !pageVisible || !inViewport) draw();
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });

    const onVisibility = () => {
      pageVisible = !document.hidden;
      if (pageVisible) {
        resize();
        draw();
      } else {
        stop();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    const visibilityObserver = new IntersectionObserver((entries) => {
      const nextVisible = entries[0]?.isIntersecting ?? true;
      if (nextVisible === inViewport) return;
      inViewport = nextVisible;
      if (inViewport) {
        resize();
        draw();
      } else {
        stop();
      }
    }, { threshold: 0.01 });
    visibilityObserver.observe(canvas);

    const ro = new ResizeObserver(() => {
      rect = canvas!.getBoundingClientRect();
      if (reduced) draw();
    });
    ro.observe(canvas);

    const onMotionChange = () => {
      reduced = motionQuery.matches;
      if (reduced) {
        stop();
        pulses = [];
        if (pageVisible && inViewport) draw();
      } else {
        schedule();
      }
    };
    motionQuery.addEventListener("change", onMotionChange);

    return () => {
      stop();
      if (resizeTimer !== null) window.clearTimeout(resizeTimer);
      window.removeEventListener("resize", onResize);
      document.removeEventListener("visibilitychange", onVisibility);
      motionQuery.removeEventListener("change", onMotionChange);
      observer.disconnect();
      visibilityObserver.disconnect();
      ro.disconnect();
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      className="absolute inset-0 w-full h-full pointer-events-none"
      aria-hidden="true"
    />
  );
}

function toRgb(value: string): [number, number, number] | null {
  if (!value) return null;
  const v = value.trim();
  if (v.startsWith("#")) {
    const hex = v.length === 4
      ? v.slice(1).split("").map((c) => c + c).join("")
      : v.slice(1);
    if (hex.length !== 6) return null;
    const r = parseInt(hex.slice(0, 2), 16);
    const g = parseInt(hex.slice(2, 4), 16);
    const b = parseInt(hex.slice(4, 6), 16);
    if ([r, g, b].some(Number.isNaN)) return null;
    return [r, g, b];
  }
  const m = v.match(/rgba?\(([^)]+)\)/);
  if (m) {
    const parts = m[1].split(",").map((x) => parseFloat(x.trim()));
    if (parts.length >= 3 && parts.slice(0, 3).every((n) => !Number.isNaN(n))) {
      return [parts[0], parts[1], parts[2]];
    }
  }
  return null;
}
