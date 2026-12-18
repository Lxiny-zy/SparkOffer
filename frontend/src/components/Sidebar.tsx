import { useState, useEffect, useRef, type ReactNode } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import {
  Home, User, BookOpen, GitFork, Clock, Star, BriefcaseBusiness, Code2,
  Sun, Moon, LogOut, Menu, X, ChevronLeft, ChevronRight, Settings, MessageSquare, BarChart3,
  Brain, Stethoscope, LucideIcon, Target, LayoutDashboard,
} from "lucide-react";
import { useAuth } from "../contexts/AuthContext";
import { cn, safeStorageGet, safeStorageSet } from "@/lib/utils";
import { useTheme } from "@/lib/theme";
import CatAvatar from "./CatAvatar";
import { Button } from "@/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";

interface NavItem {
  path: string;
  label: string;
  icon: LucideIcon;
  /** Hidden from non-owner accounts. The backing endpoints are require_owner, so
   *  showing the entry to anyone else would only produce a 403 page. */
  ownerOnly?: boolean;
}

interface NavGroup {
  label: string;
  items: NavItem[];
}

const NAV_GROUPS: NavGroup[] = [
  {
    label: "备战",
    items: [
      { path: "/", label: "首页", icon: Home },
      { path: "/workspace", label: "备战工作台", icon: LayoutDashboard },
      { path: "/job-prep", label: "目标岗位", icon: BriefcaseBusiness },
      { path: "/training", label: "面试训练", icon: Target },
      { path: "/algorithm", label: "算法竞技场", icon: Code2 },
      { path: "/qa-arena", label: "问答演练场", icon: MessageSquare },
      { path: "/knowledge-training", label: "知识训练场", icon: Brain },
    ],
  },
  {
    label: "成长",
    items: [
      { path: "/profile", label: "成长报告", icon: User },
      { path: "/graph", label: "能力星图", icon: GitFork },
      { path: "/history", label: "训练记录", icon: Clock },
      { path: "/favorites", label: "收藏", icon: Star },
    ],
  },
  {
    label: "工具",
    items: [
      { path: "/knowledge", label: "知识库", icon: BookOpen },
      { path: "/rag-dashboard", label: "RAG 质量", icon: BarChart3 },
      { path: "/diagnostics", label: "运维诊断", icon: Stethoscope, ownerOnly: true },
      { path: "/settings", label: "设置", icon: Settings },
    ],
  },
];

function SidebarNavList({
  collapsed,
  children,
}: {
  collapsed: boolean;
  children: ReactNode;
}) {
  const navRef = useRef<HTMLElement>(null);
  const [overflow, setOverflow] = useState<{ top: boolean; bottom: boolean }>({ top: false, bottom: false });

  useEffect(() => {
    const el = navRef.current;
    if (!el) return;
    const update = () => {
      const hasOverflow = el.scrollHeight > el.clientHeight + 2;
      if (!hasOverflow) {
        setOverflow((prev) => (prev.top || prev.bottom ? { top: false, bottom: false } : prev));
        return;
      }
      setOverflow({
        top: el.scrollTop > 2,
        bottom: el.scrollTop + el.clientHeight < el.scrollHeight - 2,
      });
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(update) : null;
    ro?.observe(el);
    return () => {
      el.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
      ro?.disconnect();
    };
  }, [collapsed]);

  return (
    <div className="relative flex-1 min-h-0 flex flex-col z-10">
      {overflow.top && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 top-0 h-5 z-20 border-t"
          style={{
            borderColor: "var(--sig-line)",
            background: "linear-gradient(to bottom, var(--sig-bg) 20%, transparent)",
          }}
        />
      )}
      <nav
        ref={navRef}
        className={cn(
          "flex-1 flex flex-col overflow-y-auto sig-workspace-scroll",
          collapsed ? "px-2 py-2.5" : "px-3 py-2.5",
        )}
      >
        {children}
      </nav>
      {overflow.bottom && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 bottom-0 h-5 z-20 border-b"
          style={{
            borderColor: "var(--sig-line)",
            background: "linear-gradient(to top, var(--sig-bg) 20%, transparent)",
          }}
        />
      )}
    </div>
  );
}

