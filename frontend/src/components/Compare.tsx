import { useLayoutEffect, useRef, useState, type PointerEvent, type RefObject } from "react";
import { fullUrl, type Member } from "../api";
import { Sharpness } from "./PhotoCard";
import s from "./Viewer.module.css";
import { Choice, useViewerKeys } from "./viewer";

const MAX_PIXEL_ZOOM = 2; // 200% of the photo's own pixels

/** Zoom 1 fits the photo in its pane; x and y are the photo point in the middle, from 0 to 1. */
interface View {
  zoom: number;
  x: number;
  y: number;
}
const FIT: View = { zoom: 1, x: 0.5, y: 0.5 };

interface Box {
  w: number;
  h: number;
}

const dims = (m: Member): Box => ({ w: m.photo.width || 1, h: m.photo.height || 1 });
const fitScale = (pane: Box, photo: Box) => Math.min(pane.w / photo.w, pane.h / photo.h) || 1;
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

function usePane(): [RefObject<HTMLDivElement>, Box] {
  const ref = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState<Box>({ w: 1, h: 1 });
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }));
    watch.observe(el);
    return () => watch.disconnect();
  }, []);
  return [ref, box];
}

export function Compare(props: {
  members: Member[];
  start: number;
  best: number;
  onDecide: (i: number, d: "keep" | "delete") => void;
  onClose: () => void;
}) {
  const { members, best } = props;
  // The best photo on one side; on the other the focused one, or the next if that is the best.
  const [left, setLeft] = useState(
    props.start !== best ? props.start : best === 0 ? 1 : best - 1,
  );
  const [view, setView] = useState<View>(FIT);
  const [pane, box] = usePane();
  const drag = useRef<{ x: number; y: number } | null>(null);
  const a = members[left];
  const b = members[best];

  const maxZoom = Math.max(
    1,
    ...[a, b].map((m) => (m ? MAX_PIXEL_ZOOM / fitScale(box, dims(m)) : 1)),
  );
  const move = (next: View): View => {
    const zoom = clamp(next.zoom, 1, maxZoom);
    const edge = 0.5 / zoom;
    return { zoom, x: clamp(next.x, edge, 1 - edge), y: clamp(next.y, edge, 1 - edge) };
  };
  const zoomTo = (zoom: number) => setView((v) => move({ ...v, zoom }));
  const pixelZoom = (pixels: number) => pixels / fitScale(box, dims(b ?? members[0]!));

  const cycle = (by: number) => {
    let next = left;
    do next = (next + by + members.length) % members.length;
    while (next === best);
    setLeft(next);
  };
  useViewerKeys({
    Escape: props.onClose,
    c: props.onClose,
    ArrowLeft: () => cycle(-1),
    ArrowRight: () => cycle(1),
    k: () => props.onDecide(left, "keep"),
    d: () => props.onDecide(left, "delete"),
    "+": () => zoomTo(view.zoom * 1.4),
    "=": () => zoomTo(view.zoom * 1.4),
    "-": () => zoomTo(view.zoom / 1.4),
    "0": () => setView(FIT),
  });

  const onPointerMove = (e: PointerEvent, member: Member) => {
    if (!drag.current) return;
    const scale = fitScale(box, dims(member)) * view.zoom;
    const dx = (e.clientX - drag.current.x) / (dims(member).w * scale);
    const dy = (e.clientY - drag.current.y) / (dims(member).h * scale);
    drag.current = { x: e.clientX, y: e.clientY };
    setView((v) => move({ ...v, x: v.x - dx, y: v.y - dy }));
  };

  if (!a || !b) return null;
  const renderPane = (member: Member, index: number, ref?: RefObject<HTMLDivElement>) => {
    const photo = dims(member);
    const scale = fitScale(box, photo) * view.zoom;
    return (
      <div className={s.side} key={index === best ? "best" : "other"}>
        <div className={s.top}>
          {index === best && <span className={s.best}>Best</span>}
          <strong className="clip">{member.photo.name}</strong>
          <Sharpness photo={member.photo} />
          <span>{Math.round(scale * 100)}%</span>
          <Choice item={member} onDecide={(d) => props.onDecide(index, d)} />
        </div>
        <div
          ref={ref}
          className={s.pane}
          data-testid="compare-pane"
          onWheel={(e) => zoomTo(view.zoom * Math.exp(-e.deltaY / 400))}
          onPointerDown={(e) => {
            e.currentTarget.setPointerCapture?.(e.pointerId);
            drag.current = { x: e.clientX, y: e.clientY };
          }}
          onPointerMove={(e) => onPointerMove(e, member)}
          onPointerUp={() => (drag.current = null)}
          onPointerCancel={() => (drag.current = null)}
        >
          <img
            src={fullUrl(member.photo)}
            alt={member.photo.name}
            draggable={false}
            style={{
              width: photo.w * scale,
              height: photo.h * scale,
              transform: `translate(${box.w / 2 - view.x * photo.w * scale}px, ${
                box.h / 2 - view.y * photo.h * scale
              }px)`,
            }}
          />
        </div>
      </div>
    );
  };

  return (
    <div className={s.viewer} role="dialog" aria-modal="true" aria-label="Compare two photos">
      <div className={s.top}>
        <strong>Compare</strong>
        <button onClick={() => setView(FIT)}>Fit</button>
        <button onClick={() => zoomTo(pixelZoom(1))}>100%</button>
        <button onClick={() => zoomTo(pixelZoom(2))}>200%</button>
        <span className={s.hint}>Scroll to zoom, drag to move. Both photos follow.</span>
        {members.length > 2 && (
          <>
            <button onClick={() => cycle(-1)}>Previous photo</button>
            <button onClick={() => cycle(1)}>Next photo</button>
          </>
        )}
        <button onClick={props.onClose}>Close</button>
      </div>
      <div className={s.pair}>
        {renderPane(a, left, pane)}
        {renderPane(b, best)}
      </div>
    </div>
  );
}
