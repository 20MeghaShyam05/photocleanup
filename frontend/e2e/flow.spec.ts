import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

/** Scan the generated photos, review a group, apply, undo. */

const shots = process.env.E2E_SHOTS;
const shot = async (page: Page, name: string) => {
  if (shots) await page.screenshot({ path: join(shots, `${name}.png`) });
};

function files(dir: string): string[] {
  return readdirSync(dir, { recursive: true, withFileTypes: true })
    .filter((f) => f.isFile() && !f.parentPath.includes(".photoclean-quarantine"))
    .map((f) => join(f.parentPath, f.name))
    .sort();
}

test("scan, review, apply and undo", async ({ page }) => {
  const root = readFileSync(process.env.E2E_INFO!, "utf-8");
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));

  await page.goto("/?token=e2e-token");
  await expect(page).not.toHaveURL(/token/);
  await page.getByLabel("Folder path").fill(root);
  await page.getByRole("button", { name: "Choose folder" }).click();
  await expect(page.getByRole("dialog").getByRole("button", { name: "camera" })).toBeVisible();
  await shot(page, "01-folders");
  await page.getByRole("button", { name: "Choose this folder" }).click();
  const before = files(root);
  await shot(page, "02-home");
  await page.getByRole("button", { name: "Scan folder" }).click();
  await expect(page.getByRole("heading", { name: "Scanning" })).toBeVisible();
  await page.waitForTimeout(1500);
  await shot(page, "03-progress");
  await expect(page.getByRole("heading", { name: /photos scanned/ })).toBeVisible({ timeout: 60_000 });
  expect(files(root)).toEqual(before); // a scan changes nothing
  await shot(page, "04-summary");

  // Review a near-duplicate group with the keyboard only.
  await page.getByRole("button", { name: "Start review" }).click();
  await expect(page.getByRole("region", { name: /Group 1 of/ })).toBeVisible();
  await page.waitForTimeout(600);
  await shot(page, "05-similar");
  await page.getByRole("tab", { name: /Near-duplicates/ }).click();
  const group = page.getByRole("region", { name: /Group 1 of/ });
  await expect(group).toBeVisible();
  const cards = group.getByRole("article");
  const n = await cards.count();
  await page.keyboard.press("b");
  await expect(page.getByText(`${n - 1} marked for deletion`)).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("k");
  await expect(page.getByText(`${n - 2} marked for deletion`)).toBeVisible();
  await page.waitForTimeout(400);
  await shot(page, "06-near");
  await page.keyboard.press("z");
  await expect(page.getByText(`${n - 1} marked for deletion`)).toBeVisible();

  await page.keyboard.press("c");
  await expect(page.getByRole("dialog", { name: "Compare two photos" })).toBeVisible();
  await page.getByRole("button", { name: "100%" }).click();
  await page.waitForTimeout(500);
  await shot(page, "07-compare");
  const at = await page.getByTestId("compare-pane").evaluateAll((panes) =>
    panes.map((p) => {
      const img = p.querySelector("img")!.getBoundingClientRect();
      const box = p.getBoundingClientRect();
      return (box.x + box.width / 2 - img.x) / img.width;
    }),
  );
  expect(Math.abs(at[0]! - at[1]!)).toBeLessThan(0.01);
  await page.keyboard.press("Escape");
  await page.keyboard.press("Space");
  await expect(page.getByRole("dialog", { name: /Full view/ })).toBeVisible();
  await page.waitForTimeout(400);
  await shot(page, "08-lightbox");
  await page.keyboard.press("Space");

  await page.keyboard.press("Enter");
  await expect(page.getByRole("region", { name: /Group 2 of/ })).toBeVisible();
  await expect(page.getByRole("tab", { name: /Near-duplicates 1\// })).toBeVisible();

  // Other tabs.
  await page.getByRole("tab", { name: /^Duplicates/ }).click();
  await page.getByRole("button", { name: "Show copies" }).first().click();
  await page.waitForTimeout(300);
  await shot(page, "09-duplicates");
  await page.getByRole("tab", { name: /Blurry/ }).click();
  await page.getByRole("slider").fill("30");
  await page.waitForTimeout(300);
  await shot(page, "10-blurry");
  await page.getByRole("tab", { name: /Problems/ }).click();
  await page.waitForTimeout(300);
  await shot(page, "11-problems");

  // Apply.
  await page.getByRole("button", { name: "Apply", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("Nothing is permanently deleted")).toBeVisible();
  await shot(page, "12-apply");
  await dialog.getByRole("button", { name: `Move ${n - 1} files to quarantine` }).click();
  await expect(dialog.getByText(`${n - 1} files moved`)).toBeVisible();
  expect(files(root)).toHaveLength(before.length - (n - 1));
  expect(existsSync(join(root, ".photoclean-quarantine"))).toBe(true);

  // Undo from History brings every file back to its place.
  await dialog.getByRole("button", { name: "Open History" }).click();
  await expect(page.getByTestId("batch")).toHaveCount(1);
  await page.getByRole("button", { name: "Show files" }).click();
  await expect(page.getByRole("button", { name: "Restore" }).first()).toBeVisible();
  await shot(page, "13-history");
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.getByText(`Restored: ${n - 1} files`)).toBeVisible();
  expect(files(root)).toEqual(before);

  // Settings: a threshold change shows its effect before it is saved.
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByLabel("Blurry below this sharpness", { exact: true }).fill("1");
  const blurry = page.getByRole("row", { name: /^Blurry/ }).getByRole("cell");
  await expect(blurry.last()).not.toHaveText((await blurry.first().textContent())!);
  await shot(page, "14-settings");
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByText("Discard changes")).toBeHidden();
  expect(files(root)).toEqual(before);
  expect(errors).toEqual([]);
});

