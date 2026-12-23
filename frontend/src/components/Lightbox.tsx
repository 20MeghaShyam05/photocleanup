import { useEffect, useState } from "react";
import { fullUrl, type Decision, type Photo } from "../api";
import s from "./Viewer.module.css";
import { Choice, useViewerKeys } from "./viewer";

interface Item {
  photo: Photo;
  decision: Decision;
  suggestion: string;
}

export function Lightbox(props: {
  items: Item[];
  index: number;
  onIndex: (i: number) => void;
  onDecide: (i: number, d: "keep" | "delete") => void;
  onClose: () => void;
}) {
  const { items, index } = props;
  const [failed, setFailed] = useState<number | null>(null);
  const item = items[index];
  const step = (by: number) => {
    const next = index + by;
    if (next >= 0 && next < items.length) props.onIndex(next);
  };
  useViewerKeys({
    ArrowLeft: () => step(-1),
    ArrowRight: () => step(1),
    Escape: props.onClose,
    " ": props.onClose,
    k: () => props.onDecide(index, "keep"),
    d: () => props.onDecide(index, "delete"),
  });
  useEffect(() => {
    const next = items[index + 1];
    if (next) new Image().src = fullUrl(next.photo);
  }, [items, index]);
  if (!item) return null;
  const p = item.photo;
  return (
    <div className={s.viewer} role="dialog" aria-modal="true" aria-label={`Full view of ${p.name}`}>
      <div className={s.top}>
        <strong className="clip">{p.name}</strong>
        <span>
          {index + 1} of {items.length}
        </span>
        <Choice item={item} onDecide={(d) => props.onDecide(index, d)} />
        <button onClick={props.onClose}>Close</button>
      </div>
      <div className={s.stage}>
        {failed === p.id ? (
          <p>This photo cannot be shown.</p>
        ) : (
          <img
            key={p.id}
            className={s.whole}
            src={fullUrl(p)}
            alt={p.name}
            onError={() => setFailed(p.id)}
          />
        )}
        <button
          className={s.prev}
          aria-label="Previous photo"
          disabled={index === 0}
          onClick={() => step(-1)}
        >
          ‹
        </button>
        <button
          className={s.next}
          aria-label="Next photo"
          disabled={index === items.length - 1}
          onClick={() => step(1)}
        >
          ›
        </button>
      </div>
    </div>
  );
}
