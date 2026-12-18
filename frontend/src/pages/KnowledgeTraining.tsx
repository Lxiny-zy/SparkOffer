import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link, useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  Brain,
  ChevronDown,
  ChevronUp,
  Download,
  FileText,
  Layers,
  Loader2,
  Play,
  RotateCcw,
  Target,
  Trash2,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { cn, safeStorageRemove, safeStorageSet } from "@/lib/utils";
import { getTopicIcon } from "../utils/topicIcons";
import { VectorEmojiText } from "../components/VectorEmoji";
import useDraftPersist, { readDraft } from "../hooks/useDraftPersist";
import { userDraftKey } from "../lib/userDrafts";
import { useAuth } from "../contexts/AuthContext";
import ResumeCardIndexPanel, { type ResumeScope } from "../components/ResumeCardIndexPanel";
import { hasMemoryAuthToken } from "../api/client";
import { resolveTopicDisplayName, uploadResume } from "../api/interview";
import KnowledgeCardStage from "../features/knowledge-training/KnowledgeCardStage";
import { DEPTH_META, isLegacyCardSchema, resolveDepthMeta } from "../features/knowledge-training/depthMeta";
import {
  buildExportFilename,
  exportCardsToAnkiTsv,
  exportCardsToMarkdown,
  triggerTextDownload,
} from "../features/knowledge-training/cardExport";
import {
  familiarityLabel,
  formatReviewToast,
  isCardDue,
  previewCardRating,
} from "../features/knowledge-training/sm2Preview";
import {
  buildResumeIndex,
  clearKnowledgeCards,
  deleteKnowledgeCard,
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
type SavedFilter = "all" | Familiarity | "unmarked";
type SavedDepthFilter = "all" | KnowledgeTrainingDepth;
/** 按领域抽卡 (scatter) = one user-picked topic; 按简历出卡 (resume) = resume-anchored index across all topics. */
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

function resolveInitialSource(searchParams: URLSearchParams): CardSource {
  const urlSource = searchParams.get("source");
  if (urlSource === "resume") return "resume";
  if (urlSource === "scatter") return "scatter";
  const urlTopic = searchParams.get("topic");
  if (urlTopic && urlTopic.trim().length > 0) return "scatter";
  return readStoredSource();
}

const NON_TEXT_INPUT_TYPES = new Set([
  "checkbox",
  "radio",
  "button",
  "submit",
  "reset",
  "range",
  "file",
]);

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

function familiarityDotClass(value?: Familiarity) {
  if (value === "known") return "bg-green";
  if (value === "uncertain") return "bg-orange";
  if (value === "unknown") return "bg-red";
  return "bg-border";
}

export default function KnowledgeTraining() {
  const { user } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const lastAppliedUrlTopicRef = useRef<string | null>(null);
  const [availability, setAvailability] = useState<Record<string, KnowledgeTrainingAvailabilityItem>>({});
  const [selected, setSelected] = useState<string>("");
  const [count, setCount] = useState(5);
  const [mode, setMode] = useState<KnowledgeTrainingMode>("random");
  const [depth, setDepth] = useState<KnowledgeTrainingDepth>("understand");
  const [cards, setCards] = useState<KnowledgeTrainingCard[]>([]);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [revealedAnswers, setRevealedAnswers] = useState<Record<string, boolean>>({});
  const [familiarity, setFamiliarity] = useState<Record<string, Familiarity>>({});
  const [sessionRatedIds, setSessionRatedIds] = useState<Record<string, boolean>>({});
  const [retryWeakIds, setRetryWeakIds] = useState<string[] | null>(null);
  const currentIndexRef = useRef(0);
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
  const [navDir, setNavDir] = useState<"next" | "prev">("next");
  const [autoAdvance, setAutoAdvance] = useState(false);
  const [savedFilter, setSavedFilter] = useState<SavedFilter>("all");
  const [savedDepthFilter, setSavedDepthFilter] = useState<SavedDepthFilter>("all");
  const [deletingCardId, setDeletingCardId] = useState<string | null>(null);
  const [clearDialogOpen, setClearDialogOpen] = useState(false);
  const [clearingCards, setClearingCards] = useState(false);
  const [mobileConfigExpanded, setMobileConfigExpanded] = useState(false);
  const [mobileDeckOpen, setMobileDeckOpen] = useState(false);

  useEffect(() => {
    if (!clearDialogOpen) return;
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !clearingCards) {
        setClearDialogOpen(false);
      }
    };
    window.addEventListener("keydown", onEsc);
    return () => window.removeEventListener("keydown", onEsc);
  }, [clearDialogOpen, clearingCards]);

  useEffect(() => {
    if (!mobileDeckOpen || clearDialogOpen) return;
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setMobileDeckOpen(false);
      }
    };
    window.addEventListener("keydown", onEsc);
    return () => window.removeEventListener("keydown", onEsc);
  }, [mobileDeckOpen, clearDialogOpen]);
  // Aggregated (resume) mode state.
  const [source, setSource] = useState<CardSource>(() => resolveInitialSource(searchParams));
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
  const deckGenRef = useRef(0);
  const generatingRef = useRef(false);
  const workspaceRootRef = useRef<HTMLDivElement | null>(null);
  const scrollContainerRef = useRef<HTMLElement | null>(null);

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
  const topicKeys = useMemo(
    () =>
      Object.keys(availability).sort((a, b) => {
        const ae = availability[a]?.enabled !== false ? 0 : 1;
        const be = availability[b]?.enabled !== false ? 0 : 1;
        return ae - be;
      }),
    [availability],
  );
  const selectedInfo = selected ? availability[selected] : null;
  const stageCards = useMemo(() => {
    if (retryWeakIds !== null) {
      const weakSet = new Set(retryWeakIds);
      return cards.filter((card) => weakSet.has(card.id));
    }
    if (studyMode === "saved") {
      return cards.filter((card) => {
        if (savedFilter === "unmarked" && familiarity[card.id]) return false;
        if (savedFilter !== "all" && savedFilter !== "unmarked" && familiarity[card.id] !== savedFilter) {
          return false;
        }
        if (savedDepthFilter !== "all" && (card.depth || "understand") !== savedDepthFilter) {
          return false;
        }
        return true;
      });
    }
    return cards;
  }, [cards, familiarity, retryWeakIds, savedDepthFilter, savedFilter, studyMode]);
  const hasActiveSavedFilter = savedFilter !== "all" || savedDepthFilter !== "all";
  const effectiveIndex = stageCards.length > 0 ? Math.min(currentIndex, stageCards.length - 1) : 0;
  currentIndexRef.current = effectiveIndex;
  const currentCard = stageCards[effectiveIndex] || null;
  const dueCount = isResume ? resumeIndex?.card_totals.due ?? 0 : selectedInfo?.due_count ?? 0;
  const savedCount = isResume ? resumeIndex?.card_totals.cards ?? 0 : selectedInfo?.saved_count ?? 0;

  useEffect(() => {
    const urlSource = searchParams.get("source");
    const urlTopic = searchParams.get("topic");
    if (urlSource === "resume") {
      setSource("resume");
    } else if (urlSource === "scatter" || (urlTopic && urlTopic.trim().length > 0)) {
      setSource("scatter");
    }
  }, [searchParams]);

  const loadAvailability = useCallback(async () => {
    setLoadingTopics(true);
    try {
      const data = await getKnowledgeTrainingAvailability();
      setAvailability(data.topics);
      const keys = Object.keys(data.topics);
      const firstEnabled = keys.find((k) => data.topics[k]?.enabled !== false) ?? keys[0] ?? "";
      // Prefer ?topic= URL param (e.g. from Profile weak-point links), then
      // existing state, then first enabled topic.
      const urlTopic = searchParams.get("topic");
      const shouldApplyUrlTopic = urlTopic !== lastAppliedUrlTopicRef.current;
      lastAppliedUrlTopicRef.current = urlTopic;
      const preferredTopic = shouldApplyUrlTopic && urlTopic && data.topics[urlTopic] ? urlTopic : null;
      setSelected((prev) =>
        preferredTopic ||
        (prev && data.topics[prev] && data.topics[prev].enabled !== false ? prev : firstEnabled)
      );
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
    deckGenRef.current += 1;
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
      if (state?.build?.status === "building") {
        if (state.build.kind === "supplement") {
          void runSupplement();
        } else {
          void runBuild();
        }
      }
    });
  }, [source, loadResumeIndex, runBuild, runSupplement]);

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
  const activeDeckKeyRef = useRef<string | null>(null);

  const persistSessionForKey = useCallback(
    (targetKey: string | null, nextCards: KnowledgeTrainingCard[], nextIndex = 0) => {
      if (!targetKey || !nextCards.length) return;
      if (targetKey.startsWith("draft:v2:") && !hasMemoryAuthToken()) return;
      try {
        safeStorageSet(
          targetKey,
          JSON.stringify({
            value: {
              cards: nextCards,
              currentIndex: Math.max(0, Math.min(nextCards.length - 1, nextIndex)),
            },
            savedAt: Date.now(),
          }),
        );
      } catch {
        /* storage unavailable */
      }
    },
    [],
  );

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
    deckGenRef.current += 1;
    cancelCardStream();
    setReviewingCardId(null);
    setRevealedAnswers({});
    setRevealedHints({});
    setSessionRatedIds({});
    setRetryWeakIds(null);
    setError("");
    currentIndexRef.current = 0;
    setCurrentIndex(0);
    setNavDir("next");
    setSavedFilter("all");
    setSavedDepthFilter("all");
    activeDeckKeyRef.current = studyMode === "new" ? sessionKey : null;
    if (studyMode === "new") {
      const saved = readDraft<{ cards: KnowledgeTrainingCard[]; currentIndex: number }>(sessionKey);
      if (saved?.cards?.length) {
        const restoredIdx = Math.min(saved.currentIndex || 0, saved.cards.length - 1);
        setCards(saved.cards);
        currentIndexRef.current = restoredIdx;
        setCurrentIndex(restoredIdx);
        hydrateFamiliarity(saved.cards);
        return;
      }
    }
    setCards([]);
    setFamiliarity({});
  }, [sessionKey, studyMode, hydrateFamiliarity, cancelCardStream]);

  const draftSessionValue = useMemo(
    () => ({ cards, currentIndex: retryWeakIds !== null ? 0 : effectiveIndex }),
    [cards, effectiveIndex, retryWeakIds],
  );

  // Persist the generated card session per topic (new mode only).
  const { clear: clearDraft } = useDraftPersist({
    key: studyMode === "new" && cards.length > 0 ? sessionKey : null,
    value: draftSessionValue,
    isEmpty: (s) => !s.cards.length,
  });

  const markedStats = useMemo(() => {
    return stageCards.reduce(
      (acc, card) => {
        const f = familiarity[card.id];
        if (f === "known" || f === "uncertain" || f === "unknown") {
          acc[f] += 1;
        }
        return acc;
      },
      { known: 0, uncertain: 0, unknown: 0 } as Record<Familiarity, number>,
    );
  }, [stageCards, familiarity]);

  const sessionRatedCount = useMemo(
    () => stageCards.reduce((acc, card) => (sessionRatedIds[card.id] ? acc + 1 : acc), 0),
    [stageCards, sessionRatedIds],
  );
  const roundComplete = stageCards.length > 0 && sessionRatedCount === stageCards.length;
  const ratedPct = stageCards.length > 0 ? Math.round((sessionRatedCount / stageCards.length) * 100) : 0;

  const selectCardIndex = useCallback(
    (nextIndex: number) => {
      if (stageCards.length === 0) return;
      const clamped = Math.max(0, Math.min(stageCards.length - 1, nextIndex));
      const prev = currentIndexRef.current;
      if (clamped !== prev) {
        setNavDir(clamped > prev ? "next" : "prev");
      }
      currentIndexRef.current = clamped;
      setCurrentIndex(clamped);
      setMobileDeckOpen(false);
      if (
        studyMode === "new" &&
        retryWeakIds === null &&
        sessionKey &&
        activeDeckKeyRef.current === sessionKey &&
        cards.length > 0
      ) {
        persistSessionForKey(sessionKey, cards, clamped);
      }
    },
    [cards, persistSessionForKey, retryWeakIds, sessionKey, stageCards.length, studyMode],
  );

  useEffect(() => {
    const mainEl = scrollContainerRef.current;
    const target =
      mainEl && window.getComputedStyle(mainEl).overflowY === "auto"
        ? mainEl
        : workspaceRootRef.current;
    target?.scrollTo({ top: 0, behavior: "smooth" });
  }, [effectiveIndex, currentCard?.id]);

  useEffect(() => {
    if (!currentCard?.id) return;
    const active = document.activeElement;
    if (
      active instanceof HTMLElement &&
      active.tagName === "BUTTON" &&
      active.closest("[data-card-footer-actions]")
    ) {
      active.blur();
    }
  }, [currentCard?.id]);

  const startTraining = useCallback(async () => {
    if ((!isResume && !selected) || generating || generatingRef.current || uploading) return;
    const targetSessionKey = sessionKey;
    clearDraft();
    if (targetSessionKey) safeStorageRemove(targetSessionKey);
    generatingRef.current = true;
    setGenerating(true);
    setMobileConfigExpanded(false);
    setShowResumeIndex(false);
    setProgress("正在准备训练卡片...");
    setError("");
    setCards([]);
    currentIndexRef.current = 0;
    setCurrentIndex(0);
    setRevealedAnswers({});
    setRevealedHints({});
    setSessionRatedIds({});
    setRetryWeakIds(null);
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
      currentIndexRef.current = 0;
      setCurrentIndex(0);
      hydrateFamiliarity(result.cards);
      activeDeckKeyRef.current = targetSessionKey;
      persistSessionForKey(targetSessionKey, result.cards, 0);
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
  }, [clearDraft, count, depth, generating, hydrateFamiliarity, isResume, loadAvailability, loadResumeIndex, mode, persistSessionForKey, scope, selected, sessionKey, uploading]);

  const startReview = useCallback(async () => {
    if ((!isResume && !selected) || generating || generatingRef.current || uploading) return;
    generatingRef.current = true;
    setGenerating(true);
    setMobileConfigExpanded(false);
    setProgress("正在加载到期卡片...");
    setError("");
    setCards([]);
    currentIndexRef.current = 0;
    setCurrentIndex(0);
    setRevealedAnswers({});
    setRevealedHints({});
    setSessionRatedIds({});
    setRetryWeakIds(null);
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
      currentIndexRef.current = 0;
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
    setMobileConfigExpanded(false);
    setProgress("正在加载已保存卡片...");
    setError("");
    setCards([]);
    currentIndexRef.current = 0;
    setCurrentIndex(0);
    setRevealedAnswers({});
    setRevealedHints({});
    setSessionRatedIds({});
    setRetryWeakIds(null);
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
      currentIndexRef.current = 0;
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

  const startSession = useMemo(
    () => (studyMode === "review" ? startReview : studyMode === "saved" ? startSaved : startTraining),
    [studyMode, startReview, startSaved, startTraining],
  );

  const setCardFamiliarity = useCallback(async (value: Familiarity) => {
    if (!currentCard) return;
    const cardId = currentCard.id;
    if (reviewRequests.current.has(cardId)) return;
    const gen = deckGenRef.current;
    reviewRequests.current.add(cardId);
    setReviewingCardId(cardId);
    const prevValue = familiarity[cardId];
    const wasSessionRated = !!sessionRatedIds[cardId];
    const idxAtClick = effectiveIndex;
    const stageLenAtClick = stageCards.length;
    const willLeaveStage =
      retryWeakIds === null &&
      studyMode === "saved" &&
      savedFilter !== "all" &&
      value !== savedFilter;
    const preview = previewCardRating(currentCard, value);
    // Optimistic mark; the server applies the SM-2 schedule update.
    // Mirror the mark onto the card object too, so it survives the
    // localStorage round-trip and hydrateFamiliarity() on page/mode switch
    // (which rebuilds the lookup from each card's own `familiarity` field).
    setFamiliarity((prev) => ({ ...prev, [cardId]: value }));
    setSessionRatedIds((prev) => ({ ...prev, [cardId]: true }));
    setCards((prev) => prev.map((c) => (c.id === cardId ? { ...c, familiarity: value } : c)));
    if (willLeaveStage) {
      const nextStageLen = Math.max(0, stageLenAtClick - 1);
      const clampedIdx = Math.min(idxAtClick, Math.max(0, nextStageLen - 1));
      setNavDir(clampedIdx < idxAtClick ? "prev" : "next");
      currentIndexRef.current = clampedIdx;
      setCurrentIndex(clampedIdx);
    }
    try {
      const res = await reviewKnowledgeCard(cardId, value);
      if (deckGenRef.current !== gen) return;
      const updated = res?.card;
      const stampedAt = updated?.last_reviewed_at || new Date().toISOString();
      if (updated && updated.id) {
        setCards((prev) =>
          prev.map((c) =>
            c.id === cardId
              ? { ...c, ...updated, last_reviewed_at: stampedAt }
              : c,
          ),
        );
        if (
          updated.familiarity === "known" ||
          updated.familiarity === "uncertain" ||
          updated.familiarity === "unknown"
        ) {
          setFamiliarity((prev) => ({ ...prev, [cardId]: updated.familiarity as Familiarity }));
        }
      } else {
        setCards((prev) =>
          prev.map((c) => (c.id === cardId ? { ...c, last_reviewed_at: stampedAt } : c)),
        );
      }
      toast.success(formatReviewToast(value, updated, preview));
      loadAvailability(); // due/saved counts shifted
      if (isResume) loadResumeIndex();
      if (!willLeaveStage && autoAdvance && idxAtClick < stageLenAtClick - 1) {
        if (currentIndexRef.current === idxAtClick) {
          const nextIdx = Math.min(stageLenAtClick - 1, idxAtClick + 1);
          setNavDir("next");
          currentIndexRef.current = nextIdx;
          setCurrentIndex(nextIdx);
        }
      }
    } catch (e: any) {
      if (deckGenRef.current !== gen) return;
      setFamiliarity((prev) => {
        const next = { ...prev };
        if (prevValue) next[cardId] = prevValue;
        else delete next[cardId];
        return next;
      });
      if (!wasSessionRated) {
        setSessionRatedIds((prev) => {
          const next = { ...prev };
          delete next[cardId];
          return next;
        });
      }
      setCards((prev) =>
        prev.map((c) => (c.id === cardId ? { ...c, familiarity: prevValue ?? "" } : c)),
      );
      if (willLeaveStage) {
        currentIndexRef.current = idxAtClick;
        setCurrentIndex(idxAtClick);
      }
      toast.error(e?.message || "保存熟悉度失败");
    } finally {
      reviewRequests.current.delete(cardId);
      if (deckGenRef.current === gen) {
        setReviewingCardId((current) => current === cardId ? null : current);
      }
    }
  }, [
    autoAdvance,
    currentCard,
    effectiveIndex,
    familiarity,
    isResume,
    loadAvailability,
    loadResumeIndex,
    retryWeakIds,
    savedFilter,
    sessionRatedIds,
    stageCards.length,
    studyMode,
  ]);

  const revealCurrent = useCallback(() => {
    if (!currentCard) return;
    const cardId = currentCard.id;
    setRevealedAnswers((prev) => {
      const nextOpen = !prev[cardId];
      if (nextOpen && presentation === "test") {
        setRevealedHints((h) => (h[cardId] ? { ...h, [cardId]: false } : h));
      }
      return { ...prev, [cardId]: nextOpen };
    });
  }, [currentCard, presentation]);

  const toggleHintCurrent = useCallback(() => {
    if (!currentCard) return;
    setRevealedHints((prev) => ({ ...prev, [currentCard.id]: !prev[currentCard.id] }));
  }, [currentCard]);

  const handleRetryWeak = useCallback(() => {
    const sourceDeck = stageCards.length > 0 ? stageCards : cards;
    const weakIds = sourceDeck
      .filter((c) => {
        const f = familiarity[c.id];
        return f === "uncertain" || f === "unknown";
      })
      .map((c) => c.id);
    if (weakIds.length === 0) return;
    const weakIdSet = new Set(weakIds);
    setRevealedAnswers((prev) => {
      const next = { ...prev };
      for (const id of weakIdSet) delete next[id];
      return next;
    });
    setRevealedHints((prev) => {
      const next = { ...prev };
      for (const id of weakIdSet) delete next[id];
      return next;
    });
    setSessionRatedIds((prev) => {
      const next = { ...prev };
      for (const id of weakIdSet) delete next[id];
      return next;
    });
    setRetryWeakIds(weakIds);
    setNavDir("prev");
    currentIndexRef.current = 0;
    setCurrentIndex(0);
  }, [cards, familiarity, stageCards]);

  const handleExitRetryWeak = useCallback(() => {
    setRetryWeakIds(null);
    setNavDir("prev");
    currentIndexRef.current = 0;
    setCurrentIndex(0);
  }, []);

  const handleSavedFilterChange = useCallback((nextFilter: SavedFilter) => {
    setRetryWeakIds(null);
    setSavedFilter(nextFilter);
    setNavDir("next");
    currentIndexRef.current = 0;
    setCurrentIndex(0);
  }, []);

  const handleSavedDepthFilterChange = useCallback((nextDepth: SavedDepthFilter) => {
    setRetryWeakIds(null);
    setSavedDepthFilter(nextDepth);
    setNavDir("next");
    currentIndexRef.current = 0;
    setCurrentIndex(0);
  }, []);

  const handleResetSavedFilters = useCallback(() => {
    setRetryWeakIds(null);
    setSavedFilter("all");
    setSavedDepthFilter("all");
    setNavDir("next");
    currentIndexRef.current = 0;
    setCurrentIndex(0);
  }, []);

  const handleCardUpdated = useCallback(
    (updated: KnowledgeTrainingCard) => {
      setCards((prev) => {
        const next = prev.map((c) => (c.id === updated.id ? { ...c, ...updated } : c));
        if (
          studyMode === "new" &&
          sessionKey &&
          activeDeckKeyRef.current === sessionKey &&
          next.length > 0
        ) {
          persistSessionForKey(sessionKey, next, currentIndexRef.current);
        }
        return next;
      });
    },
    [persistSessionForKey, sessionKey, studyMode],
  );

  const handleDeleteCard = useCallback(
    async (card: KnowledgeTrainingCard) => {
      if (deletingCardId) return;
      const gen = deckGenRef.current;
      setDeletingCardId(card.id);
      try {
        await deleteKnowledgeCard(card.id);
        if (deckGenRef.current !== gen) return;
        setCards((prev) => {
          const next = prev.filter((c) => c.id !== card.id);
          if (studyMode === "new" && sessionKey && activeDeckKeyRef.current === sessionKey) {
            if (next.length > 0) {
              persistSessionForKey(sessionKey, next, Math.min(currentIndexRef.current, next.length - 1));
            } else {
              safeStorageRemove(sessionKey);
            }
          }
          return next;
        });
        setRetryWeakIds((prev) => {
          if (!prev) return null;
          const next = prev.filter((id) => id !== card.id);
          return next.length > 0 ? next : null;
        });
        toast.success("已删除该卡片");
        loadAvailability();
        if (isResume || card.resume_link) loadResumeIndex();
      } catch (e: unknown) {
        if (deckGenRef.current !== gen) return;
        toast.error(e instanceof Error ? e.message : "删除卡片失败");
      } finally {
        if (deckGenRef.current === gen) setDeletingCardId(null);
      }
    },
    [deletingCardId, isResume, loadAvailability, loadResumeIndex, persistSessionForKey, sessionKey, studyMode],
  );

  const handleClearCards = useCallback(
    async (modeKind: "current" | "all") => {
      if (clearingCards) return;
      setClearingCards(true);
      try {
        const res =
          modeKind === "all"
            ? await clearKnowledgeCards({ scope: "all" })
            : isResume
              ? await clearKnowledgeCards({ origin: "resume" })
              : await clearKnowledgeCards({ topic: selected });
        setClearDialogOpen(false);
        setCards([]);
        setFamiliarity({});
        setSessionRatedIds({});
        setRetryWeakIds(null);
        setRevealedAnswers({});
        setRevealedHints({});
        currentIndexRef.current = 0;
        setCurrentIndex(0);
        if (sessionKey) safeStorageRemove(sessionKey);
        if (modeKind === "all") {
          for (const key of Object.keys(availability)) {
            const k = userDraftKey(user?.id, `knowledge-training:session:${key}`);
            if (k) safeStorageRemove(k);
          }
          const rk = userDraftKey(user?.id, RESUME_SESSION_KEY);
          if (rk) safeStorageRemove(rk);
        }
        toast.success(`已清空 ${res.deleted} 张已保存卡片`);
        loadAvailability();
        if (isResume || modeKind === "all") loadResumeIndex();
      } catch (e: unknown) {
        toast.error(e instanceof Error ? e.message : "清空卡片失败");
      } finally {
        setClearingCards(false);
      }
    },
    [availability, clearingCards, isResume, loadAvailability, loadResumeIndex, selected, sessionKey, user?.id],
  );

  const exportScopeLabel = isResume
    ? "简历关联"
    : resolveTopicDisplayName(selected, selectedInfo?.name) || selected || "全部";
  const exportScopeSlug = isResume ? "resume" : selected || "cards";

  const handleExportMarkdown = useCallback(
    (list: KnowledgeTrainingCard[], customSlug?: string) => {
      if (list.length === 0) return;
      const md = exportCardsToMarkdown(list, {
        scopeLabel: customSlug ? list[0]?.title || exportScopeLabel : exportScopeLabel,
        resolveTopicName: (t) => resolveTopicDisplayName(t, availability[t]?.name),
      });
      triggerTextDownload(
        buildExportFilename(customSlug || exportScopeSlug, "md"),
        md,
        "text/markdown;charset=utf-8",
      );
      toast.success(`已导出 ${list.length} 张卡片为 Markdown 笔记`);
    },
    [availability, exportScopeLabel, exportScopeSlug],
  );

  const handleExportAnki = useCallback(
    (list: KnowledgeTrainingCard[]) => {
      if (list.length === 0) return;
      const tsv = exportCardsToAnkiTsv(list);
      triggerTextDownload(
        buildExportFilename(`${exportScopeSlug}-anki`, "tsv"),
        tsv,
        "text/tab-separated-values;charset=utf-8",
      );
      toast.success(`已导出 ${list.length} 张卡片为 Anki (.tsv)`);
    },
    [exportScopeSlug],
  );

  useEffect(() => {
    const isCardStageActive = !!currentCard && !(isResume && studyMode === "new" && showResumeIndex);
    if (!isCardStageActive) return;

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || e.isComposing) return;
      if (document.querySelector('[role="dialog"], [aria-modal="true"]')) return;
      const target = e.target as HTMLElement | null;
      const active = document.activeElement as HTMLElement | null;
      if (active?.tagName === "SUMMARY" || target?.tagName === "SUMMARY") return;
      const assistantRoot = document.querySelector('button[aria-label="Close assistant"]')?.closest(".fixed");
      if (
        assistantRoot &&
        ((target && assistantRoot.contains(target)) || (active && assistantRoot.contains(active)))
      ) {
        return;
      }
      const isTextField = (el: HTMLElement | null) => {
        if (!el) return false;
        if (el.tagName === "INPUT") {
          const type = (el as HTMLInputElement).type?.toLowerCase() || "text";
          return !NON_TEXT_INPUT_TYPES.has(type);
        }
        return (
          el.tagName === "TEXTAREA" ||
          el.tagName === "SELECT" ||
          el.isContentEditable
        );
      };
      if (isTextField(target) || isTextField(active)) return;

      if (e.key === "ArrowLeft") {
        if (effectiveIndex > 0) {
          e.preventDefault();
          selectCardIndex(effectiveIndex - 1);
        }
      } else if (e.key === "ArrowRight") {
        if (effectiveIndex < stageCards.length - 1) {
          e.preventDefault();
          selectCardIndex(effectiveIndex + 1);
        }
      } else if (e.key === " ") {
        const tag = active?.tagName;
        const role = active?.getAttribute("role");
        if (tag === "BUTTON" || tag === "A" || role === "button" || role === "switch") return;
        e.preventDefault();
        revealCurrent();
      } else if (e.key === "h" || e.key === "H") {
        if (presentation === "test") {
          e.preventDefault();
          toggleHintCurrent();
        }
      } else if (e.key === "1") {
        e.preventDefault();
        void setCardFamiliarity("known");
      } else if (e.key === "2") {
        e.preventDefault();
        void setCardFamiliarity("uncertain");
      } else if (e.key === "3") {
        e.preventDefault();
        void setCardFamiliarity("unknown");
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    currentCard,
    effectiveIndex,
    isResume,
    presentation,
    revealCurrent,
    selectCardIndex,
    setCardFamiliarity,
    showResumeIndex,
    stageCards.length,
    studyMode,
    toggleHintCurrent,
  ]);

  const resumeReady = !!resumeIndex && resumeIndex.stats.bound_points > 0;
  const canStart = !generating && !uploading && (
    isResume
      ? studyMode !== "new" || (resumeReady && !building)
      : !!selected && (studyMode === "review" || studyMode === "saved" || !!selectedInfo?.available)
  );

  const switchSource = (next: CardSource) => {
    if (next === source || generating) return;
    setSource(next);
    const nextParams = new URLSearchParams(searchParams);
    if (next === "resume") {
      nextParams.delete("topic");
      nextParams.set("source", "resume");
      lastAppliedUrlTopicRef.current = null;
    } else {
      nextParams.set("source", "scatter");
      if (selected) {
        nextParams.set("topic", selected);
        lastAppliedUrlTopicRef.current = selected;
      } else {
        nextParams.delete("topic");
        lastAppliedUrlTopicRef.current = null;
      }
    }
    setSearchParams(nextParams, { replace: true });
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

  const isCompactMobileSession =
    (!!currentCard || generating) && !(isResume && studyMode === "new" && showResumeIndex);

  return (
    <div
      ref={workspaceRootRef}
      className="sig-page sig-workspace flex flex-1 min-h-0 flex-col overflow-y-auto md:overflow-hidden"
    >
      {isCompactMobileSession && (
        <div className="flex items-center justify-between gap-2 border-b border-border bg-card/80 px-3.5 py-2 text-xs md:hidden">
          <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-hidden">
            {generating && <Loader2 size={13} className="shrink-0 animate-spin text-primary" />}
            <span className="truncate font-medium text-text">
              {isResume
                ? "按简历"
                : resolveTopicDisplayName(selected, selectedInfo?.name) || "按领域"}{" "}
              ·{" "}
              {studyMode === "review"
                ? "到期复习"
                : studyMode === "saved"
                  ? "已保存"
                  : DEPTH_META[depth].label}
            </span>
            {generating && progress && (
              <span className="truncate text-primary">· {progress}</span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            <button
              type="button"
              onClick={() => setMobileConfigExpanded((v) => !v)}
              aria-expanded={mobileConfigExpanded}
              className="inline-flex min-h-[32px] items-center gap-1 rounded-md border border-border bg-card px-2.5 py-1 text-xs text-text transition-colors hover:bg-secondary/50 cursor-pointer"
            >
              <span>配置</span>
              {mobileConfigExpanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
            </button>
            {(cards.length > 0 || studyMode === "saved") && (
              <button
                type="button"
                onClick={() => setMobileDeckOpen(true)}
                className="inline-flex min-h-[32px] items-center gap-1 rounded-md border border-border bg-card px-2.5 py-1 text-xs text-text transition-colors hover:bg-secondary/50 cursor-pointer"
              >
                <span>
                  目录{" "}
                  {stageCards.length > 0
                    ? `${effectiveIndex + 1}/${stageCards.length}`
                    : cards.length}
                </span>
              </button>
            )}
          </div>
        </div>
      )}
      <header
        className={cn(
          "sig-workspace-header border-b border-border px-3.5 py-3 md:px-6",
          isCompactMobileSession && !mobileConfigExpanded && "hidden md:flex",
        )}
        style={{ background: "var(--sig-bg)" }}
      >
        <div className="flex w-full flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="sig-workspace-heading min-w-0">
            <div className="sig-kicker mb-1 hidden sm:block">// KNOWLEDGE TRAINING</div>
            <h1 className="sig-workspace-title sig-display">知识训练场</h1>
          </div>
          <div className="sig-workspace-toolbar flex flex-wrap items-center gap-2">
            <div role="group" aria-label="卡片来源" className="flex max-w-full rounded-md border border-[color:var(--sig-line-2)] p-0.5 text-xs sm:text-sm">
              <button
                type="button"
                className={cn(
                  "flex items-center gap-1 rounded px-2.5 sm:px-3 py-1.5 sm:py-1 min-h-[36px] sm:min-h-0 border transition-colors cursor-pointer",
                  !isResume
                    ? "bg-surface text-primary border-primary/50 shadow-xs font-medium"
                    : "border-transparent text-dim hover:text-text",
                )}
                onClick={() => switchSource("scatter")}
                disabled={generating}
                aria-pressed={!isResume}
                title="按领域抽卡：自选一个知识库，按该库原文生成卡片"
              >
                <Layers size={13} /> 按领域抽卡
              </button>
              <button
                type="button"
                aria-label="按简历出卡（简历聚合）"
                className={cn(
                  "flex items-center gap-1 rounded px-2.5 sm:px-3 py-1.5 sm:py-1 min-h-[36px] sm:min-h-0 border transition-colors cursor-pointer",
                  isResume
                    ? "bg-surface text-primary border-primary/50 shadow-xs font-medium"
                    : "border-transparent text-dim hover:text-text",
                )}
                onClick={() => switchSource("resume")}
                disabled={generating}
                aria-pressed={isResume}
                title="按简历出卡：基于简历深度分析结果，跨全部知识库聚合生成针对性卡片"
              >
                <Target size={13} /> 按简历出卡
              </button>
            </div>
            <div className="flex max-w-full rounded-md border border-[color:var(--sig-line-2)] p-0.5 text-xs sm:text-sm">
              <button
                type="button"
                className={cn(
                  "rounded px-2.5 sm:px-3 py-1.5 sm:py-1 min-h-[36px] sm:min-h-0 border transition-colors cursor-pointer",
                  studyMode === "new"
                    ? "bg-surface text-primary border-primary/50 shadow-xs font-medium"
                    : "border-transparent text-dim hover:text-text",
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
                  "flex items-center gap-1 rounded px-2.5 sm:px-3 py-1.5 sm:py-1 min-h-[36px] sm:min-h-0 border transition-colors cursor-pointer",
                  studyMode === "review"
                    ? "bg-surface text-primary border-primary/50 shadow-xs font-medium"
                    : "border-transparent text-dim hover:text-text",
                )}
                onClick={() => setStudyMode("review")}
                disabled={generating}
                aria-pressed={studyMode === "review"}
              >
                到期复习
                {dueCount > 0 && (
                  <span className="rounded-full px-1.5 text-[10px] font-mono bg-red/15 text-red">
                    {dueCount}
                  </span>
                )}
              </button>
              <button
                type="button"
                className={cn(
                  "flex items-center gap-1 rounded px-2.5 sm:px-3 py-1.5 sm:py-1 min-h-[36px] sm:min-h-0 border transition-colors cursor-pointer",
                  studyMode === "saved"
                    ? "bg-surface text-primary border-primary/50 shadow-xs font-medium"
                    : "border-transparent text-dim hover:text-text",
                )}
                onClick={() => setStudyMode("saved")}
                disabled={generating}
                aria-pressed={studyMode === "saved"}
              >
                已保存
                {savedCount > 0 && (
                  <span className={cn(
                    "rounded-full px-1.5 text-[10px] font-mono",
                    studyMode === "saved" ? "bg-primary/15 text-primary" : "bg-secondary text-dim",
                  )}>{savedCount}</span>
                )}
              </button>
            </div>
            {!isResume && (
              <select
                aria-label="Knowledge topic"
                className="h-10 md:h-9 flex-1 min-w-[calc(50%-0.25rem)] sm:flex-none sm:min-w-[150px] max-w-full truncate rounded-md border border-[color:var(--sig-line-2)] bg-card px-3 text-base md:text-sm text-text transition-colors hover:border-[color:var(--sig-fg)]/40 focus:outline-none focus:border-[color:var(--sig-accent)]"
                value={selected}
                onChange={(e) => {
                  const nextTopic = e.target.value;
                  setSelected(nextTopic);
                  lastAppliedUrlTopicRef.current = nextTopic || null;
                  const nextParams = new URLSearchParams(searchParams);
                  if (nextTopic) nextParams.set("topic", nextTopic);
                  else nextParams.delete("topic");
                  if (nextParams.get("source") === "resume") nextParams.set("source", "scatter");
                  setSearchParams(nextParams, { replace: true });
                }}
                disabled={loadingTopics || generating}
              >
                {topicKeys.map((key) => (
                  <option key={key} value={key}>
                    {resolveTopicDisplayName(key, availability[key]?.name)}
                    {availability[key]?.enabled === false ? "（未启用训练）" : ""}
                    {availability[key]?.due_count ? ` · ${availability[key]?.due_count} 到期` : ""}
                  </option>
                ))}
              </select>
            )}
            {studyMode === "new" && (
              <>
                <select
                  aria-label="Number of training cards"
                  className="h-10 md:h-9 flex-1 min-w-[calc(50%-0.25rem)] sm:flex-none sm:min-w-0 max-w-full rounded-md border border-[color:var(--sig-line-2)] bg-card px-3 text-base md:text-sm text-text transition-colors hover:border-[color:var(--sig-fg)]/40 focus:outline-none focus:border-[color:var(--sig-accent)]"
                  value={count}
                  onChange={(e) => setCount(Number(e.target.value))}
                  disabled={generating}
                >
                  {COUNT_OPTIONS.map((n) => <option key={n} value={n}>{n} 张</option>)}
                </select>
                {!isResume && (
                  <select
                    aria-label="Training mode"
                    className="h-10 md:h-9 flex-1 min-w-[calc(50%-0.25rem)] sm:flex-none sm:min-w-0 max-w-full rounded-md border border-[color:var(--sig-line-2)] bg-card px-3 text-base md:text-sm text-text transition-colors hover:border-[color:var(--sig-fg)]/40 focus:outline-none focus:border-[color:var(--sig-accent)]"
                    value={mode}
                    onChange={(e) => setMode(e.target.value as KnowledgeTrainingMode)}
                    disabled={generating}
                  >
                    {MODE_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                  </select>
                )}
                <select
                  aria-label="Training depth"
                  title={DEPTH_META[depth].summary}
                  className="h-10 md:h-9 flex-1 min-w-[calc(50%-0.25rem)] sm:flex-none sm:min-w-0 max-w-full rounded-md border border-[color:var(--sig-line-2)] bg-card px-3 text-base md:text-sm text-text transition-colors hover:border-[color:var(--sig-fg)]/40 focus:outline-none focus:border-[color:var(--sig-accent)]"
                  value={depth}
                  onChange={(e) => setDepth(e.target.value as KnowledgeTrainingDepth)}
                  disabled={generating}
                >
                  {DEPTH_OPTIONS.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                </select>
              </>
            )}
            <Button onClick={startSession} disabled={!canStart} size="sm" className="w-full sm:w-auto h-10 md:h-8 shrink-0">
              {generating ? (
                <Loader2 className="animate-spin" />
              ) : studyMode === "review" ? (
                <RotateCcw />
              ) : studyMode === "saved" ? (
                <Layers />
              ) : (
                <Play />
              )}
              {studyMode === "review"
                ? "开始复习"
                : studyMode === "saved"
                  ? "刷新已保存"
                  : currentCard && currentCard.depth && currentCard.depth !== depth
                    ? `按「${DEPTH_META[depth].label}」生成`
                    : "开始训练"}
            </Button>
          </div>
        </div>
      </header>

      <div
        className={cn(
          "sig-workspace-context border-b border-border/60 px-3.5 py-2 md:px-6",
          isCompactMobileSession && !mobileConfigExpanded && "hidden md:flex",
        )}
        style={{ background: "color-mix(in srgb, var(--sig-fg) 3%, transparent)" }}
      >
        <div className="flex flex-wrap items-center gap-3 text-xs text-dim">
          {isResume ? (
            <>
              <span className="flex items-center gap-1.5 text-text">
                <Target size={13} className="text-dim" />
                按简历出卡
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
                {resolveTopicDisplayName(selected, selectedInfo.name)}
              </span>
              <span className="flex items-center gap-1"><FileText size={13} /> {selectedInfo.file_count} 文件</span>
              <span className="flex items-center gap-1"><Layers size={13} /> {selectedInfo.chunk_count} chunks</span>
              {selectedInfo.enabled === false && (
                <Badge variant="outline" className="text-[10px]">
                  未启用训练 · 仅可复习已保存卡片
                </Badge>
              )}
              {selectedInfo.enabled !== false && selectedInfo.chunk_count === 0 && selectedInfo.file_count > 0 && (
                <Badge variant="outline" className="text-[10px]">索引未完成，仍可从原文抽样</Badge>
              )}
            </>
          ) : (
            <span>暂无知识库模块</span>
          )}
          {studyMode === "new" && (
            <span className="flex flex-wrap items-center gap-1.5 md:ml-auto">
              <Badge variant="outline" className={cn("text-[10px] font-medium", DEPTH_META[depth].badgeClass)}>
                {DEPTH_META[depth].label} · {DEPTH_META[depth].shortTag}
              </Badge>
              <span className="hidden sm:inline">{DEPTH_META[depth].summary}</span>
              {currentCard && currentCard.depth && currentCard.depth !== depth && (
                <span className="text-primary">（切换后点击生成生效）</span>
              )}
            </span>
          )}
          {progress && <span className="flex items-center gap-1 text-primary"><Loader2 size={13} className="animate-spin" /> {progress}</span>}
        </div>
      </div>

      <main
        ref={scrollContainerRef}
        className="sig-workspace-scroll flex-none md:flex-1 md:min-h-0 md:overflow-y-auto px-3.5 py-4 pb-[max(1.5rem,env(safe-area-inset-bottom,0px))] md:px-6 md:py-7"
      >
        <div className="mx-auto grid w-full max-w-[1128px] items-start gap-6 xl:grid-cols-[minmax(0,780px)_320px] xl:justify-center">
        <section className="min-w-0 w-full">
          {error && (
            <div className="mb-4 flex items-start gap-2 rounded-md border border-red/30 bg-red/10 px-3 py-2 text-sm text-red">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {isResume && studyMode === "new" && ((!currentCard && !generating) || showResumeIndex) ? (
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
          ) : !currentCard && generating ? (
            <Card interactive={false} className="overflow-hidden" aria-busy="true" aria-label="正在生成训练卡片">
              <div className="sig-progress">
                <div className="sig-progress-fill w-1/3 animate-pulse" />
              </div>
              <CardContent className="space-y-5 p-4 md:p-6">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex gap-2">
                    <div className="sig-skeleton h-8 w-20" />
                    <div className="sig-skeleton h-8 w-20" />
                  </div>
                  <div className="sig-skeleton h-8 w-20" />
                </div>
                <div className="space-y-3 border-b border-border pb-4">
                  <div className="flex gap-2">
                    <div className="sig-skeleton h-5 w-14" />
                    <div className="sig-skeleton h-5 w-16" />
                    <div className="sig-skeleton h-5 w-24" />
                  </div>
                  <div className="sig-skeleton h-7 w-2/3" />
                </div>
                <div className="sig-skeleton h-28 w-full" />
                <div className="sig-skeleton h-24 w-full" />
                <div className="flex items-center justify-between border-t border-border pt-4">
                  <div className="flex gap-2">
                    <div className="sig-skeleton h-8 w-20" />
                    <div className="sig-skeleton h-8 w-20" />
                  </div>
                  <div className="flex gap-2">
                    <div className="sig-skeleton h-8 w-20" />
                    <div className="sig-skeleton h-8 w-20" />
                    <div className="sig-skeleton h-8 w-20" />
                  </div>
                </div>
              </CardContent>
            </Card>
          ) : cards.length > 0 && stageCards.length === 0 ? (
            <Card interactive={false} className="min-h-[320px]">
              <CardContent className="flex min-h-[320px] flex-col items-center justify-center p-6 text-center">
                <Layers className="mb-3 h-9 w-9 text-dim" />
                <h2 className="mb-2 text-base font-semibold">当前筛选条件下暂无卡片</h2>
                <p className="max-w-md text-sm leading-6 text-dim">
                  当前共有 {cards.length} 张卡片，但没有匹配当前筛选条件的卡片。
                </p>
                <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
                  <Button
                    variant="outline"
                    className="xl:hidden"
                    onClick={() => setMobileDeckOpen(true)}
                  >
                    筛选 / 目录
                  </Button>
                  <Button
                    variant="outline"
                    onClick={handleResetSavedFilters}
                  >
                    显示全部卡片
                  </Button>
                </div>
              </CardContent>
            </Card>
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
                      卡片从当前知识库原文抽样生成，按所选深度独立统计覆盖率（同一知识点可依次进阶生成），
                      默认用大白话拆解术语，标记后按遗忘曲线安排复习。
                    </p>
                    <div className="mt-5 grid w-full max-w-2xl gap-2.5 text-left sm:grid-cols-3" role="group" aria-label="选择训练深度卡片样式">
                      {DEPTH_OPTIONS.map((item) => {
                        const meta = DEPTH_META[item.value];
                        const active = depth === item.value;
                        return (
                          <button
                            key={item.value}
                            type="button"
                            aria-pressed={active}
                            onClick={() => setDepth(item.value)}
                            className={cn(
                              "rounded-md border p-3 transition-colors cursor-pointer",
                              active
                                ? "border-primary bg-primary/[0.06]"
                                : "border-border bg-secondary/20 hover:border-primary/40",
                            )}
                          >
                            <div className="mb-1 flex items-center justify-between gap-1.5">
                              <span className="text-xs font-semibold text-text">{meta.label}</span>
                              <Badge variant="outline" className={cn("text-[10px]", meta.badgeClass)}>
                                {meta.shortTag}
                              </Badge>
                            </div>
                            <p className="text-[11px] leading-5 text-dim">{meta.summary}</p>
                            <div className="mt-1.5 sig-mono text-[10px] text-dim/80">{meta.pace}</div>
                          </button>
                        );
                      })}
                    </div>
                    <Button className="mt-5" onClick={startTraining} disabled={!canStart}>
                      {generating ? <Loader2 className="animate-spin" /> : <Play />}
                      按「{DEPTH_META[depth].label}」开始训练
                    </Button>
                  </>
                ) : selectedInfo?.enabled === false ? (
                  <>
                    <FileText className="mb-3 h-9 w-9 text-dim" />
                    <h2 className="mb-2 text-base font-semibold">该知识领域当前已停用训练</h2>
                    <p className="max-w-md text-sm leading-6 text-dim">
                      停用后不会从此领域抽取新卡片；如需恢复参与训练，请在自有知识库中开启开关。已保存或到期的卡片仍可切换上方「到期复习 / 已保存」继续查看。
                    </p>
                    <Button asChild size="sm" variant="outline" className="mt-4">
                      <Link to={`/knowledge?topic=${encodeURIComponent(selected)}`}>前往自有知识库开启</Link>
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
            <KnowledgeCardStage
              card={currentCard}
              cardsCount={stageCards.length}
              currentIndex={effectiveIndex}
              navDir={navDir}
              presentation={presentation}
              onPresentationChange={(next) => {
                if (next === "test") {
                  setPresentation("test");
                  setRevealedAnswers({});
                  setRevealedHints({});
                } else {
                  setPresentation("learn");
                }
              }}
              showHints={presentation === "learn" || !!revealedHints[currentCard.id]}
              hintsRevealed={!!revealedHints[currentCard.id]}
              onToggleHints={toggleHintCurrent}
              showAnswer={!!revealedAnswers[currentCard.id]}
              onToggleAnswer={revealCurrent}
              currentFamiliarity={familiarity[currentCard.id]}
              reviewing={reviewingCardId === currentCard.id}
              onRate={setCardFamiliarity}
              autoAdvance={autoAdvance}
              onAutoAdvanceChange={setAutoAdvance}
              onPrev={() => selectCardIndex(Math.max(0, effectiveIndex - 1))}
              onNext={() => selectCardIndex(Math.min(stageCards.length - 1, effectiveIndex + 1))}
              canPrev={effectiveIndex > 0}
              canNext={effectiveIndex < stageCards.length - 1}
              isResume={isResume}
              studyMode={studyMode}
              topicName={resolveTopicDisplayName(currentCard.topic, availability[currentCard.topic]?.name)}
              generating={generating}
              canStart={canStart}
              onShowResumeIndex={() => setShowResumeIndex(true)}
              onRefreshSession={startSession}
              roundComplete={roundComplete}
              markedStats={markedStats}
              onRetryWeak={handleRetryWeak}
              isRetryWeak={retryWeakIds !== null}
              onExitRetryWeak={handleExitRetryWeak}
              onCardUpdated={handleCardUpdated}
              onDeleteCard={(card) => void handleDeleteCard(card)}
              deletingCard={deletingCardId === currentCard.id}
              onExportCard={(card) => handleExportMarkdown([card], `${card.topic || "card"}-${card.id}`)}
              refreshLabel={
                studyMode === "new" && currentCard.depth && currentCard.depth !== depth
                  ? `按「${DEPTH_META[depth].label}」生成`
                  : undefined
              }
              onOpenDeck={() => setMobileDeckOpen(true)}
              hasActiveFilter={studyMode === "saved" && hasActiveSavedFilter}
            />
          )}
        </section>

        {mobileDeckOpen && (
          <div
            className="fixed inset-0 z-40 bg-black/45 xl:hidden"
            onClick={() => setMobileDeckOpen(false)}
            aria-hidden="true"
          />
        )}
        <aside
          className={cn(
            "sig-workspace-rail min-w-0 w-full xl:sticky xl:top-0 xl:bottom-auto xl:inset-x-auto xl:z-auto xl:block xl:max-h-none xl:overflow-visible xl:rounded-none xl:border-0 xl:bg-transparent xl:pb-0 xl:shadow-none",
            mobileDeckOpen
              ? "fixed inset-x-0 bottom-0 z-50 max-h-[82dvh] overflow-y-auto rounded-t-xl border-t border-border bg-card shadow-2xl pb-[max(1rem,env(safe-area-inset-bottom,0px))]"
              : "hidden xl:block",
          )}
        >
          <div className="sticky top-0 z-10 flex items-center justify-between border-b border-border bg-card px-4 py-3 xl:hidden">
            <span className="text-sm font-semibold text-text">卡片目录与筛选</span>
            <button
              type="button"
              onClick={() => setMobileDeckOpen(false)}
              className="inline-flex min-h-[32px] items-center gap-1 rounded-md px-2 py-1 text-xs text-dim transition-colors hover:bg-secondary hover:text-text cursor-pointer"
            >
              <X size={15} />
              关闭
            </button>
          </div>
          <Card interactive={false} className={cn(mobileDeckOpen && "max-xl:rounded-none max-xl:border-0 max-xl:shadow-none")}>
            <CardContent className="p-4">
              <div className="mb-2 flex items-center justify-between gap-2">
                <div className="text-sm font-semibold">
                  {retryWeakIds !== null
                    ? "重练未掌握"
                    : studyMode === "review"
                      ? "到期卡片"
                      : studyMode === "saved"
                        ? "已保存卡片"
                        : "本轮卡片"}
                </div>
                <Badge variant="outline" className="sig-num text-[10px]">
                  {retryWeakIds !== null
                    ? `${stageCards.length}/${cards.length}`
                    : studyMode === "new"
                      ? `${cards.length}/${count}`
                      : studyMode === "saved" && hasActiveSavedFilter
                        ? `${stageCards.length}/${cards.length}`
                        : cards.length}
                </Badge>
              </div>
              {stageCards.length > 0 && (
                <div className="mb-3 space-y-1">
                  <div className="flex items-center justify-between text-[11px] text-dim">
                    <span>已标记进度</span>
                    <span className="sig-num">
                      {sessionRatedCount}/{stageCards.length}
                    </span>
                  </div>
                  <div className="sig-progress">
                    <div className="sig-progress-fill" style={{ width: `${ratedPct}%` }} />
                  </div>
                </div>
              )}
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

              {(stageCards.length > 0 || (studyMode === "saved" && (cards.length > 0 || savedCount > 0))) && (
                <div className="mb-3 flex flex-wrap items-center gap-1.5">
                  {stageCards.length > 0 && (
                    <>
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        className="shrink-0 gap-1 px-2 text-[11px]"
                        onClick={() => handleExportMarkdown(stageCards)}
                      >
                        <Download size={12} />
                        导出 .md
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        className="shrink-0 gap-1 px-2 text-[11px]"
                        onClick={() => handleExportAnki(stageCards)}
                      >
                        <Download size={12} />
                        Anki .tsv
                      </Button>
                    </>
                  )}
                  {studyMode === "saved" && (cards.length > 0 || savedCount > 0) && (
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      className="ml-auto shrink-0 gap-1 border-red/35 px-2 text-[11px] text-red hover:border-red hover:bg-red/10"
                      onClick={() => setClearDialogOpen(true)}
                      disabled={generating || clearingCards}
                    >
                      <Trash2 size={12} />
                      清空旧卡
                    </Button>
                  )}
                </div>
              )}

              {studyMode === "saved" && cards.length > 0 && (
                <div className="mb-3 space-y-2">
                  <div role="group" aria-label="熟悉度筛选" className="flex flex-wrap gap-1.5">
                    {(
                      [
                        { value: "all", label: "全部" },
                        { value: "known", label: "已掌握" },
                        { value: "uncertain", label: "模糊" },
                        { value: "unknown", label: "不会" },
                        { value: "unmarked", label: "未标记" },
                      ] as const
                    ).map((item) => (
                      <button
                        key={item.value}
                        type="button"
                        onClick={() => handleSavedFilterChange(item.value)}
                        aria-pressed={savedFilter === item.value && retryWeakIds === null}
                        className={cn(
                          "rounded border px-2 py-0.5 text-[11px] transition-colors cursor-pointer",
                          savedFilter === item.value && retryWeakIds === null
                            ? "bg-surface text-primary border-primary/50 shadow-xs font-medium"
                            : "border-border text-dim hover:text-text",
                        )}
                      >
                        {item.label}
                      </button>
                    ))}
                  </div>
                  <div role="group" aria-label="深度筛选" className="flex flex-wrap gap-1.5">
                    {(
                      [
                        { value: "all", label: "全部深度" },
                        ...DEPTH_OPTIONS,
                      ] as const
                    ).map((item) => (
                      <button
                        key={item.value}
                        type="button"
                        onClick={() => handleSavedDepthFilterChange(item.value)}
                        aria-pressed={savedDepthFilter === item.value && retryWeakIds === null}
                        className={cn(
                          "rounded border px-2 py-0.5 text-[11px] transition-colors cursor-pointer",
                          savedDepthFilter === item.value && retryWeakIds === null
                            ? "bg-surface text-primary border-primary/50 shadow-xs font-medium"
                            : "border-border text-dim hover:text-text",
                        )}
                      >
                        {item.label}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {cards.length === 0 ? (
                <div className="rounded-md border border-dashed border-border px-3 py-8 text-center text-sm text-dim">
                  生成后会显示卡片目录。
                </div>
              ) : stageCards.length === 0 ? (
                <div className="rounded-md border border-dashed border-border px-3 py-6 text-center text-xs text-dim">
                  当前筛选下暂无卡片。
                </div>
              ) : (
                <div className="space-y-1.5">
                  {stageCards.map((card, stageIdx) => {
                    const cardFam = familiarity[card.id];
                    const due = isCardDue(card);
                    return (
                      <button
                        key={card.id}
                        type="button"
                        className={cn(
                          "w-full rounded-md border px-3 py-2 text-left text-sm transition-colors",
                          stageIdx === effectiveIndex
                            ? "border-primary bg-primary/10"
                            : "border-border bg-secondary/20 hover:bg-secondary/50",
                        )}
                        onClick={() => selectCardIndex(stageIdx)}
                      >
                        <div className="flex items-center gap-2">
                          <span
                            className={cn("h-2 w-2 shrink-0 rounded-full", familiarityDotClass(cardFam))}
                            aria-hidden="true"
                          />
                          <span className="font-mono text-[11px] text-dim">{stageIdx + 1}</span>
                          <span className="min-w-0 flex-1 truncate">
                            <VectorEmojiText text={card.title || card.question} />
                          </span>
                          {due && (
                            <span className="shrink-0 rounded border border-red/40 bg-red/10 px-1 py-0.5 text-[10px] leading-none text-red">
                              到期
                            </span>
                          )}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-1.5 pl-4 text-[11px] text-dim">
                          <span>{familiarityLabel(cardFam)}</span>
                          {resolveDepthMeta(card.depth).shortTag && (
                            <span className="rounded border border-border/70 px-1 py-0 text-[10px]">
                              {resolveDepthMeta(card.depth).shortTag}
                            </span>
                          )}
                          {isLegacyCardSchema(card) && (
                            <span className="rounded border border-border/60 px-1 py-0 text-[10px] text-dim/80">
                              旧版
                            </span>
                          )}
                          {(card.follow_ups?.length ?? 0) > 0 && (
                            <span className="text-[10px] text-primary">
                              · {card.follow_ups?.length} 条追问
                            </span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </CardContent>
          </Card>
        </aside>
        </div>
      </main>
      {clearDialogOpen &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="clear-cards-dialog-title"
            className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 p-4 backdrop-blur-[1px]"
            onClick={() => {
              if (!clearingCards) setClearDialogOpen(false);
            }}
          >
            <div
              className="w-full max-w-md rounded-lg border border-border bg-card p-5 shadow-xl"
              onClick={(e) => e.stopPropagation()}
            >
              <h2 id="clear-cards-dialog-title" className="text-base font-semibold text-text">
                清空已保存的知识卡片
              </h2>
              <p className="mt-2 text-xs leading-6 text-dim">
                此操作会永久删除所选范围内的卡片、SM-2 复习进度以及卡片上的追问笔记，无法撤销。
                如需留底，建议先点击右侧「导出 .md」或「Anki .tsv」。
              </p>
              <div className="mt-4 flex flex-col gap-2">
                <Button
                  type="button"
                  variant="outline"
                  className="justify-start border-red/40 text-red hover:border-red hover:bg-red/10"
                  disabled={clearingCards}
                  onClick={() => void handleClearCards("current")}
                >
                  {clearingCards ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
                  仅清空{isResume ? "简历关联卡片" : `「${exportScopeLabel}」模块`}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  className="justify-start border-red/60 bg-red/5 text-red hover:bg-red/15"
                  disabled={clearingCards}
                  onClick={() => void handleClearCards("all")}
                >
                  {clearingCards ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
                  清空全部已保存卡片（所有模块与简历）
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  className="mt-1 self-end"
                  disabled={clearingCards}
                  onClick={() => setClearDialogOpen(false)}
                >
                  取消
                </Button>
              </div>
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
}
