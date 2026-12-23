import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Scope } from "../api";
import { ApplyModal } from "../components/ApplyModal";
import { BlurryTab, standaloneQuery } from "../components/BlurryTab";
import { DuplicatesTab } from "../components/DuplicatesTab";
import { GroupTab } from "../components/GroupTab";
import { ProblemsTab, problemsQuery } from "../components/ProblemsTab";
import { ShortcutHelp } from "../components/ShortcutHelp";
import { count, size } from "../format";
import { ReviewProvider, useReview } from "../review";
import { go, TABS, type Tab } from "../router";
import { useShortcuts } from "../ui";
import s from "./pages.module.css";

const LABELS: Record<Tab, string> = {
  similar: "Similar",
  near: "Near-duplicates",
  exact: "Duplicates",
  blurry: "Blurry",
  problems: "Problems",
};

type Places = Partial<Record<Tab, number>>;

export function Review({ scan, tab }: { scan: number; tab: Tab | null }) {
  const [places, setPlaces] = useState<Places>({});
  const open = (next: Tab) => go(`/scan/${scan}/review/${next}`, true);
  return (
    <ReviewProvider
      scan={scan}
      onUndo={(at) => {
        if (at.index !== undefined) setPlaces((old) => ({ ...old, [at.tab]: at.index }));
        open(at.tab);
      }}
    >
      <ReviewScreen scan={scan} tab={tab} places={places} setPlaces={setPlaces} open={open} />
    </ReviewProvider>
  );
}

function ReviewScreen(props: {
  scan: number;
  tab: Tab | null;
  places: Places;
  setPlaces: (update: (old: Places) => Places) => void;
  open: (t: Tab) => void;
}) {
  const { scan, places } = props;
  const review = useReview();
  const [applying, setApplying] = useState<Scope | null>(null);
  const [help, setHelp] = useState(false);
  const summary = useQuery({ queryKey: ["summary", scan], queryFn: () => api.summary(scan) });
  const items = useQuery(standaloneQuery(scan));
  const problems = useQuery(problemsQuery(scan));
  const cards = summary.data?.cards;

  const files = problems.data?.files.filter((f) => f.can_quarantine) ?? [];
  const progress: Record<Tab, [number, number]> = {
    similar: [cards?.similar.reviewed ?? 0, cards?.similar.groups ?? 0],
    near: [cards?.near.reviewed ?? 0, cards?.near.groups ?? 0],
    exact: [cards?.exact.reviewed ?? 0, cards?.exact.groups ?? 0],
    blurry: [items.data?.filter((x) => x.decision).length ?? 0, items.data?.length ?? 0],
    problems: [files.filter((f) => f.decision).length, files.length],
  };
  // Without a chosen tab, open the first one that has something in it.
  const tab = props.tab ?? TABS.find((t) => progress[t][1] > 0) ?? "similar";

  useShortcuts({
    z: review.undo,
    "Mod+z": review.undo,
    "?": () => setHelp(true),
  });

  if (!summary.data) {
    return <div className={s.page}>{summary.isError ? summary.error.message : "Loading…"}</div>;
  }
  const marked = summary.data.marked;
  const at = (t: "similar" | "near") => ({
    scan,
    kind: t,
    index: places[t] ?? null,
    onIndex: (i: number) => props.setPlaces((old) => ({ ...old, [t]: i })),
    onFinished: () => setApplying("decisions" as const),
  });
  return (
    <div className={s.review}>
      <div className={s.tabs} role="tablist" aria-label="Results">
        {TABS.map((t) => (
          <button
            key={t}
            role="tab"
            aria-selected={t === tab}
            onClick={(e) => {
              e.currentTarget.blur(); // so Enter and Space act on the photos again
              props.open(t);
            }}
          >
            {LABELS[t]}{" "}
            <span>
              {count(progress[t][0])}/{count(progress[t][1])}
            </span>
          </button>
        ))}
      </div>
      <div className={s.panel} role="tabpanel" aria-label={LABELS[tab]}>
        {(tab === "similar" || tab === "near") && <GroupTab key={tab} {...at(tab)} />}
        {tab === "exact" && (
          <DuplicatesTab scan={scan} onAutomatic={() => setApplying("automatic")} />
        )}
        {tab === "blurry" && <BlurryTab scan={scan} />}
        {tab === "problems" && <ProblemsTab scan={scan} />}
      </div>
      <footer className={s.footer}>
        <strong>
          {count(marked.photos)} marked for deletion · {size(marked.bytes)}
        </strong>
        <button className="quiet" onClick={() => setHelp(true)} title="?">
          Shortcuts
        </button>
        <button onClick={review.undo} title="Z">
          Undo decision
        </button>
        <button
          className="primary"
          disabled={!marked.photos}
          onClick={() => setApplying("decisions")}
        >
          Apply
        </button>
      </footer>
      {applying && (
        <ApplyModal scan={scan} scope={applying} onClose={() => setApplying(null)} />
      )}
      {help && <ShortcutHelp onClose={() => setHelp(false)} />}
    </div>
  );
}
