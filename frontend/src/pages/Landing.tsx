import { useEffect, useRef, useState } from "react";
import type { CSSProperties, RefObject } from "react";
import { useNavigate } from "react-router-dom";
import {
  Sun, Moon, ArrowRight, ArrowDown, Compass, Radar, ChartLine, GitFork, User, Flame,
  BarChart3, BookOpen, ShieldCheck, RotateCcw, Heart,
} from "lucide-react";
import CatAvatar from "@/components/CatAvatar";
import GeometricNetwork from "@/components/GeometricNetwork";
import {
  InteractiveSandbox,
  CoachSkillsShowcase,
  EngineeringSection,
} from "@/features/landing/LandingShowcase";
import {
  InteractiveScenesExplorer,
  ArchitectureBlueprint,
} from "@/features/landing/LandingExtraSections";
import { scrollToElement } from "@/lib/utils";
import { useTheme } from "@/lib/theme";

/* ─────────────────────────────────────────────────────────────
   访客首页 · 设计假设（sig 系统内深化，不引入新设计语言）
   - 内容源：以代码为准 —— Home MODE_CARDS 四训练模式 + Sidebar 导航
     （算法竞技场 / 问答演练场 / 数据观测页），场景命名与产品内一致
   - 两个签名可视化：闭环信号流（The Loop）、三层上下文堆叠（Context Stack）
   - 滚动 reveal 用 .sig-reveal + IntersectionObserver；动效尊重 prefers-reduced-motion
   ───────────────────────────────────────────────────────────── */

const SPECS = [
  { k: "Hybrid RAG", v: "Qdrant+BM25" },
  { k: "长期画像", v: "Mem0 风格" },
  { k: "教练技能", v: "7 Skills" },
  { k: "自动化契约", v: "1,843" },
];

const TICKER = [
  "三层上下文融合", "Mem0 风格画像合并", "SM-2 间隔复习", "Dense + BM25 RRF",
  "7 个内置教练技能", "5 类 Claim 压力追问", "三层 JD 缺口拆解", "幂等租约与零 LLM 回放",
  "Shared-Seed Copy-on-Write", "Qdrant on-disk + int8", "证据分离与用户质疑", "1,843 项自动化契约",
];

/* ── 闭环节点 ── */
const LOOP_NODES = [
  { label: "训练作答", sub: "六种场景任选" },
  { label: "LLM 评估", sub: "逐题评分 + 薄弱点" },
  { label: "画像更新", sub: "ADD / UPDATE / IMPROVE" },
  { label: "向量入库", sub: "洞察语义化存储" },
  { label: "SM-2 调度", sub: "按遗忘曲线排复习" },
  { label: "精准出题", sub: "命中当前薄弱点" },
];

const LOOP_CAPTIONS = [
  "作答被完整记录 —— 不只是对错，还有你的表达方式",
  "AI 逐题评分，提取本轮暴露的薄弱点与错误模式",
  "Mem0 风格合并进长期画像：新发现不是堆叠，是精炼",
  "洞察向量化入库，带时间衰减的语义检索随时召回",
  "SM-2 间隔重复：薄弱点按遗忘曲线自动安排复习",
  "下一轮出题融合全部历史 —— 每道题都有出处",
  "记忆回流 · 练得越多，AI 越懂你",
];

/* ── 三层上下文（视觉顺序：L3 顶 → L1 底）── */
const LAYERS = [
  {
    tag: "LAYER 3", name: "长期画像",
    desc: "跨会话累积的「你」：各领域强弱项、思维模式、表达习惯。Mem0 风格 ADD / UPDATE / IMPROVE 智能合并，几十轮训练后画像依然精炼。",
    src: ["画像档案", "向量记忆", "时间衰减检索"],
  },
  {
    tag: "LAYER 2", name: "领域掌握度",
    desc: "评分输入来自 LLM 评估，0-100 掌握度更新走确定性算法（难度/5 × 得分/10 加权）。掌握度决定难度带：概念辨析、场景应用、系统设计。",
    src: ["掌握度算法", "历史薄弱点", "SM-2 到期项"],
  },
  {
    tag: "LAYER 1", name: "会话上下文",
    desc: "本轮训练的即时输入：简历与 JD 解析、知识库 RAG 检索、最近 20 题语义去重 —— 不重复、不跑题。",
    src: ["简历 / JD", "知识库 RAG", "近题去重"],
  },
];

