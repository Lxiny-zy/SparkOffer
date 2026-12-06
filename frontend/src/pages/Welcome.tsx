import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, ArrowUpRight, BookOpen, BriefcaseBusiness, CalendarDays, FileText, LayoutDashboard, Play, Target } from "lucide-react";
import { CatCompanion } from "@/components/CatAvatar";
import { Skeleton } from "@/components/ui/skeleton";
import { useAuth } from "../contexts/AuthContext";
import { getWorkspace, localDay, type WorkspaceData } from "../api/workspace";
import "./welcome.css";

const MODES = [
  { to: "/training?mode=resume", label: "模拟面试", desc: "围绕你的简历，五个阶段层层追问", Icon: FileText },
  { to: "/training?mode=topic_drill", label: "专项训练", desc: "按可用时间选择题量，定位薄弱点", Icon: Target },
  { to: "/job-prep", label: "岗位备战", desc: "按目标岗位的 JD 定向出题", Icon: BriefcaseBusiness },
  { to: "/knowledge-training", label: "知识复习", desc: "按遗忘曲线安排，到期内容回炉", Icon: BookOpen },
];

function greeting(hour: number) {
  if (hour >= 5 && hour < 11) return "早上好";
  if (hour >= 11 && hour < 13) return "中午好";
  if (hour >= 13 && hour < 18) return "下午好";
  return "晚上好";
}

export default function Welcome() {
  const { user } = useAuth();
  const [data, setData] = useState<WorkspaceData | null>(null);
  const [loading, setLoading] = useState(true);

  // The welcome page stays fully usable without workspace data; the fetch only
  // personalises the spotlight, so a failure falls back to the static copy.
  useEffect(() => {
    const controller = new AbortController();
    getWorkspace(localDay(), controller.signal)
      .then(setData)
      .catch(() => {})
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, []);

  const now = new Date();
  const name = user?.name || user?.username || "";
  const dateLabel = now.toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "long" });
  const tasks = data?.plan?.tasks ?? [];
  const scheduled = tasks.filter((task) => task.status !== "skipped");
  const done = scheduled.filter((task) => task.status === "completed").length;
  const nextTask = tasks.find((task) => task.status === "in_progress" || task.status === "generating")
    ?? tasks.find((task) => task.status === "planned");
  const resume = data?.recent_sessions.find((session) => session.status === "in_progress");
  const target = data?.target;
  const daysLeft = target?.interview_date
    ? Math.round((Date.parse(`${target.interview_date}T12:00:00`) - Date.parse(`${localDay()}T12:00:00`)) / 86_400_000) : null;
  const allDone = scheduled.length > 0 && done === scheduled.length;

  const spotlight = !data ? { kicker: "TODAY", title: "准备好开始今天的训练了吗", detail: "进入工作台查看今日计划" }
    : allDone ? { kicker: "DONE", title: "今天的任务都完成了", detail: `共 ${done} 项训练，可以去复盘看看` }
    : nextTask ? { kicker: `NEXT · ${done}/${scheduled.length}`, title: nextTask.title, detail: nextTask.reason }
    : data.plan ? { kicker: "FREE", title: "今天按自己的节奏来", detail: "计划里没有待进行的任务" }
    : { kicker: "PLAN", title: "还没有安排今天的训练", detail: target ? `为 ${target.position} 生成一份今日计划` : "设定时间预算，自动生成今日计划" };

  return (
    <div className="sig-page welcome-page flex-1 min-h-0 overflow-y-auto">
      <div className="welcome-inner">
        <section className="welcome-hero" aria-labelledby="welcome-title">
          <div className="welcome-hero-copy">
            <p className="welcome-kicker"><CalendarDays size={13} aria-hidden="true" />{dateLabel}</p>
            <h1 id="welcome-title">
              <span className="sig-linemask">
                <span>{greeting(now.getHours())}{name && <>，<span className="sig-shine">{name}</span></>}</span>
              </span>
            </h1>
            <p className="welcome-lede">每一次训练都会被记住。评估、画像、复习调度，一起把你推向下一场面试。</p>
            <div className="welcome-actions">
              <Link to="/workspace" data-magnetic className="sig-cta btn-sheen magnetic"><LayoutDashboard size={16} aria-hidden="true" />进入备战工作台</Link>
              {resume
                ? <Link to={`/interview/${resume.session_id}`} className="welcome-ghost"><Play size={15} aria-hidden="true" />继续上次训练</Link>
                : <Link to="/training" className="welcome-ghost"><Play size={15} aria-hidden="true" />自由训练</Link>}
            </div>
          </div>
          <div data-spotlight className="welcome-mascot spotlight"><CatCompanion size={168} mood={allDone ? "happy" : "curious"} label="摸摸小鱼" /></div>
        </section>

        <Link to="/workspace" data-spotlight className="welcome-spotlight spotlight" aria-busy={loading && !data}>
          {loading && !data ? (
            <>
              <Skeleton className="h-[26px] w-20" />
              <div className="welcome-spotlight-body space-y-2">
                <Skeleton className="h-[25px] w-60 max-w-full" />
                <Skeleton className="h-[20px] w-80 max-w-full" />
              </div>
              <ArrowUpRight className="welcome-spotlight-arrow" size={22} aria-hidden="true" />
            </>
          ) : (
            <>
              <span className="welcome-spotlight-kicker">{spotlight.kicker}</span>
              <div className="welcome-spotlight-body">
                <h2>{spotlight.title}</h2>
                <p>{spotlight.detail}</p>
              </div>
              {target && <div className="welcome-spotlight-target">
                <span>{target.company ? `${target.company} · ` : ""}{target.position}</span>
                {daysLeft !== null && daysLeft >= 0 && <strong>距面试 {daysLeft} 天</strong>}
              </div>}
              <ArrowUpRight className="welcome-spotlight-arrow" size={22} aria-hidden="true" />
            </>
          )}
        </Link>

        <section aria-labelledby="welcome-modes">
          <div className="welcome-section-head"><h2 id="welcome-modes">选择训练方式</h2><span>04 MODES</span></div>
          <div className="welcome-modes">
            {MODES.map(({ to, label, desc, Icon }, index) => <Link key={to} to={to} data-spotlight className="welcome-mode spotlight">
              <span className="welcome-mode-index">{String(index + 1).padStart(2, "0")}</span>
              <Icon size={22} strokeWidth={1.6} aria-hidden="true" />
              <h3>{label}</h3>
              <p>{desc}</p>
              <ArrowRight className="welcome-mode-arrow" size={16} aria-hidden="true" />
            </Link>)}
          </div>
        </section>
      </div>
    </div>
  );
}
