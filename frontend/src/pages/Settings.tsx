import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { api, type RegroupResult, type Settings as Values, type SettingValue } from "../api";
import { count } from "../format";
import { Banner, useToast } from "../ui";
import s from "./pages.module.css";

type Kind = "number" | "fraction" | "switch" | "text" | "list" | "device";
interface Field {
  key: string;
  label: string;
  help?: string;
  kind: Kind;
  /** Changes the groups without opening the photos again, so the effect can be previewed. */
  regroup?: boolean;
}

const GROUPS: { title: string; fields: Field[] }[] = [
  {
    title: "Detection",
    fields: [
      { key: "similar_threshold", label: "Similar photos: minimum similarity", help: "Higher finds fewer, closer matches.", kind: "fraction", regroup: true },
      { key: "similar_threshold_time", label: "Minimum similarity for photos taken close together", kind: "fraction", regroup: true },
      { key: "burst_window_seconds", label: "Taken close together means within (seconds)", kind: "number", regroup: true },
      { key: "similar_threshold_screens", label: "Minimum similarity for screenshots and documents", kind: "fraction", regroup: true },
      { key: "max_group_size", label: "Largest similar group", help: "Bigger groups are split.", kind: "number", regroup: true },
      { key: "near_phash_max", label: "Near-duplicates: allowed difference", help: "0 to 12. Higher finds more altered copies.", kind: "number", regroup: true },
      { key: "near_dhash_max", label: "Near-duplicates: allowed difference, second check", help: "0 to 20.", kind: "number", regroup: true },
      { key: "detect_rotated_copies", label: "Find copies that were rotated", kind: "switch", regroup: true },
      { key: "blur_hard", label: "Blurry below this sharpness", help: "Only these are removed by the automatic actions.", kind: "number", regroup: true },
      { key: "blur_soft", label: "Possibly blurry below this sharpness", kind: "number", regroup: true },
      { key: "blur_flat_tile_std", label: "Ignore areas with less detail than", help: "Sky and walls do not count as blur.", kind: "number", regroup: true },
      { key: "blank_gray_std", label: "Blank below this contrast", kind: "number", regroup: true },
      { key: "low_light_luma", label: "Low light below this brightness", help: "0 to 255. Dark photos are never removed automatically.", kind: "number", regroup: true },
      { key: "screenshot_name_patterns", label: "File names that mean a screenshot", kind: "list" },
    ],
  },
  {
    title: "Decisions",
    fields: [
      { key: "auto_apply", label: "Run the automatic actions after each scan", help: "Moves exact copies and clearly blurry photos to quarantine without asking.", kind: "switch" },
      { key: "similar_preselect_delete", label: "Suggest deleting all but the best in similar groups", kind: "switch", regroup: true },
      { key: "preferred_folders", label: "Keep the copy in these folders", help: "One folder path per line, the most important first.", kind: "list", regroup: true },
      { key: "low_priority_folder_words", label: "Prefer to delete from folders named", kind: "list", regroup: true },
      { key: "copy_name_markers", label: "File name parts that mean a copy", kind: "list", regroup: true },
      { key: "format_preference", label: "Format preference", help: "The best first.", kind: "list", regroup: true },
    ],
  },
  {
    title: "Storage",
    fields: [
      { key: "quarantine_dir", label: "Quarantine folder", help: "Empty means inside each scanned folder. Use a folder on the same drive.", kind: "text" },
      { key: "quarantine_reminder_days", label: "Remind me about quarantined files after (days)", kind: "number" },
      { key: "include_subfolders", label: "Include subfolders by default", kind: "switch" },
      { key: "skip_folder_names", label: "Folders to skip", kind: "list" },
      { key: "min_file_bytes", label: "Small file: under (bytes)", help: "Small files are only checked for exact duplicates.", kind: "number" },
      { key: "min_dimension_px", label: "Small photo: long side under (pixels)", help: "Small photos are only checked for exact duplicates.", kind: "number" },
      { key: "max_image_megapixels", label: "Largest photo to open (megapixels)", help: "Larger photos are only checked for exact duplicates.", kind: "number" },
    ],
  },
  {
    title: "Performance",
    fields: [
      { key: "workers", label: "Photos to analyze at the same time", kind: "number" },
      { key: "clip_enabled", label: "Use the image model to find similar photos", help: "The model is downloaded once, then works offline.", kind: "switch", regroup: true },
      { key: "clip_batch_size", label: "Photos per model step", kind: "number" },
      { key: "device", label: "Run the model on", kind: "device" },
      { key: "analysis_long_side_px", label: "Analysis size (pixels)", help: "Changing this analyzes every photo again.", kind: "number" },
      { key: "blur_grid", label: "Sharpness areas per side", help: "Changing this analyzes every photo again.", kind: "number" },
      { key: "thumb_long_side_px", label: "Thumbnail size (pixels)", kind: "number" },
    ],
  },
];
const REGROUP = new Set(GROUPS.flatMap((g) => g.fields.filter((f) => f.regroup).map((f) => f.key)));

