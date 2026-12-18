import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { BriefcaseBusiness, ChevronDown, ClipboardCheck, Loader2, MessageSquareText, Pencil, Sparkles, FileText, Target, ShieldAlert, ArrowRight, Save, Play } from "lucide-react";
import { ApiError } from "../api/client";
import { getResumeStatus, getTopics, previewJobPrep, startJobPrep } from "../api/interview";
import { saveTarget, type JobTarget } from "../api/workspace";
import type { HardRequirement, JobPreview, TopicInfo } from "../types/api";
import { useAuth } from "../contexts/AuthContext";
import { userDraftKey } from "../lib/userDrafts";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { PipelineTimeline, applyStageEvent, type PipelineStages } from "@/components/PipelineTimeline";
import { RAGMetricsPanel } from "@/components/RAGMetricsPanel";
import useDraftPersist from "../hooks/useDraftPersist";

function isRetrievalProgressNotice(msg: string): boolean {
  return (
    msg.includes("向量") ||
    msg.includes("关键词") ||
    msg.includes("索引准备") ||
    msg.includes("索引重建")
  );
}

// The JD form and its analysis result survive refresh/navigation. The preview
// is an LLM call the user paid for — losing it to an accidental refresh forces
// a full re-analysis.
const JOB_PREP_DRAFT_KEY = "job-prep:draft";
const JOB_PREP_START_REQUEST_PREFIX = "job-prep:start-request:v1:";

interface JobPrepDraft {
  company: string;
  position: string;
  jdText: string;
  preview: JobPreview | null;
  previewSignature: string;
  interviewDate?: string;
  dailyMinutes?: number;
  useResume?: boolean;
  targetVersion?: number;
}

function priorityVariant(priority: string): "destructive" | "blue" | "secondary" {
  if (priority === "high") return "destructive";
  if (priority === "medium") return "blue";
  return "secondary";
}

function hardRequirementStatusMeta(status?: string): {
  label: string;
  variant: "success" | "destructive" | "warning";
} {
  const normalized = (status || "").trim().toLowerCase();
  if (normalized === "met") return { label: "已满足", variant: "success" };
  if (normalized === "unmet") return { label: "未满足", variant: "destructive" };
  return { label: "待确认", variant: "warning" };
}

interface ResumeFile {
  filename: string;
  size: number;
}

interface PendingJobPrepStart {
  signature: string;
  requestKey: string;
  target: JobTarget;
}

function readPendingJobPrepStart(storageKey: string | null): PendingJobPrepStart | null {
  if (!storageKey) return null;
  try {
    const parsed: unknown = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    if (parsed && typeof parsed === "object") {
      const record = parsed as Partial<PendingJobPrepStart>;
      if (typeof record.signature === "string" && typeof record.requestKey === "string" && record.target?.id) {
        return record as PendingJobPrepStart;
      }
    }
  } catch { /* sessionStorage may be unavailable */ }
  return null;
}

function writePendingJobPrepStart(storageKey: string | null, value: PendingJobPrepStart | null) {
  if (!storageKey) return;
  try {
    if (value) sessionStorage.setItem(storageKey, JSON.stringify(value));
    else sessionStorage.removeItem(storageKey);
  } catch { /* keep the in-memory retry key if browser storage is blocked */ }
}

function isTerminalStartError(err: unknown): boolean {
  if (err instanceof ApiError && [400, 404, 409, 422].includes(err.status)) return true;
  const msg = err instanceof Error ? err.message : String(err ?? "");
  return msg.includes("已删除");
}

const GENERIC_TOPIC_WORDS = new Set([
  "核心", "工程", "基础", "后端", "前端", "开发", "面试", "进阶", "实战", "知识", "专题", "技术", "原理", "系统",
]);

const TOPIC_KEYWORD_ALIASES: Record<string, string[]> = {
  cpp: ["c++", "cpp"],
  golang: ["golang", "go"],
  kubernetes: ["kubernetes", "k8s"],
  k8s: ["kubernetes", "k8s"],
  javascript: ["javascript", "js"],
  typescript: ["typescript", "ts"],
  agent: ["agent", "智能体", "langgraph", "tool-use", "function calling"],
  rag: ["rag", "检索增强", "混合检索", "向量检索", "qdrant", "llamaindex"],
  llm: ["llm", "大模型", "prompt"],
  system_design: ["系统设计", "分布式", "高并发", "微服务", "架构设计"],
};

