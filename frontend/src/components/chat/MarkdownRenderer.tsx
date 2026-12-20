"use client";

import React, { useCallback, useEffect, useMemo, useRef } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import { Copy, Check } from "lucide-react";
import { cn } from "@/lib/utils";
import { SOURCE_HREF_PREFIX, linkifyCitations } from "@/lib/sources";
import { ContextSourceBadge, SourcesContext } from "./SourceBadge";
import type { SourceRef } from "@/types";
import { copyText } from "@/lib/clipboard";
import { normalizeMath } from "@/lib/math";

// Estrae ricorsivamente il testo grezzo da children React (nodi misti stringa/oggetto)
function extractText(children: React.ReactNode): string {
  if (typeof children === "string") return children;
  if (typeof children === "number") return String(children);
  if (Array.isArray(children)) return children.map(extractText).join("");
  if (React.isValidElement(children)) {
    const el = children as React.ReactElement<{ children?: React.ReactNode }>;
    return extractText(el.props.children);
  }
  return "";
}

interface CodeBlockProps {
  language: string;
  code: string;
}

function CodeBlock({ language, code }: CodeBlockProps) {
  const [copied, setCopied] = React.useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (timerRef.current) clearTimeout(timerRef.current);
  }, []);

  const handleCopy = useCallback(async () => {
    if (!(await copyText(code))) return;
    setCopied(true);
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => setCopied(false), 2000);
  }, [code]);

  // Highlight lato client con highlight.js direttamente
  const highlighted = React.useMemo(() => {
    try {
      // highlight.js è importato solo se disponibile
      const hljs = require("highlight.js").default;
      if (language && hljs.getLanguage(language)) {
        return hljs.highlight(code, { language }).value;
      }
      return hljs.highlightAuto(code).value;
    } catch {
      // Fallback: testo grezzo HTML-escaped
      return code
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
    }
  }, [code, language]);

  return (
    <div className="code-block group/code relative my-4 overflow-hidden rounded-xl border border-border bg-surface-sunken">
      <div className="flex items-center justify-between border-b border-border bg-white/[0.03] px-3.5 py-2">
        <span className="font-mono text-2xs uppercase tracking-wider text-text-muted">
          {language || "codice"}
        </span>
        <button
          onClick={handleCopy}
          className={cn(
            "flex items-center gap-1.5 rounded-md px-2 py-1 text-2xs",
            "transition-[transform,background-color,color] duration-150 ease-out-strong active:scale-95",
            copied
              ? "text-status-ok"
              : "text-text-muted hover:bg-white/5 hover:text-text-primary"
          )}
        >
          {copied ? (
            <span key="ok" className="inline-flex animate-pop-in items-center gap-1.5">
              <Check className="h-3 w-3" />
              Copiato
            </span>
          ) : (
            <span key="copy" className="inline-flex items-center gap-1.5">
              <Copy className="h-3 w-3" />
              Copia
            </span>
          )}
        </button>
      </div>
      <pre className="overflow-x-auto text-sm leading-relaxed">
        <code
          className="hljs block font-mono text-[0.8125rem]"
          dangerouslySetInnerHTML={{ __html: highlighted }}
        />
      </pre>
    </div>
  );
}

// Plugin e componenti sono costanti di modulo: devono avere identità stabile.
// Se venissero ricreati a ogni render (come prima), React smonterebbe e rimonterebbe tutto il Markdown
// a ogni chunk dello streaming: lento, e farebbe ripartire le animazioni dei blocchi.
const REMARK_PLUGINS = [remarkGfm, remarkMath];
const REHYPE_PLUGINS = [rehypeKatex];

const COMPONENTS: Components = {
  code({ className: cls, children, node: _node, ...props }) {
    const match = /language-([\w-]+)/.exec(cls ?? "");
    const text = extractText(children);
    // Blocco = fence con linguaggio, oppure fence senza linguaggio (contiene a capo).
    const isBlock = !!match || text.includes("\n");

    if (isBlock) {
      return <CodeBlock language={match?.[1] ?? ""} code={text.replace(/\n$/, "")} />;
    }
    // Inline code
    return (
      <code
        className="rounded-md bg-white/[0.07] px-1.5 py-0.5 font-mono text-[0.85em] text-indigo-300"
        {...props}
      >
        {children}
      </code>
    );
  },
  a({ href, children }) {
    // I riferimenti [N] alle fonti dei documenti diventano badge cliccabili (vedi linkifyCitations).
    if (href?.startsWith(SOURCE_HREF_PREFIX)) {
      const n = parseInt(href.slice(SOURCE_HREF_PREFIX.length), 10);
      if (Number.isFinite(n)) return <ContextSourceBadge n={n} />;
    }
    return (
      <a href={href} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    );
  },
  pre({ children }) {
    return <>{children}</>;
  },
  // Le tabelle larghe scorrono in orizzontale dentro un riquadro con bordo arrotondato
  table({ children }) {
    return (
      <div className="table-wrap my-4 overflow-x-auto rounded-xl border border-border">
        <table>{children}</table>
      </div>
    );
  },
};

interface MarkdownRendererProps {
  content: string;
  isStreaming?: boolean;
  className?: string;
  /** Fonti del messaggio: se presenti, i `[N]` nel testo diventano badge con popover. */
  sources?: SourceRef[] | null;
}

function MarkdownRenderer({
  content,
  isStreaming = false,
  className,
  sources,
}: MarkdownRendererProps) {
  const text = useMemo(() => linkifyCitations(normalizeMath(content), sources), [content, sources]);
  const byN = useMemo(
    () => (sources && sources.length > 0 ? new Map(sources.map((s) => [s.n, s])) : null),
    [sources]
  );
  // Durante lo streaming ogni NUOVO blocco (paragrafo, voce di elenco, codice…) entra con una breve
  // dissolvenza e un cursore luminoso segue l'ultima riga: tutto via CSS (vedi globals.css), senza stato.
  return (
    <div
      className={cn("prose-jarvis", className)}
      data-streaming={isStreaming ? "true" : undefined}
    >
      <SourcesContext.Provider value={byN}>
        <ReactMarkdown
          remarkPlugins={REMARK_PLUGINS}
          rehypePlugins={REHYPE_PLUGINS}
          components={COMPONENTS}
        >
          {text}
        </ReactMarkdown>
      </SourcesContext.Provider>
    </div>
  );
}

// memo: i messaggi già completi non vengono rianalizzati mentre arriva lo streaming di quello nuovo.
export default React.memo(MarkdownRenderer);
