// A text in the part of Markdown of markdown.ts as React elements. Only text nodes and the elements below are made,
// so HTML in the text shows as text.
import type { ReactNode } from "react";
import { parseMarkdown, type Block, type Inline } from "./markdown";

function inline(parts: Inline[]): ReactNode[] {
  return parts.map((part, i) => {
    switch (part.kind) {
      case "text":
        return part.text;
      case "code":
        return <code key={i}>{part.text}</code>;
      case "strong":
        return <strong key={i}>{inline(part.children)}</strong>;
      case "em":
        return <em key={i}>{inline(part.children)}</em>;
      case "link":
        return (
          <a key={i} href={part.href} target="_blank" rel="noopener noreferrer nofollow">
            {inline(part.children)}
          </a>
        );
    }
  });
}

function block(item: Block, i: number): ReactNode {
  switch (item.kind) {
    case "heading": {
      // Headings of a text stay below the headings of the page.
      const Tag = `h${Math.min(item.level + 2, 6)}` as "h3";
      return <Tag key={i}>{inline(item.children)}</Tag>;
    }
    case "paragraph":
      return <p key={i}>{inline(item.children)}</p>;
    case "list": {
      const items = item.items.map((parts, j) => <li key={j}>{inline(parts)}</li>);
      return item.ordered ? <ol key={i}>{items}</ol> : <ul key={i}>{items}</ul>;
    }
    case "code":
      return (
        <pre key={i}>
          <code>{item.text}</code>
        </pre>
      );
  }
}

export function Markdown(props: { source: string; testId?: string; className?: string }) {
  return (
    <div className={props.className ? `projects-markdown ${props.className}` : "projects-markdown"} data-testid={props.testId}>
      {parseMarkdown(props.source).map(block)}
    </div>
  );
}
