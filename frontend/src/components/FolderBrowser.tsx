import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { Modal } from "../ui";
import s from "./FolderBrowser.module.css";

export function FolderBrowser(props: {
  start: string;
  onPick: (path: string) => void;
  onClose: () => void;
}) {
  const [path, setPath] = useState(props.start);
  const query = useQuery({
    queryKey: ["folders", path],
    queryFn: () => api.folders(path),
    placeholderData: keepPreviousData,
  });
  const data = query.data;
  return (
    <Modal title="Choose a folder" onClose={props.onClose} wide>
      <div className={s.where}>
        <button
          disabled={!data || data.parent === null}
          onClick={() => setPath(data?.parent ?? "")}
        >
          Up
        </button>
        <span className="path">{data?.path || "This computer"}</span>
      </div>
      <ul className={s.list}>
        {query.isError && (
          <li className={s.none}>
            {query.error.message} <button onClick={() => setPath("")}>Start from the top</button>
          </li>
        )}
        {data?.folders.map((f) => (
          <li key={f.path}>
            <button className={s.folder} onClick={() => setPath(f.path)}>
              <span className="clip">{f.name}</span>
            </button>
          </li>
        ))}
        {data && data.folders.length === 0 && <li className={s.none}>No folders inside this one.</li>}
      </ul>
      <div className={s.buttons}>
        <button onClick={props.onClose}>Cancel</button>
        <button
          className="primary"
          disabled={!data?.path || query.isError}
          onClick={() => data && props.onPick(data.path)}
        >
          Choose this folder
        </button>
      </div>
    </Modal>
  );
}
