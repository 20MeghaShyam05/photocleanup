import { useQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { api, type StandaloneItem } from "../api";
import { blurReason, count, plural, state } from "../format";
import { useReview } from "../review";
import { useShortcuts } from "../ui";
import { Lightbox } from "./Lightbox";
import { Companions, Sharpness, Thumb } from "./PhotoCard";
import s from "./tabs.module.css";

const BATCH = 5000;
const CELL = 210;
const ROW = 226;

async function loadAll(scan: number) {
  const items: StandaloneItem[] = [];
  for (;;) {
    const part = await api.standalone(scan, items.length, BATCH);
    items.push(...part.items);
    if (!part.items.length || items.length >= part.total) return items;
  }
}

export const standaloneQuery = (scan: number) => ({
  queryKey: ["standalone", scan],
  queryFn: () => loadAll(scan),
});

export function BlurryTab({ scan }: { scan: number }) {
  const query = useQuery(standaloneQuery(scan));
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const review = useReview();
  const items = useMemo(() => query.data ?? [], [query.data]);
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());
  const [threshold, setThreshold] = useState(0);
  const [focus, setFocus] = useState(0);
  const anchor = useRef(0);
  const [open, setOpen] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const [columns, setColumns] = useState(5);

  useEffect(() => {
    const el = scroller.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(() =>
      setColumns(Math.max(1, Math.floor((el.clientWidth - 28) / CELL))),
    );
    watch.observe(el);
    return () => watch.disconnect();
  }, [items.length]);

  const rows = useVirtualizer({
    count: Math.ceil(items.length / columns),
    getScrollElement: () => scroller.current,
    estimateSize: () => ROW,
    overscan: 3,
  });

  const top = Number(settings.data?.settings.blur_soft ?? 90);
  /** Arrows move without changing the selection; with Shift they add the photos passed. */
  const moveTo = (i: number, extend: boolean) => {
    const next = Math.min(items.length - 1, Math.max(0, i));
    setFocus(next);
    rows.scrollToIndex(Math.floor(next / columns));
    if (extend) addRange(next);
    else anchor.current = next;
  };
  const addRange = (to: number) => {
    const [lo, hi] = [Math.min(anchor.current, to), Math.max(anchor.current, to)];
    setSelected((now) => new Set([...now, ...items.slice(lo, hi + 1).map((x) => x.unit_id)]));
  };
  /** A click selects a photo, and a second click deselects it. Shift-click adds a range. */
  const toggle = (i: number) => {
    const id = items[i]!.unit_id;
    anchor.current = i;
    setSelected((now) => {
      const next = new Set(now);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  };
  const click = (e: MouseEvent, i: number) => {
    setFocus(i);
    if (e.shiftKey) addRange(i);
    else toggle(i);
  };
  const slide = (value: number) => {
    setThreshold(value);
    setSelected(
      new Set(items.filter((x) => (x.photo.sharpness ?? Infinity) < value).map((x) => x.unit_id)),
    );
  };
  const decide = (ids: Iterable<number>, decision: "keep" | "delete") => {
    const all = Object.fromEntries([...ids].map((id) => [id, decision]));
    if (!Object.keys(all).length) return;
    void review.decideItems(all, { tab: "blurry" });
    setSelected(new Set()); // what remains on screen is what Apply will do: the ✓ and ✕ marks
  };

  useShortcuts({
    ArrowLeft: (e) => moveTo(focus - 1, e.shiftKey),
    ArrowRight: (e) => moveTo(focus + 1, e.shiftKey),
    ArrowUp: (e) => moveTo(focus - columns, e.shiftKey),
    ArrowDown: (e) => moveTo(focus + columns, e.shiftKey),
    k: () => decide(selected, "keep"),
    d: () => decide(selected, "delete"),
    Enter: () => toggle(focus),
    " ": () => setOpen(true),
    "Mod+a": () => setSelected(new Set(items.map((x) => x.unit_id))),
    Escape: () => setSelected(new Set()),
  }, items.length > 0);

  if (query.isPending) return <p className={s.empty}>Loading photos…</p>;
  if (query.isError) return <p className={s.empty}>The photos could not be loaded.</p>;
  if (!items.length) return <p className={s.empty}>There are no blurry or blank photos here.</p>;

  const chosen = items.filter((x) => selected.has(x.unit_id)).length;
  return (
    <div className={s.tab}>
      <div className={s.toolbar}>
        <label className={s.slider}>
          Select sharpness below <output>{threshold}</output>
          <input
            type="range"
            min={0}
            max={Math.ceil(top) + 1}
            value={threshold}
            onChange={(e) => slide(Number(e.target.value))}
          />
        </label>
        <span className="muted">
          {chosen
            ? `${count(chosen)} selected, not marked yet`
            : "Click photos to select them, then press Delete or Keep"}
        </span>
        {chosen > 0 && (
          <button className="quiet" onClick={() => setSelected(new Set())} title="Esc">
            Clear selection
          </button>
        )}
        <div className={s.spacer} />
        <button disabled={!chosen} onClick={() => decide(selected, "keep")} title="K">
          Keep {chosen ? plural(chosen, "photo") : "selected"}
        </button>
        <button
          className={s.danger}
          disabled={!chosen}
          onClick={() => decide(selected, "delete")}
          title="D"
        >
          Delete {chosen ? plural(chosen, "photo") : "selected"}
        </button>
      </div>
      <div ref={scroller} className={s.scroll}>
        <div style={{ blockSize: rows.getTotalSize(), position: "relative" }}>
          {rows.getVirtualItems().map((row) => (
            <div
              key={row.key}
              className={s.gridRow}
              style={{
                transform: `translateY(${row.start}px)`,
                gridTemplateColumns: `repeat(${columns}, 1fr)`,
                blockSize: ROW,
              }}
            >
              {items
                .slice(row.index * columns, (row.index + 1) * columns)
                .map((item, offset) => {
                  const i = row.index * columns + offset;
                  const now = state(item as never);
                  return (
                    <div
                      key={item.unit_id}
                      className={s.cell}
                      data-state={now}
                      data-decided={item.decision !== null}
                      data-selected={selected.has(item.unit_id)}
                      data-focused={i === focus}
                      role="option"
                      aria-selected={selected.has(item.unit_id)}
                      aria-label={`${item.photo.name}, ${now === "none" ? "undecided" : now}`}
                      title={`${item.photo.path}\n${blurReason(item.photo)}`}
                      onClick={(e) => click(e, i)}
                      onDoubleClick={() => setOpen(true)}
                    >
                      <div className={s.cellFrame}>
                        <Thumb photo={item.photo} className={s.cellImage} />
                        {selected.has(item.unit_id) && (
                          <span className={s.cellCheck} aria-hidden>
                            ✓
                          </span>
                        )}
                        {now !== "none" && (
                          <span className={s.cellMark} aria-hidden>
                            {now === "keep" ? "✓" : "✕"}
                          </span>
                        )}
                      </div>
                      <div className={s.cellInfo}>
                        <Sharpness photo={item.photo} />
                        <Companions items={item.companions} />
                        <span className="clip muted">{item.photo.name}</span>
                      </div>
                    </div>
                  );
                })}
            </div>
          ))}
        </div>
      </div>
      {open && (
        <Lightbox
          items={items}
          index={focus}
          onIndex={setFocus}
          onDecide={(i, d) => decide([items[i]!.unit_id], d)}
          onClose={() => setOpen(false)}
        />
      )}
    </div>
  );
}
