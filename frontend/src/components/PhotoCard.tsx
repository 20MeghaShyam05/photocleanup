import { useState } from "react";
import { thumbUrl, type Companion, type Member, type Photo } from "../api";
import { BLUR_LABELS, blurReason, date, folder, size, state } from "../format";
import s from "./PhotoCard.module.css";

const COMPANION: Record<Companion["role"], string> = {
  raw: "RAW",
  live_video: "Live",
  sidecar: "Sidecar",
};

const FACTORS: [string, string][] = [
  ["sharpness", "Sharpness"],
  ["resolution", "Resolution"],
  ["exposure", "Exposure"],
  ["originalness", "Originality"],
  ["format", "Format"],
];

export function Thumb({ photo, className }: { photo: Photo; className?: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) return <span className={s.missing}>No preview</span>;
  return (
    <img
      className={className}
      src={thumbUrl(photo)}
      alt={photo.name}
      loading="lazy"
      decoding="async"
      draggable={false}
      onError={() => setFailed(true)}
    />
  );
}

export function Companions({ items }: { items: Companion[] }) {
  return (
    <>
      {items.map((c) => (
        <span key={c.name} className={s.companion} title={`${c.name} moves together with this photo`}>
          {COMPANION[c.role]}
        </span>
      ))}
    </>
  );
}

export function Sharpness({ photo }: { photo: Photo }) {
  if (photo.sharpness === null || photo.blur_class === null) return null;
  return (
    <span className={s.sharpness} data-blur={photo.blur_class} title={blurReason(photo)}>
      {BLUR_LABELS[photo.blur_class]} {photo.sharpness.toFixed(0)}
    </span>
  );
}

export function PhotoCard(props: {
  member: Member;
  best: boolean;
  originalName: string | null;
  focused: boolean;
  onFocus: () => void;
  onDecide: (d: "keep" | "delete") => void;
  onOpen: () => void;
}) {
  const { member: m, best, focused } = props;
  const p = m.photo;
  const now = state(m);
  return (
    <article
      className={s.card}
      data-state={now}
      data-decided={m.decision !== null}
      data-focused={focused}
      aria-current={focused || undefined}
      aria-label={`${p.name}, ${now === "none" ? "undecided" : now}${best ? ", best" : ""}`}
      onClick={props.onFocus}
    >
      <div className={s.frame} onDoubleClick={props.onOpen}>
        <Thumb photo={p} className={s.image} />
        {best && <span className={s.best}>Best</span>}
        {now !== "none" && (
          <span className={s.mark} aria-hidden>
            {now === "keep" ? "✓" : "✕"}
          </span>
        )}
        {m.score && (
          <dl className={s.score}>
            {FACTORS.map(([key, label]) => (
              <div key={key}>
                <dt>{label}</dt>
                <dd>
                  <i style={{ inlineSize: `${(m.score?.[key] ?? 0) * 100}%` }} />
                </dd>
              </div>
            ))}
            <div>
              <dt>Total</dt>
              <dd>{((m.score.total ?? 0) * 100).toFixed(0)} of 100</dd>
            </div>
          </dl>
        )}
      </div>
      <div className={s.info}>
        <div className={s.name}>
          <span className="clip" title={p.path}>
            {p.name}
          </span>
          <Companions items={m.companions} />
        </div>
        <div className={s.facts}>
          <Sharpness photo={p} />
          <span>
            {p.width} × {p.height}
          </span>
          <span>{size(p.size)}</span>
          <span>{(p.format ?? "").toUpperCase()}</span>
        </div>
        <div className="muted">
          {date(p.taken)}
          {p.date_source === "mtime" && " (estimated)"}
        </div>
        <div className="muted clip" title={p.path}>
          {folder(p) || "Top folder"}
        </div>
        {props.originalName && (
          <div className={s.edit}>
            Edited version of <bdi>{props.originalName}</bdi>. Your choice which to keep.
          </div>
        )}
        <div className={s.buttons}>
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
        </div>
      </div>
    </article>
  );
}
