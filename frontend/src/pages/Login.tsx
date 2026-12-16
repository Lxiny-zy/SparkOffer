import React, { useState, useEffect } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import { useAuth } from "../contexts/AuthContext";
import { ApiError, readApiError } from "../api/client";
import { ArrowLeft, ArrowRight, BrainCircuit, Database, Moon, ShieldCheck, Sun } from "lucide-react";
import CatAvatar from "@/components/CatAvatar";
import GeometricNetwork from "@/components/GeometricNetwork";
import { safeStorageGet, safeStorageSet } from "@/lib/utils";

interface AuthConfigResponse {
  allow_registration?: boolean;
  invite_required?: boolean;
}

const AUTH_ERROR_MAP: Record<string, string> = {
  "Invalid email or password": "邮箱或密码错误",
  "Too many failed attempts, try again later": "登录失败次数过多，请稍后再试",
  "Too many registration attempts, try again later": "注册尝试过于频繁，请稍后再试",
  "Too many password verification attempts, try again later": "密码校验次数过多，请稍后再试",
  "Authentication service unavailable": "认证服务暂时不可用，请稍后重试",
  "Registration is disabled": "当前未开放注册",
  "Invalid invite code": "邀请码无效",
  "Invalid email format": "邮箱格式不正确",
  "Email already registered": "该邮箱已被注册",
  "User not found": "未找到该账号",
  "Invalid token": "登录状态无效，请重新登录",
  "Invalid or expired token": "登录已过期，请重新登录",
  "Current password is incorrect": "当前密码不正确",
  "Failed to fetch": "网络连接失败，请检查网络或服务状态",
  "Load failed": "网络连接失败，请检查网络或服务状态",
  "NetworkError when attempting to fetch resource.": "网络连接失败，请检查网络或服务状态",
};

function localizeAuthDetail(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "操作失败";
  if (AUTH_ERROR_MAP[trimmed]) return AUTH_ERROR_MAP[trimmed];
  const lower = trimmed.toLowerCase();
  for (const [en, zh] of Object.entries(AUTH_ERROR_MAP)) {
    if (en.toLowerCase() === lower) return zh;
  }
  const minMatch = trimmed.match(/^Password must be at least (\d+) characters$/i);
  if (minMatch) return `密码至少 ${minMatch[1]} 个字符`;
  const maxMatch = trimmed.match(/^Password must be at most (\d+) UTF-8 bytes$/i);
  if (maxMatch) return `密码长度不能超过 ${maxMatch[1]} 字节`;
  return trimmed;
}

function formatAuthError(err: unknown): string {
  if (err instanceof ApiError) {
    const msg = localizeAuthDetail(err.detail);
    return err.requestId && err.status >= 500 ? `${msg}（诊断号 ${err.requestId}）` : msg;
  }
  if (err instanceof Error) {
    const diagMatch = err.message.match(/^(.*)（诊断号\s*([^）]+)）$/);
    if (diagMatch) return localizeAuthDetail(diagMatch[1]);
    return localizeAuthDetail(err.message);
  }
  return "操作失败";
}

