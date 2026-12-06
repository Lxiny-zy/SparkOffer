import { memo, useEffect, useId, useRef, useState } from "react";
import { AlertTriangle, Check, Copy } from "lucide-react";

const STREAM_DEBOUNCE_MS = 180;

function useIsDarkMode(): boolean {
  const [dark, setDark] = useState(() =>
    typeof document !== "undefined" ? document.documentElement.classList.contains("dark") : true,
  );
  useEffect(() => {
    if (typeof document === "undefined") return;
    const observer = new MutationObserver(() => {
      setDark(document.documentElement.classList.contains("dark"));
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => observer.disconnect();
  }, []);
  return dark;
}

function MermaidDiagram({ code }: { code: string }) {
  const rawId = useId();
  const baseId = `mermaid_${rawId.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
  const seqRef = useRef(0);
  const isInitialRef = useRef(true);
  const prevCodeRef = useRef(code);
  const hasSvgRef = useRef(false);
  const dark = useIsDarkMode();
  const [svg, setSvg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let active = true;
    let timer: number | null = null;

    const codeChanged = prevCodeRef.current !== code;
    prevCodeRef.current = code;
    const shouldDebounce = !isInitialRef.current && (codeChanged || hasSvgRef.current) && codeChanged;
    isInitialRef.current = false;

    const runRender = async () => {
      const renderId = `${baseId}_${++seqRef.current}`;
      try {
        const mod = await import("mermaid");
        if (!active) return;
        const mermaid = mod.default;
        mermaid.initialize({
          startOnLoad: false,
          suppressErrorRendering: true,
          securityLevel: "strict",
          theme: dark ? "dark" : "default",
          fontFamily: '"Inter", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif',
        });
        const rendered = await mermaid.render(renderId, code);
        if (!active) return;
        hasSvgRef.current = true;
        setSvg(rendered.svg);
        setError(null);
      } catch (err) {
        if (!active) return;
        hasSvgRef.current = false;
        setSvg(null);
        setError(err instanceof Error ? err.message : "Mermaid 图表解析失败");
      } finally {
        if (typeof document !== "undefined") {
          document.getElementById(`d${renderId}`)?.remove();
          const stray = document.getElementById(renderId);
          if (stray && !stray.closest(".md-mermaid-wrapper")) {
            stray.remove();
          }
        }
      }
    };

    if (shouldDebounce) {
      timer = window.setTimeout(() => {
        void runRender();
      }, STREAM_DEBOUNCE_MS);
    } else {
      void runRender();
    }

    return () => {
      active = false;
      if (timer !== null) {
        window.clearTimeout(timer);
      }
    };
  }, [baseId, code, dark]);

  const handleCopy = () => {
    navigator.clipboard?.writeText(code).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  };

  return (
    <div className="md-mermaid-wrapper">
      <div className="md-code-toolbar">
        <span className="md-code-lang">MERMAID</span>
        <button
          type="button"
          onClick={handleCopy}
          className="md-code-copy"
          aria-label={copied ? "已复制源码" : "复制源码"}
        >
          {copied ? <Check size={11} /> : <Copy size={11} />}
          <span>{copied ? "已复制" : "复制"}</span>
        </button>
      </div>
      {error ? (
        <div className="p-4 pt-9 space-y-2">
          <div className="flex items-center gap-1.5 text-xs text-orange">
            <AlertTriangle size={13} />
            <span>Mermaid 渲染失败，已回退源码：{error}</span>
          </div>
          <pre className="md-diagram-pre !p-2">
            <code>{code}</code>
          </pre>
        </div>
      ) : svg ? (
        <div
          className="md-mermaid-body"
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      ) : (
        <pre className="md-diagram-pre">
          <code>{code}</code>
        </pre>
      )}
    </div>
  );
}

export default memo(MermaidDiagram);
