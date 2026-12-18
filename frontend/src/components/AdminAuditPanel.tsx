import { useState, useEffect, useCallback, useRef } from "react";
import { ShieldCheck, Users, RefreshCw, Loader2, Crown, EyeOff } from "lucide-react";
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { getAuditLogs, getAdminUsers } from "@/api/settings";

interface AuditItem {
  id: number;
  event: string;
  user_id?: string;
  email?: string;
  ip?: string;
  detail?: string;
  created_at: string;
}

interface AdminUser {
  id: string;
  email: string;
  name: string;
  created_at: string;
  is_owner: boolean;
}

const EVENT_LABEL: Record<string, string> = {
  login_success: "登录成功",
  login_failed: "登录失败",
  login_rate_limited: "登录限流",
  register_success: "注册成功",
  register_blocked: "注册拦截",
  register_rate_limited: "注册限流",
  password_changed: "修改密码",
  password_change_failed: "改密失败",
  password_change_rate_limited: "改密限流",
  profile_updated: "更新资料",
  profile_email_rate_limited: "改邮限流",
  ai_config_updated: "AI 配置变更",
  channels_updated: "渠道变更",
  channel_section_updated: "渠道分组变更",
  tuning_updated: "调参变更",
};

const RISK_EVENTS = new Set([
  "login_failed", "login_rate_limited", "register_blocked",
  "register_rate_limited", "password_change_failed",
  "password_change_rate_limited", "profile_email_rate_limited",
]);

const PAGE_SIZE = 50;

