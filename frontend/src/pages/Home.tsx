import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Detector } from "../api";
import { FolderBrowser } from "../components/FolderBrowser";
import { date, plural } from "../format";
import { go } from "../router";
import { useToast } from "../ui";
import s from "./pages.module.css";

const DETECTORS: [Detector, string][] = [
  ["exact", "Exact duplicates"],
  ["near", "Near-duplicates"],
  ["similar", "Similar photos"],
  ["blur", "Blurry photos"],
];

const BUSY = new Set(["running", "paused"]);

export function Home() {
  const toast = useToast();
  const roots = useQuery({ queryKey: ["roots"], queryFn: api.roots });
  const [path, setPath] = useState("");
  const [browsing, setBrowsing] = useState(false);
  const [subfolders, setSubfolders] = useState(true);
  const [detectors, setDetectors] = useState<ReadonlySet<Detector>>(
    new Set(DETECTORS.map(([d]) => d)),
  );
  const scan = useMutation({
    mutationFn: (root: string) => api.startScan(root, subfolders, [...detectors]),
    onSuccess: ({ scan_id }) => go(`/scan/${scan_id}/progress`),
    onError: (err) => toast(err.message, "error"),
  });
  const toggle = (d: Detector) => {
    const next = new Set(detectors);
    if (!next.delete(d)) next.add(d);
    setDetectors(next);
  };
  return (
    <div className={s.page}>
      <div>
        <h1>Find the photos you can let go</h1>
        <p className="muted">
          Choose a folder to find duplicates, near-identical shots and blurry photos. Scanning never
          changes your files, and nothing leaves this computer.
        </p>
      </div>
      <form
        className={s.stack}
        onSubmit={(e) => {
          e.preventDefault();
          if (path.trim()) scan.mutate(path.trim());
        }}
      >
        <div className={s.row}>
          <button type="button" onClick={() => setBrowsing(true)}>
            Choose folder
          </button>
          <input
            type="text"
            className={s.grow}
            dir="auto"
            aria-label="Folder path"
            placeholder="or paste a folder path"
            value={path}
            onChange={(e) => setPath(e.target.value)}
          />
          <button
            type="submit"
            className="primary"
            disabled={!path.trim() || !detectors.size || scan.isPending}
          >
            Scan folder
          </button>
        </div>
        <fieldset className={s.options}>
          <legend className="muted">What to look for</legend>
          {DETECTORS.map(([id, label]) => (
            <label key={id}>
              <input type="checkbox" checked={detectors.has(id)} onChange={() => toggle(id)} />
              {label}
            </label>
          ))}
        </fieldset>
        <fieldset className={s.options}>
          <legend className="muted">Options</legend>
          <label>
            <input
              type="checkbox"
              checked={subfolders}
              onChange={(e) => setSubfolders(e.target.checked)}
            />
            Include subfolders
          </label>
          <label>
            <input
              type="checkbox"
              checked={!detectors.has("similar")}
              onChange={() => toggle("similar")}
            />
            Quick mode: skip similar photos, which take the longest
          </label>
        </fieldset>
      </form>

      {roots.data && roots.data.length > 0 && (
        <section className={s.stack}>
          <h2>Recent folders</h2>
          <ul className={s.list}>
            {roots.data.map((r) => (
              <li key={r.id} className={s.recent}>
                <div className={s.grow}>
                  <div className="path">{r.path}</div>
                  <div className="muted">
                    {!r.reachable && "Folder not reachable. "}
                    {r.last_scan
                      ? `Scanned ${date(r.last_scan.finished_at ?? r.last_scan.started_at)}, ${
                          r.last_scan.status === "done"
                            ? `${plural(r.unreviewed_groups, "group")} to review`
                            : r.last_scan.status
                        }`
                      : "Not scanned yet"}
                  </div>
                </div>
                {r.last_scan && BUSY.has(r.last_scan.status) ? (
                  <button onClick={() => go(`/scan/${r.last_scan!.id}/progress`)}>
                    Show progress
                  </button>
                ) : (
                  <>
                    <button
                      disabled={!r.reachable || !detectors.size || scan.isPending}
                      onClick={() => scan.mutate(r.path)}
                    >
                      Scan again
                    </button>
                    {r.last_scan?.status === "done" && (
                      <button onClick={() => go(`/scan/${r.last_scan!.id}`)}>Open results</button>
                    )}
                  </>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      {browsing && (
        <FolderBrowser
          start={path.trim()}
          onClose={() => setBrowsing(false)}
          onPick={(p) => {
            setPath(p);
            setBrowsing(false);
          }}
        />
      )}
    </div>
  );
}
