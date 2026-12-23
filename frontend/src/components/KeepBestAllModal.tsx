import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { plural } from "../format";
import { Modal } from "../ui";
import s from "./ApplyModal.module.css";

const NAMES = { similar: "similar", near: "near-duplicate" } as const;

/** Keep best only in every group of one tab, after showing what it will change. */
export function KeepBestAllModal(props: {
  scan: number;
  kind: "near" | "similar";
  onConfirm: (includeReviewed: boolean) => void;
  onClose: () => void;
}) {
  const { scan, kind } = props;
  const [includeReviewed, setIncludeReviewed] = useState(false);
  const count = useQuery({
    queryKey: ["keep-best-count", scan, kind, includeReviewed],
    queryFn: () => api.keepBestAll(scan, kind, includeReviewed, true),
    staleTime: 0,
    gcTime: 0,
  });
  const c = count.data;
  const ready = c !== undefined && c.groups > 0;
  return (
    <Modal title={`Keep the best photo in all ${NAMES[kind]} groups`} onClose={props.onClose}>
      <div className={s.body}>
        {count.isPending && <p className="muted">Counting…</p>}
        {count.isError && <p>{count.error.message}</p>}
        {c && c.groups === 0 && (
          <p>
            Every {NAMES[kind]} group is already reviewed. Tick the box below to change those
            too.
          </p>
        )}
        {c && c.groups > 0 && (
          <p>
            In <strong>{plural(c.groups, "group")}</strong>, the photo marked Best is kept and the
            other <strong>{plural(c.photos_to_delete, "photo")}</strong>{" "}
            {c.photos_to_delete === 1 ? "is" : "are"} marked for deletion. These groups are then
            marked reviewed.
          </p>
        )}
        <label className={s.confirm}>
          <input
            type="checkbox"
            checked={includeReviewed}
            onChange={(e) => setIncludeReviewed(e.target.checked)}
          />
          Also change groups I have already reviewed
        </label>
        <p className="muted">
          Nothing moves until you press Apply. Press Z to undo this in one step.
        </p>
      </div>
      <div className={s.buttons}>
        <button onClick={props.onClose}>Cancel</button>
        <button
          className="primary"
          disabled={!ready}
          onClick={() => props.onConfirm(includeReviewed)}
        >
          {c && c.groups > 0 ? `Keep best in ${plural(c.groups, "group")}` : "Keep best"}
        </button>
      </div>
    </Modal>
  );
}