export default function AdminAuditPanel() {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [items, setItems] = useState<AuditItem[]>([]);
  const [events, setEvents] = useState<string[]>([]);
  const [eventFilter, setEventFilter] = useState("");
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const loadGenerationRef = useRef(0);

  const load = useCallback(async (filter: string, offset: number) => {
    const generation = ++loadGenerationRef.current;
    setLoading(true);
    try {
      const data = await getAuditLogs({ event: filter || undefined, limit: PAGE_SIZE, offset });
      if (generation !== loadGenerationRef.current) return;
      setTotal(data.total ?? 0);
      setEvents(data.events || []);
      const nextItems = Array.isArray(data.items) ? data.items : [];
      setItems((prev) => (offset === 0 ? nextItems : [...prev, ...nextItems]));
    } catch { /* 403 etc — silent */ } finally {
      if (generation === loadGenerationRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(eventFilter, 0);
    return () => {
      loadGenerationRef.current += 1;
    };
  }, [eventFilter, load]);

  // User list is filter-independent — fetch once on mount, not on every
  // event-filter change (it used to ride along in the effect above).
  useEffect(() => {
    let cancelled = false;
    getAdminUsers()
      .then((d) => {
        if (!cancelled) setUsers(d.users || []);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <>
      <Card>
        <CardHeader className="px-4 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-[6px] bg-tertiary/10 flex items-center justify-center">
              <Users className="w-5 h-5 text-tertiary" />
            </div>
            <div>
              <CardTitle className="text-base">用户列表</CardTitle>
              <CardDescription>已注册的全部账号（{users.length}）</CardDescription>
            </div>
          </div>
        </CardHeader>
        <CardContent className="px-4 sm:px-6">
          <div className="space-y-2">
            {users.map((u) => (
              <div key={u.id} className="min-w-0 py-2 border-b border-border/40 last:border-0">
                {/* Compact layout: keep long UUIDs from painting over adjacent fields. */}
                <div className="flex min-w-0 items-start gap-3 sm:hidden">
                  <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 items-center gap-2">
                      <span className="min-w-0 flex-1 truncate text-sm" title={u.email}>{u.email}</span>
                      {u.is_owner && (
                        <span className="flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium"
                              style={{ background: "color-mix(in srgb, var(--sig-warning) 15%, transparent)", color: "var(--sig-warning)" }}>
                          <Crown size={11} /> 管理员
                        </span>
                      )}
                    </div>
                    <div className="mt-1 grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-3 text-[11px] text-dim">
                      <span className="min-w-0 truncate sig-mono" title={u.id}>
                        {u.id}
                      </span>
                      <span className="sig-mono shrink-0">{u.created_at?.slice(0, 10)}</span>
                    </div>
                  </div>
                </div>

                {/* Wide layout: every flexible column has min-width: 0 so truncation works. */}
                <div className="hidden min-w-0 grid-cols-[minmax(80px,1fr)_minmax(140px,1.65fr)_minmax(70px,.8fr)_auto] items-center gap-3 text-sm sm:grid">
                  <span className="sig-mono min-w-0 truncate text-[11px] text-dim" title={u.id}>{u.id}</span>
                  <span className="min-w-0 truncate" title={u.email}>{u.email}</span>
                  <span className="flex min-w-0 items-center gap-1.5 text-dim">
                    <EyeOff size={13} className="shrink-0" aria-hidden="true" />
                    <span className="truncate">姓名已隐藏</span>
                  </span>
                  <div className="flex shrink-0 items-center justify-end gap-2">
                    {u.is_owner && (
                      <span className="flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium"
                            style={{ background: "color-mix(in srgb, var(--sig-warning) 15%, transparent)", color: "var(--sig-warning)" }}>
                        <Crown size={11} /> 管理员
                      </span>
                    )}
                    <span className="sig-mono text-[11px] text-dim">{u.created_at?.slice(0, 10)}</span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="px-4 sm:px-6">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <div className="w-9 h-9 rounded-[6px] bg-primary/10 flex items-center justify-center">
                <ShieldCheck className="w-5 h-5 text-primary" />
              </div>
              <div>
                <CardTitle className="text-base">安全审计日志</CardTitle>
                <CardDescription>登录 / 注册 / 配置变更事件（共 {total} 条）</CardDescription>
              </div>
            </div>
            <Button size="sm" variant="outline" className="gap-1.5 shrink-0" onClick={() => load(eventFilter, 0)} disabled={loading}>
              {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
              刷新
            </Button>
          </div>
        </CardHeader>
        <CardContent className="px-4 sm:px-6">
          <div className="flex flex-wrap gap-1.5 mb-4">
            <button
              onClick={() => setEventFilter("")}
              className={`text-[11px] sig-mono px-2 py-1 rounded border transition-colors ${!eventFilter ? "border-primary text-primary bg-primary/10" : "border-border text-dim hover:text-text"}`}
            >
              全部
            </button>
            {events.map((ev) => (
              <button
                key={ev}
                onClick={() => setEventFilter(ev)}
                className={`text-[11px] sig-mono px-2 py-1 rounded border transition-colors ${eventFilter === ev ? "border-primary text-primary bg-primary/10" : "border-border text-dim hover:text-text"}`}
              >
                {EVENT_LABEL[ev] || ev}
              </button>
            ))}
          </div>

          <div className="space-y-1">
            {items.map((it) => (
              <div key={it.id} className="flex flex-col sm:flex-row sm:flex-wrap sm:items-center gap-1 sm:gap-x-3 sm:gap-y-1 text-[12.5px] py-2 sm:py-1.5 border-b border-border/40 last:border-0">
                <div className="flex items-center justify-between sm:justify-start gap-2 sm:contents">
                  <span className="sig-mono text-[11px] text-dim sm:w-[130px] shrink-0">{it.created_at}</span>
                  <span
                    className="text-[11px] font-medium px-1.5 py-0.5 rounded shrink-0"
                    style={RISK_EVENTS.has(it.event)
                      ? { background: "color-mix(in srgb, var(--sig-danger) 12%, transparent)", color: "var(--sig-danger)" }
                      : { background: "color-mix(in srgb, var(--sig-success) 12%, transparent)", color: "var(--sig-success)" }}
                  >
                    {EVENT_LABEL[it.event] || it.event}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2 min-w-0 sm:contents">
                  <span className="truncate min-w-0 flex-1 text-dim">{it.email || it.user_id || "—"}</span>
                  {it.ip && <span className="sig-mono text-[11px] text-dim shrink-0">{it.ip}</span>}
                </div>
              </div>
            ))}
            {items.length === 0 && !loading && (
              <div className="text-sm text-dim py-4 text-center">暂无记录</div>
            )}
          </div>

          {items.length < total && (
            <div className="flex justify-center mt-4">
              <Button size="sm" variant="outline" onClick={() => load(eventFilter, items.length)} disabled={loading}>
                加载更多（{items.length}/{total}）
              </Button>
            </div>
          )}
        </CardContent>
      </Card>
    </>
  );
}
