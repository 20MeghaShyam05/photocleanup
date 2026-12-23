import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, type Scope } from "../api";
import { count, plural, size } from "../format";
import { go } from "../router";
import { Banner, Bar, Modal, useToast } from "../ui";
import s from "./ApplyModal.module.css";

const CATEGORY: Record<string, string> = {
  exact: "Exact duplicates",
  near: "Near-duplicates",
  similar: "Similar photos",
  hard: "Blurry",
  borderline: "Possibly blurry",
  blank: "Blank",
  problem: "Damaged or empty files",
};

export function ApplyModal(props: { scan: number; scope: Scope; onClose: () => void }) {
  const { scan, scope, onClose } = props;
  const client = useQueryClient();
  const toast = useToast();
  const [confirmed, setConfirmed] = useState(false);
  const [sending, setSending] = useState(false);
  const [batch, setBatch] = useState<number | null>(null);
  const preview = useQuery({
    queryKey: ["apply-preview", scan, scope],
    queryFn: () => api.preview(scan, scope),
    enabled: batch === null,
    staleTime: 0,
    gcTime: 0,
  });

  const start = async () => {
    setSending(true);
    try {
      setBatch((await api.apply(scan, scope, confirmed)).batch_id);
    } catch (err) {
      toast((err as Error).message, "error");
      if (err instanceof ApiError && err.status === 409) void preview.refetch();
    } finally {
      setSending(false);
    }
  };

  if (batch !== null) {
    return (
      <Modal title="Moving to quarantine" onClose={onClose}>
        <BatchProgress
          id={batch}
          onFinished={() => void client.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "batch" })}
        />
        <div className={s.buttons}>
          <button onClick={() => go("/history")}>Open History</button>
          <button className="primary" data-autofocus onClick={onClose}>
            Close
          </button>
        </div>
      </Modal>
    );
  }
  const p = preview.data;
  const risky = p?.all_delete_groups ?? [];
  const ready = !!p && p.files > 0 && !p.blocked && !sending && (risky.length === 0 || confirmed);
  return (
    <Modal
      title={scope === "automatic" ? "Apply automatic actions" : "Apply your decisions"}
      onClose={onClose}
      wide
    >
      {preview.isPending && <p className="muted">Counting files…</p>}
      {preview.isError && <p>{preview.error.message}</p>}
      {p && (
        <div className={s.body}>
          {scope === "automatic" && (
            <p>Only extra copies of identical files and clearly blurry photos are moved.</p>
          )}
          {scope === "decisions" && (
            <p>
              Every photo marked for deletion (✕) is moved, in all tabs together. Photos that are
              only selected, or not marked at all, stay where they are.
            </p>
          )}
          {p.files === 0 ? (
            <p>There is nothing to move.</p>
          ) : (
            <>
              <table className={s.table}>
                <thead>
                  <tr>
                    <th scope="col">Category</th>
                    <th scope="col">Photos</th>
                    <th scope="col">Files</th>
                    <th scope="col">Size</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(p.categories).map(([key, c]) => (
                    <tr key={key}>
                      <th scope="row">{CATEGORY[key] ?? key}</th>
                      <td>{count(c.photos)}</td>
                      <td>{count(c.files)}</td>
                      <td>{size(c.bytes)}</td>
                    </tr>
                  ))}
                  <tr className={s.total}>
                    <th scope="row">Total</th>
                    <td>{count(p.photos)}</td>
                    <td>{count(p.files)}</td>
                    <td>{size(p.bytes)}</td>
                  </tr>
                </tbody>
              </table>
              {p.files > p.photos && (
                <p className="muted">Files include the RAW, Live Photo and sidecar files that belong to the photos.</p>
              )}
              <div>
                <div className="muted">Files go to</div>
                <div className="path">{p.destination}</div>
              </div>
              <p>Nothing is permanently deleted. You can undo from History.</p>
            </>
          )}
          {risky.length > 0 && (
            <Banner tone="warn">
              <p>
                <strong>
                  {risky.length === 1
                    ? "In 1 group every photo would go"
                    : `In ${count(risky.length)} groups every photo would go`}
                </strong>
              </p>
              <ul className={s.risky}>
                {risky.map((g) => (
                  <li key={g.id}>
                    {CATEGORY[g.kind]}
                    {g.paths.map((path) => (
                      <div key={path} className="path muted">
                        {path}
                      </div>
                    ))}
                  </li>
                ))}
              </ul>
              <label className={s.confirm}>
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(e) => setConfirmed(e.target.checked)}
                />
                Yes, keep no photo from {risky.length === 1 ? "this group" : "these groups"}
              </label>
            </Banner>
          )}
          {p.blocked && <Banner tone="warn">{p.blocked}</Banner>}
        </div>
      )}
      <div className={s.buttons}>
        <button onClick={onClose}>Cancel</button>
        <MoveButton ready={ready} onClick={() => void start()}>
          {p && p.files > 0 ? `Move ${plural(p.files, "file")} to quarantine` : "Move to quarantine"}
        </MoveButton>
      </div>
    </Modal>
  );
}

/** Takes the focus when it becomes usable, unless the user has moved it on in the meantime. */
function MoveButton(props: { ready: boolean; onClick: () => void; children: React.ReactNode }) {
  const button = useRef<HTMLButtonElement>(null);
  const was = useRef(false);
  useEffect(() => {
    const el = button.current;
    const dialog = el?.closest('[role="dialog"]');
    const active = document.activeElement;
    const untouched = active === dialog || active?.textContent === "Cancel";
    if (props.ready && !was.current && el && untouched) el.focus();
    was.current = props.ready;
  }, [props.ready]);
  return (
    <button ref={button} className="primary" disabled={!props.ready} onClick={props.onClick}>
      {props.children}
    </button>
  );
}

/** Follows a running batch until it ends, then shows what happened. */
export function BatchProgress({ id, onFinished }: { id: number; onFinished: () => void }) {
  const query = useQuery({
    queryKey: ["batch", id],
    queryFn: () => api.batch(id),
    refetchInterval: (q) => (q.state.data?.status === "running" || !q.state.data ? 400 : false),
  });
  const b = query.data;
  const finished = b !== undefined && b.status !== "running";
  useEffect(() => {
    if (finished) onFinished();
    // Only when it ends; a new callback on each render must not repeat it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [finished]);
  if (!b || !finished) {
    const p = b?.progress;
    return (
      <div className={s.body}>
        <Bar value={p?.total ? p.done / p.total : null} label="Progress" />
        <p>{p?.total ? `${count(p.done)} of ${count(p.total)}` : "Starting…"}</p>
      </div>
    );
  }
  const problems = b.actions.filter((a) => a.state === "failed" || a.state === "skipped");
  return (
    <div className={s.body}>
      <p>
        <strong>{plural(b.summary.moved ?? 0, "file")} moved</strong>
        {b.summary.bytes ? ` · ${size(b.summary.bytes)}` : ""}
      </p>
      {b.summary.stopped && <Banner tone="warn">{b.summary.stopped}</Banner>}
      {problems.length > 0 && (
        <Banner tone="warn">
          <p>{plural(problems.length, "file")} stayed where they were:</p>
          <ul className={s.risky}>
            {problems.slice(0, 50).map((a) => (
              <li key={a.id}>
                <div className="path">{a.src}</div>
                <div className="muted">{a.error}</div>
              </li>
            ))}
          </ul>
        </Banner>
      )}
    </div>
  );
}