export default function Sidebar() {
  const navigate = useNavigate();
  const location = useLocation();
  const { user, logout } = useAuth();
  const isOwner = !!user?.is_owner;
  const [theme, setTheme] = useTheme();
  const [openForLocation, setOpenForLocation] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState(() => safeStorageGet("sidebar-collapsed") === "true");
  const open = openForLocation === location.key;
  const drawerRef = useRef<HTMLDivElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const mobileCollapsedRef = useRef<boolean | null>(null);

  const closeDrawer = () => {
    if (mobileCollapsedRef.current !== null) {
      setCollapsed(mobileCollapsedRef.current);
      mobileCollapsedRef.current = null;
    }
    setOpenForLocation(null);
  };
  const toggleDrawer = () => {
    if (open) {
      closeDrawer();
      return;
    }
    previousFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    mobileCollapsedRef.current = collapsed;
    setCollapsed(false);
    setOpenForLocation(location.key);
  };

  // Mobile drawer is modal: close on Escape, trap focus, and restore focus.
  useEffect(() => {
    if (!open) {
      const target = previousFocusRef.current;
      previousFocusRef.current = null;
      if (target) requestAnimationFrame(() => target.focus());
      return;
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        closeDrawer();
        return;
      }
      if (e.key !== "Tab" || !drawerRef.current) return;
      const focusable = Array.from(drawerRef.current.querySelectorAll<HTMLElement>(
        'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
      ));
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    requestAnimationFrame(() => drawerRef.current?.querySelector<HTMLElement>("button:not([disabled])")?.focus());
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);

  useEffect(() => {
    safeStorageSet("sidebar-collapsed", String(collapsed));
  }, [collapsed]);

  const toggleTheme = () => setTheme((t) => t === "dark" ? "light" : "dark");
  const isActive = (path: string) =>
    path === "/" ? location.pathname === "/" : location.pathname === path || location.pathname.startsWith(`${path}/`);

  const handleLogout = () => {
    logout();
    navigate("/login", { replace: true });
  };

  const renderNavItem = ({ path, label, icon: Icon }: NavItem, forceExpanded = false) => {
    const active = isActive(path);
    const isCollapsed = forceExpanded ? false : collapsed;
    const btn = (
      <button
        type="button"
        onClick={() => {
          closeDrawer();
          navigate(path);
        }}
        className={cn(
          "sig-navitem active:scale-[0.97]",
          active && !isCollapsed && "sig-navitem-active",
          isCollapsed && "justify-center px-0"
        )}
        aria-current={active ? "page" : undefined}
      >
        <Icon
          size={18}
          strokeWidth={1.85}
          className={cn("shrink-0 transition-colors", active && "text-[color:var(--sig-accent)]")}
        />
        {!isCollapsed && <span className="truncate">{label}</span>}
      </button>
    );

    if (isCollapsed) {
      return (
        <Tooltip key={path} delayDuration={0}>
          <TooltipTrigger asChild>
            <div className="flex flex-col items-center relative">
              {btn}
              {active && <div className="w-5 h-0.5 mt-0.5" style={{ background: "var(--sig-accent)" }} />}
            </div>
          </TooltipTrigger>
          <TooltipContent side="right" sideOffset={8}>{label}</TooltipContent>
        </Tooltip>
      );
    }
    return <div key={path}>{btn}</div>;
  };

  const renderGroup = (group: NavGroup, index: number, forceExpanded = false) => {
    const isCollapsed = forceExpanded ? false : collapsed;
    return (
      <div key={group.label} className={cn(index > 0 && (isCollapsed ? "mt-2" : "mt-3.5"))}>
        {!isCollapsed && (
          <div className="px-3 mb-1 flex items-center justify-between">
            <span className="sig-sidebar-group-label">{group.label}</span>
            <span className="sig-sidebar-group-index">0{index + 1}</span>
          </div>
        )}
        {isCollapsed && index > 0 && <div className="h-1.5" />}
        <div className="flex flex-col gap-0.5">
          {group.items.filter((item) => !item.ownerOnly || isOwner).map((item) => renderNavItem(item, forceExpanded))}
        </div>
      </div>
    );
  };

  const renderSidebar = (isMobileDrawer = false) => {
    const isCollapsed = isMobileDrawer ? false : collapsed;
    return (
      <aside
        className={cn(
          "sig-sidebar flex flex-col h-full relative transition-all duration-300 ease-[cubic-bezier(0.2,0,0,1)] overflow-hidden border-r",
          isCollapsed ? "w-[72px]" : "w-[260px]"
        )}
        data-collapsed={isCollapsed ? "true" : "false"}
        style={{ background: "var(--sig-bg)", borderColor: "var(--sig-line)" }}
      >
        {/* Brand */}
        <div className={cn("sig-sidebar-brand flex items-center shrink-0 relative z-10", isCollapsed ? "justify-center px-0" : "px-6 gap-3")}>
          <CatAvatar size={isCollapsed ? 28 : 32} mood="idle" className="shrink-0" />
          {!isCollapsed && (
            <div className="min-w-0">
              <span className="sig-display block text-[18px] leading-none tracking-[-0.025em]">SparkOffer</span>
              <span className="sig-mono block mt-1.5 text-[11px] font-medium leading-none tracking-[0.14em] text-[color:var(--sig-dim)]">INTERVIEW / OS</span>
            </div>
          )}
        </div>

        <TooltipProvider delayDuration={0}>
          <SidebarNavList collapsed={isCollapsed}>
            {NAV_GROUPS.map((group, index) => renderGroup(group, index, isMobileDrawer))}
          </SidebarNavList>

          {/* Bottom section */}
          <div
            className={cn(
              "border-t relative z-10 shrink-0",
              isCollapsed ? "px-2 py-2.5 space-y-1" : "px-3 py-2.5 space-y-2",
              isMobileDrawer && "pb-[max(0.625rem,env(safe-area-inset-bottom,0px))]",
            )}
            style={{ borderColor: "var(--sig-line)" }}
          >
            {/* User card */}
            {user && !isCollapsed && (
              <div className="sig-card sig-user-card px-3 py-2 flex items-center gap-2.5">
                <div
                  className="w-8 h-8 rounded-md flex items-center justify-center text-sm font-semibold shrink-0"
                  style={{ background: "var(--sig-accent)", color: "var(--sig-accent-fg)" }}
                >
                  {(user.name || user.email).slice(0, 1).toUpperCase()}
                </div>
                <div className="flex-1 min-w-0">
                  <div className="text-[14px] font-semibold text-text truncate flex items-center gap-1.5">
                    {user.name || user.email.split("@")[0]}
                    <span className="status-dot shrink-0" />
                  </div>
                  <div className="text-xs text-dim truncate leading-tight mt-0.5">{user.email}</div>
                </div>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button type="button" onClick={handleLogout} aria-label="logout" className="text-muted-fg hover:text-[color:var(--sig-danger)] transition-colors p-1 -mr-1 rounded">
                      <LogOut size={16} />
                    </button>
                  </TooltipTrigger>
                  <TooltipContent side="top">退出登录</TooltipContent>
                </Tooltip>
              </div>
            )}
            {user && isCollapsed && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <button type="button" onClick={handleLogout} aria-label="logout" className="sig-navitem justify-center px-0 hover:text-[color:var(--sig-danger)]">
                    <LogOut size={18} />
                  </button>
                </TooltipTrigger>
                <TooltipContent side="right" sideOffset={8}>退出登录</TooltipContent>
              </Tooltip>
            )}

            {isCollapsed ? (
              <>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      type="button"
                      onClick={toggleTheme}
                      aria-label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
                      className="sig-navitem justify-center px-0"
                    >
                      {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
                    </button>
                  </TooltipTrigger>
                  <TooltipContent side="right" sideOffset={8}>{theme === "dark" ? "浅色模式" : "深色模式"}</TooltipContent>
                </Tooltip>
                {!isMobileDrawer && (
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        onClick={() => setCollapsed((c: boolean) => !c)}
                        aria-label="Expand sidebar"
                        className="sig-navitem group justify-center px-0"
                      >
                        <span className="transition-transform duration-300 group-hover:translate-x-0.5">
                          <ChevronRight size={18} />
                        </span>
                      </button>
                    </TooltipTrigger>
                    <TooltipContent side="right" sideOffset={8}>展开侧栏</TooltipContent>
                  </Tooltip>
                )}
              </>
            ) : (
              <div className={cn("grid gap-1.5", isMobileDrawer ? "grid-cols-1" : "grid-cols-2")}>
                <button
                  type="button"
                  onClick={toggleTheme}
                  aria-label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
                  className="min-h-[36px] px-2.5 rounded-md border border-[color:var(--sig-line)] hover:border-[color:var(--sig-line-2)] hover:bg-[color:color-mix(in_srgb,var(--sig-fg)_4%,transparent)] flex items-center justify-center gap-1.5 text-[13px] font-medium text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)] transition-colors"
                >
                  {theme === "dark" ? <Sun size={16} className="shrink-0" /> : <Moon size={16} className="shrink-0" />}
                  <span className="truncate">{theme === "dark" ? "浅色模式" : "深色模式"}</span>
                </button>
                {!isMobileDrawer && (
                  <button
                    type="button"
                    onClick={() => setCollapsed((c: boolean) => !c)}
                    aria-label="Collapse sidebar"
                    className="group min-h-[36px] px-2.5 rounded-md border border-[color:var(--sig-line)] hover:border-[color:var(--sig-line-2)] hover:bg-[color:color-mix(in_srgb,var(--sig-fg)_4%,transparent)] flex items-center justify-center gap-1.5 text-[13px] font-medium text-[color:var(--sig-dim)] hover:text-[color:var(--sig-fg)] transition-colors"
                  >
                    <span className="transition-transform duration-300 group-hover:-translate-x-0.5 shrink-0">
                      <ChevronLeft size={16} />
                    </span>
                    <span className="truncate">收起侧栏</span>
                  </button>
                )}
              </div>
            )}
          </div>
        </TooltipProvider>
      </aside>
    );
  };

  const activeMobileLabel = (() => {
    const p = location.pathname;
    if (p.startsWith("/interview/")) return "面试进行中";
    if (p.startsWith("/review/")) return "面试复盘";
    if (p.startsWith("/profile/topic/")) return "领域详情";
    if (p.startsWith("/algorithm/collection")) return "算法收藏";
    for (const group of NAV_GROUPS) {
      for (const item of group.items) {
        if (isActive(item.path)) return item.label;
      }
    }
    return "";
  })();

  return (
    <>
      <div
        className="sig-mobile-header md:hidden flex items-center justify-between gap-2 px-3.5 py-2 shrink-0 border-b"
        style={{ background: "var(--sig-bg)", borderColor: "var(--sig-line)" }}
      >
        <button
          type="button"
          className="flex items-center gap-2 min-w-0 cursor-pointer text-left"
          onClick={() => {
            closeDrawer();
            navigate("/");
          }}
        >
          <CatAvatar size={24} mood="static" className="shrink-0" />
          <span className="sig-display text-[15px] tracking-[-0.02em] shrink-0">SparkOffer</span>
          {activeMobileLabel && location.pathname !== "/" && (
            <span
              className="text-xs text-[color:var(--sig-dim)] truncate border-l pl-2 font-medium"
              style={{ borderColor: "var(--sig-line)" }}
            >
              {activeMobileLabel}
            </span>
          )}
        </button>
        <div className="flex items-center gap-1.5 shrink-0">
          <div id="sig-mobile-assistant-slot" className="flex items-center" />
          <Button
            variant="ghost"
            size="icon"
            className="h-9 w-9"
            onClick={toggleDrawer}
            aria-label={open ? "关闭导航" : "打开导航"}
          >
            {open ? <X size={18} /> : <Menu size={18} />}
          </Button>
        </div>
      </div>

      <div className="hidden md:flex shrink-0">{renderSidebar(false)}</div>

      {open && (
        <div
          ref={drawerRef}
          role="dialog"
          aria-modal="true"
          aria-label="站点导航"
          className="fixed inset-0 z-[60] md:hidden flex"
        >
          <div className="animate-slide-in-left">{renderSidebar(true)}</div>
          <div className="flex-1 animate-fade-in" style={{ background: "var(--sig-overlay)" }} onClick={closeDrawer} aria-hidden="true" />
        </div>
      )}
    </>
  );
}
