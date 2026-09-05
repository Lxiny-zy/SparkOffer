import { useState, useEffect, useId, useSyncExternalStore, useRef, type PointerEvent } from "react";
import { cn } from "@/lib/utils";
import "./cat-avatar.css";

const darkListeners = new Set<() => void>();
let darkSnapshot = typeof document !== "undefined" && document.documentElement.classList.contains("dark");
if (typeof document !== "undefined") {
  new MutationObserver(() => {
    const next = document.documentElement.classList.contains("dark");
    if (next !== darkSnapshot) {
      darkSnapshot = next;
      darkListeners.forEach((fn) => fn());
    }
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
}
function subscribeDark(cb: () => void) { darkListeners.add(cb); return () => { darkListeners.delete(cb); }; }
function getDark() { return darkSnapshot; }

const motionQuery = typeof window !== "undefined" ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
function subscribeMotion(cb: () => void) { motionQuery?.addEventListener("change", cb); return () => motionQuery?.removeEventListener("change", cb); }
function getReducedMotion() { return motionQuery?.matches ?? false; }

type Mood = "idle" | "curious" | "happy" | "thinking" | "sleepy" | "static";
interface CatAvatarProps { size?: number; className?: string; mood?: Mood; gaze?: { x: number; y: number }; }

/** Layered vector mascot. Head, ears and face share a pose; eyes blink as a
 * group so highlights never float outside them. Small avatars omit fine details. */
export default function CatAvatar({ size = 48, className = "", mood = "idle", gaze = { x: 0, y: 0 } }: CatAvatarProps) {
  const uid = useId().replace(/:/g, "");
  const isDark = useSyncExternalStore(subscribeDark, getDark, () => false);
  const reducedMotion = useSyncExternalStore(subscribeMotion, getReducedMotion, () => true);
  const detailed = size > 32;
  const still = reducedMotion || mood === "static";
  const happy = mood === "happy" || mood === "static";
  const lookX = still ? 0 : Math.max(-2, Math.min(2, gaze.x));
  const lookY = still ? 0 : Math.max(-1.5, Math.min(1.5, gaze.y));
  const color = isDark ? {
    fur: "#A590DD", light: "#E5DBFF", shadow: "#7257A8", cream: "#F1E9FF", stripe: "#7656AB", innerEar: "#F0B6CE", blush: "#EEA5D4", eye: "#332B52", iris: "#7B68AA", collar: "#A0DDD3",
  } : {
    fur: "#F4B267", light: "#FFE5B7", shadow: "#D7803E", cream: "#FFF3DF", stripe: "#D98A43", innerEar: "#F4ACA7", blush: "#EC9690", eye: "#382B37", iris: "#AD795B", collar: "#7B64B3",
  };
  const fill = (name: string) => `url(#${uid}-${name})`;

  return (
    <svg width={size} height={size} viewBox="0 0 120 120" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false" className={cn("mascot", `mascot-mood-${mood}`, className)} data-motion={still ? "still" : "active"}>
      <defs>
        <radialGradient id={`${uid}-fur`} cx="32%" cy="22%" r="80%"><stop stopColor={color.light} /><stop offset="0.48" stopColor={color.fur} /><stop offset="1" stopColor={color.shadow} /></radialGradient>
        <radialGradient id={`${uid}-cream`} cx="40%" cy="15%" r="85%"><stop stopColor="#FFFFFF" /><stop offset="1" stopColor={color.cream} /></radialGradient>
        <linearGradient id={`${uid}-ear`} x2="0" y2="1"><stop stopColor={color.innerEar} /><stop offset="1" stopColor={color.cream} /></linearGradient>
        <radialGradient id={`${uid}-eye`} cx="50%" cy="90%" r="90%"><stop stopColor={color.iris} /><stop offset="0.55" stopColor={color.eye} /><stop offset="1" stopColor="#241F30" /></radialGradient>
        <radialGradient id={`${uid}-blush`}><stop stopColor={color.blush} stopOpacity="0.7" /><stop offset="1" stopColor={color.blush} stopOpacity="0" /></radialGradient>
      </defs>

      {detailed && <ellipse cx="61" cy="112" rx="33" ry="4" fill={color.shadow} opacity="0.12" />}
      <g className="mascot-body">
        <g className="mascot-tail"><path d="M80 98C104 104 111 84 106 73C102 65 97 69 99 75" stroke={color.shadow} strokeWidth="12" strokeLinecap="round" /><path d="M81 95C101 102 108 84 104 74C102 70 100 70 100 73" stroke={fill("fur")} strokeWidth="9" strokeLinecap="round" />{detailed && <path d="M103 86L109 88M98 95L102 100" stroke={color.stripe} strokeWidth="3.5" strokeLinecap="round" opacity="0.7" />}</g>
        <path d="M39 73C31 80 28 94 31 104C36 114 82 114 88 104C90 94 86 79 80 74Z" fill={fill("fur")} />
        <ellipse cx="59" cy="94" rx="17" ry="16" fill={fill("cream")} />
        <ellipse cx="42" cy="108" rx="12" ry="5" fill={fill("cream")} /><ellipse cx="76" cy="108" rx="12" ry="5" fill={fill("cream")} />
        {detailed && <g stroke={color.shadow} strokeWidth="1" strokeLinecap="round" opacity="0.35"><path d="M38 108V111M43 109V112M73 109V112M78 108V111" /></g>}
        <path d="M37 78Q59 88 82 78" stroke={color.collar} strokeWidth="5" strokeLinecap="round" />
        {detailed && <g><circle cx="60" cy="86" r="5" fill="#FFD878" stroke="#D8A646" strokeWidth="0.8" /><path d="M60 82.8L60.9 85.1L63.2 86L60.9 86.9L60 89.2L59.1 86.9L56.8 86L59.1 85.1Z" fill="#AD7633" /></g>}
        <g className="mascot-paw-left"><path d="M36 84C28 88 31 103 37 104C44 105 45 92 43 87" fill={fill("fur")} /><ellipse cx="37" cy="100" rx="5" ry="4" fill={color.cream} /></g>
      </g>

      <g className="mascot-head-look" transform={`rotate(${lookX * 0.65} 60 75)`}>
        <g className="mascot-head">
          <g className="mascot-ear-left"><path d="M22 43C17 32 15 11 22 10C29 9 42 24 44 30Z" fill={fill("fur")} /><path d="M25 33C22 27 21 18 24 17C27 17 33 24 36 29Z" fill={fill("ear")} /></g>
          <g className="mascot-ear-right"><path d="M78 29C82 22 93 9 98 11C104 14 102 33 97 44Z" fill={fill("fur")} /><path d="M85 29C89 23 94 18 96 18C99 21 96 30 95 34Z" fill={fill("ear")} /></g>
          <path d="M34 24Q42 14 47 20Q53 12 59 20Q63 16 68 21" fill={color.fur} />
          <path d="M59 21C35 19 21 30 19 46C17 50 13 54 14 57L18 59L14 63L20 66C23 80 38 85 59 86C80 86 96 80 100 67L107 63L102 59L105 55L100 50C100 32 84 20 59 21Z" fill={fill("fur")} />
          {detailed && <><path d="M31 33C36 27 44 25 49 25" stroke="white" strokeWidth="2.5" strokeLinecap="round" opacity="0.3" /><path d="M52 24L54 32M60 23V33M68 24L66 32" stroke={color.stripe} strokeWidth="3.5" strokeLinecap="round" opacity="0.5" /><path d="M21 50L28 52M20 58L27 59M99 50L92 52M100 58L93 59" stroke={color.stripe} strokeWidth="2.8" strokeLinecap="round" opacity="0.45" /></>}
          <path d="M29 63C30 55 43 53 51 57Q60 61 68 57C78 52 89 56 90 64C92 75 76 81 60 81C43 81 27 75 29 63Z" fill={fill("cream")} opacity="0.96" />
          <g className="mascot-face-look" transform={`translate(${lookX * 0.4} ${lookY * 0.3})`}>
            {[42, 78].map((x) => <g key={x}>{happy ? <path d={`M${x - 7} 51Q${x} 42 ${x + 7} 51`} stroke={color.eye} strokeWidth="3.5" strokeLinecap="round" /> : mood === "sleepy" ? <path d={`M${x - 7} 50Q${x} 56 ${x + 7} 50`} stroke={color.eye} strokeWidth="2.8" strokeLinecap="round" /> : <g className="mascot-eye" style={{ transformOrigin: `${x}px 50px` }}><ellipse cx={x} cy="50" rx={mood === "curious" ? 10 : 9} ry={mood === "curious" ? 12 : 10.5} fill={fill("eye")} /><g transform={`translate(${lookX + (mood === "thinking" ? -1 : 0)} ${lookY})`}><ellipse cx={x} cy="51" rx="5.8" ry="7.8" fill={color.eye} /><ellipse cx={x - 3} cy="46.5" rx="3.1" ry="3.6" fill="white" /><circle cx={x + 3.5} cy="54" r="1.5" fill="white" opacity="0.85" /></g></g>}</g>)}
            {mood === "thinking" && <path d="M70 36Q76 33 83 36" stroke={color.stripe} strokeWidth="2" strokeLinecap="round" />}
            <ellipse cx="29" cy="62" rx="10" ry="6" fill={fill("blush")} /><ellipse cx="91" cy="62" rx="10" ry="6" fill={fill("blush")} />
            <path d="M56 62Q56 60 60 61Q64 60 64 62Q63 64 60 66Q57 64 56 62Z" fill="#C67982" /><path d="M60 65V68M52 68Q56 73 60 68Q64 73 68 68" stroke="#A46570" strokeWidth="1.6" strokeLinecap="round" />
            {mood === "happy" && <path d="M56 71Q60 81 64 71Q60 74 56 71Z" fill="#E8A0AC" />}
            {detailed && <g stroke={color.shadow} strokeWidth="1" strokeLinecap="round" opacity="0.5"><path d="M17 63L30 65M18 70L30 68M90 65L103 63M90 68L102 70" /></g>}
          </g>
        </g>
      </g>
      <g className="mascot-paw-right"><path d="M80 84C90 86 90 101 82 104C76 105 74 90 77 87Z" fill={fill("fur")} /><ellipse cx="82" cy="100" rx="5" ry="4" fill={color.cream} />{mood === "happy" && detailed && <g fill={color.innerEar}><ellipse cx="82" cy="95" rx="3" ry="3.5" /><circle cx="79" cy="90" r="1.2" /><circle cx="82" cy="89" r="1.2" /><circle cx="85" cy="90" r="1.2" /></g>}</g>
      {mood === "happy" && detailed && <g className="mascot-sparkle" fill={color.innerEar}><path d="M106 29C99 22 105 18 109 22C114 18 119 24 106 29Z" /><path d="M10 35L11.5 39L15 40.5L11.5 42L10 46L8.5 42L5 40.5L8.5 39Z" fill="#EBC16E" /></g>}
    </svg>
  );
}

interface CatCompanionProps { size?: number; className?: string; mood?: Mood; label?: string; }
export function CatCompanion({ size = 112, className = "", mood = "idle", label = "摸摸小鱼" }: CatCompanionProps) {
  const [gaze, setGaze] = useState({ x: 0, y: 0 });
  const [petted, setPetted] = useState(false);
  const resetTimer = useRef<number | null>(null);
  useEffect(() => () => { if (resetTimer.current !== null) window.clearTimeout(resetTimer.current); }, []);
  const handlePointerMove = (event: PointerEvent<HTMLButtonElement>) => {
    if (event.pointerType !== "mouse" || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const rect = event.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    setGaze({ x: ((event.clientX - rect.left) / rect.width - 0.5) * 4, y: ((event.clientY - rect.top) / rect.height - 0.5) * 3 });
  };
  const pet = () => {
    if (resetTimer.current !== null) window.clearTimeout(resetTimer.current);
    setPetted(true); setGaze({ x: 0, y: 0 });
    resetTimer.current = window.setTimeout(() => setPetted(false), 1600);
  };
  return <div className={cn("cat-companion", className)}><button type="button" className="cat-companion-button" aria-label={label} onClick={pet} onPointerMove={handlePointerMove} onPointerLeave={() => setGaze({ x: 0, y: 0 })}><CatAvatar size={size} mood={petted ? "happy" : mood} gaze={gaze} /></button><span className={cn("cat-companion-message", !petted && "is-hidden")} role="status" aria-live="polite" aria-atomic="true">{petted ? "喵～一起加油！" : ""}</span></div>;
}
