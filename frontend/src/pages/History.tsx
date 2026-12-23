import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, type Batch, type History as Data } from "../api";
import { BatchProgress } from "../components/ApplyModal";
import { count, date, plural, size } from "../format";
import { Banner, Modal, useToast } from "../ui";
import s from "./pages.module.css";

const TITLES: Record<Batch["kind"], string> = {
  quarantine: "Moved to quarantine",
  restore: "Restored",
  empty_to_trash: "Quarantine emptied",
};
const STATUS: Record<Batch["status"], string> = {
  running: "Running",
  done: "Done",
  partial: "Done, with some files left out",
  failed: "Stopped",
};

type Quarantine = Data["quarantine"][number];

export function History() {
  const client = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState<number | null>(null);
  const [emptying, setEmptying] = useState<Quarantine | null>(null);
  const query = useQuery({
    queryKey: ["batches"],
    queryFn: api.history,
    refetchInterval: (q) =>
      q.state.data?.batches.some((b) => b.status === "running") ? 500 : false,
  });
  const running = query.data?.batches.some((b) => b.status === "running") ?? false;
  const was = useRef(false);
  useEffect(() => {
    // Restored photos come back into the results.
    if (was.current && !running) void client.invalidateQueries();
    was.current = running;
  }, [client, running]);

  const start = {
    onSuccess: () => client.invalidateQueries({ queryKey: ["batches"] }),
    onError: (err: Error) => toast(err.message, "error"),
  };
  const undo = useMutation({ mutationFn: api.undoBatch, ...start });
  const undoOne = useMutation({ mutationFn: api.undoAction, ...start });

  if (!query.data) {
    return <div className={s.page}>{query.isError ? query.error.message : "Loading…"}</div>;
  }
  const { batches, quarantine } = query.data;
  return (
    <div className={s.page}>
      <h1>History</h1>
      {quarantine.some((q) => q.reminder) && (
        <Banner tone="warn">
          Some files have been in quarantine for a long time. Empty it to get the space back, when
          you are sure you do not need them.
        </Banner>
      )}
      {quarantine.length > 0 && (
        <section className={s.stack}>
          <h2>In quarantine</h2>
          <ul className={s.list}>
            {quarantine.map((q) => (
              <li key={q.root_id} className={s.recent}>
                <div className={s.grow}>
                  <div className="path">{q.root}</div>
                  <div className="muted">
                    {plural(q.files, "file")}, {size(q.bytes)}
                  </div>
                </div>
                <button disabled={running} onClick={() => setEmptying(q)}>
                  Empty quarantine
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section className={s.stack}>
        <h2>Batches</h2>
        {batches.length === 0 && (
          <p className="muted">Nothing has been moved yet. Files you apply will be listed here.</p>
        )}
        <ul className={s.list}>
          {batches.map((b) => (
            <li key={b.id} className={s.batch} data-testid="batch">
              <div>
                <strong>
                  {TITLES[b.kind]}: {plural(b.summary.moved ?? 0, "file")}
                  {b.summary.bytes ? `, ${size(b.summary.bytes)}` : ""}
                </strong>
                <div className="muted">
                  {date(b.created_at)} · {STATUS[b.status]}
                  {b.progress?.total && ` (${count(b.progress.done)} of ${count(b.progress.total)})`}
                  {b.summary.failed ? ` · ${count(b.summary.failed)} failed` : ""}
                  {b.summary.skipped ? ` · ${count(b.summary.skipped)} skipped` : ""}
                </div>
                <div className="muted path">{b.summary.root}</div>
              </div>
              <div className={s.row}>
                <button
                  className="quiet"
                  aria-expanded={open === b.id}
                  onClick={() => setOpen(open === b.id ? null : b.id)}
                >
                  {open === b.id ? "Hide files" : "Show files"}
                </button>
                {b.undoable > 0 && (
                  <button
                    disabled={running || undo.isPending}
                    onClick={() => undo.mutate(b.id)}
                  >
                    Undo
                  </button>
                )}
              </div>
              {open === b.id && (
                <Details
                  key={b.status + b.undoable}
                  id={b.id}
                  busy={running || undoOne.isPending}
                  onRestore={(id) => undoOne.mutate(id)}
                />
              )}
            </li>
          ))}
        </ul>
      </section>
      {emptying && <EmptyModal target={emptying} onClose={() => setEmptying(null)} />}
    </div>
  );
}

const SHOWN = 500;

function Details(props: { id: number; busy: boolean; onRestore: (id: number) => void }) {
  const query = useQuery({ queryKey: ["batch", props.id], queryFn: () => api.batch(props.id), staleTime: 0 });
  if (!query.data) return <p className="muted">Loading files…</p>;
  const { actions, summary } = query.data;
  return (
    <div className={s.actions}>
      {summary.stopped && <p className={s.error}>{summary.stopped}</p>}
      {summary.notes?.map((n) => <p key={n}>{n}</p>)}
      {actions.slice(0, SHOWN).map((a) => (
        <div key={a.id} className={s.action}>
          <div>
            <div className="path">{a.src}</div>
            {a.error && <div className={s.error}>{a.error}</div>}
          </div>
          <span className="muted">{size(a.size)}</span>
          {a.undoable && (
            <button disabled={props.busy} onClick={() => props.onRestore(a.id)}>
              Restore
            </button>
          )}
        </div>
      ))}
      {actions.length > SHOWN && (
        <p className="muted">The first {count(SHOWN)} of {count(actions.length)} files are shown.</p>
      )}
    </div>
  );
}

function EmptyModal({ target, onClose }: { target: Quarantine; onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const [batch, setBatch] = useState<number | null>(null);
  const empty = useMutation({
    mutationFn: () => api.empty(target.root_id),
    onSuccess: (r) => setBatch(r.batch_id),
    onError: (err) => toast(err.message, "error"),
  });
  return (
    <Modal title="Empty quarantine" onClose={onClose}>
      {batch === null ? (
        <div className={s.stack}>
          <p>
            {plural(target.files, "file")}, {size(target.bytes)}, will move to the system trash.
          </p>
          <p>Undo in PhotoClean will no longer be possible for these files.</p>
          <div className={s.row} style={{ justifyContent: "end" }}>
            <button data-autofocus onClick={onClose}>
              Cancel
            </button>
            <button className="primary" disabled={empty.isPending} onClick={() => empty.mutate()}>
              Move {plural(target.files, "file")} to the trash
            </button>
          </div>
        </div>
      ) : (
        <div className={s.stack}>
          <BatchProgress id={batch} onFinished={() => void client.invalidateQueries({ queryKey: ["batches"] })} />
          <div className={s.row} style={{ justifyContent: "end" }}>
            <button onClick={onClose}>Close</button>
          </div>
        </div>
      )}
    </Modal>
  );
}