const COUNTS: [string, string][] = [
  ["exact_groups", "Exact duplicate groups"],
  ["near_groups", "Near-duplicate groups"],
  ["similar_groups", "Similar groups"],
  ["hard", "Blurry"],
  ["borderline", "Possibly blurry"],
  ["blank", "Blank"],
];

const same = (a: SettingValue | undefined, b: SettingValue | undefined) =>
  JSON.stringify(a) === JSON.stringify(b);

const PREVIEW_DELAY_MS = 500;

export function Settings() {
  const client = useQueryClient();
  const toast = useToast();
  const saved = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const roots = useQuery({ queryKey: ["roots"], queryFn: api.roots });
  const [draft, setDraft] = useState<Values | null>(null);
  const [preview, setPreview] = useState<RegroupResult | string | null>(null);

  const scan = useMemo(
    () =>
      (roots.data ?? [])
        .filter((r) => r.last_scan?.status === "done")
        .sort((a, b) => b.last_scan!.id - a.last_scan!.id)[0],
    [roots.data],
  );
  const now = saved.data?.settings;
  const values = draft ?? now;
  const changed = values && now ? Object.keys(values).filter((k) => !same(values[k], now[k])) : [];
  const affectsGroups = changed.some((k) => REGROUP.has(k));
  const draftKey = JSON.stringify(draft);

  const scanId = scan?.last_scan?.id;
  const summary = useQuery({
    queryKey: ["summary", scanId],
    queryFn: () => api.summary(scanId!),
    enabled: scanId !== undefined,
  });

  useEffect(() => {
    setPreview(null);
    if (!affectsGroups || !draft || scanId === undefined) return;
    let current = true;
    const timer = window.setTimeout(() => {
      api
        .regroup(scanId, draft, true)
        .then((r) => current && setPreview(r))
        .catch((err: Error) => current && setPreview(err.message));
    }, PREVIEW_DELAY_MS);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
    // draftKey stands for the contents of draft
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftKey, affectsGroups, scanId]);

  const save = useMutation({
    mutationFn: async () => {
      await api.saveSettings(draft!);
      return affectsGroups && scanId !== undefined ? api.regroup(scanId, draft!, false) : null;
    },
    onSuccess: async (result) => {
      await client.invalidateQueries();
      setDraft(null);
      toast(result?.notice ?? "Settings saved.");
    },
    onError: (err) => {
      void client.invalidateQueries({ queryKey: ["settings"] });
      toast(err.message, "error");
    },
  });

  if (!values || !now || !saved.data) {
    return <div className={s.page}>{saved.isError ? saved.error.message : "Loading…"}</div>;
  }
  const set = (key: string, value: SettingValue) => setDraft({ ...values, [key]: value });
  const isDefault = Object.keys(saved.data.defaults).every((k) =>
    same(values[k], saved.data.defaults[k]),
  );
  const before = summary.data?.cards;
  const beforeCount = (key: string): number | null => {
    if (!before) return null;
    const kind = key.replace("_groups", "") as "exact" | "near" | "similar";
    if (key.endsWith("_groups")) return before[kind].groups;
    return before[key as "hard" | "borderline" | "blank"].count;
  };
  return (
    <form
      className={s.page}
      onSubmit={(e) => {
        e.preventDefault();
        if (changed.length) save.mutate();
      }}
    >
      <div className={s.head}>
        <div>
          <h1>Settings</h1>
        </div>
        <button type="button" disabled={isDefault} onClick={() => setDraft(saved.data.defaults)}>
          Reset to defaults
        </button>
      </div>
      {GROUPS.map((g) => (
        <section key={g.title} className={s.group}>
          <h2>{g.title}</h2>
          {g.fields.map((f) => (
            <div key={f.key} className={`${s.setting} ${changed.includes(f.key) ? s.changed : ""}`}>
              <div>
                <label htmlFor={f.key}>{f.label}</label>
                {f.help && <p>{f.help}</p>}
              </div>
              <Control field={f} value={values[f.key] ?? null} onChange={(v) => set(f.key, v)} />
            </div>
          ))}
        </section>
      ))}
      {changed.length > 0 && (
        <div className={s.saveBar}>
          <div className={s.preview} aria-live="polite">
            {affectsGroups && scan && (
              <>
                <p className="muted path">What this changes in {scan.path}</p>
                {preview === null && <p>Counting…</p>}
                {typeof preview === "string" && <Banner tone="warn">{preview}</Banner>}
                {preview !== null && typeof preview !== "string" && (
                  <>
                    <table>
                      <tbody>
                        {COUNTS.map(([key, label]) => {
                          const old = beforeCount(key);
                          const next = preview.counts[key] ?? 0;
                          return (
                            <tr key={key} style={{ fontWeight: old !== next ? 700 : 400 }}>
                              <th scope="row" style={{ fontWeight: "inherit" }}>{label}</th>
                              <td>{old === null ? "" : count(old)}</td>
                              <td>→</td>
                              <td>{count(next)}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                    <p className="muted">
                      Your decisions stay, except for photos that are no longer grouped together.
                    </p>
                  </>
                )}
              </>
            )}
            {!affectsGroups && <p className="muted">These changes apply from the next scan.</p>}
          </div>
          <button type="button" onClick={() => setDraft(null)}>
            Discard changes
          </button>
          <button type="submit" className="primary" disabled={save.isPending}>
            Save settings
          </button>
        </div>
      )}
    </form>
  );
}

function Control(props: {
  field: Field;
  value: SettingValue;
  onChange: (v: SettingValue) => void;
}) {
  const { field, value, onChange } = props;
  const id = field.key;
  switch (field.kind) {
    case "switch":
      return (
        <input
          id={id}
          type="checkbox"
          style={{ justifySelf: "start", inlineSize: 20, blockSize: 20 }}
          checked={value === true}
          onChange={(e) => onChange(e.target.checked)}
        />
      );
    case "device":
      return (
        <select id={id} value={String(value)} onChange={(e) => onChange(e.target.value)}>
          <option value="auto">Choose automatically</option>
          <option value="cpu">Processor</option>
          <option value="cuda">NVIDIA graphics card</option>
          <option value="mps">Apple graphics</option>
        </select>
      );
    case "text":
      return (
        <input
          id={id}
          type="text"
          dir="auto"
          value={String(value ?? "")}
          onChange={(e) => onChange(e.target.value || null)}
        />
      );
    case "list":
      return <Lines id={id} value={(value as string[]) ?? []} onChange={onChange} />;
    default:
      return (
        <NumberBox
          id={id}
          step={field.kind === "fraction" ? 0.01 : 1}
          value={Number(value)}
          onChange={onChange}
        />
      );
  }
}

/** Keeps what is being typed, such as an empty box, without sending it as a number. */
function NumberBox(props: {
  id: string;
  step: number;
  value: number;
  onChange: (v: number) => void;
}) {
  const [text, setText] = useState(String(props.value));
  useEffect(() => {
    setText((t) => (t !== "" && Number(t) === props.value ? t : String(props.value)));
  }, [props.value]);
  return (
    <input
      id={props.id}
      type="number"
      required
      min={0}
      step={props.step === 1 ? "any" : props.step}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        if (e.target.value !== "") props.onChange(Number(e.target.value));
      }}
    />
  );
}

/** One entry per line. Spaces are kept, because markers such as " (1)" start with one. */
function Lines(props: { id: string; value: string[]; onChange: (v: string[]) => void }) {
  const parse = (t: string) => t.split("\n").filter((x) => x.trim());
  const [text, setText] = useState(props.value.join("\n"));
  useEffect(() => {
    setText((t) => (same(parse(t), props.value) ? t : props.value.join("\n")));
  }, [props.value]);
  return (
    <textarea
      id={props.id}
      rows={Math.min(6, Math.max(2, props.value.length))}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        props.onChange(parse(e.target.value));
      }}
    />
  );
}
