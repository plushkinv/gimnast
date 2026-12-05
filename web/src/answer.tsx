import { createElement, type ReactNode } from 'react';

const tags = new Set(['b', 'strong', 'i', 'em', 'u', 's', 'del', 'code', 'pre', 'br', 'p', 'ul', 'ol', 'li', 'blockquote']);

/** Convert the small Telegram HTML vocabulary to React nodes, never raw HTML. */
export function Answer({ text }: { text: string }) {
  const template = document.createElement('template');
  template.innerHTML = text;
  const render = (node: Node, key: string): ReactNode => {
    if (node.nodeType === Node.TEXT_NODE) return node.textContent;
    if (!(node instanceof Element)) return null;
    const children = Array.from(node.childNodes).map((child, index) => render(child, key + ':' + index));
    const tag = node.tagName.toLowerCase();
    if (tag === 'a') {
      try {
        const url = new URL(node.getAttribute('href') || '');
        if (['https:', 'http:'].includes(url.protocol) && !url.username && !url.password)
          return <a key={key} href={url.href} target="_blank" rel="noreferrer noopener">{children}</a>;
      } catch { /* Render an invalid link as ordinary text. */ }
    }
    return tags.has(tag) ? createElement(tag, { key }, tag === 'br' ? undefined : children) : children;
  };
  return <div className="gimnast-answer">{Array.from(template.content.childNodes).map((node, index) => render(node, String(index)))}</div>;
}
