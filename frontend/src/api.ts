/** Typed access to the local API. The session cookie is set when the page opens. */

export type Decision = "keep" | "delete" | null;
export type Kind = "similar" | "near" | "exact";
export type Detector = "exact" | "near" | "similar" | "blur";
export type BlurClass = "blank" | "hard" | "borderline" | "sharp";

export interface Photo {
  id: number;
  unit_id: number;
  name: string;
  path: string;
  folder: string;
  size: number;
  format: string | null;
  width: number | null;
  height: number | null;
  taken: string;
  date_source: "exif" | "exif_fallback" | "mtime";
  camera: string | null;
  sharpness: number | null;
  blur_class: BlurClass | null;
  blur_exempt_reason: string | null;
  is_screenshot: boolean;
  problem: string | null;
  version: string;
}

export interface Companion {
  role: "raw" | "live_video" | "sidecar";
  name: string;
  size: number;
}

export interface Member {
  unit_id: number;
  quality: number | null;
  score: Record<string, number> | null;
  suggestion: "keep" | "delete" | "none";
  decision: Decision;
  edit_of: number | null;
  companions: Companion[];
  photo: Photo;
}

export interface Group {
  id: number;
  kind: Kind;
  reviewed: boolean;
  keeper: number;
  members: Member[];
}

export interface GroupPage {
  total: number;
  reviewed: number;
  offset: number;
  first_unreviewed: number | null;
  groups: Group[];
}

export interface Marked {
  photos: number;
  bytes: number;
}

export interface UndoStep {
  group_id: number;
  decisions: Record<string, Decision>;
  reviewed?: boolean;
}

export interface DecisionResult {
  group: Group;
  undo: UndoStep[];
  marked: Marked;
}

export interface KeepBestResult {
  groups: number;
  photos_to_delete: number;
  undo: UndoStep[];
  marked: Marked;
}

export interface StandaloneItem {
  unit_id: number;
  category: "hard" | "borderline" | "blank" | "problem";
  suggestion: string;
  decision: Decision;
  companions: Companion[];
  photo: Photo;
}

export interface ScanState {
  id: number;
  root: string;
  status: "running" | "paused" | "cancelled" | "done" | "failed";
  stage: string;
  done: number;
  total: number | null;
  rate: number;
  eta_seconds: number | null;
  message: string | null;
  banners: string[];
  counters: Record<"photos" | "duplicates" | "blurry" | "problems" | "skipped", number>;
  stages: { id: string; label: string }[];
}

export interface GroupCard {
  groups: number;
  reviewed: number;
  extra: number;
  bytes: number;
}

export interface CountCard {
  count: number;
  bytes: number;
}

export interface Summary {
  scan_id: number;
  root: string;
  status: string;
  photos: number;
  finished_at: string | null;
  cards: Record<Kind, GroupCard> & Record<"hard" | "borderline" | "blank", CountCard>;
  problems: Record<string, number>;
  skipped: Record<string, number>;
  banners: string[];
  auto_batch: number | null;
  marked: Marked;
}

export interface Root {
  id: number;
  path: string;
  reachable: boolean;
  last_scan: { id: number; status: string; started_at: string; finished_at: string | null } | null;
  unreviewed_groups: number;
}

export interface ProblemFile {
  unit_id: number;
  photo_id: number;
  path: string;
  reason: string;
  detail: string | null;
  decision: Decision;
  can_quarantine: boolean;
}

export interface Problems {
  files: ProblemFile[];
  skipped: { id: number; path: string; reason: string; detail: string | null }[];
  skip_counts: Record<string, number>;
}

export interface ApplyPreview {
  photos: number;
  files: number;
  bytes: number;
  categories: Record<string, { photos: number; files: number; bytes: number }>;
  all_delete_groups: { id: number; kind: Kind; paths: string[] }[];
  destination: string;
  blocked: string | null;
}

export interface Batch {
  id: number;
  scan_id: number | null;
  kind: "quarantine" | "restore" | "empty_to_trash";
  status: "running" | "done" | "partial" | "failed";
  created_at: string;
  undoable: number;
  progress: { done: number; total: number | null } | null;
  summary: {
    root: string;
    moved?: number;
    skipped?: number;
    failed?: number;
    bytes?: number;
    stopped?: string;
    notes?: string[];
    undo_of?: number;
    auto?: boolean;
  };
}

export interface BatchAction {
  id: number;
  role: string;
  src: string;
  dst: string | null;
  size: number;
  state: "pending" | "done" | "failed" | "skipped";
  error: string | null;
  undoable: boolean;
}

export interface History {
  batches: Batch[];
  quarantine: { root_id: number; root: string; files: number; bytes: number; reminder: boolean }[];
}

export type SettingValue = number | boolean | string | string[] | null;
export type Settings = Record<string, SettingValue>;