export default function Login() {
  const [isRegister, setIsRegister] = useState(false);
  const [allowReg, setAllowReg] = useState<boolean | null>(null);
  const [inviteRequired, setInviteRequired] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [inviteCode, setInviteCode] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [theme, setTheme] = useState<string>(() => {
    if (typeof window === "undefined") return "dark";
    const saved = safeStorageGet("theme");
    if (saved === "light" || saved === "dark") return saved;
    return typeof document !== "undefined" && !document.documentElement.classList.contains("dark")
      ? "light"
      : "dark";
  });
  const { login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();

  useEffect(() => {
    document.documentElement.classList.toggle("dark", theme === "dark");
    safeStorageSet("theme", theme);
  }, [theme]);

  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/auth/config", { signal: controller.signal })
      .then((r) => (r.ok ? (r.json() as Promise<AuthConfigResponse>) : Promise.reject(new Error("config_failed"))))
      .then((d) => {
        setAllowReg(Boolean(d.allow_registration));
        setInviteRequired(Boolean(d.invite_required));
      })
      .catch(() => {
        if (!controller.signal.aborted) setAllowReg(false);
      });
    return () => controller.abort();
  }, []);

  async function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError("");

    if (isRegister && password.length < 6) {
      setError("密码至少 6 个字符");
      return;
    }
    if (isRegister && inviteRequired && !inviteCode.trim()) {
      setError("请输入邀请码");
      return;
    }

    setLoading(true);
    try {
      const endpoint = isRegister ? "/api/auth/register" : "/api/auth/login";
      const body = isRegister
        ? { email, password, name, invite_code: inviteCode.trim() }
        : { email, password };

      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });

      if (!res.ok) {
        throw await readApiError(res, "操作失败");
      }

      const data = await res.json();
      login(data.token, data.user);
      const returnTo = (location.state as { returnTo?: unknown } | null)?.returnTo;
      navigate(
        typeof returnTo === "string" && returnTo.startsWith("/") && !returnTo.startsWith("//")
          ? returnTo
          : isRegister
            ? "/"
            : "/workspace",
        { replace: true, state: null }
      );
    } catch (err: unknown) {
      setError(formatAuthError(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="sig-root min-h-screen relative overflow-hidden flex flex-col">
      <div className="sig-grid fixed inset-0 pointer-events-none" aria-hidden />

      <div className="sig-hr" />

      {/* Header */}
      <header className="relative z-10 mx-auto w-full max-w-[1200px] px-6 md:px-8 h-16 flex items-center justify-between">
        <div className="flex items-center gap-5">
          <button type="button" onClick={() => navigate("/")} className="sig-navlink sig-mono text-[12.5px] uppercase tracking-[0.14em] flex items-center gap-2 group cursor-pointer">
            <ArrowLeft size={14} className="transition-transform duration-300 group-hover:-translate-x-1" />
            返回首页
          </button>
          <button type="button" onClick={() => navigate("/demo")} className="sig-navlink sig-mono text-[12.5px] uppercase tracking-[0.14em] text-[color:var(--sig-accent)] cursor-pointer">
            Demo 展厅
          </button>
        </div>
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
            className="sig-iconbtn"
            aria-label={theme === "dark" ? "切换为亮色主题" : "切换为暗色主题"}
            title={theme === "dark" ? "切换为亮色主题" : "切换为暗色主题"}
          >
            {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
          </button>
          <CatAvatar size={22} mood="static" />
          <span className="sig-display text-[15px] tracking-[-0.03em]">SparkOffer</span>
        </div>
      </header>

      <div className="sig-hr" />

      {/* Editorial split: product thesis on the left, focused auth on the right */}
      <div className="relative z-10 flex-1 w-full max-w-[1440px] mx-auto grid lg:grid-cols-[minmax(0,1.25fr)_minmax(420px,0.75fr)]">
        <section className="sig-auth-manifesto hidden lg:flex relative min-h-[calc(100vh-130px)] overflow-hidden border-r" style={{ borderColor: "var(--sig-line)" }}>
          <GeometricNetwork />
          <div className="relative z-10 w-full flex flex-col justify-between p-12 xl:p-16">
            <div>
              <div className="sig-kicker">// CONTINUOUS INTERVIEW INTELLIGENCE</div>
              <h2 className="sig-display mt-8 text-[clamp(4rem,7vw,7.5rem)] leading-[0.84]">
                ONE<br />SESSION<br /><span className="sig-accent-c">AHEAD.</span>
              </h2>
              <p className="mt-8 max-w-xl text-[15px] leading-relaxed text-[color:var(--sig-dim)]">
                不是清空上下文后重新开始。训练、评估、画像与复习调度组成同一个持续演进的系统。
              </p>
            </div>

            <div className="grid grid-cols-3 border bg-[color:var(--sig-surface)]" style={{ borderColor: "var(--sig-line)" }}>
              {[
                [BrainCircuit, "MEMORY", "跨会话画像"],
                [Database, "CONTEXT", "知识库检索"],
                [ShieldCheck, "PRIVATE", "数据归你"],
              ].map(([Icon, label, detail]) => {
                const FeatureIcon = Icon as typeof BrainCircuit;
                return (
                  <div key={String(label)} className="p-4 border-r last:border-r-0" style={{ borderColor: "var(--sig-line)" }}>
                    <FeatureIcon size={16} className="text-[color:var(--sig-accent)]" />
                    <div className="sig-kicker mt-4">{String(label)}</div>
                    <div className="mt-1 text-[11px] text-[color:var(--sig-dim)]">{String(detail)}</div>
                  </div>
                );
              })}
            </div>
          </div>
        </section>

        <section className="flex items-center justify-center px-6 py-14 md:py-20 lg:px-10">
          <div className="w-full max-w-[420px]">
            <div className="sig-kicker">// {isRegister ? "创建账号" : "登录"}</div>
            <h1 className="sig-display mt-4 text-[clamp(2rem,6vw,3.25rem)]">
              {isRegister ? "开始训练" : "欢迎回来"}<span className="sig-accent-c">.</span>
            </h1>
            <p className="mt-3 text-[13.5px] text-[color:var(--sig-dim)]">
              {isRegister ? "创建账号，开启你的自适应面试训练。" : "继续你的训练 — 进度与画像已为你保留。"}
            </p>

            <div data-spotlight className="sig-card sig-auth-card spotlight mt-8 p-6 md:p-7">
              <form onSubmit={handleSubmit} className="space-y-5">
                {isRegister && (
                  <div className="space-y-2">
                    <label htmlFor="login-name" className="sig-kicker block">昵称 / Name</label>
                    <input
                      id="login-name"
                      name="name"
                      autoComplete="name"
                      type="text"
                      className="sig-field"
                      placeholder="你的称呼（选填）"
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                    />
                  </div>
                )}

                <div className="space-y-2">
                  <label htmlFor="login-email" className="sig-kicker block">邮箱 / Email</label>
                  <input
                    id="login-email"
                    name="email"
                    autoComplete="email"
                    type="email"
                    className="sig-field"
                    placeholder="your@email.com"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    required
                  />
                </div>

                <div className="space-y-2">
                  <label htmlFor="login-password" className="sig-kicker block">密码 / Password</label>
                  <input
                    id="login-password"
                    name="password"
                    autoComplete={isRegister ? "new-password" : "current-password"}
                    type="password"
                    className="sig-field"
                    placeholder={isRegister ? "至少 6 个字符" : "输入密码"}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                  />
                </div>

                {isRegister && inviteRequired && (
                  <div className="space-y-2">
                    <label htmlFor="login-invite" className="sig-kicker block">邀请码 / Invite Code</label>
                    <input
                      id="login-invite"
                      name="invite_code"
                      autoComplete="one-time-code"
                      type="text"
                      className="sig-field"
                      placeholder="向管理员索取"
                      value={inviteCode}
                      onChange={(e) => setInviteCode(e.target.value)}
                      required
                    />
                  </div>
                )}

                {error && (
                  <div
                    role="alert"
                    className="sig-mono text-[12.5px] rounded border px-3 py-2.5"
                    style={{
                      borderColor: "color-mix(in srgb, var(--sig-danger) 45%, transparent)",
                      color: "var(--sig-danger)",
                      background: "color-mix(in srgb, var(--sig-danger) 8%, transparent)",
                    }}
                  >
                    {error}
                  </div>
                )}

                <button data-magnetic type="submit" className="sig-cta btn-sheen magnetic w-full justify-center mt-1" disabled={loading}>
                  {loading ? "处理中…" : isRegister ? "立即注册" : "登录"}
                  {!loading && <ArrowRight size={16} />}
                </button>
              </form>

              {allowReg && (
                <div className="mt-6 pt-5">
                  <div className="sig-hr mb-4" />
                  <div className="text-center">
                    <span className="sig-kicker">{isRegister ? "已有账号？" : "还没有账号？"}</span>
                    <button
                      type="button"
                      onClick={() => { setIsRegister(!isRegister); setError(""); }}
                      className="sig-navlink sig-mono text-[12px] uppercase tracking-[0.14em] ml-2 sig-accent-c"
                    >
                      {isRegister ? "去登录" : "立即注册"}
                    </button>
                  </div>
                </div>
              )}
              <div className="mt-5 pt-4 border-t border-[color:var(--sig-line)] flex items-center justify-between gap-3">
                <span className="text-[12px] text-[color:var(--sig-dim)]">没有账号？免登录体验全套界面</span>
                <button
                  type="button"
                  onClick={() => navigate("/demo")}
                  className="sig-btn sig-mono text-[11.5px] py-1.5 px-3 cursor-pointer"
                >
                  进入 Demo 展厅 <ArrowRight size={13} aria-hidden="true" />
                </button>
              </div>
            </div>

            <p className="sig-kicker mt-6 text-center">本地优先 · 数据归你 · Built with Claude</p>
          </div>
        </section>
      </div>
    </div>
  );
}
