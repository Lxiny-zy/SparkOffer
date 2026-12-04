import React, { useEffect, useRef, useState } from "react";
import { Loader2, Menu, Plus, X } from "lucide-react";
import { getTopicIcon, ICON_OPTIONS } from "../../utils/topicIcons";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Card, CardContent } from "@/components/ui/card";
import type { TopicInfo } from "../../types/api";

export interface KnowledgeTopicRailProps {
  topics: Record<string, TopicInfo>;
  selected: string | null;
  anyDirty: boolean;
  deletingTopic?: string | null;
  sidebarOpen: boolean;
  onToggleSidebar: () => void;
  onCloseSidebar: () => void;
  onSelectTopic: (key: string) => void;
  onCreateTopic: (name: string, icon: string) => Promise<boolean>;
  onDeleteTopic: (key: string) => void;
}

export function KnowledgeTopicRail({
  topics,
  selected,
  anyDirty,
  deletingTopic = null,
  sidebarOpen,
  onToggleSidebar,
  onCloseSidebar,
  onSelectTopic,
  onCreateTopic,
  onDeleteTopic,
}: KnowledgeTopicRailProps) {
  const [showAddTopic, setShowAddTopic] = useState(false);
  const [newTopicName, setNewTopicName] = useState("");
  const [newTopicIcon, setNewTopicIcon] = useState("FileText");
  const [creatingTopic, setCreatingTopic] = useState(false);
  const creatingTopicRef = useRef(false);

  const topicKeys = Object.keys(topics);

  useEffect(() => {
    if (!showAddTopic) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !creatingTopicRef.current) {
        setShowAddTopic(false);
        setNewTopicName("");
        setNewTopicIcon("FileText");
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [showAddTopic]);

  const handleCreateSubmit = async () => {
    const name = newTopicName.trim();
    if (!name || creatingTopic || creatingTopicRef.current) return;
    creatingTopicRef.current = true;
    setCreatingTopic(true);
    try {
      const ok = await onCreateTopic(name, newTopicIcon);
      if (ok) {
        setNewTopicName("");
        setNewTopicIcon("FileText");
        setShowAddTopic(false);
      }
    } finally {
      creatingTopicRef.current = false;
      setCreatingTopic(false);
    }
  };

  return (
    <>
      <Button
        variant="default"
        size="icon"
        className="sig-workspace-mobile-toggle fixed bottom-4 left-4 z-40 lg:hidden rounded-md w-11 h-11"
        onClick={onToggleSidebar}
        aria-label={sidebarOpen ? "关闭知识领域列表" : "打开知识领域列表"}
      >
        {sidebarOpen ? <X size={20} /> : <Menu size={20} />}
      </Button>

      <div
        className={cn(
          "sig-workspace-sidebar fixed inset-y-0 left-0 z-30 w-[210px] border-r border-border/50 p-4 flex flex-col transition-transform duration-200 lg:static lg:translate-x-0 lg:shrink-0",
          sidebarOpen ? "translate-x-0" : "-translate-x-full"
        )}
        style={{ background: "var(--sig-bg)" }}
      >
        <div className="sig-workspace-sidebar-head -mx-4 -mt-4 mb-3 px-4">
          <div className="min-w-0 flex-1">
            <div className="sig-workspace-sidebar-label">KNOWLEDGE INDEX</div>
            <div className="mt-1 text-[13px] font-semibold text-dim">专项领域</div>
          </div>
          <Button
            variant="ghost"
            size="icon"
            className="w-6 h-6"
            title="新增领域"
            aria-label="新增领域"
            onClick={() => setShowAddTopic(true)}
          >
            <Plus size={14} />
          </Button>
        </div>
        <div className="sig-workspace-sidebar-list flex-1 overflow-y-auto">
          {topicKeys.map((key) => {
            const isCurrent = selected === key;
            const showDirtyDot = isCurrent && anyDirty;
            return (
              <div key={key} className="relative mb-0.5 group">
                <button
                  data-active={isCurrent}
                  className={cn(
                    "sig-workspace-row w-full px-3 py-2.5 rounded-md text-sm text-left flex items-center gap-2 transition-all cursor-pointer",
                    isCurrent ? "bg-secondary text-text" : "text-dim hover:bg-secondary/60 hover:translate-x-0.5"
                  )}
                  style={isCurrent ? { boxShadow: "inset 2px 0 0 var(--sig-accent)" } : undefined}
                  onClick={() => onSelectTopic(key)}
                >
                  <span className="text-dim">{getTopicIcon(topics[key]?.icon, 16)}</span>
                  <span className="flex-1 overflow-hidden text-ellipsis whitespace-nowrap">
                    {topics[key]?.name || key}
                  </span>
                  {showDirtyDot && (
                    <span
                      title="有未保存的修改"
                      className="w-1.5 h-1.5 rounded-full bg-orange shrink-0 animate-pulse-dot"
                    />
                  )}
                </button>
                <button
                  type="button"
                  disabled={deletingTopic === key}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-dim text-sm px-1.5 py-1 rounded opacity-0 group-hover:opacity-100 hover:text-[color:var(--sig-danger)] hover:bg-secondary transition-all cursor-pointer disabled:opacity-30 disabled:pointer-events-none"
                  title="删除领域"
                  onClick={() => onDeleteTopic(key)}
                >
                  <X size={14} />
                </button>
              </div>
            );
          })}
        </div>
      </div>

      {sidebarOpen && (
        <div
          className="fixed inset-0 z-20 lg:hidden"
          style={{ background: "var(--sig-overlay)" }}
          onClick={onCloseSidebar}
        />
      )}

      {showAddTopic && (
        <div
          className="fixed inset-0 flex items-center justify-center z-50 animate-fade-in"
          style={{ background: "var(--sig-overlay)" }}
          onClick={() => {
            if (!creatingTopic) {
              setShowAddTopic(false);
              setNewTopicName("");
              setNewTopicIcon("FileText");
            }
          }}
        >
          <Card
            role="dialog"
            aria-modal="true"
            aria-label="新增训练领域"
            className="w-[380px] max-w-[90vw] animate-bounce-in"
            onClick={(e: React.MouseEvent) => e.stopPropagation()}
          >
            <CardContent className="p-6 md:p-8">
              <div className="text-lg font-semibold mb-5">新增训练领域</div>
              <div className="mb-3.5 space-y-1.5">
                <Label>名称</Label>
                <Input
                  placeholder="Docker 容器化"
                  value={newTopicName}
                  disabled={creatingTopic}
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => setNewTopicName(e.target.value)}
                  onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                    if (e.key === "Enter" && !e.nativeEvent.isComposing) void handleCreateSubmit();
                  }}
                  autoFocus
                />
              </div>
              <div className="mb-3.5 space-y-1.5">
                <Label>图标</Label>
                <div className="grid grid-cols-8 gap-1.5">
                  {ICON_OPTIONS.map(({ name, Icon }: { name: string; Icon: any }) => (
                    <button
                      key={name}
                      type="button"
                      disabled={creatingTopic}
                      className={cn(
                        "w-9 h-9 rounded-md flex items-center justify-center transition-all cursor-pointer border disabled:opacity-50",
                        newTopicIcon === name
                          ? "bg-primary/20 text-primary border-primary"
                          : "bg-secondary text-dim border-transparent hover:text-text"
                      )}
                      onClick={() => setNewTopicIcon(name)}
                      title={name}
                    >
                      <Icon size={16} />
                    </button>
                  ))}
                </div>
              </div>
              <div className="flex gap-2.5 justify-end mt-6">
                <Button
                  variant="outline"
                  disabled={creatingTopic}
                  onClick={() => {
                    setShowAddTopic(false);
                    setNewTopicName("");
                    setNewTopicIcon("FileText");
                  }}
                >
                  取消
                </Button>
                <Button
                  variant="default"
                  onClick={() => void handleCreateSubmit()}
                  disabled={!newTopicName.trim() || creatingTopic}
                >
                  {creatingTopic ? <Loader2 size={14} className="animate-spin" /> : null}
                  {creatingTopic ? "添加中..." : "添加"}
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </>
  );
}