export interface RegroupResult {
  counts: Record<string, number>;
  reset_decisions: number;
  notice: string | null;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly body: unknown,
  ) {
    super(message);
  }
}

function describe(body: unknown, status: number): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d: { msg?: string }) => d.msg ?? "").join(". ");
  }
  return `The request failed (${status}).`;
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("PhotoClean is not running. Start it again to continue.", 0, null);
  }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(describe(data, response.status), response.status, data);
  return data as T;
}

const get = <T>(path: string) => call<T>("GET", path);
const post = <T>(path: string, body?: unknown) => call<T>("POST", path, body);
const put = <T>(path: string, body: unknown) => call<T>("PUT", path, body);

export const api = {
  health: () => get<{ notices: string[] }>("/health"),
  folders: (path: string) =>
    get<{ path: string; parent: string | null; folders: { name: string; path: string }[] }>(
      `/fs/list?path=${encodeURIComponent(path)}`,
    ),
  roots: () => get<Root[]>("/roots"),
  startScan: (root: string, include_subfolders: boolean, detectors: Detector[]) =>
    post<{ scan_id: number }>("/scans", { root, include_subfolders, detectors }),
  scan: (id: number) => get<ScanState>(`/scans/${id}`),
  control: (id: number, action: "pause" | "resume" | "cancel") =>
    post<ScanState>(`/scans/${id}/${action}`),
  summary: (id: number) => get<Summary>(`/scans/${id}/summary`),
  regroup: (id: number, settings: Settings, dry_run: boolean) =>
    post<RegroupResult>(`/scans/${id}/regroup`, { settings, dry_run }),
  groups: (id: number, kind: Kind, offset: number, limit: number) =>
    get<GroupPage>(`/scans/${id}/groups?kind=${kind}&offset=${offset}&limit=${limit}`),
  decide: (
    groupId: number,
    decisions: Record<string, Decision>,
    options: { propagate?: boolean; reviewed?: boolean } = {},
  ) => {
    const query = new URLSearchParams({ propagate: String(options.propagate ?? true) });
    if (options.reviewed !== undefined) query.set("reviewed", String(options.reviewed));
    return put<DecisionResult>(`/groups/${groupId}/decisions?${query}`, decisions);
  },
  accept: (groupId: number) => post<DecisionResult>(`/groups/${groupId}/accept`),
  keepBestAll: (
    id: number,
    kind: "near" | "similar",
    include_reviewed: boolean,
    dry_run: boolean,
  ) =>
    post<KeepBestResult>(`/scans/${id}/groups/keep-best`, { kind, include_reviewed, dry_run }),
  restoreGroups: (id: number, steps: UndoStep[]) =>
    post<{ marked: Marked }>(`/scans/${id}/groups/restore`, { steps }),
  standalone: (id: number, offset: number, limit: number) =>
    get<{ total: number; reviewed: number; items: StandaloneItem[] }>(
      `/scans/${id}/standalone?offset=${offset}&limit=${limit}`,
    ),
  decideStandalone: (id: number, decisions: Record<string, Decision>) =>
    put<{ undo: Record<string, Decision>; marked: Marked }>(
      `/scans/${id}/standalone/decisions`,
      decisions,
    ),
  problems: (id: number) => get<Problems>(`/scans/${id}/problems`),
  reveal: (photoId: number) => post<{ ok: boolean }>(`/photos/${photoId}/reveal`),
  revealSkipped: (scan: number, id: number) =>
    post<{ ok: boolean }>(`/scans/${scan}/skipped/${id}/reveal`),
  preview: (id: number, scope: Scope) =>
    get<ApplyPreview>(`/scans/${id}/apply-preview?scope=${scope}`),
  apply: (scan_id: number, scope: Scope, confirm_all_delete_groups: boolean) =>
    post<{ batch_id: number }>("/apply", { scan_id, scope, confirm_all_delete_groups }),
  history: () => get<History>("/batches"),
  batch: (id: number) => get<Batch & { actions: BatchAction[] }>(`/batches/${id}`),
  undoBatch: (id: number) => post<{ batch_id: number }>(`/batches/${id}/undo`),
  undoAction: (id: number) => post<{ batch_id: number }>(`/actions/${id}/undo`),
  empty: (root_id: number) =>
    post<{ batch_id: number }>("/quarantine/empty", { root_id, confirm: true }),
  settings: () => get<{ settings: Settings; defaults: Settings }>("/settings"),
  saveSettings: (settings: Settings) => put<{ settings: Settings }>("/settings", settings),
};

export type Scope = "automatic" | "decisions";

export const thumbUrl = (p: Photo) => `/api/photos/${p.id}/thumb?v=${p.version}`;
export const fullUrl = (p: Photo) => `/api/photos/${p.id}/full?v=${p.version}`;
