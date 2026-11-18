import React, { lazy, Suspense, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Check, Copy } from "lucide-react";

const CodeHighlighter = lazy(() => import("./markdown/CodeHighlighter"));

interface ChatBubbleProps {
  role: "user" | "assistant";
  content: string;
}

/** 从 className 里解析语言名，react-markdown 会注入 language-xxx */
function getLang(className?: string): string {
  if (!className) return "";
  const match = className.match(/language-([\w+-]+)/);
  return match ? match[1] : "";
}

function FencedCodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    navigator.clipboard?.writeText(code).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  };

  return (
    <div className="md-code-wrapper">
      <div className="md-code-toolbar">
        {lang && <span className="md-code-lang">{lang}</span>}
        <button
          type="button"
          onClick={handleCopy}
          className="md-code-copy"
          aria-label={copied ? "已复制代码" : "复制代码"}
        >
          {copied ? <Check size={11} /> : <Copy size={11} />}
          <span>{copied ? "已复制" : "复制"}</span>
        </button>
      </div>
      <Suspense
        fallback={
          <pre>
            <code>{code}</code>
          </pre>
        }
      >
        <CodeHighlighter language={lang} code={code} />
      </Suspense>
    </div>
  );
}

/** 统一传给 ReactMarkdown 的 remark 插件列表，启用 GFM（表格/删除线/任务列表等） */
export const remarkPlugins: React.ComponentProps<typeof ReactMarkdown>["remarkPlugins"] = [remarkGfm];

/** 统一的 ReactMarkdown components，供各处复用 */
export const markdownComponents: React.ComponentProps<typeof ReactMarkdown>["components"] = {
  table({ children, ...props }) {
    return (
      <div className="md-table-wrapper">
        <table {...props}>{children}</table>
      </div>
    );
  },
  pre({ children }) {
    const codeElement = children as React.ReactElement<{ className?: string; children?: React.ReactNode }>;
    const className = codeElement?.props?.className || "";
    const code = codeElement?.props?.children;
    const lang = getLang(className);
    const codeString = String(code ?? "").replace(/\n$/, "");
    return <FencedCodeBlock lang={lang} code={codeString} />;
  },
  code({ className, children, ...props }) {
    const lang = getLang(className);
    const isBlock = Boolean(lang || className?.includes("language-"));
    if (isBlock) return null;
    return (
      <code className={className} {...props}>
        {children}
      </code>
    );
  },
};

/**
 * 统一 Markdown 渲染组件：固定带上 remarkPlugins（GFM）+ markdownComponents。
 * 各处一律用 <Markdown> 代替裸 <ReactMarkdown>。
 */
export function Markdown({ children }: { children?: string | null }) {
  return (
    <ReactMarkdown remarkPlugins={remarkPlugins} components={markdownComponents}>
      {children}
    </ReactMarkdown>
  );
}

export default function ChatBubble({ role, content }: ChatBubbleProps) {
  if (role === "user") {
    return (
      <div className="flex justify-end animate-fade-in">
        <div className="max-w-[70%] px-4 py-2.5 rounded-md bg-primary text-primary-foreground text-[15px] leading-[1.7] whitespace-pre-wrap">
          {content}
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col animate-fade-in">
      <div className="h-px bg-muted mb-6" />
      <div className="max-w-full md:max-w-[720px] leading-[1.8] text-[15px] text-text">
        <div className="md-content">
          <Markdown>{content}</Markdown>
        </div>
      </div>
    </div>
  );
}
