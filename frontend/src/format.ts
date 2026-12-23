import type { BlurClass, Member, Photo } from "./api";

export function size(bytes: number): string {
  if (bytes < 1000) return `${bytes} B`;
  for (const unit of ["KB", "MB"]) {
    bytes /= 1000;
    if (bytes < 1000) return `${bytes.toFixed(bytes < 10 ? 1 : 0)} ${unit}`;
  }
  return `${(bytes / 1000).toFixed(1)} GB`;
}

export const count = (n: number): string => n.toLocaleString();

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${count(n)} ${n === 1 ? one : many}`;
}

/** Camera times carry no time zone, so they are shown exactly as the camera wrote them. */
export function date(iso: string): string {
  const local = new Date(iso);
  if (Number.isNaN(local.getTime())) return iso;
  return local.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function duration(seconds: number): string {
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export const BLUR_LABELS: Record<BlurClass, string> = {
  sharp: "Sharp",
  borderline: "Borderline",
  hard: "Blurry",
  blank: "Blank",
};

const EXEMPT: Record<string, string> = {
  low_light: "taken in low light",
  low_detail: "a scene with little detail",
  low_contrast: "a low-contrast scene",
  screenshot: "a screenshot or document",
  animated: "an animated image",
  small_image: "a small image",
  edit_pair: "an edited photo or its original",
  long_exposure: "a long exposure",
  motion_blur: "motion blur, possibly on purpose",
};

/** The score and the rule behind a blur flag. */
export function blurReason(p: Photo): string {
  if (p.sharpness === null || p.blur_class === null) return "Sharpness was not measured";
  const score = `Sharpness ${p.sharpness.toFixed(0)}`;
  if (p.blur_class === "sharp") return `${score}: sharp`;
  if (p.blur_class === "blank") return "Almost no contrast: a blank or black frame";
  if (p.blur_class === "hard") return `${score}: below the blurry limit`;
  return p.blur_exempt_reason
    ? `${score}: looks blurry, but left to you because it is ${EXEMPT[p.blur_exempt_reason] ?? p.blur_exempt_reason}`
    : `${score}: between the blurry and sharp limits`;
}

export const PROBLEM_LABELS: Record<string, string> = {
  decode_error: "Damaged",
  zero_bytes: "Empty file",
  in_use: "In use",
  too_large: "Too large",
  unsupported: "Not a readable image",
  online_only: "Online only",
  wrong_extension: "Wrong extension",
  no_permission: "No permission",
  app_library: "Photo app library",
  symlink: "Link",
  hard_link: "Second link to the same file",
};

/** Folder inside the scanned folder; empty for the scanned folder itself. */
export const folder = (p: Photo): string => (p.folder === "." ? "" : p.folder);

/** Path inside the scanned folder. */
export const place = (p: Photo): string =>
  p.path.endsWith(`${p.folder}${p.path[p.path.length - p.name.length - 1]}${p.name}`)
    ? `${p.folder}${p.path[p.path.length - p.name.length - 1]}${p.name}`
    : p.name;

export const state = (m: Member): "keep" | "delete" | "none" => m.decision ?? m.suggestion;
