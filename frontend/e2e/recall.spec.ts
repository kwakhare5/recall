import { expect, test, type Page } from "@playwright/test";

async function addNoteAndSave(page: Page, noteText: string, expectedClaim: string) {
  await page.getByRole("button", { name: /add thread/i }).click();
  await expect(page.getByRole("heading", { name: "add a thread" })).toBeVisible();
  await page.locator("textarea").fill(noteText);
  await page.getByRole("button", { name: /extract facts/i }).click();
  await expect(page.getByText(expectedClaim)).toBeVisible();
  await page.getByRole("button", { name: /\+ save 1 fact/i }).click();
  await expect(page.getByRole("button", { name: new RegExp(expectedClaim, "i") })).toBeVisible();
}

test("core Recall flow: create, ingest/commit, proof highlight, conflict, kill/edit/undo, search, reload", async ({
  page,
}) => {
  await page.goto("/app");

  // 1. Create a card.
  await page.getByPlaceholder("card name (e.g. auth rewrite)").fill("auth rewrite");
  await page.getByPlaceholder("optional short description").fill("session rules");
  await page.getByRole("button", { name: "new card" }).last().click();
  await expect(page.getByRole("heading", { name: "auth rewrite" })).toBeVisible();
  await expect(page).toHaveURL(/view=card/);

  // 2. Paste note -> SSE ingest -> signed commit.
  await addNoteAndSave(
    page,
    "Team agreed today. Use session cookies. Keep sessions revocable.",
    "Use session cookies"
  );

  // 3. Open Source proof, confirm verbatim <mark> highlight, and verify URL reload persistence.
  await page.getByRole("button", { name: "Use session cookies" }).first().click();
  await expect(page.getByText("pulled from this source")).toBeVisible();
  await expect(page.locator("mark")).toHaveText("Use session cookies.");
  await expect(page).toHaveURL(/card=.+&view=source&fact=.+/);

  const proofUrl = page.url();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Use session cookies" })).toBeVisible();
  await expect(page.locator("mark")).toHaveText("Use session cookies.");
  expect(page.url()).toBe(proofUrl);

  // Go back to card view.
  await page.getByRole("button", { name: "auth rewrite" }).click();
  await expect(page.getByRole("heading", { name: "auth rewrite" })).toBeVisible();

  // 4. Add clashing note -> conflict appears -> resolve conflict.
  await addNoteAndSave(
    page,
    "Later thread. Use stateless JWT tokens. No server store.",
    "Use stateless JWT tokens"
  );
  await expect(page.getByText("these two live claims clash")).toBeVisible();
  const conflictKeepButtons = page.getByRole("button", { name: "keep this" });
  await expect(conflictKeepButtons).toHaveCount(2);
  await conflictKeepButtons.first().click();
  await expect(page.getByText("these two live claims clash")).toBeHidden();
  await expect(page.getByText(/picked by you/)).toBeVisible();

  // 5. Add deploy fact -> open proof -> append-only edit -> reload shows replacement.
  await addNoteAndSave(
    page,
    "Release plan. Deploy on Tuesdays. Avoid Friday deploys.",
    "Deploy on Tuesdays"
  );
  await page.getByRole("button", { name: "Deploy on Tuesdays" }).first().click();
  await page.getByRole("button", { name: "edit", exact: true }).click();
  await page.getByLabel("updated claim").fill("Deploy on Wednesdays");
  await page.getByLabel("lane (optional)").fill("release");
  await page.getByRole("button", { name: "save", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Deploy on Wednesdays" })).toBeVisible();
  await expect(page.getByText("replaces")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Deploy on Wednesdays" })).toBeVisible();

  // 6. Manual retract (kill) on the edited replacement fact (verify no dead undo button).
  await expect(page.getByRole("button", { name: "undo", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "retract", exact: true }).click();
  await page.getByLabel("retraction reason (optional)").fill("freeze active");
  await page.getByRole("button", { name: "mark dead", exact: true }).click();
  await expect(page.getByText(/retracted by you · freeze active/)).toBeVisible();

  // 7. Add cache fact (AI created) -> open proof -> undo marks it dead without deleting.
  await page.getByRole("button", { name: "auth rewrite" }).click();
  await page.getByRole("button", { name: "lineage", exact: true }).click();
  await expect(page).toHaveURL(/view=lineage/);
  await page.reload();
  await expect(page).toHaveURL(/view=lineage/);
  await page.getByRole("button", { name: "card", exact: true }).click();
  await addNoteAndSave(
    page,
    "Performance note. Cache responses in Redis. TTL 5 minutes.",
    "Cache responses in Redis"
  );
  await page.getByRole("button", { name: "Cache responses in Redis" }).first().click();
  await page.getByRole("button", { name: "undo", exact: true }).click();
  await expect(page.getByText(/undone by you/)).toBeVisible();
  await expect(page.getByRole("button", { name: "undo", exact: true })).toHaveCount(0);

  // 8. Go home and run cross-card search -> click matching fact -> opens Source proof.
  await page.getByRole("button", { name: /recall/i }).first().click();
  const searchInput = page.getByPlaceholder("search a project or topic");
  await searchInput.fill("Wednesdays");
  await expect(page.getByRole("heading", { name: "matching facts" })).toBeVisible();
  await page.getByRole("button", { name: /Deploy on Wednesdays/i }).click();
  await expect(page.getByRole("heading", { name: "Deploy on Wednesdays" })).toBeVisible();
  await expect(page).toHaveURL(/view=source&fact=.+/);
});
