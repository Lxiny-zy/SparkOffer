import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  Brain,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Eye,
  EyeOff,
  FileText,
  HelpCircle,
  Layers,
  Lightbulb,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Target,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { Markdown } from "@/components/ChatBubble";
import { getTopicIcon } from "../utils/topicIcons";
import useDraftPersist, { readDraft } from "../hooks/useDraftPersist";
import { userDraftKey } from "../lib/userDrafts";
import { useAuth } from "../contexts/AuthContext";
import ResumeCardIndexPanel, { type ResumeScope } from "../components/ResumeCardIndexPanel";
import { uploadResume } from "../api/interview";
import {
  RESUME_SUPPLEMENT_TOPIC,
  buildResumeIndex,
  generateKnowledgeTrainingCards,
  generateResumeCards,
  getDueKnowledgeCards,
  getKnowledgeTrainingAvailability,
  getResumeIndex,
  getSavedKnowledgeCards,
  reviewKnowledgeCard,
  supplementResumeGaps,
  type Familiarity,
  type KnowledgeTrainingAvailabilityItem,
  type KnowledgeTrainingCard,
  type KnowledgeTrainingDepth,
  type KnowledgeTrainingMode,
  type ResumeIndexState,
} from "../api/knowledgeTraining";

const MAX_RESUME_SIZE_BYTES = 30 * 1024 * 1024;

type StudyMode = "new" | "review" | "saved";
/** 散落 = one user-picked topic; 聚合 = resume-anchored index across all topics. */
type CardSource = "scatter" | "resume";
type ResumeIndexJob = { kind: "build" } | { kind: "supplement"; pointIds?: string[] };

const SOURCE_STORAGE_KEY = "knowledge-training:source";
const RESUME_SESSION_KEY = "knowledge-training:session:__resume__";

function readStoredSource(): CardSource {
  try {
    return localStorage.getItem(SOURCE_STORAGE_KEY) === "resume" ? "resume" : "scatter";
  } catch {
    return "scatter";
  }
}

const COUNT_OPTIONS = [3, 5, 10];
const MODE_OPTIONS: { value: KnowledgeTrainingMode; label: string }[] = [
  { value: "random", label: "随机知识点" },
  { value: "high_freq", label: "高频考点" },
];
const DEPTH_OPTIONS: { value: KnowledgeTrainingDepth; label: string }[] = [
  { value: "basic", label: "基础记忆" },
  { value: "understand", label: "例子理解" },
  { value: "interview_expression", label: "面试表达" },
];

