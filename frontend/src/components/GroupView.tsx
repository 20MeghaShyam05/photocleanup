import { useEffect, useRef, useState } from "react";
import type { Decision, Group } from "../api";
import { plural } from "../format";
import { useShortcuts } from "../ui";
import { Compare } from "./Compare";
import s from "./GroupView.module.css";
import { Lightbox } from "./Lightbox";
import { PhotoCard } from "./PhotoCard";

const VISIBLE = 4;

/** One near-duplicate or similar group, photos side by side. */
export function GroupView(props: {
  group: Group;
  index: number;
  total: number;
  onDecide: (decisions: Record<string, Decision>, propagate: boolean) => void;
  onAccept: () => void;
  onMove: (step: 1 | -1) => void;
  onKeepBestAll: () => void;
}) {
  const { group, index, total } = props;
  const [focus, setFocus] = useState(0);
  const [open, setOpen] = useState<"compare" | "lightbox" | null>(null);
  const strip = useRef<HTMLDivElement>(null);
  const members = group.members;
  const at = Math.min(focus, members.length - 1);
  const current = members[at];
  const bestAt = Math.max(0, members.findIndex((m) => m.unit_id === group.keeper));

  useEffect(() => {
    strip.current?.children[at]?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [at]);

  const decide = (i: number, decision: "keep" | "delete") => {
    const member = members[i];
    if (member) props.onDecide({ [member.unit_id]: decision }, true);
  };
  const keepBest = () =>
    props.onDecide(
      Object.fromEntries(members.map((m, i) => [m.unit_id, i === bestAt ? "keep" : "delete"])),
      false,
    );
  const keepAll = () =>
    props.onDecide(Object.fromEntries(members.map((m) => [m.unit_id, "keep"])), false);

  useShortcuts({
    ArrowLeft: () => setFocus(Math.max(0, at - 1)),
    ArrowRight: () => setFocus(Math.min(members.length - 1, at + 1)),
    ArrowUp: () => props.onMove(-1),
    ArrowDown: () => props.onMove(1),
    k: () => decide(at, "keep"),
    d: () => decide(at, "delete"),
    b: keepBest,
    a: keepAll,
    c: () => setOpen("compare"),
    " ": () => setOpen("lightbox"),
    Enter: props.onAccept,
  });
  if (!current) return null;

  return (
    <section className={s.view} aria-label={`Group ${index + 1} of ${total}`}>
      <div className={s.toolbar}>
        <h2>
          Group {index + 1} <span className="muted">of {total}</span>
        </h2>
        <span className="muted">
          {plural(members.length, "photo")}
          {group.reviewed && " · Reviewed"}
        </span>
        <div className={s.spacer} />
        <button onClick={keepBest} title="B">
          Keep best only
        </button>
        <button onClick={props.onKeepBestAll} title="Keep best only, in every group of this tab">
          Keep best in all groups…
        </button>
        <button onClick={keepAll} title="A">
          Keep all
        </button>
        <button onClick={() => setOpen("compare")} title="C">
          Compare
        </button>
        <button onClick={() => props.onMove(1)} title="↓">
          Skip group
        </button>
        <button className="primary" onClick={props.onAccept} title="Enter">
          Mark reviewed and next
        </button>
      </div>
      <div
        ref={strip}
        className={s.strip}
        style={{ "--shown": Math.min(members.length, VISIBLE) } as React.CSSProperties}
      >
        {members.map((m, i) => (
          <PhotoCard
            key={m.unit_id}
            member={m}
            best={i === bestAt}
            originalName={
              members.find((o) => o.unit_id === m.edit_of)?.photo.name ?? null
            }
            focused={i === at}
            onFocus={() => setFocus(i)}
            onDecide={(d) => {
              setFocus(i);
              decide(i, d);
            }}
            onOpen={() => {
              setFocus(i);
              setOpen("lightbox");
            }}
          />
        ))}
      </div>
      {open === "compare" && members.length > 1 && (
        <Compare
          members={members}
          start={at}
          best={bestAt}
          onDecide={decide}
          onClose={() => setOpen(null)}
        />
      )}
      {open === "lightbox" && (
        <Lightbox
          items={members}
          index={at}
          onIndex={setFocus}
          onDecide={decide}
          onClose={() => setOpen(null)}
        />
      )}
    </section>
  );
}
