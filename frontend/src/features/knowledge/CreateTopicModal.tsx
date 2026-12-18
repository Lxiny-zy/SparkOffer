import React, { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { ICON_OPTIONS, normalizeTopicIconName } from "../../utils/topicIcons";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Card, CardContent } from "@/components/ui/card";
import { TopicToggleSwitch } from "./TopicToggleSwitch";

export interface EditingTopicInfo {
  key: string;
  name: string;
  icon: string;
}

export interface CreateTopicModalProps {
  open: boolean;
  editingTopic?: EditingTopicInfo | null;
  onClose: () => void;
  onCreateTopic: (name: string, icon: string, enabled: boolean) => Promise<boolean>;
  onUpdateTopic?: (key: string, name: string, icon: string) => Promise<boolean>;
}

export function CreateTopicModal({
  open,
  editingTopic = null,
  onClose,
  onCreateTopic,
  onUpdateTopic,
}: CreateTopicModalProps) {
  const isEditing = Boolean(editingTopic);
  const [name, setName] = useState("");
  const [icon, setIcon] = useState("FileText");
  const [enabled, setEnabled] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);

  useEffect(() => {
    if (!open) return;
    if (editingTopic) {
      setName(editingTopic.name);
      setIcon(normalizeTopicIconName(editingTopic.icon));
    } else {
      setName("");
      setIcon("FileText");
      setEnabled(true);
    }
  }, [open, editingTopic]);

  const resetAndClose = () => {
    if (submittingRef.current) return;
    setName("");
    setIcon("FileText");
    setEnabled(true);
    onClose();
  };

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submittingRef.current) {
        setName("");
        setIcon("FileText");
        setEnabled(true);
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const handleSubmit = async () => {
    const trimmed = name.trim();
    if (!trimmed || submitting || submittingRef.current) return;
    submittingRef.current = true;
    setSubmitting(true);
    try {
      const ok = editingTopic && onUpdateTopic
        ? await onUpdateTopic(editingTopic.key, trimmed, icon)
        : await onCreateTopic(trimmed, icon, enabled);
      if (ok) {
        setName("");
        setIcon("FileText");
        setEnabled(true);
        onClose();
      }
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 flex items-center justify-center z-50 animate-fade-in"
      style={{ background: "var(--sig-overlay)" }}
      onClick={resetAndClose}
    >
      <Card
        interactive={false}
        role="dialog"
        aria-modal="true"
        aria-label={isEditing ? "编辑知识领域" : "新增知识领域"}
        className="w-[420px] max-w-[calc(100vw-2rem)] max-h-[90dvh] overflow-y-auto animate-bounce-in"
        onClick={(e: React.MouseEvent) => e.stopPropagation()}
      >
        <CardContent className="p-4 sm:p-6 md:p-7">
          <div className="sig-kicker mb-1">
            {isEditing ? "EDIT KNOWLEDGE DOMAIN" : "NEW KNOWLEDGE DOMAIN"}
          </div>
          <div className="text-lg font-semibold mb-5">
            {isEditing ? "编辑知识领域" : "新增知识领域"}
          </div>

          <div className="mb-4 space-y-1.5">
            <Label htmlFor="new-topic-name">领域名称</Label>
            <Input
              id="new-topic-name"
              placeholder="例如：Docker 容器化、分布式系统"
              value={name}
              disabled={submitting}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setName(e.target.value)}
              onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                if (e.key === "Enter" && !e.nativeEvent.isComposing) void handleSubmit();
              }}
              autoFocus
            />
          </div>

          <div className="mb-4 space-y-1.5">
            <Label>领域图标</Label>
            <div className="grid grid-cols-6 sm:grid-cols-8 gap-1.5">
              {ICON_OPTIONS.map(({ name: optName, Icon }: { name: string; Icon: any }) => (
                <button
                  key={optName}
                  type="button"
                  disabled={submitting}
                  className={cn(
                    "w-10 h-10 sm:w-9 sm:h-9 rounded-md flex items-center justify-center transition-all cursor-pointer border disabled:opacity-50",
                    icon === optName
                      ? "bg-primary/20 text-primary border-primary"
                      : "bg-secondary text-dim border-transparent hover:text-text"
                  )}
                  onClick={() => setIcon(optName)}
                  title={optName}
                  aria-label={`选择图标 ${optName}`}
                >
                  <Icon size={16} />
                </button>
              ))}
            </div>
          </div>

          {!isEditing && (
            <div className="flex items-center justify-between gap-3 rounded-md border border-border bg-secondary/35 px-3.5 py-2.5">
              <div className="min-w-0">
                <div className="text-xs font-medium text-text">创建后立即参与训练</div>
                <div className="text-[11px] text-dim mt-0.5">
                  开启后将进入面试出题、知识卡片与每日计划
                </div>
              </div>
              <TopicToggleSwitch
                checked={enabled}
                disabled={submitting}
                ariaLabel="创建后立即参与训练"
                onChange={setEnabled}
              />
            </div>
          )}

          <div className="flex gap-2.5 justify-end mt-6">
            <Button variant="outline" disabled={submitting} onClick={resetAndClose}>
              取消
            </Button>
            <Button
              variant="default"
              onClick={() => void handleSubmit()}
              disabled={!name.trim() || submitting}
            >
              {submitting ? <Loader2 size={14} className="animate-spin" /> : null}
              {isEditing
                ? (submitting ? "保存中..." : "保存修改")
                : (submitting ? "添加中..." : "创建领域")}
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