function escapeRegExp(raw: string): string {
  return raw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function textContainsToken(haystackLower: string, tokenLower: string): boolean {
  if (!tokenLower || !haystackLower) return false;
  if (/^[a-z0-9+#.-]+$/.test(tokenLower) && tokenLower.length <= 4) {
    const re = new RegExp(`(?<![a-z0-9])${escapeRegExp(tokenLower)}(?![a-z0-9])`, "i");
    return re.test(haystackLower);
  }
  return haystackLower.includes(tokenLower);
}

function matchBestEnabledTopic(
  topics: Record<string, TopicInfo>,
  capabilityGaps: string[],
  prepPriorities: string[],
  focusAreas: Array<{ area?: string; reason?: string }>,
): string | null {
  const entries = Object.entries(topics).filter(
    ([key, info]) => key !== "resume_gaps" && info && info.enabled !== false,
  );
  if (entries.length === 0) return null;

  const primaryText = capabilityGaps.join("\n").toLowerCase();
  const secondaryText = prepPriorities.join("\n").toLowerCase();
  const tertiaryText = focusAreas
    .map((f) => `${f.area || ""} ${f.reason || ""}`)
    .join("\n")
    .toLowerCase();

  let bestKey: string | null = null;
  let bestScore = 0;

  for (const [key, info] of entries) {
    const tokens = new Set<string>();
    const keyLower = key.trim().toLowerCase();
    if (keyLower.length >= 2) tokens.add(keyLower.replace(/_/g, " "));
    for (const part of keyLower.split(/[_-]+/)) {
      if (part.length >= 2 && !GENERIC_TOPIC_WORDS.has(part)) tokens.add(part);
      for (const alias of TOPIC_KEYWORD_ALIASES[part] || []) tokens.add(alias.toLowerCase());
    }
    for (const alias of TOPIC_KEYWORD_ALIASES[keyLower] || []) tokens.add(alias.toLowerCase());

    const rawName = (info.name || "").trim().toLowerCase();
    if (rawName.length >= 2) tokens.add(rawName);
    for (const part of rawName.split(/[\s·/、,，()（）\-_]+/)) {
      if (part.length >= 2 && !GENERIC_TOPIC_WORDS.has(part)) tokens.add(part);
    }

    let score = 0;
    for (const token of tokens) {
      if (textContainsToken(primaryText, token)) score += 3;
      else if (textContainsToken(secondaryText, token)) score += 2;
      else if (textContainsToken(tertiaryText, token)) score += 1;
    }
    if (score > bestScore) {
      bestScore = score;
      bestKey = key;
    }
  }

  return bestScore > 0 ? bestKey : null;
}

function dispatchOpenCoachAssistant(prompt: string) {
  window.dispatchEvent(
    new CustomEvent("sparkoffer:open-assistant", {
      detail: { prompt },
    }),
  );
}

export default function JobPrep({ initialTarget, onSaved }: { initialTarget?: JobTarget; onSaved: (target: JobTarget) => void }) {
  const navigate = useNavigate();
  const { user } = useAuth();
  const [savedTarget, setSavedTarget] = useState(initialTarget);
  const [company, setCompany] = useState(initialTarget?.company ?? "");
  const [position, setPosition] = useState(initialTarget?.position ?? "");
  const [jdText, setJdText] = useState(initialTarget?.jd_text ?? "");
  const [interviewDate, setInterviewDate] = useState(initialTarget?.interview_date ?? "");
  const [dailyMinutesInput, setDailyMinutesInput] = useState<string>(() =>
    String(initialTarget?.daily_minutes ?? 30),
  );
  const [saving, setSaving] = useState(false);
  const [topics, setTopics] = useState<Record<string, TopicInfo>>({});
  const [resumeFile, setResumeFile] = useState<ResumeFile | null>(null);
  const [useResume, setUseResume] = useState(initialTarget?.use_resume ?? false);
  const [preview, setPreview] = useState<JobPreview | null>(initialTarget?.preview ?? null);
  const [formExpanded, setFormExpanded] = useState<boolean>(() => !initialTarget?.preview);
  const [previewSignature, setPreviewSignature] = useState(() => initialTarget?.preview ? JSON.stringify({ company: initialTarget.company || null, position: initialTarget.position || null, jd_text: initialTarget.jd_text, use_resume: initialTarget.use_resume }) : "");
  const [loadingResume, setLoadingResume] = useState<boolean>(true);
  const [previewing, setPreviewing] = useState<boolean>(false);
  const [previewProgress, setPreviewProgress] = useState<string>("");
  const [starting, setStarting] = useState<boolean>(false);
  const [startProgress, setStartProgress] = useState<string>("");
  const [runId, setRunId] = useState<string | null>(null);
  const [retrievalNotice, setRetrievalNotice] = useState<string>("");
  const [pipelineStages, setPipelineStages] = useState<PipelineStages>({});
  const [error, setError] = useState<string>("");
  // Aborts the in-flight preview/start stream on unmount so the SSE connection
  // is released instead of lingering and firing setState on an unmounted page.
  const previewAbortRef = useRef<AbortController | null>(null);
  const startAbortRef = useRef<AbortController | null>(null);
  const startRequestRef = useRef<{ signature: string; requestKey: string; target: JobTarget } | null>(null);
  const startRequestStorageKey = user?.id ? `${JOB_PREP_START_REQUEST_PREFIX}${user.id}` : null;
  useEffect(() => {
    if (!startRequestStorageKey) return;
    startRequestRef.current = readPendingJobPrepStart(startRequestStorageKey);
  }, [startRequestStorageKey]);
  const busyRef = useRef(false);
  const savedTargetRef = useRef(initialTarget);
  savedTargetRef.current = savedTarget;
  const mountedRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      previewAbortRef.current?.abort();
      startAbortRef.current?.abort();
    };
  }, []);

  const parsedDailyMinutes =
    dailyMinutesInput.trim() === "" ? Number.NaN : Number(dailyMinutesInput);
  const dailyMinutesValid =
    Number.isFinite(parsedDailyMinutes) && parsedDailyMinutes >= 15 && parsedDailyMinutes <= 180;
  const dailyMinutes = Number.isFinite(parsedDailyMinutes) ? Math.trunc(parsedDailyMinutes) : 0;

  const draftValue = useMemo<JobPrepDraft>(
    () => ({
      company,
      position,
      jdText,
      preview,
      previewSignature,
      interviewDate,
      dailyMinutes: dailyMinutes > 0 ? dailyMinutes : 30,
      useResume,
      targetVersion: savedTarget?.version,
    }),
    [company, position, jdText, preview, previewSignature, interviewDate, dailyMinutes, useResume, savedTarget?.version],
  );

  const { clear: clearJobPrepDraft } = useDraftPersist<JobPrepDraft>({
    key: userDraftKey(user?.id, `${JOB_PREP_DRAFT_KEY}:${initialTarget?.id ?? "new"}`),
    value: draftValue,
    onRestore: (d) => {
      if (initialTarget && d.targetVersion !== initialTarget.version) return;
      setCompany(d.company || "");
      setPosition(d.position || "");
      setJdText(d.jdText || "");
      setInterviewDate(d.interviewDate || "");
      const restoredMinutes =
        typeof d.dailyMinutes === "number" && Number.isFinite(d.dailyMinutes) && d.dailyMinutes > 0
          ? Math.trunc(d.dailyMinutes)
          : 30;
      setDailyMinutesInput(String(restoredMinutes));
      setUseResume(d.useResume ?? false);
      if (d.preview) {
        setPreview(d.preview);
        setPreviewSignature(d.previewSignature || "");
        setFormExpanded(false);
      }
    },
    isEmpty: (d) => !d.jdText.trim() && !d.company.trim() && !d.position.trim() && !d.preview,
  });

  useEffect(() => {
    let active = true;
    getTopics()
      .then((raw: unknown) => {
        if (active && raw && typeof raw === "object" && !Array.isArray(raw)) {
          setTopics(raw as Record<string, TopicInfo>);
        }
      })
      .catch(() => {});
    getResumeStatus()
      .then((data: any) => {
        if (active && data.has_resume) {
          setResumeFile({ filename: data.filename, size: data.size });
        }
      })
      .catch(() => {
        if (active) setError("简历状态加载失败，请刷新后重试。");
      })
      .finally(() => {
        if (active) setLoadingResume(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const payload = useMemo(() => ({
    company: company.trim() || null,
    position: position.trim() || null,
    jd_text: jdText.trim(),
    use_resume: useResume,
  }), [company, position, jdText, useResume]);

  const signature = JSON.stringify(payload);
  const previewStale = !!preview && previewSignature !== signature;
  const busy = previewing || starting || saving;
  const canSave = payload.jd_text.length >= 50 && !!position.trim() && dailyMinutesValid && !busy && savedTarget?.status !== "archived";
  const canPreview = canSave && !loadingResume && (!useResume || !!resumeFile);
  const canStart = canPreview && !!preview && !previewStale;

  const persistTarget = async () => {
    const current = savedTargetRef.current;
    const result = await saveTarget({
      company: company.trim(), position: position.trim(), jd_text: jdText.trim(),
      interview_date: interviewDate || null, daily_minutes: dailyMinutes, use_resume: useResume,
      preview: previewStale ? null : preview, version: current?.version,
    }, current?.id);
    savedTargetRef.current = result;
    if (mountedRef.current) setSavedTarget(result);
    return result;
  };

  const handleSave = async () => {
    if (!canSave || busyRef.current) return;
    busyRef.current = true;
    setSaving(true);
    try {
      const result = await persistTarget();
      startRequestRef.current = null;
      writePendingJobPrepStart(startRequestStorageKey, null);
      clearJobPrepDraft();
      if (mountedRef.current) { toast.success("目标岗位已保存"); onSaved(result); }
    } catch (err) {
      if (mountedRef.current) setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      busyRef.current = false;
      if (mountedRef.current) setSaving(false);
    }
  };

  const handlePreview = async () => {
    if (!canPreview || busyRef.current) return;
    // Warn on re-analysis, as it discards "你现在能打的点" and other analysis results.
    if (preview && !confirm('重新分析将覆盖当前的岗位分析结果（含"你现在能打的点"），确定继续？')) {
      return;
    }
    busyRef.current = true;
    setPreviewing(true);
    setPreviewProgress("");
    setRetrievalNotice("");
    setPipelineStages({});
    setError("");
    previewAbortRef.current?.abort();
    const controller = new AbortController();
    previewAbortRef.current = controller;
    try {
      const data = await previewJobPrep(payload, {
        onProgress: (msg) => {
          if (mountedRef.current && previewAbortRef.current === controller) {
            setPreviewProgress(msg);
            if (isRetrievalProgressNotice(msg)) setRetrievalNotice(msg);
          }
        },
        onStage: (evt) => {
          if (mountedRef.current && previewAbortRef.current === controller) {
            setPipelineStages((prev) => applyStageEvent(prev, evt));
          }
        },
      }, controller.signal);
      if (!mountedRef.current || controller.signal.aborted || previewAbortRef.current !== controller) return;
      setPreview(data.preview);
      setPreviewSignature(signature);
      setFormExpanded(false);
    } catch (err: any) {
      if (controller.signal.aborted || !mountedRef.current || previewAbortRef.current !== controller) return;
      setError("JD 分析失败: " + err.message);
    } finally {
      if (previewAbortRef.current === controller) {
        previewAbortRef.current = null;
        busyRef.current = false;
        if (mountedRef.current) setPreviewing(false);
      }
    }
  };

  const handleStart = async () => {
    if (!canStart || busyRef.current) return;
    busyRef.current = true;
    setStarting(true);
    setStartProgress("");
    setRunId(null);
    setRetrievalNotice("");
    setPipelineStages({});
    setError("");
    startAbortRef.current?.abort();
    const controller = new AbortController();
    startAbortRef.current = controller;
    let persisted: JobTarget | null = null;
    const requestInputs = {
      payload,
      preview,
      previewSignature,
      interviewDate: interviewDate || null,
      dailyMinutes,
    };
    const requestSignature = (targetId: string | null) => JSON.stringify({ ...requestInputs, targetId });
    const memoryRequest = startRequestRef.current;
    const currentSignature = requestSignature(savedTargetRef.current?.id ?? initialTarget?.id ?? null);
    let previousRequest = memoryRequest?.signature === currentSignature
      ? memoryRequest
      : readPendingJobPrepStart(startRequestStorageKey);
    if (
      savedTargetRef.current &&
      previousRequest &&
      savedTargetRef.current.version !== previousRequest.target.version
    ) {
      previousRequest = null;
      startRequestRef.current = null;
      writePendingJobPrepStart(startRequestStorageKey, null);
    }
    const requestKey = previousRequest?.signature === currentSignature
      ? previousRequest.requestKey
      : crypto.randomUUID();
    try {
      // Reuse the exact target version sent with a previous failed/dropped
      // request. Saving it again would bump its version and make a safe retry
      // look like a different idempotency payload to the server.
      persisted = previousRequest?.signature === currentSignature
        ? previousRequest.target
        : await persistTarget();
      if (!mountedRef.current || controller.signal.aborted) {
        clearJobPrepDraft();
        return;
      }
      const pendingRequest = { signature: requestSignature(persisted.id), requestKey, target: persisted };
      startRequestRef.current = pendingRequest;
      writePendingJobPrepStart(startRequestStorageKey, pendingRequest);
      const data = await startJobPrep({ ...payload, preview_data: preview, job_target_id: persisted.id, job_target_version: persisted.version }, {
        onRun: (id) => {
          if (mountedRef.current && startAbortRef.current === controller) {
            setRunId(id);
          }
        },
        onProgress: (msg) => {
          if (mountedRef.current && startAbortRef.current === controller) {
            setStartProgress(msg);
            if (isRetrievalProgressNotice(msg)) setRetrievalNotice(msg);
          }
        },
        onStage: (evt) => {
          if (mountedRef.current && startAbortRef.current === controller) {
            setPipelineStages((prev) => applyStageEvent(prev, evt));
          }
        },
      }, controller.signal, requestKey);
      if (!mountedRef.current || controller.signal.aborted || startAbortRef.current !== controller) return;
      startRequestRef.current = null;
      if (readPendingJobPrepStart(startRequestStorageKey)?.requestKey === requestKey) {
        writePendingJobPrepStart(startRequestStorageKey, null);
      }
      // The session is created — this form's job is done. Clear the draft so
      // returning to the page starts fresh instead of resurrecting a used JD.
      clearJobPrepDraft();
      navigate(`/interview/${data.session_id}`, { state: data });
    } catch (err: any) {
      if (controller.signal.aborted || !mountedRef.current || startAbortRef.current !== controller) return;
      if (isTerminalStartError(err)) {
        startRequestRef.current = null;
        writePendingJobPrepStart(startRequestStorageKey, null);
      }
      setRunId(null);
      const msg = "启动失败: " + err.message;
      setError(msg);
      // If persistTarget already created/updated the target on the server, sync
      // parent URL/list state so refreshing or retrying uses the saved target
      // (with its preview preserved) instead of losing the draft on `?new=1`.
      if (persisted) {
        toast.error(msg);
        clearJobPrepDraft();
        onSaved(persisted);
      }
    } finally {
      if (startAbortRef.current === controller) {
        startAbortRef.current = null;
        busyRef.current = false;
        if (mountedRef.current) setStarting(false);
      }
    }
  };

  const showFormOpen = !preview || formExpanded;
  const alignment = preview?.resume_alignment;
  const expressionGaps = (alignment?.expression_gaps || []).filter((item): item is string => typeof item === "string" && !!item.trim());
  const evidenceGaps = (alignment?.evidence_gaps || []).filter((item): item is string => typeof item === "string" && !!item.trim());
  const capabilityGaps = (alignment?.capability_gaps || []).filter((item): item is string => typeof item === "string" && !!item.trim());
  const hasCategorizedGaps = expressionGaps.length > 0 || evidenceGaps.length > 0 || capabilityGaps.length > 0;
  const hardRequirements = (alignment?.hard_requirements || []).filter(
    (item): item is HardRequirement => !!item && typeof item.requirement === "string" && !!item.requirement.trim(),
  );
  const matchedTopic = useMemo(
    () =>
      preview
        ? matchBestEnabledTopic(
            topics,
            capabilityGaps,
            preview.prep_priorities || [],
            preview.focus_areas || [],
          )
        : null,
    [capabilityGaps, preview, topics],
  );
  const targetRoleLabel =
    [company.trim(), (preview?.position || position).trim()].filter(Boolean).join(" · ") || "目标岗位";

  const handleOpenRewriteCoach = () => {
    const items = expressionGaps.slice(0, 3).map((g, i) => `${i + 1}. ${g}`).join("\n");
    dispatchOpenCoachAssistant(
      `我正在准备「${targetRoleLabel}」，JD 分析指出以下简历表达缺口：\n${items}\n请参考 resume-evidence-audit 教练指南，帮我把对应经历改写为紧扣 JD、具备清晰动作与结果证据的简历表述。`,
    );
  };

  const handleOpenGrillCoach = () => {
    const items = evidenceGaps.slice(0, 3).map((g, i) => `${i + 1}. ${g}`).join("\n");
    dispatchOpenCoachAssistant(
      `我正在准备「${targetRoleLabel}」，目前简历在以下方面证据不足：\n${items}\n请参考 resume-claim-grill 教练指南，按面试官追问标准对我逐项压测核验，帮我补齐指标口径、个人职责边界和故障案例。`,
    );
  };

  const jdFormFields = (
    <fieldset disabled={busy || savedTarget?.status === "archived"} className="space-y-5 min-w-0">
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="space-y-1.5">
          <Label htmlFor="target-company" className="text-xs">公司（可选）</Label>
          <Input id="target-company" maxLength={200} placeholder="公司名称" value={company} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setCompany(e.target.value)} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="target-position" className="text-xs">岗位</Label>
          <Input id="target-position" maxLength={200} placeholder="例：AI 后端工程师" value={position} onChange={(e: React.ChangeEvent<HTMLInputElement>) => setPosition(e.target.value)} />
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div className="space-y-1.5 min-w-0"><Label htmlFor="target-date" className="text-xs">面试日期（可选）</Label><Input id="target-date" type="date" className="min-w-0 max-w-full" value={interviewDate} onChange={(event) => setInterviewDate(event.target.value)} /></div>
        <div className="space-y-1.5">
          <Label htmlFor="target-budget" className="text-xs">每日预算（分钟）</Label>
          <Input
            id="target-budget"
            type="number"
            min={15}
            max={180}
            step={15}
            value={dailyMinutesInput}
            onChange={(event) => setDailyMinutesInput(event.target.value)}
            onBlur={() => {
              if (Number.isFinite(parsedDailyMinutes) && dailyMinutesInput.trim() !== "") {
                setDailyMinutesInput(String(Math.trunc(parsedDailyMinutes)));
              }
            }}
          />
        </div>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="target-jd" className="text-xs">岗位 JD</Label>
        <Textarea
          id="target-jd" maxLength={200000} className="min-h-[150px] sm:min-h-[200px] resize-y"
          placeholder="粘贴完整 JD。内容越完整，问题预测和岗位匹配分析越准。"
          value={jdText}
          onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setJdText(e.target.value)}
        />
        <div className="text-[12px] text-dim">{jdText.trim().length} 字</div>
      </div>

      <div className="rounded-[6px] border border-border bg-secondary/50 px-4 py-3.5">
        <label className={cn("flex items-start gap-3 cursor-pointer", !resumeFile && "opacity-70")}>
          <input
            type="checkbox"
            className="mt-1 shrink-0 accent-primary"
            checked={useResume}
            disabled={loadingResume}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setUseResume(e.target.checked)}
          />
          <div className="flex-1 min-w-0">
            <div className="flex flex-wrap items-center gap-2 mb-1">
              <span className="text-sm font-medium">结合简历生成针对性追问</span>
              <Badge variant={resumeFile ? "blue" : "secondary"}>
                {loadingResume ? "检查中" : resumeFile ? "已可用" : "未上传简历"}
              </Badge>
            </div>
            <div className="text-[13px] text-dim leading-relaxed break-words [overflow-wrap:anywhere]">
              {resumeFile
                ? `已检测到简历：${resumeFile.filename}。开启后，问题会直接对照你的项目和岗位要求。`
                : "当前没有可用简历。你仍然可以只基于 JD 做岗位拆解和定向训练。"}
            </div>
          </div>
        </label>
      </div>
    </fieldset>
  );

  return (
    <div className="job-editor">
      <div className="w-full">
        <div className="mb-6 animate-fade-in flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-xl font-semibold">{savedTarget ? savedTarget.position : "新建目标岗位"}</h2>
            {savedTarget && <p className="text-xs text-dim mt-2">版本 {savedTarget.version} · {savedTarget.status === "archived" ? "已归档" : "已保存"}</p>}
          </div>
          {preview && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-expanded={showFormOpen}
              onClick={() => setFormExpanded((prev) => !prev)}
            >
              <Pencil size={13} />
              {showFormOpen ? "收起岗位与 JD 原文" : "编辑岗位与 JD 原文"}
            </Button>
          )}
        </div>

        {error && (
          <div className="mb-4 px-4 py-3 rounded-md border text-sm animate-fade-in" style={{ borderColor: "color-mix(in srgb, var(--sig-danger) 35%, transparent)", background: "color-mix(in srgb, var(--sig-danger) 8%, transparent)", color: "var(--sig-danger)" }}>
            {error}
          </div>
        )}

        {!savedTarget && preview && !previewStale && (
          <div className="mb-4 px-4 py-3 rounded-md border border-border/70 bg-secondary/40 text-xs text-dim flex flex-wrap items-center justify-between gap-2 animate-fade-in">
            <span>当前岗位分析已暂存于本地草稿；点击「保存岗位」或「开始定向训练」后将正式写入目标岗位列表。</span>
          </div>
        )}

        {previewStale && (
          <div className="mb-4 px-4 py-3 rounded-md border text-sm animate-fade-in" style={{ borderColor: "color-mix(in srgb, var(--sig-warning) 35%, transparent)", background: "color-mix(in srgb, var(--sig-warning) 8%, transparent)", color: "var(--sig-warning)" }}>
            你修改了 JD 或岗位信息，请重新分析后再开始训练。
          </div>
        )}

        {!preview && <div className="mb-6">{jdFormFields}</div>}

        {preview && (
          <div className="space-y-6 animate-fade-in mb-6">
            <Card>
              <CardContent className="p-4 md:p-6">
                <div className="flex items-start justify-between gap-4 flex-wrap mb-4">
                  <div>
                    <div className="flex items-center gap-2 mb-2">
                      <BriefcaseBusiness size={18} className="text-tertiary" />
                      <span className="text-lg font-semibold">
                        {preview.company ? `${preview.company} · ` : ""}{preview.position || "目标岗位"}
                      </span>
                    </div>
                    <p className="text-sm text-dim leading-relaxed">{preview.role_summary}</p>
                  </div>
                  <Badge variant={preview.resume_alignment?.resume_used ? "blue" : "secondary"}>
                    {preview.resume_alignment?.resume_used ? "JD + 简历联动" : "仅 JD 分析"}
                  </Badge>
                </div>

                {alignment?.fit_assessment && (
                  <div className="rounded-xl bg-tertiary/8 border border-tertiary/15 px-4 py-3 text-sm leading-relaxed">
                    <div className="text-[13px] font-semibold text-tertiary mb-1.5">岗位匹配判断</div>
                    {alignment.fit_assessment}
                  </div>
                )}

                {hardRequirements.length > 0 && (
                  <div className="mt-4 pt-4 border-t border-border">
                    <div className="flex items-center gap-2 mb-2.5">
                      <ClipboardCheck size={15} className="text-primary" />
                      <span className="text-[13px] font-semibold">硬性门槛核对</span>
                      <span className="text-xs text-dim">（{hardRequirements.length} 项）</span>
                    </div>
                    <div className="space-y-2">
                      {hardRequirements.map((item, idx) => {
                        const meta = hardRequirementStatusMeta(item.status);
                        return (
                          <div
                            key={`${item.requirement}-${idx}`}
                            className="flex flex-wrap items-start justify-between gap-2 rounded-xl border border-border bg-secondary/40 px-3.5 py-2.5"
                          >
                            <div className="min-w-0 flex-1">
                              <div className="text-sm font-medium leading-snug break-words">{item.requirement}</div>
                              {item.evidence && (
                                <div className="text-xs text-dim leading-relaxed mt-0.5 break-words">{item.evidence}</div>
                              )}
                            </div>
                            <Badge variant={meta.variant} className="shrink-0">
                              {meta.label}
                            </Badge>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              <Card>
                <CardContent className="p-4 md:p-6">
                  <div className="flex items-center gap-2 mb-4">
                    <Target size={17} className="text-primary" />
                    <span className="font-semibold">核心考察点</span>
                  </div>
                  <div className="space-y-3">
                    {(preview.focus_areas || []).map((item, idx) => (
                      <div key={`${item.area}-${idx}`} className="rounded-xl border border-border px-4 py-3">
                        <div className="flex items-center justify-between gap-3 mb-1.5">
                          <span className="font-medium text-sm">{item.area}</span>
                          <Badge variant={priorityVariant(item.priority || "")}>{item.priority || "normal"}</Badge>
                        </div>
                        <div className="text-[13px] text-dim leading-relaxed">{item.reason}</div>
                      </div>
                    ))}
                  </div>
                </CardContent>
              </Card>

              <Card>
                <CardContent className="p-4 md:p-6">
                  <div className="flex items-center gap-2 mb-4">
                    <ShieldAlert size={17} className="text-red" />
                    <span className="font-semibold">面试前优先补强</span>
                  </div>
                  <div className="space-y-3">
                    {(preview.prep_priorities || []).length > 0 && (
                      <div className="space-y-2">
                        {(preview.prep_priorities || []).map((item, idx) => (
                          <div key={`${item}-${idx}`} className="rounded-xl bg-red/8 border border-red/15 px-4 py-3 text-sm leading-relaxed">
                            {item}
                          </div>
                        ))}
                      </div>
                    )}

                    {hasCategorizedGaps ? (
                      <div className="space-y-3 pt-1">
                        {expressionGaps.length > 0 && (
                          <div className="space-y-2">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-2">
                                <Badge variant="blue">表达缺口</Badge>
                                <span className="text-xs text-dim">做过但简历未写清 · 建议优化简历表述</span>
                              </div>
                              <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                className="h-9 md:h-7 px-3 md:px-2.5 text-xs gap-1"
                                onClick={handleOpenRewriteCoach}
                              >
                                <MessageSquareText size={12} />
                                唤起教练改写
                              </Button>
                            </div>
                            {expressionGaps.map((item, idx) => (
                              <div key={`expr-gap-${idx}`} className="rounded-xl bg-tertiary/8 border border-tertiary/15 px-3.5 py-2.5 text-sm leading-relaxed">
                                {item}
                              </div>
                            ))}
                          </div>
                        )}

                        {evidenceGaps.length > 0 && (
                          <div className="space-y-2">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-2">
                                <Badge variant="warning">证据不足</Badge>
                                <span className="text-xs text-dim">需补充指标口径、个人边界或故障案例</span>
                              </div>
                              <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                className="h-9 md:h-7 px-3 md:px-2.5 text-xs gap-1"
                                onClick={handleOpenGrillCoach}
                              >
                                <MessageSquareText size={12} />
                                唤起教练压测
                              </Button>
                            </div>
                            {evidenceGaps.map((item, idx) => (
                              <div key={`evid-gap-${idx}`} className="rounded-xl bg-warning/8 border border-warning/15 px-3.5 py-2.5 text-sm leading-relaxed">
                                {item}
                              </div>
                            ))}
                          </div>
                        )}

                        {capabilityGaps.length > 0 && (
                          <div className="space-y-2">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-2">
                                <Badge variant="destructive">真实缺口</Badge>
                                <span className="text-xs text-dim">建议通过专项训练或知识补齐</span>
                              </div>
                              <div className="flex items-center gap-1.5">
                                <Button
                                  type="button"
                                  variant="outline"
                                  size="sm"
                                  className="h-9 md:h-7 px-3 md:px-2.5 text-xs"
                                  onClick={() =>
                                    navigate(
                                      `/training?mode=topic_drill${matchedTopic ? `&topic=${encodeURIComponent(matchedTopic)}` : ""}`,
                                    )
                                  }
                                >
                                  专项训练
                                  <ArrowRight size={12} />
                                </Button>
                                <Button
                                  type="button"
                                  variant="ghost"
                                  size="sm"
                                  className="h-9 md:h-7 px-3 md:px-2.5 text-xs"
                                  onClick={() =>
                                    navigate(
                                      `/knowledge-training?${
                                        alignment?.resume_used
                                          ? "source=resume"
                                          : matchedTopic
                                            ? `topic=${encodeURIComponent(matchedTopic)}`
                                            : "source=scatter"
                                      }`,
                                    )
                                  }
                                >
                                  知识卡片
                                  <ArrowRight size={12} />
                                </Button>
                              </div>
                            </div>
                            {capabilityGaps.map((item, idx) => (
                              <div key={`cap-gap-${idx}`} className="rounded-xl bg-red/8 border border-red/15 px-3.5 py-2.5 text-sm leading-relaxed">
                                {item}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    ) : (
                      (alignment?.risk_gaps || []).length > 0 && (
                        <div className="space-y-2">
                          {alignment?.risk_gaps?.map((item, idx) => (
                            <div key={`gap-${idx}`} className="rounded-xl bg-secondary px-4 py-3 text-sm text-dim leading-relaxed">
                              {item}
                            </div>
                          ))}
                        </div>
                      )
                    )}
                  </div>
                </CardContent>
              </Card>
            </div>

            {(preview.resume_alignment?.matching_evidence?.length > 0 || preview.resume_alignment?.recommended_stories?.length > 0) && (
              <Card>
                <CardContent className="p-4 md:p-6">
                  <div className="flex items-center gap-2 mb-4">
                    <FileText size={17} className="text-green" />
                    <span className="font-semibold">简历对位建议</span>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div>
                      <div className="text-[13px] font-semibold text-green mb-2">你现在能打的点</div>
                      <div className="space-y-2">
                        {(preview.resume_alignment?.matching_evidence || []).map((item: string, idx: number) => (
                          <div key={`evidence-${idx}`} className="rounded-xl bg-green/8 border border-green/15 px-4 py-3 text-sm leading-relaxed">
                            {item}
                          </div>
                        ))}
                      </div>
                    </div>
                    <div>
                      <div className="text-[13px] font-semibold text-primary mb-2">优先拿来讲的经历</div>
                      <div className="space-y-2">
                        {(preview.resume_alignment?.recommended_stories || []).map((item: any, idx: number) => (
                          <div key={`story-${idx}`} className="rounded-xl bg-secondary px-4 py-3">
                            <div className="text-sm font-medium mb-1">{item.project}</div>
                            <div className="text-[13px] text-dim leading-relaxed">{item.reason}</div>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                </CardContent>
              </Card>
            )}

            <Card>
              <CardContent className="p-4 md:p-6">
                <div className="flex items-center gap-2 mb-4">
                  <Sparkles size={17} className="text-primary" />
                  <span className="font-semibold">高概率提问方向</span>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {(preview.likely_question_groups || []).map((group: any, idx: number) => (
                    <div key={`${group.title}-${idx}`} className="rounded-xl border border-border px-4 py-4">
                      <div className="text-sm font-medium mb-1.5">{group.title}</div>
                      <div className="text-[13px] text-dim leading-relaxed mb-3">{group.reason}</div>
                      <div className="space-y-2">
                        {(group.sample_questions || []).map((q: string, qIdx: number) => (
                          <div key={`${q}-${qIdx}`} className="text-sm leading-relaxed text-text bg-secondary rounded-lg px-3 py-2.5">
                            {q}
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </CardContent>
            </Card>
          </div>
        )}

        {preview && (
          <Card interactive={false} className="mb-6">
            <CardContent className="p-0">
              <button
                type="button"
                aria-expanded={showFormOpen}
                onClick={() => setFormExpanded((prev) => !prev)}
                className="w-full flex items-center justify-between gap-3 px-4 py-3.5 md:px-5 text-left hover:bg-secondary/40 transition-colors cursor-pointer"
              >
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  <Pencil size={14} className="text-primary shrink-0" />
                  <span className="text-sm font-semibold text-text">编辑岗位与 JD 原文</span>
                  <span className="text-xs text-dim font-mono">
                    {company.trim() ? `${company.trim()} · ` : ""}
                    {jdText.trim().length} 字 · {dailyMinutesValid ? dailyMinutes : "—"} 分钟/天
                    {useResume ? " · 结合简历" : ""}
                  </span>
                </div>
                <ChevronDown
                  size={16}
                  className={cn("text-dim shrink-0 transition-transform duration-200", showFormOpen && "rotate-180")}
                />
              </button>
              {showFormOpen && (
                <div className="border-t border-border p-4 md:p-5 animate-fade-in">
                  {jdFormFields}
                </div>
              )}
            </CardContent>
          </Card>
        )}

        {(previewing || starting) && <p role="status" className="text-sm text-dim mt-3 break-words">{previewing ? previewProgress || "正在分析岗位..." : startProgress || "正在准备训练..."}</p>}
        {runId && starting && (
          <div className="mt-3 text-xs text-dim flex flex-wrap items-center justify-between gap-3">
            <span>训练已登记，离开页面后仍会继续准备。</span>
            <Button type="button" size="sm" variant="outline" className="min-h-9 md:min-h-8" onClick={() => navigate("/workspace")}>
              去工作台查看结果
            </Button>
          </div>
        )}
        {retrievalNotice && (
          <div className="mt-3 rounded-md border border-border/60 bg-muted/30 px-3 py-2 text-xs flex flex-wrap items-center gap-2">
            <span className="text-dim font-mono">{retrievalNotice}</span>
            {(retrievalNotice.includes("索引准备中") || retrievalNotice.includes("索引重建中")) && (
              <span className="sig-badge sig-badge-warning text-[10px] py-0 px-1.5">
                索引重建中
              </span>
            )}
            {retrievalNotice.includes("关键词检索已降级") && (
              <span className="sig-badge sig-badge-warning text-[10px] py-0 px-1.5">
                关键词检索已降级
              </span>
            )}
          </div>
        )}
        {Object.keys(pipelineStages).length > 0 && (
          <div className="mt-3 space-y-3">
            <PipelineTimeline stages={pipelineStages} />
            {pipelineStages.retrieve?.rag_metrics && (
              <RAGMetricsPanel metrics={pipelineStages.retrieve.rag_metrics} />
            )}
          </div>
        )}

        <div className="job-editor-actions">
          <Button variant="outline" disabled={!canSave} onClick={handleSave}>
            {saving ? <Loader2 size={16} className="animate-spin" /> : <Save size={16} />}保存岗位
          </Button>
          <Button variant="outline" disabled={!canPreview} onClick={handlePreview}>
            {previewing ? <Loader2 size={16} className="animate-spin" /> : <Sparkles size={16} />}{preview ? "重新分析" : "分析岗位"}
          </Button>
          <Button disabled={!canStart} onClick={handleStart}>
            {starting ? <Loader2 size={16} className="animate-spin" /> : <Play size={16} />}开始定向训练
          </Button>
        </div>
        {savedTarget?.recent_sessions && savedTarget.recent_sessions.length > 0 && <section className="mt-8 border-t border-border pt-5">
          <h3 className="text-base font-semibold mb-3">关联训练</h3>
          {savedTarget.recent_sessions.map((session) => <button key={session.session_id} className="workspace-session-row w-full text-left" onClick={() => navigate(`/${session.status === "completed" ? "review" : "interview"}/${session.session_id}`)}>
            <FileText size={16} /><span className="flex-1">{session.position || session.topic || "面试训练"}</span><span className="text-xs text-dim">{session.status === "completed" ? `得分 ${session.avg_score ?? "-"}` : "进行中"} · v{session.job_target_version ?? 1}</span><ArrowRight size={15} />
          </button>)}
        </section>}
      </div>
    </div>
  );
}
