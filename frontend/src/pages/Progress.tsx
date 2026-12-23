import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { api, type ScanState } from "../api";
import { count, duration } from "../format";
import { go } from "../router";
import { Banner, Bar, useToast } from "../ui";
import s from "./pages.module.css";

const ENDED = new Set(["done", "cancelled", "failed"]);

export function Progress({ scan }: { scan: number }) {
  const client = useQueryClient();
  const toast = useToast();
  const query = useQuery({ queryKey: ["scan", scan], queryFn: () => api.scan(scan) });
  const state = query.data;
  const ended = state !== undefined && ENDED.has(state.status);

  useEffect(() => {
    if (ended || typeof EventSource === "undefined") return;
    const events = new EventSource(`/api/scans/${scan}/events`);
    events.addEventListener("progress", (e) =>
      client.setQueryData(["scan", scan], JSON.parse((e as MessageEvent<string>).data)),
    );
    return () => events.close();
  }, [client, scan, ended]);

  useEffect(() => {
    if (state?.status !== "done") return;
    void client.invalidateQueries({ queryKey: ["roots"] });
    go(`/scan/${scan}`, true);
  }, [client, scan, state?.status]);

  const control = useMutation({
    mutationFn: (action: "pause" | "resume" | "cancel") => api.control(scan, action),
    onSuccess: (next: ScanState) => client.setQueryData(["scan", scan], next),
    onError: (err) => toast(err.message, "error"),
  });

  if (!state) {
    return <div className={s.page}>{query.isError ? query.error.message : "Loading…"}</div>;
  }
  const at = state.stages.findIndex((x) => x.id === state.stage);
  const paused = state.status === "paused";
  return (
    <div className={s.page}>
      <div className={s.head}>
        <div>
          <h1>
            {state.status === "cancelled"
              ? "Scan cancelled"
              : state.status === "failed"
                ? "Scan stopped"
                : paused
                  ? "Scan paused"
                  : "Scanning"}
          </h1>
          <p className="muted path">{state.root}</p>
        </div>
        {!ended && (
          <div className={s.row} style={{ flex: "none", minInlineSize: 0 }}>
            <button onClick={() => control.mutate(paused ? "resume" : "pause")}>
              {paused ? "Resume" : "Pause"}
            </button>
            <button onClick={() => control.mutate("cancel")}>Cancel</button>
          </div>
        )}
      </div>
      {state.message && <Banner tone="warn">{state.message}</Banner>}
      {state.banners.map((b) => (
        <Banner key={b}>{b}</Banner>
      ))}
      {state.status === "cancelled" && (
        <div className={s.row}>
          <p className={s.grow}>
            Finished work is saved. The next scan of this folder continues from there.
          </p>
          <button onClick={() => go("/")}>Back to folders</button>
        </div>
      )}
      <div className={s.columns}>
        <ol className={s.stages}>
          {state.stages.map((x, i) => (
            <li key={x.id} data-state={i < at ? "done" : i === at ? "now" : "next"}>
              {x.label}
            </li>
          ))}
        </ol>
        <div className={s.stack} style={{ alignContent: "start", gap: 24 }}>
          {!ended && (
            <div className={s.stack}>
              <Bar
                value={state.total ? Math.min(1, state.done / state.total) : null}
                label="Current step"
              />
              <p>
                {count(state.done)}
                {state.total !== null && ` of ${count(state.total)}`}
                {state.rate > 0 && ` · ${state.rate.toFixed(state.rate < 10 ? 1 : 0)} per second`}
                {state.eta_seconds !== null && ` · about ${duration(state.eta_seconds)} left`}
              </p>
            </div>
          )}
          <dl className={s.counters}>
            {(["photos", "duplicates", "blurry", "problems"] as const).map((key) => (
              <div key={key}>
                <dt>{key[0]!.toUpperCase() + key.slice(1)}</dt>
                <dd>{count(state.counters[key] ?? 0)}</dd>
              </div>
            ))}
          </dl>
        </div>
      </div>
    </div>
  );
}
