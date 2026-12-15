"use client";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/** Answers are rendered as Markdown; links open in a new tab and raw HTML is never rendered. */
export default function Markdown({ text }: { text: string }) {
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]}
      components={{ a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noreferrer" className="text-accent-fg underline" /> }}>
      {text}
    </ReactMarkdown>
  );
}