const LAYER_OUTPUT = {
  name: "融合出题",
  desc: "三层上下文融合后进入对应引擎 —— 简历面试由 LangGraph 状态机驱动，专项与岗位训练走异步流水线；命中你的薄弱点，引用你的知识库，避开你刚练过的题。",
};

/* ── 可观测成长 ── */
const OBSERVABILITY = [
  { icon: Radar, title: "掌握度雷达", desc: "各领域 0-100 一眼横评" },
  { icon: ChartLine, title: "成长趋势", desc: "每一轮训练后的掌握度曲线" },
  { icon: GitFork, title: "能力星图", desc: "题目与知识点的关联图谱" },
  { icon: User, title: "长期画像", desc: "思维模式 · 表达习惯 · 习惯性问题" },
  { icon: Flame, title: "高频错题", desc: "反复出错的考点热区" },
  { icon: BarChart3, title: "RAG 仪表盘", desc: "检索质量在线指标可观测" },
];

/* ── hooks ── */

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState(
    () => typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  );
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const on = () => setReduced(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return reduced;
}

function useInView<T extends HTMLElement>(threshold = 0.25): [RefObject<T | null>, boolean] {
  const ref = useRef<T | null>(null);
  const [inView, setInView] = useState(
    () => typeof window === "undefined" || !("IntersectionObserver" in window),
  );
  useEffect(() => {
    const el = ref.current;
    if (!el || !("IntersectionObserver" in window)) return;
    const ob = new IntersectionObserver(([e]) => setInView(e.isIntersecting), { threshold });
    ob.observe(el);
    return () => ob.disconnect();
  }, [threshold]);
  return [ref, inView];
}

/** 给页面上所有 .sig-reveal 挂一次性 scroll-reveal（进入视口加 .sig-in 后停止观察）。 */
function useScrollReveal() {
  useEffect(() => {
    const els = Array.from(document.querySelectorAll<HTMLElement>(".sig-reveal"));
    if (!("IntersectionObserver" in window)) {
      els.forEach((el) => el.classList.add("sig-in"));
      return;
    }
    const ob = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) { e.target.classList.add("sig-in"); ob.unobserve(e.target); }
        }
      },
      { threshold: 0.15, rootMargin: "0px 0px -40px 0px" },
    );
    els.forEach((el) => ob.observe(el));
    return () => ob.disconnect();
  }, []);
}

/** 顶部滚动进度条：监听 scroll，0..1 写入 ref（不触发重渲染）。 */
function useScrollProgress(ref: RefObject<HTMLSpanElement | null>) {
  useEffect(() => {
    let raf = 0;
    const update = () => {
      raf = 0;
      const doc = document.documentElement;
      const max = doc.scrollHeight - window.innerHeight;
      const ratio = max > 0 ? Math.min(1, window.scrollY / max) : 0;
      if (ref.current) ref.current.style.transform = `scaleX(${ratio})`;
    };
    const onScroll = () => { if (raf === 0) raf = requestAnimationFrame(update); };
    window.addEventListener("scroll", onScroll, { passive: true });
    update();
    return () => {
      window.removeEventListener("scroll", onScroll);
      if (raf !== 0) cancelAnimationFrame(raf);
    };
  }, [ref]);
}
/* ── 闭环信号流 ──
   phase 0..11：偶数 = 节点点亮驻留（0,2,…,10 → 节点 0-5），奇数 = 连接线通流
   （1,3,…,9 → conn 0-4），11 = 回环虚线（右→左），之后清零重来。 */
const NODE_MS = 1100, CONN_MS = 700, RETURN_MS = 1400;
const CONN_VAR = { "--sig-flow-ms": `${CONN_MS}ms` } as CSSProperties;
const RETURN_VAR = { "--sig-flow-ms": `${RETURN_MS}ms` } as CSSProperties;

