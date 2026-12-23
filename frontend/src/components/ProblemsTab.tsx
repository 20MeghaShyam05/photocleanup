import { useQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useRef, useState } from "react";
import { api, type ProblemFile } from "../api";
import { plural, PROBLEM_LABELS } from "../format";
import { useReview } from "../review";
import { useToast } from "../ui";
import s from "./tabs.module.css";

type Row =
  | { kind: "file"; file: ProblemFile }
  | { kind: "skip"; id: number; path: string; reason: string; detail: string | null };

export const problemsQuery = (scan: number) => ({
  queryKey: ["problems", scan],
  queryFn: () => api.problems(scan),
});

export function ProblemsTab({ scan }: { scan: number }) {
  const query = useQuery(problemsQuery(scan));
  const review = useReview();
  const toast = useToast();
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());
  const scroller = useRef<HTMLDivElement>(null);
  const rows: Row[] = [
    ...(query.data?.files ?? []).map((file) => ({ kind: "file" as const, file })),
    ...(query.data?.skipped ?? []).map((x) => ({ kind: "skip" as const, ...x })),
  ];
  const list = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scroller.current,
    estimateSize: () => 64,
    overscan: 8,
  });
  if (query.isPending) return <p className={s.empty}>Loading problems…</p>;
  if (query.isError) return <p className={s.empty}>The problems could not be loaded.</p>;
  if (!rows.length) return <p className={s.empty}>Every photo could be read. No problems here.</p>;

  const allowed = query.data.files.filter((f) => f.can_quarantine);
  const chosen = allowed.filter((f) => selected.has(f.unit_id));
  const decide = (files: ProblemFile[], decision: "delete" | null) =>
    void review.decideItems(Object.fromEntries(files.map((f) => [f.unit_id, decision])), {
      tab: "problems",
    });
  const reveal = (row: Row) =>
    (row.kind === "file"
      ? api.reveal(row.file.photo_id)
      : api.revealSkipped(scan, row.id)
    ).catch((err: Error) => toast(err.message, "error"));

  return (
    <div className={s.tab}>
      <div className={s.toolbar}>
        <span>
          These files were left out of the results. Damaged and empty files can be marked for
          deletion.
        </span>
        <div className={s.spacer} />
        {allowed.length > 0 && (
          <label className={s.line}>
            <input
              type="checkbox"
              checked={chosen.length === allowed.length}
              onChange={(e) =>
                setSelected(new Set(e.target.checked ? allowed.map((f) => f.unit_id) : []))
              }
            />
            Select all damaged and empty
          </label>
        )}
        <button
          className={s.danger}
          disabled={!chosen.length}
          onClick={() => {
            decide(chosen, "delete");
            setSelected(new Set());
          }}
        >
          Delete {chosen.length ? plural(chosen.length, "file") : "selected"}
        </button>
      </div>
      <div ref={scroller} className={s.scroll}>
        <div style={{ blockSize: list.getTotalSize(), position: "relative" }}>
          {list.getVirtualItems().map((v) => {
            const row = rows[v.index]!;
            const item = row.kind === "file" ? row.file : row;
            return (
              <div
                key={v.key}
                data-index={v.index}
                ref={list.measureElement}
                className={s.listRow}
                style={{ transform: `translateY(${v.start}px)` }}
              >
                <div className={s.problem}>
                  <span className={s.check}>
                    {row.kind === "file" && row.file.can_quarantine && row.file.decision === null && (
                      <input
                        type="checkbox"
                        aria-label={`Select ${row.file.path}`}
                        checked={selected.has(row.file.unit_id)}
                        onChange={() => {
                          const next = new Set(selected);
                          if (!next.delete(row.file.unit_id)) next.add(row.file.unit_id);
                          setSelected(next);
                        }}
                      />
                    )}
                  </span>
                  <strong>{PROBLEM_LABELS[item.reason] ?? item.reason}</strong>
                  <div className={s.dupText}>
                    <div className="path">{item.path}</div>
                    {item.detail && <div className="muted">{item.detail}</div>}
                  </div>
                  {row.kind === "file" && row.file.decision === "delete" && (
                    <>
                      <b className={s.delete}>Delete</b>
                      <button onClick={() => decide([row.file], null)}>Leave it</button>
                    </>
                  )}
                  <button onClick={() => void reveal(row)}>Show in folder</button>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
