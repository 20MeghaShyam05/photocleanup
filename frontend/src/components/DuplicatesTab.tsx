import { useQueries, useQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useRef, useState } from "react";
import type { Group } from "../api";
import { date, place, plural, size, state } from "../format";
import { groupsQuery, PAGE, useReview } from "../review";
import { Companions, Thumb } from "./PhotoCard";
import s from "./tabs.module.css";

function Row(props: { group: Group; open: boolean; onToggle: () => void }) {
  const { group } = props;
  const review = useReview();
  const kept = group.members.filter((m) => state(m) === "keep");
  const keeper = kept[0] ?? group.members[0]!;
  const copies = group.members.filter((m) => state(m) === "delete");
  const at = { tab: "exact" as const };
  const makeKeeper = (unit: number) =>
    void review.decide(
      group,
      Object.fromEntries(group.members.map((m) => [m.unit_id, m.unit_id === unit ? "keep" : "delete"])),
      true,
      at,
    );
  return (
    <div className={s.dup}>
      <div className={s.dupHead}>
        <div className={s.dupThumb}>
          <Thumb photo={keeper.photo} className={s.cellImage} />
        </div>
        <div className={s.dupText}>
          <div className={s.line}>
            <b className={s.keep}>Keep</b>
            <span className="clip" title={keeper.photo.path}>
              {place(keeper.photo)}
            </span>
          </div>
          <div className="muted">
            {plural(group.members.length - 1, "identical copy", "identical copies")},{" "}
            {size(keeper.photo.size)} each
            {copies.length < group.members.length - 1 && `, ${copies.length} to delete`}
            {group.reviewed && " · Reviewed"}
          </div>
        </div>
        <button onClick={props.onToggle} aria-expanded={props.open}>
          {props.open ? "Hide copies" : "Show copies"}
        </button>
        <button disabled={group.reviewed} onClick={() => void review.accept(group, at)}>
          {group.reviewed ? "Reviewed" : "Mark reviewed"}
        </button>
      </div>
      {props.open && (
        <div className={s.copies}>
          {group.members.map((m) => (
            <div key={m.unit_id} className={s.copy} data-state={state(m)}>
              <label className={s.line}>
                <input
                  type="radio"
                  name={`keeper-${group.id}`}
                  checked={kept.length === 1 && m === keeper}
                  onChange={() => makeKeeper(m.unit_id)}
                />
                <span className="path" title={m.photo.path}>
                  {place(m.photo)}
                </span>
              </label>
              <Companions items={m.companions} />
              <span className="muted">{date(m.photo.taken)}</span>
              <b className={state(m) === "keep" ? s.keep : s.delete}>
                {state(m) === "keep" ? "Keep" : "Delete"}
              </b>
            </div>
          ))}
          <button
            onClick={() =>
              void review.decide(
                group,
                Object.fromEntries(group.members.map((m) => [m.unit_id, "keep"])),
                false,
                at,
              )
            }
          >
            Keep all copies
          </button>
        </div>
      )}
    </div>
  );
}

export function DuplicatesTab({ scan, onAutomatic }: { scan: number; onAutomatic: () => void }) {
  const first = useQuery(groupsQuery(scan, "exact", 0));
  const total = first.data?.total ?? 0;
  const [open, setOpen] = useState<ReadonlySet<number>>(new Set());
  const scroller = useRef<HTMLDivElement>(null);
  const rows = useVirtualizer({
    count: total,
    getScrollElement: () => scroller.current,
    estimateSize: () => 84,
    overscan: 6,
  });
  const visible = rows.getVirtualItems();
  const pages = [...new Set(visible.map((r) => Math.floor(r.index / PAGE)))];
  const loaded = useQueries({ queries: pages.map((p) => groupsQuery(scan, "exact", p)) });
  const groupAt = (i: number): Group | undefined =>
    loaded[pages.indexOf(Math.floor(i / PAGE))]?.data?.groups[i % PAGE];

  if (first.isPending) return <p className={s.empty}>Loading duplicates…</p>;
  if (first.isError) return <p className={s.empty}>The duplicates could not be loaded.</p>;
  if (!total) return <p className={s.empty}>There are no exact duplicates in this folder.</p>;
  return (
    <div className={s.tab}>
      <div className={s.toolbar}>
        <span>
          The files in each group are identical, byte for byte. One copy stays; the others go to
          quarantine with the automatic actions.
        </span>
        <div className={s.spacer} />
        <button onClick={onAutomatic}>Apply automatic actions</button>
      </div>
      <div ref={scroller} className={s.scroll}>
        <div style={{ blockSize: rows.getTotalSize(), position: "relative" }}>
          {visible.map((row) => {
            const group = groupAt(row.index);
            return (
              <div
                key={row.key}
                data-index={row.index}
                ref={rows.measureElement}
                className={s.listRow}
                style={{ transform: `translateY(${row.start}px)` }}
              >
                {group ? (
                  <Row
                    group={group}
                    open={open.has(group.id)}
                    onToggle={() => {
                      const next = new Set(open);
                      if (!next.delete(group.id)) next.add(group.id);
                      setOpen(next);
                    }}
                  />
                ) : (
                  <div className={s.dup} style={{ blockSize: 76 }} />
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
