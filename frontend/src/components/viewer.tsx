/** Shared by the lightbox and the compare view, which both cover the whole window. */
import { useEffect, useRef } from "react";
import type { Decision } from "../api";
import s from "./Viewer.module.css";

export function useViewerKeys(handlers: Record<string, () => void>) {
  const latest = useRef(handlers);
  latest.current = handlers;
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    before?.blur?.();
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
      const onButton = (e.target as HTMLElement).closest?.("button");
      if (onButton && (key === " " || key === "Enter")) return;
      const handler = latest.current[key];
      if (!handler) return;
      e.preventDefault();
      e.stopPropagation();
      handler();
    };
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      before?.focus?.();
    };
  }, []);
}

export function Choice(props: {
  item: { decision: Decision; suggestion: string };
  onDecide: (d: "keep" | "delete") => void;
}) {
  const now = props.item.decision ?? props.item.suggestion;
  return (
    <span className={s.choice}>
      <button
        data-choice="keep"
        aria-pressed={now === "keep"}
        onClick={() => props.onDecide("keep")}
      >
        Keep
      </button>
      <button
        data-choice="delete"
        aria-pressed={now === "delete"}
        onClick={() => props.onDecide("delete")}
      >
        Delete
      </button>
    </span>
  );
}
