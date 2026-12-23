/** Decisions: shown at once, saved in order, and undoable with Z across all tabs. */
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { createContext, useContext, useMemo, useRef, type ReactNode } from "react";
import {
  api,
  type Decision,
  type DecisionResult,
  type Group,
  type GroupPage,
  type Kind,
  type Marked,
  type Summary,
  type UndoStep,
} from "./api";
import type { Tab } from "./router";
import { useToast } from "./ui";

export const PAGE = 50;

export const groupsQuery = (scan: number, kind: Kind, page: number) => ({
  queryKey: ["groups", scan, kind, page],
  queryFn: () => api.groups(scan, kind, page * PAGE, PAGE),
});

/** Put a changed group into every loaded page, and keep the reviewed counts right. */
export function patchGroup(client: QueryClient, scan: number, group: Group) {
  let flipped = 0;
  client.setQueriesData<GroupPage>({ queryKey: ["groups", scan, group.kind] }, (page) => {
    const old = page?.groups.find((g) => g.id === group.id);
    if (!page || !old) return page;
    flipped = Number(group.reviewed) - Number(old.reviewed);
    return { ...page, groups: page.groups.map((g) => (g.id === group.id ? group : g)) };
  });
  if (!flipped) return;
  client.setQueriesData<GroupPage>(
    { queryKey: ["groups", scan, group.kind] },
    (page) => page && { ...page, reviewed: page.reviewed + flipped },
  );
  client.setQueryData<Summary>(["summary", scan], (sum) => {
    if (!sum) return sum;
    const card = sum.cards[group.kind];
    return {
      ...sum,
      cards: { ...sum.cards, [group.kind]: { ...card, reviewed: card.reviewed + flipped } },
    };
  });
}

/** Where the user was, so undo can bring them back. */
export interface Place {
  tab: Tab;
  index?: number;
}

interface Entry {
  place: Place;
  groups?: UndoStep[];
  items?: Record<string, Decision>;
  /** Many groups changed at once; undone in one request. */
  bulk?: UndoStep[];
}

export interface ReviewActions {
  decide: (g: Group, d: Record<string, Decision>, propagate: boolean, at: Place) => Promise<void>;
  accept: (g: Group, at: Place) => Promise<void>;
  decideItems: (d: Record<string, Decision>, at: Place) => Promise<void>;
  /** Keep best only in every group of a kind. Resolves to the number of groups changed. */
  keepBestAll: (kind: "near" | "similar", includeReviewed: boolean, at: Place) => Promise<number>;
  undo: () => void;
}

const ReviewContext = createContext<ReviewActions | null>(null);

export function useReview(): ReviewActions {
  const value = useContext(ReviewContext);
  if (!value) throw new Error("useReview needs a ReviewProvider");
  return value;
}

export function ReviewProvider(props: {
  scan: number;
  onUndo: (place: Place) => void;
  children: ReactNode;
}) {
  const { scan } = props;
  const client = useQueryClient();
  const toast = useToast();
  const history = useRef<Entry[]>([]);
  const chain = useRef<Promise<unknown>>(Promise.resolve());
  const pending = useRef(0);
  const onUndo = useRef(props.onUndo);
  onUndo.current = props.onUndo;

  const actions = useMemo<ReviewActions>(() => {
    const setMarked = (marked: Marked) =>
      client.setQueryData<Summary>(["summary", scan], (old) => old && { ...old, marked });

    const reload = () => {
      void client.invalidateQueries({ queryKey: ["groups", scan] });
      void client.invalidateQueries({ queryKey: ["standalone", scan] });
      void client.invalidateQueries({ queryKey: ["problems", scan] });
      void client.invalidateQueries({ queryKey: ["summary", scan] });
    };

    /** One request at a time, in the order the keys were pressed. */
    const enqueue = (work: () => Promise<void>) => {
      pending.current += 1;
      const run = chain.current.then(async () => {
        try {
          await work();
        } catch (err) {
          toast(`Not saved: ${(err as Error).message}`, "error");
          reload();
        } finally {
          pending.current -= 1;
        }
      });
      chain.current = run;
      return run;
    };

    const settle = (result: DecisionResult) => {
      setMarked(result.marked);
      // Later key presses are already on screen; their own answers will follow.
      if (pending.current > 1) return;
      patchGroup(client, scan, result.group);
      const othersChanged = result.undo.length > 1 || result.group.kind === "exact";
      if (othersChanged) void client.invalidateQueries({ queryKey: ["groups", scan] });
    };

    const show = (group: Group, decisions: Record<string, Decision>, reviewed?: boolean) =>
      patchGroup(client, scan, {
        ...group,
        reviewed: reviewed ?? group.reviewed,
        members: group.members.map((m) =>
          m.unit_id in decisions ? { ...m, decision: decisions[m.unit_id] ?? null } : m,
        ),
      });

    const decideItems = (decisions: Record<string, Decision>, at: Place, record: boolean) =>
      enqueue(async () => {
        const result = await api.decideStandalone(scan, decisions);
        if (record) history.current.push({ place: at, items: result.undo });
        setMarked(result.marked);
        await Promise.all([
          client.invalidateQueries({ queryKey: ["standalone", scan] }),
          client.invalidateQueries({ queryKey: ["problems", scan] }),
        ]);
      });

    return {
      decide: (group, decisions, propagate, at) => {
        show(group, decisions);
        return enqueue(async () => {
          const result = await api.decide(group.id, decisions, { propagate });
          history.current.push({ place: at, groups: result.undo });
          settle(result);
        });
      },
      accept: (group, at) => {
        const open = group.members.filter((m) => m.decision === null && m.suggestion !== "none");
        show(group, Object.fromEntries(open.map((m) => [m.unit_id, m.suggestion as Decision])), true);
        return enqueue(async () => {
          const result = await api.accept(group.id);
          history.current.push({ place: at, groups: result.undo });
          settle(result);
        });
      },
      decideItems: (decisions, at) => decideItems(decisions, at, true),
      keepBestAll: async (kind, includeReviewed, at) => {
        let changed = 0;
        await enqueue(async () => {
          const result = await api.keepBestAll(scan, kind, includeReviewed, false);
          changed = result.groups;
          if (result.undo.length) history.current.push({ place: at, bulk: result.undo });
          setMarked(result.marked);
          await client.invalidateQueries({ queryKey: ["groups", scan] });
        });
        return changed;
      },
      undo: () => {
        // Wait for saves that are still running, so the newest decision is on the list.
        void chain.current.then(() => {
          const entry = history.current.pop();
          if (!entry) {
            toast("Nothing to undo here.");
            return;
          }
          onUndo.current(entry.place);
          if (entry.items) void decideItems(entry.items, entry.place, false);
          const bulk = entry.bulk;
          if (bulk) {
            void enqueue(async () => {
              const result = await api.restoreGroups(scan, bulk);
              setMarked(result.marked);
              await client.invalidateQueries({ queryKey: ["groups", scan] });
              toast(`Undone in ${bulk.length === 1 ? "1 group" : `${bulk.length} groups`}.`);
            });
          }
          for (const step of entry.groups ?? []) {
            void enqueue(async () => {
              const result = await api.decide(step.group_id, step.decisions, {
                propagate: false,
                reviewed: step.reviewed,
              });
              setMarked(result.marked);
              patchGroup(client, scan, result.group);
              void client.invalidateQueries({ queryKey: ["groups", scan] });
            });
          }
        });
      },
    };
  }, [client, scan, toast]);

  return <ReviewContext.Provider value={actions}>{props.children}</ReviewContext.Provider>;
}