/** Press Tab until the focused control has this name. */
async function tabTo(page: Page, name: RegExp) {
  for (let i = 0; i < 80; i++) {
    const found = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      return el?.getAttribute("aria-label") ?? el?.closest("label")?.textContent ?? el?.textContent ?? "";
    });
    if (name.test(found)) return;
    await page.keyboard.press("Tab");
  }
  throw new Error(`No control named ${name} was reached with Tab`);
}

test("everything can be reviewed with the keyboard alone", async ({ page }) => {
  const root = readFileSync(process.env.E2E_INFO!, "utf-8");
  const before = files(root);
  await page.goto("/?token=e2e-token");
  await tabTo(page, /^Scan again$/); // the settings test changed the results
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: /photos scanned/ })).toBeVisible({ timeout: 60_000 });
  await tabTo(page, /^Start review$/);
  await page.keyboard.press("Enter");
  for (const [tab, label] of [["Similar", "similar"], ["Near-duplicates", "near-duplicate"]] as const) {
    await tabTo(page, new RegExp(`^${tab} `));
    await page.keyboard.press("Enter");
    const total = Number(
      /\/(\d+)/.exec((await page.getByRole("tab", { name: new RegExp(`^${tab} `) }).textContent())!)![1],
    );
    for (let i = 1; i <= total; i++) {
      await expect(page.getByRole("region", { name: `Group ${i} of ${total}` })).toBeVisible();
      await page.keyboard.press(i % 2 ? "b" : "a");
      await page.keyboard.press("Enter");
    }
    await expect(page.getByText(`All ${label} groups are reviewed`)).toBeVisible();
  }
  await tabTo(page, /^Duplicates /);
  await page.keyboard.press("Enter");
  for (let i = 0; i < 4; i++) {
    await tabTo(page, /^Mark reviewed$/);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("tab", { name: `Duplicates ${i + 1}/4` })).toBeVisible();
  }
  await page.evaluate(() => (document.activeElement as HTMLElement).blur());
  await tabTo(page, /^Blurry /);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("option").first()).toBeVisible();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Control+a");
  await page.keyboard.press("d");
  await expect(page.getByRole("tab", { name: /^Blurry (\d+)\/\1$/ })).toBeVisible();
  await tabTo(page, /^Select sharpness/);
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("output")).toHaveText("1");
  await tabTo(page, /^Problems /);
  await page.keyboard.press("Enter");
  await tabTo(page, /^Select all damaged/);
  await page.keyboard.press("Space");
  await tabTo(page, /^Delete 2 files/);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tab", { name: "Problems 2/2" })).toBeVisible();
  await tabTo(page, /^Apply$/);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: /^Move \d+ files/ })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText(/files moved/)).toBeVisible();
  expect(files(root).length).toBeLessThan(before.length);
  await tabTo(page, /^Open History$/);
  await page.keyboard.press("Enter");
  await tabTo(page, /^Undo$/);
  await page.keyboard.press("Enter");
  await expect(page.getByText(/^Restored: \d\d files/)).toBeVisible();
  expect(files(root)).toEqual(before);
});

test("dark mode", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/?token=e2e-token");
  await page.getByRole("button", { name: "Open results" }).click();
  await expect(page.getByRole("heading", { name: /photos scanned/ })).toBeVisible();
  await shot(page, "20-dark-summary");
  await page.getByRole("button", { name: "Start review" }).click();
  await page.waitForTimeout(500);
  await page.getByRole("article").first().hover();
  await shot(page, "21-dark-review");
  await page.getByRole("tab", { name: /Blurry/ }).click();
  await page.waitForTimeout(500);
  await shot(page, "22-dark-blurry");
  await page.keyboard.press("?");
  await shot(page, "23-dark-help");
});

test("the API needs the session cookie", async ({ request }) => {
  expect((await request.get("/api/roots")).status()).toBe(401);
});
