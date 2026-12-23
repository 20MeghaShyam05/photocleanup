/** Group decisions and keyboard shortcuts, against a small in-memory stand-in for the API. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Decision, Group, Member, StandaloneItem } from "./api";
import { Review } from "./pages/Review";
import { ToastProvider } from "./ui";

let groups: Group[];
let blurry: StandaloneItem[];
let calls: { method: string; url: string; body: unknown }[];
let failNext = false;

function member(id: number, name: string, suggestion: Member["suggestion"]): Member {
  return {
    unit_id: id,
    quality: 0.9,
    score: { sharpness: 1, resolution: 1, exposure: 1, originalness: 1, format: 1, total: 0.9 },
    suggestion,
    decision: null,
    edit_of: null,
    companions: id === 1 ? [{ role: "raw", name: "a.NEF", size: 5 }] : [],
    photo: {
      id, unit_id: id, name, path: `/p/trip/${name}`, folder: "trip", size: 1000, format: "jpeg",
      width: 4000, height: 3000, taken: "2024-05-01T10:00:00", date_source: id === 2 ? "mtime" : "exif",
      camera: null, sharpness: 120, blur_class: "sharp", blur_exempt_reason: null,
      is_screenshot: false, problem: null, version: "1",
    },
  };
}

const marked = () => {
  const n = [...groups.flatMap((g) => g.members), ...blurry].filter(
    (m) => m.decision === "delete",
  ).length;
  return { photos: n, bytes: n * 1000 };
};

function answer(method: string, url: URL, body: unknown): unknown {
  const path = url.pathname.replace("/api", "");
  const empty = { groups: 0, reviewed: 0, extra: 0, bytes: 0 };
  if (path === "/scans/1/summary") {
    return {
      scan_id: 1, root: "/p", status: "done", photos: 5, finished_at: null, problems: {}, skipped: {},
      banners: [], auto_batch: null, marked: marked(),
      cards: {
        similar: { ...empty, groups: groups.length, reviewed: groups.filter((g) => g.reviewed).length },
        near: empty, exact: empty,
        hard: { count: 0, bytes: 0 }, borderline: { count: 0, bytes: 0 }, blank: { count: 0, bytes: 0 },
      },
    };
  }
  if (path === "/scans/1/groups") {
    const first = groups.findIndex((g) => !g.reviewed);
    return {
      total: groups.length, reviewed: groups.filter((g) => g.reviewed).length, offset: 0,
      first_unreviewed: first < 0 ? null : first, groups: structuredClone(groups),
    };
  }
  if (path === "/scans/1/standalone") {
    return { total: blurry.length, reviewed: 0, offset: 0, items: structuredClone(blurry) };
  }
  if (path === "/scans/1/standalone/decisions") {
    const wanted = body as Record<string, Decision>;
    const undo = Object.fromEntries(blurry.filter((x) => x.unit_id in wanted).map((x) => [x.unit_id, x.decision]));
    for (const x of blurry) if (x.unit_id in wanted) x.decision = wanted[x.unit_id] ?? null;
    return { undo, marked: marked() };
  }
  if (path === "/settings") return { settings: { blur_soft: 90 }, defaults: { blur_soft: 90 } };
  if (path === "/scans/1/problems") return { files: [], skipped: [], skip_counts: {} };
  if (path === "/scans/1/apply-preview") {
    const all = groups.filter((g) => g.members.every((m) => m.decision === "delete"));
    return {
      photos: marked().photos, files: marked().photos, bytes: marked().bytes,
      categories: { similar: { ...marked(), files: marked().photos } },
      all_delete_groups: all.map((g) => ({ id: g.id, kind: g.kind, paths: g.members.map((m) => m.photo.path) })),
      destination: "/p/.photoclean-quarantine", blocked: null,
    };
  }
  const change = /^\/groups\/(\d+)\/(decisions|accept)$/.exec(path);
  if (change) {
    const group = groups.find((g) => g.id === Number(change[1]))!;
    const wanted =
      change[2] === "accept"
        ? Object.fromEntries(
            group.members
              .filter((m) => m.decision === null && m.suggestion !== "none")
              .map((m) => [m.unit_id, m.suggestion]),
          )
        : (body as Record<string, Decision>);
    const undo = {
      group_id: group.id,
      reviewed: group.reviewed,
      decisions: Object.fromEntries(
        group.members.filter((m) => m.unit_id in wanted).map((m) => [m.unit_id, m.decision]),
      ),
    };
    for (const m of group.members) {
      if (m.unit_id in wanted) m.decision = wanted[m.unit_id] as Decision;
    }
    if (change[2] === "accept") group.reviewed = true;
    const reviewed = url.searchParams.get("reviewed");
    if (reviewed) group.reviewed = reviewed === "true";
    return { group: structuredClone(group), undo: [undo], marked: marked() };
  }
  if (path === "/scans/1/groups/keep-best") {
    const { include_reviewed, dry_run } = body as { include_reviewed: boolean; dry_run: boolean };
    const chosen = groups.filter((g) => include_reviewed || !g.reviewed);
    const undo = chosen.map((g) => ({
      group_id: g.id,
      reviewed: g.reviewed,
      decisions: Object.fromEntries(g.members.map((m) => [m.unit_id, m.decision])),
    }));
    const photos_to_delete = chosen.reduce((n, g) => n + g.members.length - 1, 0);
    if (!dry_run) {
      for (const g of chosen) {
        for (const m of g.members) m.decision = m.unit_id === g.keeper ? "keep" : "delete";
        g.reviewed = true;
      }
    }
    return { groups: chosen.length, photos_to_delete, undo: dry_run ? [] : undo, marked: marked() };
  }
  if (path === "/scans/1/groups/restore") {
    for (const step of (body as { steps: { group_id: number; reviewed: boolean; decisions: Record<string, Decision> }[] }).steps) {
      const g = groups.find((x) => x.id === step.group_id)!;
      for (const m of g.members) m.decision = step.decisions[m.unit_id] ?? null;
      g.reviewed = step.reviewed;
    }
    return { marked: marked() };
  }
  throw new Error(`Unexpected ${method} ${path}`);
}

beforeEach(() => {
  failNext = false;
  blurry = [6, 7, 8].map((id) => {
    const { photo, companions } = member(id, `blur${id}.jpg`, "none");
    return { unit_id: id, category: "hard", suggestion: "delete", decision: null, companions, photo };
  });
  calls = [];
  groups = [
    { id: 10, kind: "similar", reviewed: false, keeper: 1,
      members: [member(1, "a.jpg", "keep"), member(2, "b.jpg", "none"), member(3, "c.jpg", "none")] },
    { id: 11, kind: "similar", reviewed: false, keeper: 4,
      members: [member(4, "d.jpg", "keep"), member(5, "e.jpg", "delete")] },
  ];
  window.location.hash = "#/scan/1/review/similar";
  vi.stubGlobal("fetch", async (input: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    const body: unknown = init.body ? JSON.parse(init.body as string) : undefined;
    const url = new URL(input, "http://local");
    if (method !== "GET") {
      calls.push({ method, url: url.pathname + url.search, body });
      if (failNext) {
        failNext = false;
        return new Response(JSON.stringify({ detail: "The disk is full" }), { status: 500 });
      }
    }
    return new Response(JSON.stringify(answer(method, url, body)));
  });
});

async function open() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <Review scan={1} tab="similar" />
      </ToastProvider>
    </QueryClientProvider>,
  );
  await screen.findByRole("region", { name: "Group 1 of 2" });
  return userEvent.setup();
}

const card = (name: string) => screen.getByRole("article", { name: new RegExp(`^${name}`) });
const decisions = (index: number) => groups[index]!.members.map((m) => m.decision);

describe("group view", () => {
  it("shows what is needed to choose", async () => {
    await open();
    expect(within(card("a.jpg")).getByText("Best")).toBeInTheDocument();
    expect(within(card("a.jpg")).getByText("RAW")).toBeInTheDocument();
    expect(within(card("a.jpg")).getByText("4000 × 3000")).toBeInTheDocument();
    expect(within(card("b.jpg")).getByText(/estimated/)).toBeInTheDocument();
  });

  it("keeps and deletes the focused photo", async () => {
    const user = await open();
    await user.keyboard("{ArrowRight}d{ArrowRight}k");
    await waitFor(() => expect(decisions(0)).toEqual([null, "delete", "keep"]));
    expect(card("b.jpg")).toHaveAttribute("data-state", "delete");
    expect(await screen.findByText(/^1 marked for deletion/)).toBeInTheDocument();
  });

  it("keeps the best only, then all", async () => {
    const user = await open();
    await user.keyboard("b");
    await waitFor(() => expect(decisions(0)).toEqual(["keep", "delete", "delete"]));
    await user.keyboard("a");
    await waitFor(() => expect(decisions(0)).toEqual(["keep", "keep", "keep"]));
  });

  it("keeps the best in all groups at once, and undoes that in one step", async () => {
    const user = await open();
    await user.keyboard("{ArrowRight}k"); // b.jpg kept by hand, then the group is reviewed
    await user.keyboard("{Enter}");
    await screen.findByRole("region", { name: "Group 2 of 2" });
    await user.click(screen.getByRole("button", { name: "Keep best in all groups…" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/1 photo/)).toBeInTheDocument(); // only group 2
    await user.click(within(dialog).getByRole("checkbox"));
    const confirm = await within(dialog).findByRole("button", { name: "Keep best in 2 groups" });
    await user.click(within(dialog).getByRole("checkbox")); // back to unreviewed groups only
    await within(dialog).findByRole("button", { name: "Keep best in 1 group" });
    expect(confirm).toBeDefined();
    await user.click(within(dialog).getByRole("button", { name: "Keep best in 1 group" }));
    expect(await screen.findByText("All similar groups are reviewed")).toBeInTheDocument();
    expect(decisions(0)).toEqual(["keep", "keep", null]); // the reviewed group kept its choices
    expect(decisions(1)).toEqual(["keep", "delete"]);
    expect(await screen.findByText(/Kept the best photo in 1 group/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Back to the groups" }));
    await user.keyboard("z");
    await waitFor(() => expect(decisions(1)).toEqual([null, null]));
    expect(groups[1]!.reviewed).toBe(false);
    expect(decisions(0)).toEqual(["keep", "keep", null]);
    expect(calls.filter((c) => c.url.endsWith("/restore"))).toHaveLength(1);
  });

  it("works with the mouse", async () => {
    const user = await open();
    await user.click(within(card("c.jpg")).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(decisions(0)).toEqual([null, null, "delete"]));
    await user.click(screen.getByRole("button", { name: "Keep best only" }));
    await waitFor(() => expect(decisions(0)).toEqual(["keep", "delete", "delete"]));
  });

  it("marks reviewed with the suggestions and moves on", async () => {
    const user = await open();
    await user.keyboard("{Enter}");
    await screen.findByRole("region", { name: "Group 2 of 2" });
    await waitFor(() => expect(decisions(0)).toEqual(["keep", null, null]));
    expect(await screen.findByRole("tab", { name: "Similar 1/2" })).toBeInTheDocument();
    await user.keyboard("{Enter}");
    expect(await screen.findByText("All similar groups are reviewed")).toBeInTheDocument();
  });

  it("skips without reviewing", async () => {
    const user = await open();
    await user.keyboard("{ArrowDown}");
    await screen.findByRole("region", { name: "Group 2 of 2" });
    await user.keyboard("{ArrowUp}");
    await screen.findByRole("region", { name: "Group 1 of 2" });
    expect(calls).toEqual([]);
  });

  it("undoes the last decision and returns to its group", async () => {
    const user = await open();
    await user.keyboard("d{Enter}");
    await screen.findByRole("region", { name: "Group 2 of 2" });
    await user.keyboard("z");
    await screen.findByRole("region", { name: "Group 1 of 2" });
    await waitFor(() => expect(groups[0]!.reviewed).toBe(false));
    expect(decisions(0)).toEqual(["delete", null, null]);
    await user.keyboard("z");
    await waitFor(() => expect(decisions(0)).toEqual([null, null, null]));
  });

  it("opens compare, full view and help", async () => {
    const user = await open();
    await user.keyboard("c");
    const compare = screen.getByRole("dialog", { name: "Compare two photos" });
    expect(within(compare).getByText("b.jpg")).toBeInTheDocument(); // the best needs a partner
    await user.keyboard("{ArrowRight}");
    expect(within(compare).getByText("c.jpg")).toBeInTheDocument();
    await user.keyboard("{Escape} ");
    expect(screen.getByRole("dialog", { name: "Full view of a.jpg" })).toBeInTheDocument();
    await user.keyboard("{ArrowRight}d");
    await waitFor(() => expect(decisions(0)).toEqual([null, "delete", null]));
    await user.keyboard("{Escape}?");
    expect(screen.getByRole("dialog", { name: "Keyboard shortcuts" })).toBeInTheDocument();
  });

  it("shows an error and the saved state when a decision is not saved", async () => {
    const user = await open();
    failNext = true;
    await user.keyboard("d");
    expect(await screen.findByRole("alert")).toHaveTextContent("The disk is full");
    await waitFor(() => expect(card("a.jpg")).toHaveAttribute("data-decided", "false"));
  });
});

describe("blurry photos", () => {
  // jsdom has no layout; the grid only draws the rows that fit, so give elements a size.
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(800);
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(1200);
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1200);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(800);
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(
      { width: 1200, height: 800, top: 0, left: 0, right: 1200, bottom: 800, x: 0, y: 0, toJSON: () => ({}) },
    );
  });
  afterEach(() => vi.restoreAllMocks());
  async function openBlurry() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <Review scan={1} tab="blurry" />
        </ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByRole("option", { name: /^blur6\.jpg/ });
    return userEvent.setup();
  }
  const cell = (name: string) => screen.getByRole("option", { name: new RegExp(`^${name}`) });

  it("selects with one click and deselects with another", async () => {
    const user = await openBlurry();
    await user.click(cell("blur6.jpg"));
    await user.click(cell("blur7.jpg"));
    expect(cell("blur6.jpg")).toHaveAttribute("aria-selected", "true");
    expect(cell("blur7.jpg")).toHaveAttribute("aria-selected", "true");
    await user.click(cell("blur6.jpg"));
    expect(cell("blur6.jpg")).toHaveAttribute("aria-selected", "false");
    expect(screen.getByText("1 selected, not marked yet")).toBeInTheDocument();
    expect(calls).toEqual([]); // selecting saves nothing

    await user.click(screen.getByRole("button", { name: "Delete 1 photo" }));
    await waitFor(() => expect(blurry.map((x) => x.decision)).toEqual([null, "delete", null]));
    expect(cell("blur7.jpg")).toHaveAttribute("aria-selected", "false"); // the mark stays, the selection goes
    expect(await screen.findByText(/^1 marked for deletion/)).toBeInTheDocument();
  });

  it("selects a range with Shift and works from the keyboard", async () => {
    const user = await openBlurry();
    await user.click(cell("blur6.jpg"));
    await user.keyboard("{Shift>}");
    await user.click(cell("blur8.jpg"));
    await user.keyboard("{/Shift}");
    expect(screen.getByText("3 selected, not marked yet")).toBeInTheDocument();
    await user.keyboard("{Escape}{ArrowLeft}{Enter}"); // focus was on blur8, the last click
    expect(cell("blur7.jpg")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("1 selected, not marked yet")).toBeInTheDocument();
    await user.keyboard("{ArrowRight}{Enter}k");
    await waitFor(() => expect(blurry.map((x) => x.decision)).toEqual([null, "keep", "keep"]));
  });
});

describe("apply", () => {
  it("asks again when a group would lose every photo", async () => {
    const user = await open();
    await user.keyboard("d{ArrowRight}d{ArrowRight}d");
    await screen.findByText(/^3 marked for deletion/);
    await user.click(screen.getByRole("button", { name: "Apply" }));
    const move = await screen.findByRole("button", { name: "Move 3 files to quarantine" });
    expect(move).toBeDisabled();
    expect(screen.getByText("Nothing is permanently deleted. You can undo from History.")).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: /keep no photo from this group/ }));
    expect(move).toBeEnabled();
  });
});
