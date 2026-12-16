import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import type { LucideIcon } from "lucide-react";
import {
  ArrowLeft,
  ArrowRight,
  Bot,
  Brain,
  BriefcaseBusiness,
  ChevronLeft,
  ChevronRight,
  Compass,
  Cpu,
  FileText,
  LayoutDashboard,
  Loader2,
  LogIn,
  Menu,
  Moon,
  ShieldCheck,
  Stethoscope,
  Sun,
  UserCheck,
  X,
} from "lucide-react";
import CatAvatar from "@/components/CatAvatar";
import { useAuth } from "@/contexts/AuthContext";
import { cn, safeStorageGet, safeStorageSet } from "@/lib/utils";

const DemoJobPrepRoom = lazy(() => import("@/features/demo/DemoJobPrepRoom"));
const DemoInterviewRoom = lazy(() => import("@/features/demo/DemoInterviewRoom"));
const DemoKnowledgeRoom = lazy(() => import("@/features/demo/DemoKnowledgeRoom"));
const DemoProfileRoom = lazy(() => import("@/features/demo/DemoProfileRoom"));
const DemoAssistantRoom = lazy(() => import("@/features/demo/DemoAssistantRoom"));
const DemoDiagnosticsRoom = lazy(() => import("@/features/demo/DemoDiagnosticsRoom"));

interface ShowroomRoomMeta {
  index: string;
  slug: string;
  path: string;
  label: string;
  shortLabel: string;
  routeCode: string;
  group: "core" | "engine";
  icon: LucideIcon;
  tagline: string;
  summary: string;
  badges: string[];
}

const SHOWROOM_ROOMS: ShowroomRoomMeta[] = [
  {
    index: "01",
    slug: "job-prep",
    path: "/demo/job-prep",
    label: "岗位特训 & 准备回放",
    shortLabel: "岗位特训营",
    routeCode: "DEMO / JOB PREP & REPLAY",
    group: "core",
    icon: BriefcaseBusiness,
    tagline: "硬性门槛置顶 · 三层缺口 · 零 LLM 物化回放",
    summary:
      "体验目标 JD 与简历证据对照：独立单列硬性门槛，拆解表达缺口、证据不足与真实缺口，查看 10 道定制考题（含 Q04 原地语义修复）与持久 ai_runs 准备回放。",
    badges: ["拒绝伪精确百分比", "三层缺口", "question_update", "0 LLM 回放"],
  },
  {
    index: "02",
    slug: "interview",
    path: "/demo/interview",
    label: "实战面试 & Claim 追问",
    shortLabel: "实战模拟场",
    routeCode: "DEMO / LANGGRAPH INTERVIEW",
    group: "core",
    icon: FileText,
    tagline: "LangGraph 状态机 · 5 类 Claim · 2 轮止损",
    summary:
      "查看唯一采用 LangGraph StateGraph 的简历模拟面试全流程，打开面试官隐藏 EVAL 推理，观察孤立量化指标连续 2 轮无新证据自动止损切题与反事实边界收束。",
    badges: ["LangGraph 6 枚举态", "前缀冻结缓存", "5 类 Claim", "2 轮止损"],
  },
  {
    index: "03",
    slug: "knowledge",
    path: "/demo/knowledge",
    label: "知识卡片 & 共享种子",
    shortLabel: "知识训练场",
    routeCode: "DEMO / KNOWLEDGE & CARDS",
    group: "core",
    icon: Brain,
    tagline: "简历锚点词法聚合 · 正反翻卡 · Shared-Seed CoW",
    summary:
      "切换简历聚合与领域散落双模式，亲手翻转三档深度记忆卡片并试算 SM-2 复习间隔；体验缺口显式 AI 补写进 resume_gaps 与 Shared-Seed Copy-on-Write 软隐藏恢复。",
    badges: ["简历锚点词法召回", "严禁脑补出卡", "SM-2 试算", "Shared-Seed CoW"],
  },
  {
    index: "04",
    slug: "profile",
    path: "/demo/profile",
    label: "长期画像 & 证据质疑",
    shortLabel: "成长报告",
    routeCode: "DEMO / PROFILE & EVIDENCE",
    group: "engine",
    icon: UserCheck,
    tagline: "Mem0 风格二阶段合并 · 掌握度雷达 · 证据分离",
    summary:
      "交互查看 6 维掌握度雷达与 8 轮成长趋势，核对 ADD/UPDATE/IMPROVE/NOOP 画像合并差异，现场点击「标记判断不准确」验证调度剔除而原始模型评分永久保留。",
    badges: ["Mem0 风格合并", "确定性掌握度", "精确题号证据", "可质疑不改分"],
  },
  {
    index: "05",
    slug: "assistant",
    path: "/demo/assistant",
    label: "教练助手 & 7 Skills",
    shortLabel: "教练助手",
    routeCode: "DEMO / COACH AGENT & SKILLS",
    group: "engine",
    icon: Bot,
    tagline: "单 Agent + 19 工具 · 三轮渐进披露 · ToolPolicy 围栏",
    summary:
      "回放全部 7 个内置求职教练技能的工具取证链路，以及 navigate ↔ start_interview 并发调用被 ToolPolicy 对称围栏原子拦截的真实轨迹与 TurnContextLedger 账本。",
    badges: ["单 Agent · 19 Tools", "7 渐进披露 Skills", "ToolPolicy 围栏", "28 路由回归"],
  },
  {
    index: "06",
    slug: "diagnostics",
    path: "/demo/diagnostics",
    label: "2C2G 运维 & RAG 评测",
    shortLabel: "运维与评测",
    routeCode: "DEMO / OPS & RAG QUALITY",
    group: "engine",
    icon: Stethoscope,
    tagline: "576 MiB 容器治理 · 阴性对照探针 · 双轨 RAG 看板",
    summary:
      "查看共享 2C2G 宿主机零外部监控栈的 /diagnostics 快照、双 Outbox、NULL/0 分离缓存账本、阴性对照推理探针模拟器，以及在线指标与冻结 baseline.json 双轨评测对照。",
    badges: ["576/192/80/32 MiB", "阴性对照探针", "X-Request-Id 反查", "Wilson 95% 下界 90.4%"],
  },
];