function hasBlockMarkdown(text: string): boolean {
  return /```|^\s{0,3}(?:[-*+]\s+|\d+[.)、]\s+|#{1,6}\s+|>\s+|\|.+\|)/m.test(text);
}

function normalizeKnowledgeMarkdown(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return trimmed;

  // 新数据后端已格式化为 Markdown，含块级结构时直接渲染
  if (hasBlockMarkdown(trimmed)) return trimmed;

  // 旧数据兜底：多行无标记纯文本转成列表，单行原样作为段落
  const lines = trimmed
    .split(/\n+/)
    .map((line) => line.replace(/^\s*(?:[-*+]\s+|\d+[.)、]\s+)/, "").trim())
    .filter(Boolean);
  return lines.length > 1 ? lines.map((line) => `- ${line}`).join("\n") : trimmed;
}

function CardMarkdown({ children, className }: { children: string; className?: string }) {
  return (
    <div className={cn("md-content text-sm leading-7 text-text/90", className)}>
      <Markdown>{children}</Markdown>
    </div>
  );
}

function sourceLabel(card: KnowledgeTrainingCard): string {
  const ref = card.source_refs?.[0];
  if (!ref) return "无来源";
  return ref.header_path ? `${ref.filename} / ${ref.header_path}` : ref.filename;
}

function familiarityLabel(value?: Familiarity) {
  if (value === "known") return "已掌握";
  if (value === "uncertain") return "模糊";
  if (value === "unknown") return "不会";
  return "未标记";
}

function familiarityClass(value?: Familiarity) {
  if (value === "known") return "border-green/40 bg-green/10 text-green";
  if (value === "uncertain") return "border-orange/40 bg-orange/10 text-orange";
  if (value === "unknown") return "border-red/40 bg-red/10 text-red";
  return "border-border bg-secondary/40 text-dim";
}

export default function KnowledgeTraining() {
  const { user } = useAuth();
  const [searchParams] = useSearchParams();
  const [availability, setAvailability] = useState<Record<string, KnowledgeTrainingAvailabilityItem>>({});
  const [selected, setSelected] = useState<string>("");
  const [count, setCount] = useState(5);
  const [mode, setMode] = useState<KnowledgeTrainingMode>("random");
  const [depth, setDepth] = useState<KnowledgeTrainingDepth>("understand");
  const [cards, setCards] = useState<KnowledgeTrainingCard[]>([]);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [revealedAnswers, setRevealedAnswers] = useState<Record<string, boolean>>({});
  const [familiarity, setFamiliarity] = useState<Record<string, Familiarity>>({});
  const reviewRequests = useRef(new Set<string>());
  const [reviewingCardId, setReviewingCardId] = useState<string | null>(null);
  const [loadingTopics, setLoadingTopics] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [progress, setProgress] = useState("");
  const [error, setError] = useState("");
  // 新卡生成 vs 到期复习 (SM-2 driven).
  const [studyMode, setStudyMode] = useState<StudyMode>("new");
  const [presentation, setPresentation] = useState<"learn" | "test">("test");
  const [revealedHints, setRevealedHints] = useState<Record<string, boolean>>({});
  // Aggregated (resume) mode state.
  const [source, setSource] = useState<CardSource>(readStoredSource);
  const [resumeState, setResumeState] = useState<ResumeIndexState | null>(null);
  const [resumeLoading, setResumeLoading] = useState(false);
  const [building, setBuilding] = useState(false);
  const [buildProgress, setBuildProgress] = useState("");
  const [uploading, setUploading] = useState(false);
  const [scope, setScope] = useState<ResumeScope>({});
  const [showResumeIndex, setShowResumeIndex] = useState(false);
  const buildAbort = useRef<AbortController | null>(null);
  const cardAbortRef = useRef<AbortController | null>(null);
  const cardGenRef = useRef(0);
  const generatingRef = useRef(false);

  const cancelCardStream = useCallback(() => {
    cardGenRef.current += 1;
    cardAbortRef.current?.abort();
    cardAbortRef.current = null;
    generatingRef.current = false;
    setGenerating(false);
    setProgress("");
  }, []);

  const isResume = source === "resume";
  const resumeIndex = resumeState?.index ?? null;
  const topicKeys = Object.keys(availability);
  const selectedInfo = selected ? availability[selected] : null;
  const currentCard = cards[currentIndex] || null;
  const dueCount = isResume ? resumeIndex?.card_totals.due ?? 0 : selectedInfo?.due_count ?? 0;
  const savedCount = isResume ? resumeIndex?.card_totals.cards ?? 0 : selectedInfo?.saved_count ?? 0;

  const loadAvailability = useCallback(async () => {
    setLoadingTopics(true);
    try {
      const data = await getKnowledgeTrainingAvailability();
      setAvailability(data.topics);
      const keys = Object.keys(data.topics);
      // Prefer ?topic= URL param (e.g. from Profile weak-point links), then
      // existing state, then first available topic.
      const urlTopic = searchParams.get("topic");
      const preferredTopic = urlTopic && data.topics[urlTopic] ? urlTopic : null;
      setSelected((prev) => preferredTopic || (prev && data.topics[prev] ? prev : keys[0] || ""));
    } catch (e: any) {
      setError(e.message || "加载知识库模块失败");
    } finally {
      setLoadingTopics(false);
    }
  }, [searchParams]);

  useEffect(() => {
    loadAvailability();
  }, [loadAvailability]);

  const loadResumeIndex = useCallback(async () => {
    setResumeLoading(true);
    try {
      const state = await getResumeIndex();
      setResumeState(state);
      return state;
    } catch (e: any) {
      setError(e.message || "加载简历知识索引失败");
      return null;
    } finally {
      setResumeLoading(false);
    }
  }, []);

  // Follow a server-side index job (build, or AI gap supplement). Both share one
  // busy state because the backend runs at most one index job per user. The
  // build endpoint attaches to whatever job is running, so it is also how a
  // reloaded page resumes showing progress.
  const runIndexJob = useCallback(async (job: ResumeIndexJob) => {
    if (buildAbort.current) return;
    const controller = new AbortController();
    buildAbort.current = controller;
    setBuilding(true);
    setBuildProgress(job.kind === "supplement" ? "正在启动知识缺口补写…" : "正在启动简历分析…");
    setError("");
    try {
      if (job.kind === "supplement") {
        const result = await supplementResumeGaps(job.pointIds, { onProgress: setBuildProgress }, controller.signal);
        if (!controller.signal.aborted) {
          const written = result?.written.length ?? 0;
          const failed = result?.failed.length ?? 0;
          if (written > 0) {
            toast.success(`已补写 ${written} 个知识点，可直接生成简历卡片${failed ? `（${failed} 个未成功，可重试）` : ""}`);
          } else {
            toast.error("本次没有成功补写的知识点，请稍后重试");
          }
        }
      } else {
        await buildResumeIndex({ onProgress: setBuildProgress }, controller.signal);
        if (!controller.signal.aborted) toast.success("简历知识索引已构建");
      }
    } catch (e: any) {
      if (e?.name !== "AbortError") {
        toast.error(e?.message || (job.kind === "supplement" ? "知识缺口补写失败" : "简历索引构建失败"));
      }
    } finally {
      if (buildAbort.current === controller) buildAbort.current = null;
      if (!controller.signal.aborted) {
        setBuilding(false);
        setBuildProgress("");
        loadResumeIndex();
        loadAvailability();
      }
    }
  }, [loadAvailability, loadResumeIndex]);

  const runBuild = useCallback(() => runIndexJob({ kind: "build" }), [runIndexJob]);
  const runSupplement = useCallback(
    (pointIds?: string[]) => runIndexJob({ kind: "supplement", pointIds }),
    [runIndexJob],
  );

  // Stop observing index jobs and abort any in-flight card stream when leaving the page.
  useEffect(() => () => {
    cardGenRef.current += 1;
    cardAbortRef.current?.abort();
    buildAbort.current?.abort();
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(SOURCE_STORAGE_KEY, source);
    } catch {
      // storage unavailable — the choice just won't persist
    }
    if (source !== "resume") return;
    loadResumeIndex().then((state) => {
      // The build endpoint attaches to any running index job (build or supplement).
      if (state?.build.status === "building") runBuild();
    });
  }, [source, loadResumeIndex, runBuild]);

  // A rebuild can drop the anchor/point the user had scoped to; fall back to
  // the whole resume instead of sending ids the backend no longer knows.
  useEffect(() => {
    if (!scope.anchorId && !scope.pointId) return;
    const anchors = resumeIndex?.anchors ?? [];
    const anchorOk = !scope.anchorId || anchors.some((a) => a.id === scope.anchorId);
    const pointOk = !scope.pointId || anchors.some((a) => a.points.some((p) => p.id === scope.pointId));
    if (!anchorOk || !pointOk) setScope({});
  }, [resumeIndex, scope]);

  const handleResumeUpload = useCallback(async (file: File) => {
    if (uploading || building || generatingRef.current) return;
    if (!file.name.toLowerCase().endsWith(".pdf")) {
      toast.error("仅支持上传 PDF 格式简历");
      return;
    }
    if (file.size > MAX_RESUME_SIZE_BYTES) {
      toast.error("简历文件不能超过 30MB");
      return;
    }
    setUploading(true);
    setError("");
    try {
      await uploadResume(file);
      toast.success("简历已上传，开始深度分析");
      setScope({});
    } catch (e: any) {
      toast.error(e?.message || "简历上传失败");
      return;
    } finally {
      setUploading(false);
    }
    runBuild();
  }, [building, runBuild, uploading]);

  const sessionKey = userDraftKey(user?.id, isResume
    ? RESUME_SESSION_KEY
    : selected ? `knowledge-training:session:${selected}` : "");

  // Familiarity now lives server-side on each card (SM-2 state). Build the
  // in-view lookup from the cards' own familiarity field.
  const hydrateFamiliarity = useCallback((list: KnowledgeTrainingCard[]) => {
    const map: Record<string, Familiarity> = {};
    for (const c of list) {
      if (c.familiarity === "known" || c.familiarity === "uncertain" || c.familiarity === "unknown") {
        map[c.id] = c.familiarity;
      }
    }
    setFamiliarity(map);
  }, []);

  // On topic / mode switch: reset, and in "new" mode restore the last generated
  // session (survives refresh / nav away, avoiding a wasted LLM regeneration).
  useEffect(() => {
    cancelCardStream();
    setRevealedAnswers({});
    setRevealedHints({});
    setError("");
    setCurrentIndex(0);
    if (studyMode === "new") {
      const saved = readDraft<{ cards: KnowledgeTrainingCard[]; currentIndex: number }>(sessionKey);
      if (saved?.cards?.length) {
        setCards(saved.cards);
        setCurrentIndex(Math.min(saved.currentIndex || 0, saved.cards.length - 1));
        hydrateFamiliarity(saved.cards);
        return;
      }
    }
    setCards([]);
    setFamiliarity({});
  }, [sessionKey, studyMode, hydrateFamiliarity, cancelCardStream]);

  // Persist the generated card session per topic (new mode only).
  useDraftPersist({
    key: studyMode === "new" && cards.length > 0 ? sessionKey : null,
    value: { cards, currentIndex },
    isEmpty: (s) => !s.cards.length,
  });

  const markedStats = useMemo(() => {
    const visibleIds = new Set(cards.map((card) => card.id));
    return Object.entries(familiarity).reduce(
      (acc, [id, value]) => {
        if (!visibleIds.has(id)) return acc;
        acc[value] += 1;
        return acc;
      },
      { known: 0, uncertain: 0, unknown: 0 } as Record<Familiarity, number>,
    );
  }, [cards, familiarity]);

  const startTraining = useCallback(async () => {
    if ((!isResume && !selected) || generating || generatingRef.current || uploading) return;
    generatingRef.current = true;
    setGenerating(true);
    setShowResumeIndex(false);
    setProgress("正在准备训练卡片...");
    setError("");
    setCards([]);
    setCurrentIndex(0);
    setRevealedAnswers({});
    setFamiliarity({});
    const gen = ++cardGenRef.current;
    cardAbortRef.current?.abort();
    const controller = new AbortController();
    cardAbortRef.current = controller;
    const isCurrent = () => cardGenRef.current === gen && !controller.signal.aborted;
    const callbacks = {
      onProgress: (msg: string) => {
        if (isCurrent()) setProgress(msg);
      },
      onCard: (card: KnowledgeTrainingCard) => {
        if (!isCurrent()) return;
        setCards((prev) => (prev.some((item) => item.id === card.id) ? prev : [...prev, card]));
      },
    };
    try {
      const result = isResume
        ? await generateResumeCards(
          { count, depth, anchor_id: scope.anchorId, point_id: scope.pointId },
          callbacks,
          controller.signal,
        )
        : await generateKnowledgeTrainingCards(
          { topic: selected, count, mode, depth },
          callbacks,
          controller.signal,
        );
      if (!isCurrent()) return;
      setCards(result.cards);
      setCurrentIndex(0);
      hydrateFamiliarity(result.cards);
      setProgress("");
      toast.success(`已生成 ${result.total} 张训练卡片`);
      loadAvailability(); // refresh saved/due badges
      if (isResume) loadResumeIndex(); // per-point coverage moved
    } catch (e: any) {
      if (!isCurrent() || e?.name === "AbortError") return;
      setError(e.message || "训练卡片生成失败");
      setProgress("");
    } finally {
      if (cardAbortRef.current === controller) cardAbortRef.current = null;
      if (cardGenRef.current === gen) {
        generatingRef.current = false;
        setGenerating(false);
      }
    }
  }, [count, depth, generating, hydrateFamiliarity, isResume, loadAvailability, loadResumeIndex, mode, scope, selected, uploading]);

  const startReview = useCallback(async () => {
    if ((!isResume && !selected) || generating || generatingRef.current || uploading) return;
    generatingRef.current = true;
    setGenerating(true);
    setProgress("正在加载到期卡片...");
    setError("");
    setCards([]);
    setCurrentIndex(0);
    setRevealedAnswers({});
    setFamiliarity({});
    const gen = ++cardGenRef.current;
    cardAbortRef.current?.abort();
    const controller = new AbortController();
    cardAbortRef.current = controller;
    const isCurrent = () => cardGenRef.current === gen && !controller.signal.aborted;
    try {
      const { cards: due } = isResume
        ? await getDueKnowledgeCards(undefined, "resume", controller.signal)
        : await getDueKnowledgeCards(selected, undefined, controller.signal);
      if (!isCurrent()) return;
      setCards(due);
      setCurrentIndex(0);
      hydrateFamiliarity(due);
      setProgress("");
      if (due.length === 0) toast.info("当前没有到期需要复习的卡片");
      else toast.success(`加载了 ${due.length} 张到期卡片`);
    } catch (e: any) {
      if (!isCurrent() || e?.name === "AbortError") return;
      setError(e.message || "加载到期卡片失败");
      setProgress("");
    } finally {
      if (cardAbortRef.current === controller) cardAbortRef.current = null;
      if (cardGenRef.current === gen) {
        generatingRef.current = false;
        setGenerating(false);
      }
    }
  }, [generating, hydrateFamiliarity, isResume, selected, uploading]);

  // Load all server-persisted cards for this topic (incl. unmarked ones). This
  // is the cross-device path: the per-session card view lives in localStorage,
  // but the cards themselves live in SQLite — so on a new browser they're only
  // reachable here, not via the localStorage-restored "new" mode.
  const startSaved = useCallback(async () => {
    if ((!isResume && !selected) || generating || generatingRef.current || uploading) return;
    generatingRef.current = true;
    setGenerating(true);
    setProgress("正在加载已保存卡片...");
    setError("");
    setCards([]);
    setCurrentIndex(0);
    setRevealedAnswers({});
    setFamiliarity({});
    const gen = ++cardGenRef.current;
    cardAbortRef.current?.abort();
    const controller = new AbortController();
    cardAbortRef.current = controller;
    const isCurrent = () => cardGenRef.current === gen && !controller.signal.aborted;
    try {
      const { items } = isResume
        ? await getSavedKnowledgeCards(undefined, undefined, "resume", controller.signal)
        : await getSavedKnowledgeCards(selected, undefined, undefined, controller.signal);
      if (!isCurrent()) return;
      setCards(items);
      setCurrentIndex(0);
      hydrateFamiliarity(items);
      setProgress("");
      if (items.length === 0) toast.info(isResume ? "还没有简历关联卡片" : "当前模块还没有已保存的卡片");
      else toast.success(`加载了 ${items.length} 张已保存卡片`);
    } catch (e: any) {
      if (!isCurrent() || e?.name === "AbortError") return;
      setError(e.message || "加载已保存卡片失败");
      setProgress("");
    } finally {
      if (cardAbortRef.current === controller) cardAbortRef.current = null;
      if (cardGenRef.current === gen) {
        generatingRef.current = false;
        setGenerating(false);
      }
    }
  }, [generating, hydrateFamiliarity, isResume, selected, uploading]);

  // Auto-load on entering "saved" mode or switching topic/source, so the full
  // card set appears without a manual click — the direct fix for "cards vanish
  // on another browser". startSaved guards on selected/generating; deps
  // intentionally omit it (it changes with `generating`) to avoid a reload loop.
  useEffect(() => {
    if (studyMode === "saved" && (isResume || selected)) startSaved();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [studyMode, selected, isResume]);

  const startSession =
    studyMode === "review" ? startReview : studyMode === "saved" ? startSaved : startTraining;

  const setCardFamiliarity = async (value: Familiarity) => {
    if (!currentCard) return;
    const cardId = currentCard.id;
    if (reviewRequests.current.has(cardId)) return;
    reviewRequests.current.add(cardId);
    setReviewingCardId(cardId);
    const prevValue = familiarity[cardId];
    // Optimistic mark; the server applies the SM-2 schedule update.
    // Mirror the mark onto the card object too, so it survives the
    // localStorage round-trip and hydrateFamiliarity() on page/mode switch
    // (which rebuilds the lookup from each card's own `familiarity` field).
    setFamiliarity((prev) => ({ ...prev, [cardId]: value }));
    setCards((prev) => prev.map((c) => (c.id === cardId ? { ...c, familiarity: value } : c)));
    try {
      await reviewKnowledgeCard(cardId, value);
      loadAvailability(); // due/saved counts shifted
      if (isResume) loadResumeIndex();
    } catch (e: any) {
      setFamiliarity((prev) => {
        const next = { ...prev };
        if (prevValue) next[cardId] = prevValue;
        else delete next[cardId];
        return next;
      });
      setCards((prev) =>
        prev.map((c) => (c.id === cardId ? { ...c, familiarity: prevValue ?? "" } : c)),
      );
      toast.error(e?.message || "保存熟悉度失败");
    } finally {
      reviewRequests.current.delete(cardId);
      setReviewingCardId((current) => current === cardId ? null : current);
    }
  };

  const revealCurrent = () => {
    if (!currentCard) return;
    setRevealedAnswers((prev) => ({ ...prev, [currentCard.id]: !prev[currentCard.id] }));
  };

  const resumeReady = !!resumeIndex && resumeIndex.stats.bound_points > 0;
  const canStart = !generating && !uploading && (
    isResume
      ? studyMode !== "new" || (resumeReady && !building)
      : !!selected && (studyMode === "review" || studyMode === "saved" || !!selectedInfo?.available)
  );

  const switchSource = (next: CardSource) => {
    if (next === source || generating) return;
    setSource(next);
  };

  const resumePanel = (
    <ResumeCardIndexPanel
      state={resumeState}
      loading={resumeLoading}
      building={building}
      buildProgress={buildProgress}
      uploading={uploading}
      generating={generating}
      scope={scope}
      onScopeChange={setScope}
      onUpload={handleResumeUpload}
      onBuild={runBuild}
      onSupplement={runSupplement}
    />
  );

  return (
    <div className="sig-page sig-workspace flex flex-1 min-h-0 flex-col overflow-hidden">
      <header className="sig-workspace-header border-b border-border px-4 py-3 md:px-6" style={{ background: "var(--sig-bg)" }}>
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="sig-workspace-heading min-w-0">
            <div className="sig-kicker mb-1">// KNOWLEDGE TRAINING</div>
            <h1 className="sig-workspace-title sig-display">知识训练场</h1>
          </div>
          <div className="sig-workspace-toolbar flex flex-wrap items-center gap-2">
            <div role="group" aria-label="卡片来源" className="flex rounded-md border border-[color:var(--sig-line-2)] p-0.5 text-sm">
              <button
                type="button"
                className={cn(
                  "flex items-center gap-1 rounded px-3 py-1 transition-colors",
                  !isResume ? "bg-primary text-primary-foreground" : "text-dim hover:text-text",
                )}
                onClick={() => switchSource("scatter")}
                disabled={generating}
                aria-pressed={!isResume}
                title="散落：自选一个知识库，按该库生成卡片"
              >
                <Layers size={13} /> 散落
              </button>
              <button
                type="button"
                className={cn(
                  "flex items-center gap-1 rounded px-3 py-1 transition-colors",
                  isResume ? "bg-primary text-primary-foreground" : "text-dim hover:text-text",
                )}
                onClick={() => switchSource("resume")}
                disabled={generating}
                aria-pressed={isResume}
                title="聚合：按简历深度分析结果，跨全部知识库生成针对性卡片"
              >
                <Target size={13} /> 聚合
              </button>
            </div>
            <div className="flex rounded-md border border-[color:var(--sig-line-2)] p-0.5 text-sm">
              <button
                type="button"
                className={cn(
                  "rounded px-3 py-1 transition-colors",
                  studyMode === "new" ? "bg-primary text-primary-foreground" : "text-dim hover:text-text",
                )}
                onClick={() => setStudyMode("new")}
                disabled={generating}
                aria-pressed={studyMode === "new"}
              >
                新卡生成
              </button>
              <button
                type="button"
                className={cn(
                  "flex items-center gap-1 rounded px-3 py-1 transition-colors",
                  studyMode === "review" ? "bg-primary text-primary-foreground" : "text-dim hover:text-text",
                )}
                onClick={() => setStudyMode("review")}
                disabled={generating}
                aria-pressed={studyMode === "review"}
              >
                到期复习
                {dueCount > 0 && (
                  <span className={cn(
                    "rounded-full px-1.5 text-[10px] font-mono",
                    studyMode === "review" ? "bg-primary-foreground/20" : "bg-red/15 text-red",
                  )}>{dueCount}</span>
                )}
              </button>
              <button
                type="button"
                className={cn(
                  "flex items-center gap-1 rounded px-3 py-1 transition-colors",
                  studyMode === "saved" ? "bg-primary text-primary-foreground" : "text-dim hover:text-text",
                )}
                onClick={() => setStudyMode("saved")}
                disabled={generating}
                aria-pressed={studyMode === "saved"}
              >
                已保存
                {savedCount > 0 && (
                  <span className={cn(
                    "rounded-full px-1.5 text-[10px] font-mono",
                    studyMode === "saved" ? "bg-primary-foreground/20" : "bg-secondary text-dim",
                  )}>{savedCount}</span>
                )}
              </button>
            </div>
            {!isResume && (
              <select
                aria-label="Knowledge topic"
                className="h-9 min-w-[150px] rounded-md border border-[color:var(--sig-line-2)] bg-transparent px-3 text-sm focus:outline-none focus:border-[color:var(--sig-accent)]"
                value={selected}
                onChange={(e) => setSelected(e.target.value)}
                disabled={loadingTopics || generating}
              >
                {topicKeys.map((key) => (
                  <option key={key} value={key}>
                    {availability[key]?.name || key}
                    {availability[key]?.due_count ? ` · ${availability[key]?.due_count} 到期` : ""}
                  </option>
                ))}
              </select>
            )}
            {studyMode === "new" && (
              <>
                <select
                  aria-label="Number of training cards"
                  className="h-9 rounded-md border border-[color:var(--sig-line-2)] bg-transparent px-3 text-sm focus:outline-none focus:border-[color:var(--sig-accent)]"
                  value={count}
                  onChange={(e) => setCount(Number(e.target.value))}
                  disabled={generating}
                >
                  {COUNT_OPTIONS.map((n) => <option key={n} value={n}>{n} 张</option>)}
                </select>
                {!isResume && (
                  <select
                    aria-label="Training mode"
                    className="h-9 rounded-md border border-[color:var(--sig-line-2)] bg-transparent px-3 text-sm focus:outline-none focus:border-[color:var(--sig-accent)]"
                    value={mode}
                    onChange={(e) => setMode(e.target.value as KnowledgeTrainingMode)}
                    disabled={generating}
                  >
                    {MODE_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                  </select>
                )}
                <select
                  aria-label="Training depth"
                  className="h-9 rounded-md border border-[color:var(--sig-line-2)] bg-transparent px-3 text-sm focus:outline-none focus:border-[color:var(--sig-accent)]"
                  value={depth}
                  onChange={(e) => setDepth(e.target.value as KnowledgeTrainingDepth)}
                  disabled={generating}
                >
                  {DEPTH_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                </select>
              </>
            )}
            <Button onClick={startSession} disabled={!canStart} size="sm" className="shrink-0">
              {generating ? (
                <Loader2 className="animate-spin" />
              ) : studyMode === "review" ? (
                <RotateCcw />
              ) : studyMode === "saved" ? (
                <Layers />
              ) : (
                <Play />
              )}
              {studyMode === "review" ? "开始复习" : studyMode === "saved" ? "刷新已保存" : "开始训练"}
            </Button>
          </div>
        </div>
      </header>

      <div className="sig-workspace-context border-b border-border/60 px-4 py-2 md:px-6" style={{ background: "color-mix(in srgb, var(--sig-fg) 3%, transparent)" }}>
        <div className="flex flex-wrap items-center gap-3 text-xs text-dim">
          {isResume ? (
            <>
              <span className="flex items-center gap-1.5 text-text">
                <Target size={13} className="text-dim" />
                简历聚合
              </span>
              <span className="flex items-center gap-1">
                <FileText size={13} /> {resumeState?.resume?.filename || "未上传简历"}
              </span>
              {resumeIndex && (
                <span>
                  {resumeIndex.stats.bound_points}/{resumeIndex.stats.points} 个知识点已绑定 ·
                  覆盖 {Object.keys(resumeIndex.stats.topics).length} 个知识库
                </span>
              )}
              {studyMode === "new" && (scope.anchorId || scope.pointId) && (
                <Badge variant="outline" className="text-[10px]">已限定出卡范围</Badge>
              )}
              {building && (
                <span className="flex items-center gap-1 text-primary">
                  <Loader2 size={13} className="animate-spin" /> 索引构建中
                </span>
              )}
            </>
          ) : selectedInfo ? (
            <>
              <span className="flex items-center gap-1.5 text-text">
                <span className="text-dim">{getTopicIcon(selectedInfo.icon, 14)}</span>
                {selectedInfo.name}
              </span>
              <span className="flex items-center gap-1"><FileText size={13} /> {selectedInfo.file_count} 文件</span>
              <span className="flex items-center gap-1"><Layers size={13} /> {selectedInfo.chunk_count} chunks</span>
              {selectedInfo.chunk_count === 0 && selectedInfo.file_count > 0 && (
                <Badge variant="outline" className="text-[10px]">索引未完成，仍可从原文抽样</Badge>
              )}
            </>
          ) : (
            <span>暂无知识库模块</span>
          )}
          {progress && <span className="flex items-center gap-1 text-primary"><Loader2 size={13} className="animate-spin" /> {progress}</span>}
        </div>
      </div>

      <main className="sig-workspace-scroll grid flex-1 min-h-0 gap-4 overflow-y-auto p-4 md:p-6 xl:grid-cols-[minmax(0,1fr)_320px]">
        <section className="min-w-0">
          {error && (
            <div className="mb-4 flex items-start gap-2 rounded-md border border-red/30 bg-red/10 px-3 py-2 text-sm text-red">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {isResume && studyMode === "new" && (!currentCard || showResumeIndex) ? (
            <div className="space-y-4">
              {resumePanel}
              {resumeIndex && (
                <div className="flex flex-col items-start gap-3 rounded-md border border-primary/30 bg-primary/5 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
                  <p className="text-sm leading-6 text-dim">
                    {resumeReady
                      ? "按「出卡少、优先级高」的顺序挑选简历知识点，取其绑定的知识库原文生成追问式卡片。"
                      : "简历知识点暂时都没有对应的知识库内容：先补充知识库，再重建索引。"}
                  </p>
                  <div className="flex shrink-0 gap-2">
                    {currentCard && (
                      <Button variant="outline" onClick={() => setShowResumeIndex(false)} disabled={generating}>
                        返回本轮卡片（{cards.length}）
                      </Button>
                    )}
                    <Button onClick={startTraining} disabled={!canStart}>
                      {generating ? <Loader2 className="animate-spin" /> : <Play />}
                      生成简历卡片
                    </Button>
                  </div>
                </div>
              )}
            </div>
          ) : !currentCard ? (
            <Card interactive={false} className="min-h-[420px]">
              <CardContent className="flex min-h-[420px] flex-col items-center justify-center p-6 text-center">
                {loadingTopics ? (
                  <Loader2 className="mb-3 h-6 w-6 animate-spin text-primary" />
                ) : studyMode === "review" ? (
                  <>
                    <RotateCcw className="mb-3 h-9 w-9 text-primary" />
                    <h2 className="mb-2 text-base font-semibold">到期复习 · 遗忘曲线</h2>
                    <p className="max-w-md text-sm leading-6 text-dim">
                      已标记的卡片按 SM-2 间隔重复安排复习，到期后回到这里。
                      {dueCount > 0
                        ? `当前 ${dueCount} 张到期。`
                        : "当前没有到期卡片，先去「新卡生成」标记熟悉度。"}
                    </p>
                    <Button className="mt-5" onClick={startReview} disabled={!canStart}>
                      {generating ? <Loader2 className="animate-spin" /> : <RotateCcw />}
                      开始复习
                    </Button>
                  </>
                ) : studyMode === "saved" ? (
                  <>
                    <Layers className="mb-3 h-9 w-9 text-primary" />
                    <h2 className="mb-2 text-base font-semibold">已保存卡片 · 跨设备同步</h2>
                    <p className="max-w-md text-sm leading-6 text-dim">
                      生成过的卡片都存在服务器，换浏览器或设备登录同一账户都能在这里找回并继续标记。
                      {savedCount > 0
                        ? `${isResume ? "简历关联卡片" : "当前模块"}已保存 ${savedCount} 张。`
                        : `${isResume ? "还没有简历关联卡片" : "当前模块还没有已保存的卡片"}，先去「新卡生成」生成一组。`}
                    </p>
                    <Button className="mt-5" onClick={startSaved} disabled={!canStart}>
                      {generating ? <Loader2 className="animate-spin" /> : <Layers />}
                      加载已保存
                    </Button>
                  </>
                ) : selectedInfo?.available ? (
                  <>
                    <Brain className="mb-3 h-9 w-9 text-primary" />
                    <h2 className="mb-2 text-base font-semibold">选择配置后开始本轮记忆训练</h2>
                    <p className="max-w-md text-sm leading-6 text-dim">
                      卡片从当前知识库原文抽样生成（自动避开已出过的知识点），答案默认隐藏，
                      熟悉度标记会保存并按遗忘曲线安排复习。
                    </p>
                    <Button className="mt-5" onClick={startTraining} disabled={!canStart}>
                      {generating ? <Loader2 className="animate-spin" /> : <Play />}
                      开始训练
                    </Button>
                  </>
                ) : (
                  <>
                    <FileText className="mb-3 h-9 w-9 text-dim" />
                    <h2 className="mb-2 text-base font-semibold">当前模块没有可训练知识文件</h2>
                    <p className="max-w-md text-sm leading-6 text-dim">
                      请先到知识库上传 Markdown / 文本文件，或生成基础知识后再开始训练。
                    </p>
                  </>
                )}
              </CardContent>
            </Card>
          ) : (
            <Card interactive={false}>
              <CardContent className="p-4 md:p-6">
                <div role="group" aria-label="卡片学习方式" className="mb-4 flex gap-2">
                  <Button size="sm" variant={presentation === "test" ? "default" : "outline"} aria-pressed={presentation === "test"}
                    onClick={() => { setPresentation("test"); setRevealedAnswers({}); setRevealedHints({}); }}>先自测</Button>
                  <Button size="sm" variant={presentation === "learn" ? "default" : "outline"} aria-pressed={presentation === "learn"}
                    onClick={() => setPresentation("learn")}>先学习</Button>
                </div>
                <div className="mb-5 flex flex-col gap-3 border-b border-border pb-4 md:flex-row md:items-start md:justify-between">
                  <div className="min-w-0">
                    <div className="mb-2 flex flex-wrap items-center gap-2">
                      <Badge variant="outline" className="font-mono text-[10px]">
                        {currentIndex + 1}/{cards.length}
                      </Badge>
                      <Badge variant="outline" className={cn("text-[10px]", familiarityClass(familiarity[currentCard.id]))}>
                        {familiarityLabel(familiarity[currentCard.id])}
                      </Badge>
                      {currentCard.tags.map((tag) => (
                        <Badge key={tag} variant="blue" className="text-[10px]">{tag}</Badge>
                      ))}
                    </div>
                    <h2 className="text-xl font-semibold leading-tight tracking-normal">{currentCard.title}</h2>
                    {currentCard.resume_link && (
                      <div className="mt-2 flex items-center gap-1.5 text-xs text-primary">
                        <Target size={13} />
                        <span className="truncate">
                          简历 · {currentCard.resume_link.anchor_title} → {currentCard.resume_link.point_name}
                        </span>
                        {(currentCard.resume_link.ai_supplement || currentCard.topic === RESUME_SUPPLEMENT_TOPIC) && (
                          <Badge variant="outline" className="shrink-0 border-orange/40 text-[10px] text-orange">
                            AI 补写知识 · 建议核对
                          </Badge>
                        )}
                      </div>
                    )}
                    <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-dim">
                      <FileText size={13} />
                      <span className="truncate">
                        {isResume && availability[currentCard.topic]
                          ? `${availability[currentCard.topic].name} / `
                          : ""}
                        {sourceLabel(currentCard)}
                      </span>
                      {!currentCard.resume_link && currentCard.topic === RESUME_SUPPLEMENT_TOPIC && (
                        <Badge variant="outline" className="shrink-0 border-orange/40 text-[10px] text-orange">
                          AI 补写知识 · 建议核对
                        </Badge>
                      )}
                    </div>
                  </div>
                  <div className="flex shrink-0 gap-2">
                    {isResume && studyMode === "new" && (
                      <Button variant="outline" size="sm" onClick={() => setShowResumeIndex(true)} disabled={generating}>
                        <Target />
                        简历索引
                      </Button>
                    )}
                    <Button variant="outline" size="sm" onClick={startSession} disabled={generating || !canStart}>
                      <RefreshCw />
                      {studyMode === "review" ? "刷新到期" : studyMode === "saved" ? "刷新" : "换一组"}
                    </Button>
                  </div>
                </div>

                <div className="space-y-5">
                  <section className="rounded-md border border-primary/35 bg-primary/5 p-3">
                    <div className="mb-1.5 flex items-center gap-2 text-sm font-semibold"><HelpCircle size={15} className="text-primary" />自测问题</div>
                    <CardMarkdown className="text-text">{currentCard.question}</CardMarkdown>
                    {presentation === "test" && <Button variant="outline" size="sm" className="mt-3" aria-expanded={!!revealedHints[currentCard.id]}
                      onClick={() => setRevealedHints(previous => ({ ...previous, [currentCard.id]: !previous[currentCard.id] }))}>
                      {revealedHints[currentCard.id] ? "收起知识提示" : "展开知识提示"}</Button>}
                  </section>
                  {(presentation === "learn" || revealedHints[currentCard.id] || revealedAnswers[currentCard.id]) && <>
                  {currentCard.mnemonic && (
                    <section className="flex items-start gap-2 rounded-md border border-primary/35 bg-primary/10 px-3 py-2.5">
                      <Lightbulb size={15} className="mt-0.5 shrink-0 text-primary" />
                      <div className="text-sm leading-6">
                        <span className="mr-2 font-semibold">记忆口诀</span>
                        <span className="text-text">{currentCard.mnemonic}</span>
                      </div>
                    </section>
                  )}
                  <section>
                    <div className="mb-2 flex items-center gap-2 text-sm font-semibold">
                      <Brain size={15} className="text-primary" />
                      核心知识
                    </div>
                    <div className="rounded-md border border-border/60 bg-secondary/30 px-3 py-3">
                      <CardMarkdown>{normalizeKnowledgeMarkdown(currentCard.knowledge)}</CardMarkdown>
                    </div>
                  </section>

                  <section className="rounded-md border border-border/70 bg-secondary/20 p-3">
                    <div className="mb-1.5 text-sm font-semibold">例子</div>
                    <CardMarkdown>{currentCard.example}</CardMarkdown>
                  </section>

                  </>}

                  <section className="rounded-md border border-border/70 p-3">
                    <div className="mb-3 flex items-center justify-between gap-2">
                      <div className="text-sm font-semibold">参考答案</div>
                      <Button variant="outline" size="sm" onClick={revealCurrent} aria-expanded={!!revealedAnswers[currentCard.id]}>
                        {revealedAnswers[currentCard.id] ? <EyeOff /> : <Eye />}
                        {revealedAnswers[currentCard.id] ? "隐藏答案" : "查看答案"}
                      </Button>
                    </div>
                    {revealedAnswers[currentCard.id] ? (
                      <CardMarkdown>{currentCard.answer}</CardMarkdown>
                    ) : (
                      <div className="rounded-md bg-secondary/40 px-3 py-5 text-center text-sm text-dim">
                        答案已隐藏，先在脑中复述后再查看。
                      </div>
                    )}
                  </section>
                </div>

                <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-4">
                  <div className="flex gap-2">
                    <Button variant="outline" size="sm" onClick={() => setCurrentIndex((i) => Math.max(0, i - 1))} disabled={currentIndex === 0}>
                      <ChevronLeft /> 上一张
                    </Button>
                    <Button variant="outline" size="sm" onClick={() => setCurrentIndex((i) => Math.min(cards.length - 1, i + 1))} disabled={currentIndex >= cards.length - 1}>
                      下一张 <ChevronRight />
                    </Button>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <span className="text-xs text-dim w-full">本次熟悉度为自评，用于安排知识卡复习</span>
                    <Button variant={familiarity[currentCard.id] === "known" ? "default" : "outline"} size="sm" onClick={() => setCardFamiliarity("known")} disabled={reviewingCardId === currentCard.id}>
                      <CheckCircle2 /> 已掌握
                    </Button>
                    <Button variant={familiarity[currentCard.id] === "uncertain" ? "default" : "outline"} size="sm" onClick={() => setCardFamiliarity("uncertain")} disabled={reviewingCardId === currentCard.id}>
                      <HelpCircle /> 模糊
                    </Button>
                    <Button variant={familiarity[currentCard.id] === "unknown" ? "default" : "outline"} size="sm" onClick={() => setCardFamiliarity("unknown")} disabled={reviewingCardId === currentCard.id}>
                      <XCircle /> 不会
                    </Button>
                  </div>
                </div>
              </CardContent>
            </Card>
          )}
        </section>

        <aside className="sig-workspace-rail min-w-0 xl:sticky xl:top-0 xl:self-start">
          <Card interactive={false}>
            <CardContent className="p-4">
              <div className="mb-3 flex items-center justify-between gap-2">
                <div className="text-sm font-semibold">
                  {studyMode === "review" ? "到期卡片" : studyMode === "saved" ? "已保存卡片" : "本轮卡片"}
                </div>
                <Badge variant="outline" className="font-mono text-[10px]">
                  {studyMode === "new" ? `${cards.length}/${count}` : cards.length}
                </Badge>
              </div>
              <div className="mb-4 grid grid-cols-3 gap-2 text-center text-xs">
                <div className="rounded-md border border-green/30 bg-green/10 px-2 py-2 text-green">
                  <div className="font-mono text-base">{markedStats.known}</div>
                  <div>已掌握</div>
                </div>
                <div className="rounded-md border border-orange/30 bg-orange/10 px-2 py-2 text-orange">
                  <div className="font-mono text-base">{markedStats.uncertain}</div>
                  <div>模糊</div>
                </div>
                <div className="rounded-md border border-red/30 bg-red/10 px-2 py-2 text-red">
                  <div className="font-mono text-base">{markedStats.unknown}</div>
                  <div>不会</div>
                </div>
              </div>

              {cards.length === 0 ? (
                <div className="rounded-md border border-dashed border-border px-3 py-8 text-center text-sm text-dim">
                  生成后会显示卡片目录。
                </div>
              ) : (
                <div className="max-h-[52vh] space-y-1.5 overflow-y-auto pr-1">
                  {cards.map((card, idx) => (
                    <button
                      key={card.id}
                      className={cn(
                        "w-full rounded-md border px-3 py-2 text-left text-sm transition-colors",
                        idx === currentIndex ? "border-primary bg-primary/10" : "border-border bg-secondary/20 hover:bg-secondary/50",
                      )}
                      onClick={() => setCurrentIndex(idx)}
                    >
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-[11px] text-dim">{idx + 1}</span>
                        <span className="min-w-0 flex-1 truncate">{card.title}</span>
                      </div>
                      <div className="mt-1 text-[11px] text-dim">{familiarityLabel(familiarity[card.id])}</div>
                    </button>
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </aside>
      </main>
    </div>
  );
}