function LoopViz() {
  const reduced = usePrefersReducedMotion();
  const [ref, inView] = useInView<HTMLDivElement>(0.3);
  const [phase, setPhase] = useState(0);
  const running = inView && !reduced;

  useEffect(() => {
    if (!running) return;
    const ms = phase === 11 ? RETURN_MS : phase % 2 ? CONN_MS : NODE_MS;
    const t = setTimeout(() => setPhase((p) => (p >= 11 ? 0 : p + 1)), ms);
    return () => clearTimeout(t);
  }, [phase, running]);

  const nodeOn = (i: number) => (reduced ? true : phase >= i * 2);
  const connCls = (i: number) => {
    if (reduced) return "sig-done";
    if (phase === i * 2 + 1) return "sig-flow";
    return phase > i * 2 + 1 ? "sig-done" : "";
  };
  const caption = LOOP_CAPTIONS[reduced ? 6 : phase === 11 ? 6 : Math.floor(phase / 2)];

  return (
    <div ref={ref}>
      {/* 桌面：横排 6 节点 + 回环线 */}
      <div className="hidden md:block">
        <div className="flex items-stretch">
          {LOOP_NODES.map((n, i) => (
            <div key={n.label} className="contents">
              {i > 0 && (
                <div className={`sig-loop-conn self-center w-6 lg:w-10 shrink-0 ${connCls(i - 1)}`} style={CONN_VAR}>
                  <i />
                </div>
              )}
              <div className={`sig-loop-node flex-1 min-w-0 p-3.5 lg:p-4 ${nodeOn(i) ? "sig-on" : ""}`}>
                <div className="sig-loop-idx sig-mono text-[11px] text-[color:var(--sig-faint)]">
                  {String(i + 1).padStart(2, "0")}
                </div>
                <div className="mt-2 text-[13px] lg:text-sm font-semibold tracking-[-0.01em]">{n.label}</div>
                <div className="mt-1 text-[11px] leading-snug text-[color:var(--sig-dim)] hidden lg:block">{n.sub}</div>
              </div>
            </div>
          ))}
        </div>
        <div className={`sig-loop-return mt-6 ${!reduced && phase === 11 ? "sig-flow" : ""}`} style={RETURN_VAR}>
          <i />
        </div>
        <div className="mt-2.5 flex items-center justify-between sig-kicker">
          <span>Memory Writeback</span>
          <span className="flex items-center gap-1.5"><RotateCcw size={11} aria-hidden="true" /> 洞察回流 — 下一轮出题携带全部历史</span>
        </div>
      </div>

      {/* 移动端：纵排 */}
      <div className="md:hidden">
        {LOOP_NODES.map((n, i) => (
          <div key={n.label}>
            {i > 0 && (
              <div className="flex justify-center">
                <div className={`sig-loop-conn-v ${connCls(i - 1)}`} style={CONN_VAR}><i /></div>
              </div>
            )}
            <div className={`sig-loop-node p-4 ${nodeOn(i) ? "sig-on" : ""}`}>
              <div className="flex items-baseline gap-3">
                <span className="sig-loop-idx sig-mono text-[11px] text-[color:var(--sig-faint)]">
                  {String(i + 1).padStart(2, "0")}
                </span>
                <span className="text-sm font-semibold">{n.label}</span>
              </div>
              <div className="mt-1 pl-8 text-[11.5px] text-[color:var(--sig-dim)]">{n.sub}</div>
            </div>
          </div>
        ))}
        <div className="mt-3 sig-kicker flex items-center justify-center gap-1.5"><RotateCcw size={11} aria-hidden="true" /> 洞察回流至下一轮出题</div>
      </div>

      {/* 实时说明行 */}
      <div className="mt-5 min-h-6 sig-mono text-[12px] md:text-[12.5px] text-[color:var(--sig-accent)]">
        <span className="text-[color:var(--sig-faint)]">// </span>{caption}
      </div>
    </div>
  );
}

/* ── 三层上下文堆叠 ── 自动轮播 L1→L2→L3→融合输出；hover 可锁定任一层 */
const STACK_SEQ = [2, 1, 0, 3]; // 视觉自底向上聚合，最后输出