function RoomLoadingFallback() {
  return (
    <div className="flex-1 min-h-[320px] flex items-center justify-center">
      <div className="flex flex-col items-center gap-3 text-[color:var(--sig-dim)]">
        <Loader2 className="w-5 h-5 animate-spin text-[color:var(--sig-accent)]" />
        <span className="sig-kicker text-[11px]">正在载入展台快照…</span>
      </div>
    </div>
  );
}

function ShowroomOverview() {
  const navigate = useNavigate();

  return (
    <div className="max-w-[1160px] mx-auto px-5 sm:px-8 py-8 md:py-12 space-y-10">
      {/* Hero Banner */}
      <section className="border border-[color:var(--sig-line-2)] rounded-[6px] bg-[color:var(--sig-surface)] p-6 md:p-9 relative overflow-hidden">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="sig-badge sig-badge-accent sig-mono">
            VISITOR SHOWROOM // 免登录自路由展厅
          </span>
          <span className="sig-badge sig-badge-success sig-mono">
            零后端调用 · 0 Token 消耗
          </span>
        </div>

        <h1 className="sig-display mt-5 text-[clamp(1.85rem,4vw,2.85rem)]">
          无需账号，直接实操体验核心闭环<span className="sig-accent-c">.</span>
        </h1>
        <p className="mt-3 max-w-3xl text-sm md:text-[15px] leading-relaxed text-[color:var(--sig-dim)]">
          由于线上生产环境默认关闭开放注册（<span className="sig-mono">ALLOW_REGISTRATION=false</span>），本展厅将 SparkOffer 最核心的
          <strong className="text-[color:var(--sig-fg)]"> 6 个工作台与运维深水区界面</strong>
          以脱敏真实数据结构完整还原。可通过左侧导航或下方展台卡片自由切换子路由，所有筛选、翻卡、SM-2 试算、证据质疑与探针模拟均在浏览器本地即时响应。
        </p>

        <div className="mt-7 pt-6 border-t border-[color:var(--sig-line)] flex flex-col lg:flex-row lg:items-center justify-between gap-4">
          <div className="space-y-1">
            <div className="sig-mono text-[11px] uppercase tracking-[0.14em] text-[color:var(--sig-accent)]">
              RECOMMENDED 3-MIN TOUR // 面试官推荐巡览顺序
            </div>
            <div className="text-[12.5px] text-[color:var(--sig-dim)]">
              01 岗位缺口与回放 → 02 LangGraph 与 Claim 止损 → 03 简历聚合翻卡 → 04 画像与证据质疑 → 05 7 技能与围栏 → 06 2C2G 诊断与评测
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-3 shrink-0">
            <button
              type="button"
              onClick={() => navigate("/demo/job-prep")}
              className="sig-cta py-3 px-5 text-[12px] cursor-pointer"
            >
              从 01 号展台开始巡览 <ArrowRight size={15} aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={() => navigate("/demo/diagnostics")}
              className="sig-btn sig-mono text-[12px] py-3 px-4 cursor-pointer"
            >
              直达 2C2G 运维与 RAG 看板
            </button>
          </div>
        </div>
      </section>

      {/* 6 Room Grid */}
      <section aria-label="六大交互展台列表" className="space-y-4">
        <div className="flex items-baseline justify-between">
          <h2 className="text-base md:text-lg font-semibold tracking-[-0.01em]">
            选择展台进入对应路由
          </h2>
          <span className="sig-kicker text-[11px]">06 INTERACTIVE ROOMS</span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {SHOWROOM_ROOMS.map((room) => {
            const Icon = room.icon;
            return (
              <Link
                key={room.slug}
                to={room.path}
                className="group sig-card sig-card-hover p-5 md:p-6 flex flex-col justify-between gap-5"
              >
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5">
                      <span className="sig-mono text-xs font-semibold text-[color:var(--sig-accent)]">
                        {room.index}
                      </span>
                      <span className="sig-mono text-[11px] text-[color:var(--sig-faint)]">
                        {room.path}
                      </span>
                    </div>
                    <Icon
                      size={19}
                      className="text-[color:var(--sig-dim)] group-hover:text-[color:var(--sig-accent)] transition-colors shrink-0"
                      aria-hidden="true"
                    />
                  </div>

                  <div>
                    <h3 className="text-lg font-semibold tracking-[-0.015em] text-[color:var(--sig-fg)]">
                      {room.label}
                    </h3>
                    <div className="mt-1 sig-mono text-[11.5px] text-[color:var(--sig-accent)]">
                      {room.tagline}
                    </div>
                  </div>

                  <p className="text-[13px] leading-relaxed text-[color:var(--sig-dim)]">
                    {room.summary}
                  </p>
                </div>

                <div className="pt-3.5 border-t border-[color:var(--sig-line)] flex items-center justify-between gap-3">
                  <div className="flex flex-wrap gap-1.5">
                    {room.badges.map((b) => (
                      <span key={b} className="sig-badge sig-mono text-[10.5px]">
                        {b}
                      </span>
                    ))}
                  </div>
                  <span className="sig-mono text-[11.5px] font-semibold text-[color:var(--sig-fg)] group-hover:text-[color:var(--sig-accent)] inline-flex items-center gap-1 shrink-0">
                    进入 <ArrowRight size={13} aria-hidden="true" />
                  </span>
                </div>
              </Link>
            );
          })}
        </div>
      </section>

      {/* Bottom architectural integrity strip */}
      <section className="border border-[color:var(--sig-line)] rounded-[6px] bg-[color:var(--sig-surface-2)] p-4 md:p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-start sm:items-center gap-3">
          <ShieldCheck size={18} className="text-[color:var(--sig-accent)] shrink-0 mt-0.5 sm:mt-0" aria-hidden="true" />
          <p className="text-[12.5px] leading-relaxed text-[color:var(--sig-dim)]">
            <strong className="text-[color:var(--sig-fg)]">真实性承诺：</strong>
            展厅内所有数据结构、工具名（19 Tools）、技能目录（7 Skills）、配置限额（576 MiB / 2C2G）与冻结评测数字（Hit@8 98.2%，Wilson 95% 下界 90.4%）均与现网代码严格一致。
          </p>
        </div>
        <Link to="/" className="sig-btn sig-mono text-[11.5px] shrink-0 self-start sm:self-center">
          <ArrowLeft size={13} aria-hidden="true" /> 返回访客首页
        </Link>
      </section>
    </div>
  );
}

