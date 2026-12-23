import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { api } from "../api";
import { ApplyModal } from "../components/ApplyModal";
import { count, date, plural, PROBLEM_LABELS, size } from "../format";
import { go } from "../router";
import { Banner } from "../ui";
import s from "./pages.module.css";

const SKIPPED: Record<string, string> = {
  ...Object.fromEntries(Object.entries(PROBLEM_LABELS).map(([k, v]) => [k, v.toLowerCase()])),
  not_image: "not photos",
  hidden: "hidden",
  system: "system files",
  quarantine: "quarantine folders",
  symlink: "links",
  hard_link: "second links to the same file",
};

const list = (counts: Record<string, number>, names: Record<string, string>) =>
  Object.entries(counts)
    .map(([key, n]) => `${count(n)} ${names[key] ?? key.replaceAll("_", " ")}`)
    .join(", ");

const sum = (counts: Record<string, number>) => Object.values(counts).reduce((a, b) => a + b, 0);

export function Summary({ scan }: { scan: number }) {
  const query = useQuery({ queryKey: ["summary", scan], queryFn: () => api.summary(scan) });
  const [applying, setApplying] = useState(false);
  const d = query.data;
  if (!d) return <div className={s.page}>{query.isError ? query.error.message : "Loading…"}</div>;
  if (d.status !== "done") {
    return (
      <div className={s.page}>
        <h1>This scan is not finished</h1>
        <div className={s.row}>
          <button onClick={() => go(`/scan/${scan}/progress`)}>Show progress</button>
        </div>
      </div>
    );
  }
  const c = d.cards;
  const problems = sum(d.problems);
  const skipped = sum(d.skipped);
  if (d.photos === 0) {
    return (
      <div className={s.page}>
        <div>
          <h1>No photos found</h1>
          <p className="muted path">{d.root}</p>
        </div>
        <p>
          {skipped
            ? `${plural(skipped, "file was", "files were")} skipped: ${list(d.skipped, SKIPPED)}.`
            : "The folder is empty."}
        </p>
        <div className={s.row}>
          <button onClick={() => go("/")}>Choose another folder</button>
        </div>
      </div>
    );
  }
  const groups = c.similar.groups + c.near.groups;
  const automatic = c.exact.extra + c.hard.count;
  const card = (
    tab: string,
    title: string,
    n: number,
    bytes: number | null,
    text: ReactNode,
  ) => (
    <a className={s.card} href={`#/scan/${scan}/review/${tab}`}>
      <h2>{title}</h2>
      <b>{count(n)}</b>
      {bytes !== null && <span className={s.size}>{size(bytes)}</span>}
      <p>{text}</p>
    </a>
  );
  return (
    <div className={s.page}>
      <div className={s.head}>
        <div>
          <h1>{plural(d.photos, "photo")} scanned</h1>
          <p className="muted path">
            {d.root}
            {d.finished_at && `, ${date(d.finished_at)}`}
          </p>
        </div>
        <button disabled={!automatic} onClick={() => setApplying(true)}>
          Apply automatic actions
        </button>
        <button className="primary" onClick={() => go(`/scan/${scan}/review`)}>
          Start review
        </button>
      </div>
      {d.banners.map((b) => (
        <Banner key={b}>{b}</Banner>
      ))}
      {d.auto_batch !== null && (
        <Banner>
          The automatic actions ran after this scan. <a href="#/history">See them in History</a>
        </Banner>
      )}
      <section className={s.stack}>
        <h2>Safe to clean up now</h2>
        <div className={s.cards}>
          {card(
            "exact",
            "Exact duplicates",
            c.exact.extra,
            c.exact.bytes,
            `Extra copies in ${plural(c.exact.groups, "group")}. One copy of each stays.`,
          )}
          {card("blurry", "Blurry", c.hard.count, c.hard.bytes, "Clearly out of focus everywhere.")}
        </div>
      </section>
      <section className={s.stack}>
        <h2>For you to decide</h2>
        <div className={s.cards}>
          {card(
            "similar",
            "Similar groups",
            c.similar.groups,
            c.similar.bytes,
            `${count(c.similar.reviewed)} reviewed. Shots of the same moment or scene.`,
          )}
          {card(
            "near",
            "Near-duplicate groups",
            c.near.groups,
            c.near.bytes,
            `${count(c.near.reviewed)} reviewed. The same photo, resized, converted or edited.`,
          )}
          {card(
            "blurry",
            "Possibly blurry",
            c.borderline.count,
            c.borderline.bytes,
            "Soft, dark or low in detail.",
          )}
          {card("blurry", "Blank", c.blank.count, c.blank.bytes, "Black or empty frames.")}
          {card(
            "problems",
            "Problems",
            problems,
            null,
            problems ? list(d.problems, SKIPPED) : "Every photo could be read.",
          )}
          {card(
            "problems",
            "Skipped",
            skipped,
            null,
            skipped ? list(d.skipped, SKIPPED) : "No file or folder was skipped.",
          )}
        </div>
      </section>
      {groups + automatic + c.borderline.count + c.blank.count === 0 && (
        <p>This folder is already tidy. There is nothing to clean up.</p>
      )}
      {applying && (
        <ApplyModal scan={scan} scope="automatic" onClose={() => setApplying(false)} />
      )}
    </div>
  );
}
