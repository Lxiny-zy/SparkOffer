import { useState, useEffect, useRef } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { Markdown } from "../components/ChatBubble";
import { ArrowLeft, AlertTriangle, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { getTopicIcon } from "../utils/topicIcons";
import { getScoreBand } from "@/lib/badge-presets";
import {
  extractTopicNameMap,
  getProfile,
  getTopicHistory,
  getTopicRetrospective,
  getTopics,
  resolveTopicDisplayName,
} from "../api/interview";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import type { Profile as ProfileType } from "../types/api";

export default function TopicDetail() {
  const { topic } = useParams();
  const navigate = useNavigate();

  const [profile, setProfile] = useState<ProfileType | null>(null);
  const [topicInfo, setTopicInfo] = useState<{ name: string; icon?: string } | null>(null);
  const [sessions, setSessions] = useState<any[]>([]);
  const [retrospective, setRetrospective] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  const [retroProgress, setRetroProgress] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const loadGenRef = useRef(0);
  const retroGenRef = useRef(0);
  const retroAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const gen = ++loadGenRef.current;
    retroGenRef.current += 1;
    retroAbortRef.current?.abort();
    retroAbortRef.current = null;
    setLoading(true);
    setLoadError(null);
    setProfile(null);
    setTopicInfo(null);
    setSessions([]);
    setRetrospective(null);
    setGenerating(false);
    setRetroProgress("");
    if (!topic) {
      setLoading(false);
      return;
    }
    Promise.all([getProfile(), getTopics(), getTopicHistory(topic)])
      .then(([prof, topics, hist]) => {
        if (loadGenRef.current !== gen) return;
        setProfile(prof);
        const topicMap = extractTopicNameMap(topics);
        const rawTopic = topics?.[topic];
        setTopicInfo({
          name: resolveTopicDisplayName(
            topic,
            rawTopic && typeof rawTopic === "object" ? rawTopic.name : undefined,
            { ...topicMap, ...(prof?.topic_names || {}) },
          ),
          icon: rawTopic && typeof rawTopic === "object" ? rawTopic.icon || "" : "",
        });
        setSessions(hist);
        const cached = prof?.topic_mastery?.[topic]?.retrospective;
        setRetrospective(cached || null);
      })
      .catch((err: unknown) => {
        if (loadGenRef.current !== gen) return;
        setLoadError(err instanceof Error && err.message ? err.message : "加载领域详情失败");
      })
      .finally(() => {
        if (loadGenRef.current === gen) setLoading(false);
      });
    return () => {
      loadGenRef.current += 1;
      retroGenRef.current += 1;
      retroAbortRef.current?.abort();
    };
  }, [topic, reloadNonce]);

  const handleGenerate = async () => {
    if (!topic || generating || retroAbortRef.current) return;
    const currentTopic = topic;
    const gen = ++retroGenRef.current;
    const controller = new AbortController();
    retroAbortRef.current = controller;
    setGenerating(true);
    setRetroProgress("");
    try {
      const res = await getTopicRetrospective(
        currentTopic,
        {
          onProgress: (msg) => {
            if (retroGenRef.current === gen && !controller.signal.aborted) {
              setRetroProgress(msg);
            }
          },
        },
        controller.signal,
      );
      if (retroGenRef.current !== gen || controller.signal.aborted) return;
      setRetrospective(res.retrospective);
    } catch (err: any) {
      if (retroGenRef.current !== gen || controller.signal.aborted || err?.name === "AbortError") return;
      toast.error("生成失败: " + err.message);
    } finally {
      if (retroAbortRef.current === controller) retroAbortRef.current = null;
      if (retroGenRef.current === gen) {
        setGenerating(false);
        setRetroProgress("");
      }
    }
  };

  if (loading) {
    return (
      <div className="flex-1 overflow-y-auto min-h-0 px-4 py-5 pb-24 md:px-6 md:py-10 max-w-3xl mx-auto w-full space-y-4">
        <Skeleton className="h-4 w-20" />
        <Skeleton className="h-10 w-64" />
        <Skeleton className="h-20" />
        <Skeleton className="h-40" />
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="sig-page flex-1 overflow-y-auto min-h-0 px-4 py-5 pb-24 md:px-6 md:py-10 max-w-3xl mx-auto w-full">
        <button
          className="text-sm text-dim hover:text-text cursor-pointer mb-4 min-h-9 py-1.5 inline-flex items-center gap-1 transition-colors"
          onClick={() => navigate("/profile")}
        >
          <ArrowLeft size={16} /> 返回画像
        </button>
        <Card interactive={false} className="mt-4">
          <CardContent className="p-6 text-center space-y-3">
            <div className="flex items-center justify-center gap-2 text-base font-medium" style={{ color: "var(--sig-danger)" }}>
              <AlertTriangle size={18} />
              <span>领域详情加载失败</span>
            </div>
            <p className="text-sm text-dim break-words">{loadError}</p>
            <Button variant="default" size="sm" className="gap-1.5" onClick={() => setReloadNonce((n) => n + 1)}>
              <RefreshCw size={14} /> 重新加载
            </Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  const mastery = (topic ? profile?.topic_mastery?.[topic] : undefined) || {};
  const masteryScore = mastery.score ?? (mastery.level ? mastery.level * 20 : 0);

  return (
    <div className="sig-page flex-1 overflow-y-auto min-h-0 px-4 py-5 pb-24 md:px-6 md:py-10 max-w-3xl mx-auto w-full">
      <button
        className="text-sm text-dim hover:text-text cursor-pointer mb-4 min-h-9 py-1.5 inline-flex items-center gap-1 transition-colors"
        onClick={() => navigate("/profile")}
      >
        <ArrowLeft size={16} /> 返回画像
      </button>

      <div className="flex items-center gap-3 md:gap-4 mb-8 animate-fade-in">
        <div className="text-[color:var(--sig-accent)] shrink-0">{getTopicIcon(topicInfo?.icon, 36)}</div>
        <div className="flex-1 min-w-0">
          <h1 className="sig-display text-2xl md:text-[28px] break-words">
            {resolveTopicDisplayName(topic, topicInfo?.name, profile?.topic_names)}
          </h1>
          <div className="sig-num text-sm text-dim mt-1.5">
            {sessions.length} 次训练记录
            {mastery.last_assessed && ` · 上次评估 ${mastery.last_assessed.slice(0, 10)}`}
          </div>
        </div>
      </div>

      {(masteryScore > 0) && (
        <Card className="mb-6 animate-fade-in-up">
          <CardContent className="p-4 md:p-5">
            <div className="flex items-center gap-3 md:gap-4">
              <div>
                <span className="sig-stat text-[32px] text-[color:var(--sig-accent)]">{masteryScore}</span>
                <span className="text-base text-dim">/100</span>
              </div>
              <div className="sig-progress flex-1">
                <div className="sig-progress-fill" style={{ width: `${masteryScore}%` }} />
              </div>
              {mastery.notes && <div className="text-[13px] text-dim ml-2 md:ml-4 max-w-[200px] hidden md:block">{mastery.notes}</div>}
            </div>
            {mastery.notes && <div className="text-xs text-dim mt-2.5 pt-2.5 border-t border-border md:hidden">{mastery.notes}</div>}
          </CardContent>
        </Card>
      )}

      {sessions.length === 0 ? (
        // One merged empty state — previously both the 回顾 and 历史 sections
        // rendered an identical "该领域暂无训练记录" card.
        <Card className="mb-7 animate-fade-in-up [animation-delay:0.1s]">
          <CardContent className="p-5 md:p-10 text-center text-dim">
            该领域暂无训练记录，完成一次专项训练后，这里会生成领域回顾与历史。
          </CardContent>
        </Card>
      ) : (
        <>
      <div className="mb-7 animate-fade-in-up [animation-delay:0.1s]">
        <div className="text-base font-semibold mb-3 flex items-center justify-between">
          <span>领域回顾</span>
          {retrospective && (
            <Button variant="outline" size="sm" onClick={handleGenerate} disabled={generating}>
              {generating ? "生成中..." : "刷新回顾"}
            </Button>
          )}
        </div>

        {retrospective ? (
          <Card>
            <CardContent className="p-5 md:p-6 leading-[1.8] text-[15px]">
              <div className="md-content">
                <Markdown>{retrospective}</Markdown>
              </div>
            </CardContent>
          </Card>
        ) : (
          <Card>
            <CardContent className="p-5 md:p-10 text-center text-dim">
              <p>还没有生成领域回顾</p>
              <Button variant="default" className="mt-4" onClick={handleGenerate} disabled={generating}>
                {generating ? (retroProgress || "正在分析历史记录...") : "生成领域回顾"}
              </Button>
            </CardContent>
          </Card>
        )}
      </div>

      <div className="mb-7 animate-fade-in-up [animation-delay:0.15s]">
        <div className="text-base font-semibold mb-3">训练历史</div>
        <div className="flex flex-col gap-2 stagger-children">
            {[...sessions].reverse().map((s) => {
              const scores = s.scores || [];
              const validScores = scores.map((sc: any) => sc.score).filter((v: any) => typeof v === "number");
              const avg = validScores.length ? (validScores.reduce((a: number, b: number) => a + b, 0) / validScores.length).toFixed(1) : null;
              const band = avg != null ? getScoreBand(Number(avg)) : null;

              return (
                <Card
                  key={s.session_id}
                  hoverLift
                  className="cursor-pointer"
                  onClick={() => navigate(`/review/${s.session_id}`)}
                >
                  <CardContent className="p-3.5 md:p-4 flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 sm:gap-3 min-w-0">
                      <span className="text-sm font-medium shrink-0">{s.created_at?.slice(0, 10)}</span>
                      {band && <Badge variant="outline" style={{ color: band.color, borderColor: "transparent", background: band.bg }}>{avg}/10</Badge>}
                    </div>
                    <span className="text-xs text-dim font-mono truncate max-w-[120px] sm:max-w-none">#{s.session_id}</span>
                  </CardContent>
                </Card>
              );
            })}
        </div>
      </div>
        </>
      )}
    </div>
  );
}