export default function DemoShowroom() {
  const navigate = useNavigate();
  const location = useLocation();
  const { token } = useAuth();
  const mainScrollRef = useRef<HTMLDivElement>(null);

  const [theme, setTheme] = useState<string>(() => safeStorageGet("theme") || "dark");
  const [collapsed, setCollapsed] = useState<boolean>(
    () => safeStorageGet("demo-sidebar-collapsed") === "true",
  );
  const [mobileOpenForPath, setMobileOpenForPath] = useState<string | null>(null);
  const mobileOpen = mobileOpenForPath === location.pathname;

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    safeStorageSet("theme", theme);
  }, [theme]);

  useEffect(() => {
    safeStorageSet("demo-sidebar-collapsed", String(collapsed));
  }, [collapsed]);

  useEffect(() => {
    mainScrollRef.current?.scrollTo({ top: 0 });
  }, [location.pathname]);

  useEffect(() => {
    if (!mobileOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMobileOpenForPath(null);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen]);

  const normalizedPath = location.pathname.replace(/\/+$/, "") || "/demo";
  const currentIdx = SHOWROOM_ROOMS.findIndex((r) => normalizedPath === r.path);
  const currentRoom = currentIdx >= 0 ? SHOWROOM_ROOMS[currentIdx] : null;

  const renderActiveView = () => {
    switch (normalizedPath) {
      case "/demo":
        return <ShowroomOverview />;
      case "/demo/job-prep":
        return <DemoJobPrepRoom />;
      case "/demo/interview":
        return <DemoInterviewRoom />;
      case "/demo/knowledge":
        return <DemoKnowledgeRoom />;
      case "/demo/profile":
        return <DemoProfileRoom />;
      case "/demo/assistant":
        return <DemoAssistantRoom />;
      case "/demo/diagnostics":
        return <DemoDiagnosticsRoom />;
      default:
        return <Navigate to="/demo" replace />;
    }
  };
  const prevRoom = currentIdx > 0 ? SHOWROOM_ROOMS[currentIdx - 1] : null;
  const nextRoom =
    currentIdx >= 0 && currentIdx < SHOWROOM_ROOMS.length - 1
      ? SHOWROOM_ROOMS[currentIdx + 1]
      : currentIdx === -1
        ? SHOWROOM_ROOMS[0]
        : null;

  const routeCode = currentRoom ? currentRoom.routeCode : "DEMO / OVERVIEW";

  useEffect(() => {
    document.title = `${routeCode} | SparkOffer`;
  }, [routeCode]);

  const coreRooms = SHOWROOM_ROOMS.filter((r) => r.group === "core");
  const engineRooms = SHOWROOM_ROOMS.filter((r) => r.group === "engine");

  const toggleTheme = () => setTheme((t) => (t === "dark" ? "light" : "dark"));

  const renderNavButton = (
    itemPath: string,
    label: string,
    Icon: LucideIcon,
    isActive: boolean,
    forceExpanded = false,
    indexBadge?: string,
  ) => {
    const isCollapsed = forceExpanded ? false : collapsed;
    return (
      <button
        key={itemPath}
        type="button"
        title={isCollapsed ? label : undefined}
        onClick={() => {
          setMobileOpenForPath(null);
          navigate(itemPath);
        }}
        aria-current={isActive ? "page" : undefined}
        className={cn(
          "sig-navitem active:scale-[0.98] cursor-pointer",
          isActive && !isCollapsed && "sig-navitem-active",
          isCollapsed && "justify-center px-0",
        )}
      >
        <Icon
          size={18}
          strokeWidth={1.85}
          className={cn("shrink-0 transition-colors", isActive && "text-[color:var(--sig-accent)]")}
          aria-hidden="true"
        />
        {!isCollapsed && (
          <span className="truncate flex-1 flex items-center justify-between gap-2 pr-3">
            <span className="truncate text-[14px]">{label}</span>
            {indexBadge && (
              <span
                className={cn(
                  "sig-mono text-[10.5px]",
                  isActive ? "text-[color:var(--sig-accent)]" : "text-[color:var(--sig-faint)]",
                )}
              >
                {indexBadge}
              </span>
            )}
          </span>
        )}
      </button>
    );
  };

  const renderSidebarBody = (isMobileDrawer = false) => {
    const isCollapsed = isMobileDrawer ? false : collapsed;
    const isOverview = location.pathname === "/demo" || location.pathname === "/demo/";

    return (
      <aside
        className={cn(
          "sig-sidebar flex flex-col h-full relative transition-all duration-300 ease-[cubic-bezier(0.2,0,0,1)] overflow-hidden border-r",
          isCollapsed ? "w-[72px]" : "w-[264px]",
        )}
        style={{ background: "var(--sig-bg)", borderColor: "var(--sig-line)" }}
      >
        {/* Brand header */}
        <div
          className={cn(
            "sig-sidebar-brand flex items-center shrink-0 relative z-10",
            isCollapsed ? "justify-center px-0" : "px-5 justify-between gap-2",
          )}
        >
          <button
            type="button"
            onClick={() => navigate("/")}
            className="flex items-center gap-3 min-w-0 text-left cursor-pointer"
            title="返回 SparkOffer 首页"
          >
            <CatAvatar size={isCollapsed ? 28 : 30} mood="idle" className="shrink-0" />
            {!isCollapsed && (
              <div className="min-w-0">
                <span className="sig-display block text-[17px] leading-none tracking-[-0.025em]">
                  SparkOffer
                </span>
                <span className="sig-mono block mt-1.5 text-[10.5px] font-medium leading-none tracking-[0.14em] text-[color:var(--sig-accent)]">
                  DEMO / SHOWROOM
                </span>
              </div>
            )}
          </button>
          {isMobileDrawer && (
            <button
              type="button"
              onClick={() => setMobileOpenForPath(null)}
              className="sig-iconbtn w-8 h-8"
              aria-label="关闭展厅菜单"
            >
              <X size={15} />
            </button>
          )}
        </div>

        {/* Navigation list */}
        <nav
          aria-label="Demo 展厅导航"
          className={cn(
            "flex-1 flex flex-col overflow-y-auto",
            isCollapsed ? "px-2 py-3 space-y-2" : "px-3 py-3 space-y-4",
          )}
        >
          <div>
            {!isCollapsed && (
              <div className="px-3 mb-1 flex items-center justify-between">
                <span className="sig-sidebar-group-label">导览</span>
                <span className="sig-sidebar-group-index">00</span>
              </div>
            )}
            {renderNavButton("/demo", "展厅总览", Compass, isOverview, isMobileDrawer)}
          </div>

          <div>
            {!isCollapsed && (
              <div className="px-3 mb-1 flex items-center justify-between">
                <span className="sig-sidebar-group-label">求职训练闭环</span>
                <span className="sig-sidebar-group-index">01</span>
              </div>
            )}
            <div className="flex flex-col gap-0.5">
              {coreRooms.map((r) =>
                renderNavButton(
                  r.path,
                  r.label,
                  r.icon,
                  currentRoom?.slug === r.slug,
                  isMobileDrawer,
                  r.index,
                ),
              )}
            </div>
          </div>

          <div>
            {!isCollapsed && (
              <div className="px-3 mb-1 flex items-center justify-between">
                <span className="sig-sidebar-group-label">记忆与工程底座</span>
                <span className="sig-sidebar-group-index">02</span>
              </div>
            )}
            <div className="flex flex-col gap-0.5">
              {engineRooms.map((r) =>
                renderNavButton(
                  r.path,
                  r.label,
                  r.icon,
                  currentRoom?.slug === r.slug,
                  isMobileDrawer,
                  r.index,
                ),
              )}
            </div>
          </div>
        </nav>

        {/* Bottom actions */}
        <div
          className={cn(
            "border-t shrink-0",
            isCollapsed ? "px-2 py-2.5 space-y-1.5" : "px-3 py-3 space-y-2",
          )}
          style={{ borderColor: "var(--sig-line)" }}
        >
          {!isCollapsed && (
            <div className="rounded-[4px] border border-[color:var(--sig-line)] bg-[color:var(--sig-surface)] px-3 py-2">
              <div className="flex items-center gap-2 sig-mono text-[10.5px] font-semibold text-[color:var(--sig-fg)]">
                <span
                  className="status-dot shrink-0"
                  style={{ background: "var(--sig-accent)" }}
                  aria-hidden="true"
                />
                READ-ONLY SNAPSHOT
              </div>
              <p className="mt-1 text-[11px] leading-snug text-[color:var(--sig-dim)]">
                脱敏静态数据演示，不发送网络请求、不消耗模型额度。
              </p>
            </div>
          )}

          {!isCollapsed ? (
            <div className="grid grid-cols-2 gap-1.5">
              <button
                type="button"
                onClick={() => navigate("/")}
                className="sig-btn text-[12px] py-2 px-2.5 justify-center cursor-pointer"
              >
                <ArrowLeft size={13} aria-hidden="true" /> 访客首页
              </button>
              <button
                type="button"
                onClick={() => navigate(token ? "/workspace" : "/login")}
                className="sig-btn sig-btn-accent text-[12px] py-2 px-2.5 justify-center cursor-pointer"
              >
                {token ? (
                  <>
                    <LayoutDashboard size={13} aria-hidden="true" /> 工作台
                  </>
                ) : (
                  <>
                    <LogIn size={13} aria-hidden="true" /> 去登录
                  </>
                )}
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => navigate(token ? "/workspace" : "/login")}
              title={token ? "进入真实工作台" : "登录真实系统"}
              className="sig-navitem justify-center px-0 cursor-pointer"
            >
              {token ? <LayoutDashboard size={17} /> : <LogIn size={17} />}
            </button>
          )}

          {!isMobileDrawer && (
            <div className="flex items-center justify-between gap-1.5 pt-0.5">
              <button
                type="button"
                onClick={toggleTheme}
                className={cn(
                  "sig-navitem text-[12.5px] min-h-[32px] py-1 cursor-pointer",
                  isCollapsed ? "justify-center px-0" : "flex-1",
                )}
                aria-label="切换亮暗主题"
                title="切换亮暗主题"
              >
                {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
                {!isCollapsed && <span>{theme === "dark" ? "亮色主题" : "暗色主题"}</span>}
              </button>
              {!isCollapsed && (
                <button
                  type="button"
                  onClick={() => setCollapsed(true)}
                  className="sig-iconbtn w-8 h-8 shrink-0 cursor-pointer"
                  aria-label="收起侧边栏"
                  title="收起侧边栏"
                >
                  <ChevronLeft size={15} />
                </button>
              )}
            </div>
          )}

          {!isMobileDrawer && isCollapsed && (
            <button
              type="button"
              onClick={() => setCollapsed(false)}
              className="sig-navitem justify-center px-0 min-h-[32px] py-1 cursor-pointer"
              aria-label="展开侧边栏"
              title="展开侧边栏"
            >
              <ChevronRight size={15} />
            </button>
          )}
        </div>
      </aside>
    );
  };

  return (
    <div className="sig-root sig-app-shell flex flex-col md:flex-row h-dvh overflow-hidden">
      {/* Desktop sidebar */}
      <div className="hidden md:flex h-full shrink-0">{renderSidebarBody(false)}</div>

      {/* Mobile header */}
      <header
        className="sig-mobile-header md:hidden flex items-center justify-between px-4 border-b shrink-0 z-20"
        style={{ background: "var(--sig-bg)", borderColor: "var(--sig-line)" }}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <button
            type="button"
            onClick={() => setMobileOpenForPath(location.pathname)}
            className="sig-iconbtn w-9 h-9"
            aria-label="打开展厅导航"
          >
            <Menu size={17} />
          </button>
          <CatAvatar size={22} mood="static" />
          <span className="sig-mono text-xs font-semibold truncate">{routeCode}</span>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={toggleTheme}
            className="sig-iconbtn w-8 h-8"
            aria-label="切换主题"
          >
            {theme === "dark" ? <Sun size={14} /> : <Moon size={14} />}
          </button>
          <button
            type="button"
            onClick={() => navigate(token ? "/workspace" : "/login")}
            className="sig-btn sig-btn-accent text-[11.5px] py-1.5 px-2.5"
          >
            {token ? "工作台" : "登录"}
          </button>
        </div>
      </header>

      {/* Mobile modal drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 md:hidden flex">
          <div
            className="fixed inset-0"
            style={{ background: "var(--sig-overlay)" }}
            onClick={() => setMobileOpenForPath(null)}
            aria-hidden="true"
          />
          <div className="relative z-10 h-full">{renderSidebarBody(true)}</div>
        </div>
      )}

      {/* Main content area */}
      <main className="sig-app-main flex-1 overflow-hidden flex flex-col relative">
        {/* Desktop system bar */}
        <div className="sig-system-bar hidden md:flex shrink-0" aria-label="展厅状态栏">
          <div className="flex items-center gap-2.5 min-w-0">
            <Cpu size={15} className="shrink-0 text-[color:var(--sig-accent)]" aria-hidden="true" />
            <span className="truncate">SPARKOFFER / VISITOR DEMO SHOWROOM</span>
            <span className="sig-badge sig-badge-accent sig-mono text-[10.5px] normal-case tracking-normal">
              脱敏只读展厅 · 零后端调用
            </span>
          </div>
          <div className="flex items-center gap-4 shrink-0">
            <span className="sig-system-route">{routeCode}</span>
            <button
              type="button"
              onClick={() => navigate("/")}
              className="sig-navlink sig-mono text-[11.5px] cursor-pointer"
            >
              访客首页
            </button>
            <button
              type="button"
              onClick={() => navigate(token ? "/workspace" : "/login")}
              className="sig-navlink sig-mono text-[11.5px] text-[color:var(--sig-accent)] cursor-pointer"
            >
              {token ? "进入工作台 →" : "登录真实系统 →"}
            </button>
          </div>
        </div>

        {/* Subtle blueprint grid backdrop */}
        <div className="hidden md:block sticky top-0 left-0 h-0 w-full z-0 pointer-events-none">
          <div className="absolute top-0 left-0 right-0 h-screen overflow-hidden">
            <div className="sig-grid absolute inset-0 opacity-65" />
          </div>
        </div>

        {/* Scrollable route viewport */}
        <div
          ref={mainScrollRef}
          className="sig-app-content relative z-[1] flex-1 overflow-y-auto flex flex-col min-h-0"
        >
          <div key={normalizedPath} className="sig-page-enter flex-1">
            <Suspense fallback={<RoomLoadingFallback />}>
              {renderActiveView()}
            </Suspense>
          </div>

          {/* Bottom step-through tour bar on individual rooms */}
          {currentRoom && (
            <footer
              aria-label="展台巡览切换"
              className="border-t bg-[color:var(--sig-surface)] px-5 sm:px-8 py-4 mt-8 shrink-0"
              style={{ borderColor: "var(--sig-line)" }}
            >
              <div className="max-w-[1160px] mx-auto flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  {prevRoom ? (
                    <button
                      type="button"
                      onClick={() => navigate(prevRoom.path)}
                      className="sig-btn sig-mono text-[12px] cursor-pointer"
                    >
                      <ArrowLeft size={13} aria-hidden="true" />
                      {prevRoom.index} · {prevRoom.shortLabel}
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => navigate("/demo")}
                      className="sig-btn sig-mono text-[12px] cursor-pointer"
                    >
                      <ArrowLeft size={13} aria-hidden="true" />
                      返回展厅总览
                    </button>
                  )}
                </div>

                <div className="sig-mono text-[11px] text-[color:var(--sig-dim)]">
                  ROOM {currentRoom.index} / 06 ·{" "}
                  <Link to="/demo" className="underline underline-offset-4 hover:text-[color:var(--sig-fg)]">
                    全部展台目录
                  </Link>
                </div>

                <div className="flex items-center gap-2">
                  {nextRoom ? (
                    <button
                      type="button"
                      onClick={() => navigate(nextRoom.path)}
                      className="sig-btn sig-btn-accent sig-mono text-[12px] cursor-pointer"
                    >
                      下一展台：{nextRoom.index} · {nextRoom.shortLabel}
                      <ArrowRight size={13} aria-hidden="true" />
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => navigate(token ? "/workspace" : "/login")}
                      className="sig-btn sig-btn-accent sig-mono text-[12px] cursor-pointer"
                    >
                      {token ? "巡览完毕 · 返回工作台" : "巡览完毕 · 登录真实系统"}
                      <ArrowRight size={13} aria-hidden="true" />
                    </button>
                  )}
                </div>
              </div>
            </footer>
          )}
        </div>
      </main>
    </div>
  );
}
