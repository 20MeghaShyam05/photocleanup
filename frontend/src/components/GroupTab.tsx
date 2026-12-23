import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { thumbUrl, type Group, type GroupPage, type Kind } from "../api";
import { groupsQuery, PAGE, useReview } from "../review";
import { useToast } from "../ui";
import { plural } from "../format";
import { GroupView } from "./GroupView";
import { KeepBestAllModal } from "./KeepBestAllModal";
import s from "./tabs.module.css";

const NAMES = { similar: "similar groups", near: "near-duplicate groups" } as const;

/** Steps through the groups of one kind. `index` is null until the first open group is known. */
export function GroupTab(props: {
  scan: number;
  kind: Extract<Kind, "similar" | "near">;
  index: number | null;
  onIndex: (i: number) => void;
  onFinished: () => void;
}) {
  const { scan, kind, onIndex } = props;
  const client = useQueryClient();
  const review = useReview();
  const [finished, setFinished] = useState(false);
  const [bulk, setBulk] = useState(false);
  const toast = useToast();
  const first = useQuery(groupsQuery(scan, kind, 0));
  const total = first.data?.total ?? 0;
  const index = Math.min(props.index ?? first.data?.first_unreviewed ?? 0, Math.max(0, total - 1));
  const page = Math.floor(index / PAGE);
  const query = useQuery(groupsQuery(scan, kind, page));
  const group = query.data?.groups[index % PAGE];

  // The next and previous groups are ready before they are asked for.
  useEffect(() => {
    for (const near of [index + 1, index + 2, index - 1]) {
      if (near < 0 || near >= total) continue;
      void client
        .ensureQueryData(groupsQuery(scan, kind, Math.floor(near / PAGE)))
        .then((data: GroupPage) => {
          for (const m of data.groups[near % PAGE]?.members.slice(0, 6) ?? []) {
            new Image().src = thumbUrl(m.photo);
          }
        })
        .catch(() => undefined); // the group itself will report the problem
    }
  }, [client, scan, kind, index, total]);

  if (first.isPending || (query.isPending && total > 0)) {
    return <p className={s.empty}>Loading groups…</p>;
  }
  if (first.isError || query.isError) {
    return (
      <div className={s.empty}>
        <p>The groups could not be loaded.</p>
        <button onClick={() => void client.invalidateQueries({ queryKey: ["groups", scan] })}>
          Try again
        </button>
      </div>
    );
  }
  if (!group) return <p className={s.empty}>There are no {NAMES[kind]} in this folder.</p>;
  if (finished) {
    return (
      <div className={s.empty}>
        <h2>All {NAMES[kind]} are reviewed</h2>
        <p>Nothing moves until you press Apply.</p>
        <div className={s.row}>
          <button onClick={() => setFinished(false)}>Back to the groups</button>
          <button className="primary" onClick={props.onFinished}>
            Apply
          </button>
        </div>
      </div>
    );
  }

  const accept = async (g: Group) => {
    const saved = review.accept(g, { tab: kind, index });
    if (index + 1 < total) {
      onIndex(index + 1);
      return;
    }
    await saved;
    const fresh = await client.fetchQuery({ ...groupsQuery(scan, kind, 0), staleTime: 0 });
    if (fresh.first_unreviewed === null) setFinished(true);
    else onIndex(fresh.first_unreviewed); // some were skipped on the way
  };

  const keepBestAll = async (includeReviewed: boolean) => {
    setBulk(false);
    const changed = await review.keepBestAll(kind, includeReviewed, { tab: kind, index });
    if (!changed) return;
    toast(`Kept the best photo in ${plural(changed, "group")}. Press Z to undo.`);
    const fresh = await client.fetchQuery({ ...groupsQuery(scan, kind, 0), staleTime: 0 });
    if (fresh.first_unreviewed === null) setFinished(true);
    else onIndex(fresh.first_unreviewed);
  };

  return (
    <>
      <GroupView
        key={group.id}
        group={group}
        index={index}
        total={total}
        onDecide={(d, propagate) => void review.decide(group, d, propagate, { tab: kind, index })}
        onAccept={() => void accept(group)}
        onMove={(step) => onIndex(Math.min(total - 1, Math.max(0, index + step)))}
        onKeepBestAll={() => setBulk(true)}
      />
      {bulk && (
        <KeepBestAllModal
          scan={scan}
          kind={kind}
          onConfirm={(includeReviewed) => void keepBestAll(includeReviewed)}
          onClose={() => setBulk(false)}
        />
      )}
    </>
  );
}