function ContextStack() {
  const reduced = usePrefersReducedMotion();
  const [ref, inView] = useInView<HTMLDivElement>(0.3);
  const [step, setStep] = useState(0);
  const [hold, setHold] = useState<number | null>(null);

  useEffect(() => {
    if (reduced || !inView || hold !== null) return;
    const t = setTimeout(() => setStep((s) => (s + 1) % STACK_SEQ.length), 2600);
    return () => clearTimeout(t);
  }, [step, reduced, inView, hold]);

  const active = reduced ? 3 : hold ?? STACK_SEQ[step];
  const layerOn = (i: number) => active === i || active === 3;
  const detail = active === 3 ? null : LAYERS[active];

  return (
    <div ref={ref} className="grid grid-cols-1 lg:grid-cols-12 gap-8 lg:gap-10" onPointerLeave={() => setHold(null)}>
      {/* 左：堆叠可视化 */}
      <div className="lg:col-span-6 flex flex-col gap-2.5">
        {LAYERS.map((l, i) => (
          <div
            key={l.tag}
            className={`sig-stack-layer p-4 md:p-5 ${layerOn(i) ? "sig-on" : ""}`}
            onPointerEnter={() => setHold(i)}
          >
            <div className="flex items-baseline justify-between gap-4">
              <span className="text-sm md:text-[15px] font-semibold tracking-[-0.01em]">{l.name}</span>
              <span className="sig-kicker">{l.tag}</span>
            </div>
            <p className="lg:hidden mt-1.5 text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">{l.desc}</p>
          </div>
        ))}
        <div className="flex justify-center py-0.5">
          <ArrowDown size={15} className={active === 3 ? "text-[color:var(--sig-accent)]" : "text-[color:var(--sig-faint)]"} />
        </div>
        <div
          className={`sig-stack-layer p-4 md:p-5 ${active === 3 ? "sig-on" : ""}`}
          onPointerEnter={() => setHold(3)}
        >
          <div className="flex items-baseline justify-between gap-4">
            <span className="text-sm md:text-[15px] font-semibold tracking-[-0.01em]">{LAYER_OUTPUT.name}</span>
            <span className="sig-kicker">LangGraph / Pipeline</span>
          </div>
          <p className="lg:hidden mt-1.5 text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">{LAYER_OUTPUT.desc}</p>
        </div>
      </div>

      {/* 右：当前层详情（桌面） */}
      <div className="hidden lg:block lg:col-span-6">
        <div className="lg:sticky lg:top-10 min-h-[220px]">
          <div className="sig-kicker">{detail ? detail.tag : "OUTPUT"}</div>
          <h3 className="mt-3 text-xl font-semibold tracking-[-0.01em]">
            {detail ? detail.name : LAYER_OUTPUT.name}<span className="sig-accent-c">.</span>
          </h3>
          <p className="mt-3 max-w-md text-sm leading-relaxed text-[color:var(--sig-dim)]">
            {detail ? detail.desc : LAYER_OUTPUT.desc}
          </p>
          {detail && (
            <div className="mt-5 flex flex-wrap gap-2">
              {detail.src.map((s) => (
                <span key={s} className="sig-badge sig-badge-accent sig-mono">{s}</span>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export default function Landing() {
  const navigate = useNavigate();
  const [theme, setTheme] = useTheme();

  useScrollReveal();
  const progressRef = useRef<HTMLSpanElement>(null);
  useScrollProgress(progressRef);

  return (
    <div className="sig-root min-h-screen relative overflow-x-clip">
      {/* 顶部滚动进度 */}
      <div className="sig-scrollbar" aria-hidden="true"><span ref={progressRef} /></div>
      {/* Blueprint grid */}
      <div className="sig-grid fixed inset-0 pointer-events-none" aria-hidden />

      <div className="sig-hr" />

      {/* Header */}
      <header className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 h-16 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 sm:gap-3 shrink-0 min-w-0">
          <CatAvatar size={24} mood="static" />
          <span className="sig-display text-[16px] sm:text-[17px] tracking-[-0.03em]">SparkOffer</span>
          <span className="hidden lg:block sig-vr h-4" />
          <span className="hidden lg:block sig-kicker">AI Mock Interview</span>
        </div>
        <nav className="hidden md:flex items-center gap-5 lg:gap-7" aria-label="页面导航">
          {[
            { id: "loop", label: "闭环" },
            { id: "showcase", label: "页内预览" },
            { id: "skills", label: "教练技能" },
            { id: "architecture", label: "架构蓝图" },
            { id: "engineering", label: "工程底座" },
          ].map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => scrollToElement(document.getElementById(item.id))}
              className="sig-navlink sig-mono text-[12px] tracking-[0.08em] cursor-pointer whitespace-nowrap"
            >
              {item.label}
            </button>
          ))}
        </nav>
        <div className="flex items-center gap-1.5 sm:gap-3 shrink-0">
          <button
            type="button"
            onClick={() => navigate("/demo")}
            className="sig-btn sig-mono text-[11px] sm:text-[11.5px] py-1 sm:py-1.5 px-2 sm:px-3 cursor-pointer whitespace-nowrap"
          >
            <Compass size={13} className="hidden sm:inline-block text-[color:var(--sig-accent)]" aria-hidden="true" />
            Demo 展厅
          </button>
          <button type="button" onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))} className="sig-iconbtn shrink-0" aria-label="toggle theme">
            {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
          </button>
          <button type="button" onClick={() => navigate("/login")} className="sig-navlink sig-mono text-[12px] sm:text-[12.5px] uppercase tracking-[0.08em] sm:tracking-[0.14em] px-1 cursor-pointer whitespace-nowrap">
            登录
          </button>
        </div>
      </header>

      <div className="sig-hr" />

      {/* Hero */}
      <section className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 pt-12 sm:pt-16 md:pt-28 pb-14 sm:pb-16 md:pb-24">
        <div className="sig-landing-field hidden lg:block" aria-hidden="true">
          <GeometricNetwork />
          <span className="sig-mono">MEMORY FIELD / LIVE</span>
        </div>
        <div className="relative grid grid-cols-1 lg:grid-cols-12 gap-12 lg:gap-8">
          <div className="lg:col-span-8">
            <div className="sig-kicker sig-rise" style={{ animationDelay: "0.05s" }}>
              // 自适应面试训练系统
            </div>
            <h1 className="sig-display mt-6 text-[clamp(2.75rem,8.5vw,6.5rem)]">
              <span className="sig-linemask"><span style={{ animationDelay: "0.05s" }}>越练越懂你的</span></span>
              <span className="sig-linemask"><span style={{ animationDelay: "0.18s" }}>AI 面试<span className="sig-accent-c">教练.</span></span></span>
            </h1>
            <p className="sig-rise mt-8 max-w-xl text-[15px] md:text-base leading-relaxed text-[color:var(--sig-dim)]" style={{ animationDelay: "0.35s" }}>
              不是一次性问答，而是跨会话的训练闭环 —— 作答、评估、画像更新、复习调度自动完成。
              你练得越多，AI 越懂你；下一道题，永远来自你此刻真实的薄弱点。
            </p>
            <div className="sig-rise mt-10 flex flex-col sm:flex-row flex-wrap items-stretch sm:items-center gap-3" style={{ animationDelay: "0.45s" }}>
              <button
                type="button"
                data-magnetic
                onClick={() => navigate("/demo")}
                className="sig-cta btn-sheen magnetic justify-center cursor-pointer"
              >
                <Compass size={15} aria-hidden="true" />
                免登录进入 Demo 展厅 <ArrowRight size={16} />
              </button>
              <button
                type="button"
                onClick={() => navigate("/login")}
                className="sig-cta-ghost justify-center cursor-pointer"
              >
                账号登录 <ArrowRight size={14} />
              </button>
              <button
                type="button"
                onClick={() => scrollToElement(document.getElementById("showcase"))}
                className="sig-cta-ghost justify-center cursor-pointer"
              >
                页内快速预览 <ArrowDown size={15} />
              </button>
            </div>
          </div>

          {/* Spec sheet */}
          <div className="lg:col-span-4 sig-rise" style={{ animationDelay: "0.55s" }}>
            <div data-spotlight className="sig-spec-panel spotlight">
            <div className="sig-kicker mb-4">规格 / SPEC</div>
            <div className="sig-hr" />
            {SPECS.map((s) => (
              <div key={s.k} className="sig-spec-item">
                <div className="flex items-baseline justify-between gap-3 py-4">
                  <span className="sig-kicker whitespace-nowrap">{s.k}</span>
                  <span className="sig-num text-xl md:text-2xl font-semibold whitespace-nowrap shrink-0">{s.v}</span>
                </div>
                <div className="sig-hr" />
              </div>
            ))}
            </div>
          </div>
        </div>
      </section>

      <div className="sig-hr" />

      {/* Ticker */}
      <div className="sig-ticker relative z-10 py-3.5">
        <div className="sig-ticker-track sig-kicker">
          {[...TICKER, ...TICKER].map((t, i) => (
            <span key={i} className="flex items-center gap-2.5">
              <span className="sig-accent-c">/</span>
              {t}
            </span>
          ))}
        </div>
      </div>

      <div className="sig-hr" />

      {/* The Loop */}
      <section id="loop" className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal flex items-end justify-between mb-4">
          <h2 className="sig-display text-[clamp(1.75rem,4vw,3rem)]">每次训练都被记住<span className="sig-accent-c">.</span></h2>
          <span className="sig-kicker hidden md:block">闭环 / The Loop</span>
        </div>
        <p className="sig-reveal max-w-2xl mb-10 text-sm md:text-[15px] leading-relaxed text-[color:var(--sig-dim)]" style={{ transitionDelay: "80ms" }}>
          市面上的面试工具大多「答完即结束」。SparkOffer 把每一次训练变成一次可累积的能力建模 ——
          六个环节自动流转，洞察回流到下一轮出题。
        </p>
        <div className="sig-reveal" style={{ transitionDelay: "160ms" }}>
          <LoopViz />
        </div>
      </section>

      <div className="sig-hr" />

      {/* Three-layer context */}
      <section className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal flex items-end justify-between mb-4">
          <h2 className="sig-display text-[clamp(1.75rem,4vw,3rem)]">出题前，先读懂你<span className="sig-accent-c">.</span></h2>
          <span className="sig-kicker hidden md:block">三层上下文 / Context</span>
        </div>
        <p className="sig-reveal max-w-2xl mb-10 text-sm md:text-[15px] leading-relaxed text-[color:var(--sig-dim)]" style={{ transitionDelay: "80ms" }}>
          不是从固定题库随机抽题。每一轮提问前，三层信息被同时读取、融合注入工作流。
        </p>
        <div className="sig-reveal" style={{ transitionDelay: "160ms" }}>
          <ContextStack />
        </div>
      </section>

      <div className="sig-hr" />

      {/* Interactive sandbox — zero-backend static snapshot */}
      <section id="showcase" className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal flex flex-wrap items-end justify-between gap-4 mb-4">
          <h2 className="sig-display text-[clamp(1.75rem,4vw,3rem)]">免登录，先看核心体验<span className="sig-accent-c">.</span></h2>
          <button
            type="button"
            onClick={() => navigate("/demo")}
            className="sig-btn sig-mono text-[12px] cursor-pointer"
          >
            打开完整 6 展台 Demo 展厅 (/demo) <ArrowRight size={14} aria-hidden="true" />
          </button>
        </div>
        <p className="sig-reveal max-w-2xl mb-10 text-sm md:text-[15px] leading-relaxed text-[color:var(--sig-dim)]" style={{ transitionDelay: "80ms" }}>
          用脱敏示例快照直接点开最具代表性的三条交互链路；想体验完整自路由侧边栏工作台（含知识卡片翻面、掌握度雷达与 2C2G 运维诊断），可一键进入独立 Demo 展厅。
        </p>
        <div className="sig-reveal" style={{ transitionDelay: "140ms" }}>
          <InteractiveSandbox
            onTryLogin={() => navigate("/login")}
            onOpenDemo={(subPath) => navigate(subPath)}
          />
        </div>
      </section>

      <div className="sig-hr" />

      {/* 7 Built-in Coach Skills */}
      <section id="skills" className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal flex items-end justify-between mb-4">
          <h2 className="sig-display text-[clamp(1.75rem,4vw,3rem)]">7 个内置教练技能<span className="sig-accent-c">.</span></h2>
          <span className="sig-kicker hidden md:block">渐进披露 / Coach Skills</span>
        </div>
        <p className="sig-reveal max-w-2xl mb-10 text-sm md:text-[15px] leading-relaxed text-[color:var(--sig-dim)]" style={{ transitionDelay: "80ms" }}>
          悬浮侧栏采用单 Agent + 19 个工具，而非重型多 Agent。7 个内置技能按需渐进加载，先读技能指南，再并发受限地调用只读工具取证，最后按需加载细则文档。
        </p>
        <div className="sig-reveal" style={{ transitionDelay: "140ms" }}>
          <CoachSkillsShowcase />
        </div>
      </section>

      <div className="sig-hr" />

      {/* Training scenes — interactive expandable blueprint index */}
      <section className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal flex items-end justify-between mb-4">
          <h2 className="sig-display text-[clamp(1.75rem,4vw,3rem)]">六种训练场景<span className="sig-accent-c">.</span></h2>
          <span className="sig-kicker hidden md:block">点击展开蓝图 / Arenas</span>
        </div>
        <p className="sig-reveal max-w-2xl mb-10 text-sm md:text-[15px] leading-relaxed text-[color:var(--sig-dim)]" style={{ transitionDelay: "80ms" }}>
          点击任意场景展开输入源、执行引擎与闭环产出，并可直接跳转到 Demo 展厅的对应子路由。
        </p>
        <div className="sig-reveal" style={{ transitionDelay: "140ms" }}>
          <InteractiveScenesExplorer onOpenDemo={(subPath) => navigate(subPath)} />
        </div>
      </section>

      <div className="sig-hr" />

      {/* Architecture blueprint */}
      <section id="architecture" className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal flex items-end justify-between mb-4">
          <h2 className="sig-display text-[clamp(1.75rem,4vw,3rem)]">五层全链路工程蓝图<span className="sig-accent-c">.</span></h2>
          <span className="sig-kicker hidden md:block">架构透明 / Architecture</span>
        </div>
        <p className="sig-reveal max-w-2xl mb-10 text-sm md:text-[15px] leading-relaxed text-[color:var(--sig-dim)]" style={{ transitionDelay: "80ms" }}>
          从反代安全接入、受限 Agent 编排到混合检索、双 Outbox 崩溃恢复与 2C2G 零依赖诊断，每一层边界清晰可查。
        </p>
        <div className="sig-reveal" style={{ transitionDelay: "140ms" }}>
          <ArchitectureBlueprint onOpenDemo={(subPath) => navigate(subPath)} />
        </div>
      </section>

      <div className="sig-hr" />

      {/* Observability */}
      <section className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal flex items-end justify-between mb-10">
          <h2 className="sig-display text-[clamp(1.75rem,4vw,3rem)]">成长全程可观测<span className="sig-accent-c">.</span></h2>
          <span className="sig-kicker hidden md:block">数据 / Observability</span>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-px bg-[color:var(--sig-line)] border border-[color:var(--sig-line)]">
          {OBSERVABILITY.map((o, i) => {
            const Icon = o.icon;
            return (
              <div key={o.title} className="sig-reveal bg-[color:var(--sig-bg)] p-7 md:p-8 group" style={{ transitionDelay: `${i * 50}ms` }}>
                <div className="flex items-center justify-between">
                  <span className="sig-num text-xl md:text-2xl font-bold text-[color:var(--sig-faint)]">{String(i + 1).padStart(2, "0")}</span>
                  <Icon size={19} className="text-[color:var(--sig-faint)] group-hover:text-[color:var(--sig-accent)] transition-colors" />
                </div>
                <div className="mt-6 text-[15px] md:text-base font-semibold">{o.title}</div>
                <div className="mt-1 text-[12.5px] md:text-[13px] text-[color:var(--sig-dim)]">{o.desc}</div>
              </div>
            );
          })}
        </div>
      </section>

      <div className="sig-hr" />

      {/* Engineering comparison & verified metrics */}
      <section id="engineering" className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal flex items-end justify-between mb-4">
          <h2 className="sig-display text-[clamp(1.75rem,4vw,3rem)]">不止能对话，更经得起工程深挖<span className="sig-accent-c">.</span></h2>
          <span className="sig-kicker hidden md:block">工程底座 / Engineering</span>
        </div>
        <p className="sig-reveal max-w-2xl mb-10 text-sm md:text-[15px] leading-relaxed text-[color:var(--sig-dim)]" style={{ transitionDelay: "80ms" }}>
          每一条指标都附带真实来源、测试条件与边界说明 —— 把长耗时、会失败的模型调用，收敛成可恢复、可追溯、能在 2C2G 宿主机稳定运行的闭环系统。
        </p>
        <div className="sig-reveal" style={{ transitionDelay: "140ms" }}>
          <EngineeringSection />
        </div>
      </section>

      <div className="sig-hr" />

      {/* Knowledge & ownership */}
      <section className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-14 sm:py-16 md:py-24">
        <div className="sig-reveal sig-kicker mb-10">知识与数据 / Ownership</div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-px bg-[color:var(--sig-line)] border border-[color:var(--sig-line)]">
          <div className="sig-reveal bg-[color:var(--sig-bg)] p-7 md:p-9">
            <BookOpen size={20} className="text-[color:var(--sig-accent)]" />
            <h3 className="mt-6 text-lg md:text-xl font-semibold">Shared-Seed 知识库，出题的事实依据</h3>
            <p className="mt-2 text-[13.5px] md:text-sm leading-relaxed text-[color:var(--sig-dim)]">
              内置语料采用 Shared-Seed 共享只读种子 + Copy-on-Write 租户覆盖层与软删除标记；上传个人 Markdown 笔记后增量向量化入库，通过 Dense / BM25 RRF 混合检索命中原文出处，而非模型泛泛记忆。
            </p>
            <div className="mt-5 flex flex-wrap gap-2">
              {["Shared-Seed CoW", "Dense/BM25 RRF", "增量向量化", "引用出处"].map((s) => (
                <span key={s} className="sig-badge sig-mono">{s}</span>
              ))}
            </div>
          </div>
          <div className="sig-reveal bg-[color:var(--sig-bg)] p-7 md:p-9" style={{ transitionDelay: "80ms" }}>
            <ShieldCheck size={20} className="text-[color:var(--sig-accent)]" />
            <h3 className="mt-6 text-lg md:text-xl font-semibold">数据归你</h3>
            <p className="mt-2 text-[13.5px] md:text-sm leading-relaxed text-[color:var(--sig-dim)]">
              每个用户独立数据目录，画像、记忆与训练记录彼此隔离；支持完全自部署。免费、无广告，你的成长数据只属于你。
            </p>
            <div className="mt-5 flex flex-wrap gap-2">
              {["用户隔离", "可自部署", "本地优先"].map((s) => (
                <span key={s} className="sig-badge sig-mono">{s}</span>
              ))}
            </div>
          </div>
        </div>
      </section>

      <div className="sig-hr" />

      {/* Final CTA */}
      <section className="sig-final relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 py-20 sm:py-24 md:py-32 text-center overflow-hidden">
        <div className="sig-reveal sig-kicker mb-6">// 免费 · 无广告 · 数据归你</div>
        <h2 className="sig-reveal sig-display text-[clamp(2.25rem,7vw,5.5rem)]" style={{ transitionDelay: "80ms" }}>
          成为下一个 <span className="sig-stroke">OFFER</span>
          <br />
          <span className="sig-accent-c">holder</span> 了吗？
        </h2>
        <div className="sig-reveal mt-12 flex flex-col sm:flex-row flex-wrap items-stretch sm:items-center justify-center gap-3" style={{ transitionDelay: "160ms" }}>
          <button type="button" data-magnetic onClick={() => navigate("/demo")} className="sig-cta btn-sheen magnetic justify-center cursor-pointer">
            <Compass size={15} aria-hidden="true" />
            免登录进入 Demo 展厅 <ArrowRight size={16} />
          </button>
          <button type="button" onClick={() => navigate("/login")} className="sig-cta-ghost justify-center cursor-pointer">
            账号登录 <ArrowRight size={15} />
          </button>
        </div>
      </section>

      <div className="sig-hr" />

      {/* Footer */}
      <footer className="relative z-10 mx-auto max-w-[1200px] px-4 sm:px-6 md:px-8 h-16 flex items-center justify-between sig-kicker">
        <span>© 2026 SparkOffer</span>
        <span className="flex items-center gap-1.5">Built with <Heart size={11} strokeWidth={1.8} aria-hidden="true" /> + Claude</span>
      </footer>
    </div>
  );
}
