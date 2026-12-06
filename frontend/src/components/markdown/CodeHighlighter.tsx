import { memo } from "react";
import { PrismLight as SyntaxHighlighter } from "react-syntax-highlighter";
import { oneDark } from "react-syntax-highlighter/dist/esm/styles/prism";

import python from "react-syntax-highlighter/dist/esm/languages/prism/python";
import javascript from "react-syntax-highlighter/dist/esm/languages/prism/javascript";
import typescript from "react-syntax-highlighter/dist/esm/languages/prism/typescript";
import jsx from "react-syntax-highlighter/dist/esm/languages/prism/jsx";
import tsx from "react-syntax-highlighter/dist/esm/languages/prism/tsx";
import java from "react-syntax-highlighter/dist/esm/languages/prism/java";
import go from "react-syntax-highlighter/dist/esm/languages/prism/go";
import rust from "react-syntax-highlighter/dist/esm/languages/prism/rust";
import cpp from "react-syntax-highlighter/dist/esm/languages/prism/cpp";
import c from "react-syntax-highlighter/dist/esm/languages/prism/c";
import csharp from "react-syntax-highlighter/dist/esm/languages/prism/csharp";
import sql from "react-syntax-highlighter/dist/esm/languages/prism/sql";
import bash from "react-syntax-highlighter/dist/esm/languages/prism/bash";
import json from "react-syntax-highlighter/dist/esm/languages/prism/json";
import yaml from "react-syntax-highlighter/dist/esm/languages/prism/yaml";
import markdown from "react-syntax-highlighter/dist/esm/languages/prism/markdown";
import cmake from "react-syntax-highlighter/dist/esm/languages/prism/cmake";

const SYNTAX: Record<string, unknown> = {
  python, javascript, typescript, jsx, tsx, java, go, rust,
  cpp, c, csharp, sql, bash, json, yaml, markdown, cmake,
};

const ALIASES: Record<string, string> = {
  py: "python", js: "javascript", ts: "typescript",
  sh: "bash", shell: "bash", zsh: "bash", console: "bash",
  yml: "yaml", golang: "go", cs: "csharp", md: "markdown",
  cuda: "cpp", cu: "cpp", "c++": "cpp", cxx: "cpp", cc: "cpp", hpp: "cpp",
};

Object.entries(SYNTAX).forEach(([name, syntax]) => SyntaxHighlighter.registerLanguage(name, syntax));
Object.entries(ALIASES).forEach(([alias, target]) => SyntaxHighlighter.registerLanguage(alias, SYNTAX[target]));

const CODE_BLOCK_STYLE = {
  margin: 0,
  borderRadius: "4px",
  fontSize: "13px",
  lineHeight: 1.7,
  padding: "32px 18px 16px",
  background: "var(--md-pre-bg)",
  border: "1px solid var(--md-pre-border)",
  borderLeft: "2px solid var(--md-pre-accent)",
};

const CODE_TAG_PROPS = {
  style: {
    background: "transparent",
    textShadow: "none",
    fontFamily: '"JetBrains Mono", "Fira Code", monospace',
  },
};

function CodeHighlighter({ language, code }: { language: string; code: string }) {
  return (
    <SyntaxHighlighter
      language={language.toLowerCase() || "text"}
      style={oneDark}
      customStyle={CODE_BLOCK_STYLE}
      codeTagProps={CODE_TAG_PROPS}
      showLineNumbers={false}
    >
      {code}
    </SyntaxHighlighter>
  );
}

export default memo(CodeHighlighter);
