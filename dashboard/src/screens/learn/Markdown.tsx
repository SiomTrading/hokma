import ReactMarkdown from "react-markdown";
import type { Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { getToken } from "@/api";
import "./markdown.css";

/** A relative image path (`assets/x.png`) has no scheme and no leading slash; anything else is never loaded. */
const RELATIVE_SRC = /^(?![a-z][a-z0-9+.-]*:|\/|\\|\/\/)[^?#]+$/i;

/** Where the api serves a guide image: by language and file name, with the session token the screen already uses. */
export function assetUrl(src: string, locale: string): string | null {
  if (!RELATIVE_SRC.test(src)) return null;
  const parts = src.split("/");
  if (parts.includes("..")) return null;
  const name = parts.pop() ?? "";
  if (!name || name === ".") return null;
  return `/api/learn/assets/${encodeURIComponent(locale)}/${encodeURIComponent(name)}?token=${encodeURIComponent(getToken() ?? "")}`;
}

/**
 * Links open outside the app. Images load only when they are relative (they come from the guide, through the local
 * api); an http(s) image is never requested, because the panel only talks to the local server.
 */
function components(locale: string | undefined): Components {
  return {
    a: ({ href, children }) =>
      href && /^(https?:\/\/|mailto:)/i.test(href) ? (
        <a href={href} target="_blank" rel="noopener noreferrer">
          {children}
        </a>
      ) : (
        <span>{children}</span>
      ),
    img: ({ src, alt }) => {
      const url = locale && typeof src === "string" ? assetUrl(src, locale) : null;
      // A capture that is not in the guide yet is hidden instead of showing a broken image.
      return url ? <img src={url} alt={alt ?? ""} loading="lazy" onError={(event) => { event.currentTarget.style.display = "none"; }} /> : null;
    },
  };
}

/**
 * Markdown from the guide, the CHANGELOG and release notes, with GitHub tables, task lists and strikethrough. Raw HTML
 * is never rendered (react-markdown without a raw-HTML plugin turns it into text), so what comes from disk or from the
 * network cannot inject markup. `locale` turns on the guide images; without it no image is rendered.
 */
export function Markdown({ source, locale }: { source: string; locale?: string }) {
  return (
    <div className="md">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components(locale)}>
        {source}
      </ReactMarkdown>
    </div>
  );
}
