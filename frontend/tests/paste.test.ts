import assert from "node:assert/strict";
import { test } from "node:test";
import { pastedFiles } from "../src/paste.ts";

const body = {};
const field = {}; // a text field on the page
const search = {}; // a text field outside it
const page = { ownerDocument: { body }, contains: (n: unknown) => n === field } as unknown as HTMLElement;
const area = (hovered: boolean) => ({ matches: (s: string) => s === ":hover" && hovered }) as unknown as HTMLElement;
const image = [{ name: "image.png" }] as unknown as FileList;
const paste = (target: unknown, files: FileList | null = image) =>
  ({ target, clipboardData: files && { files } }) as unknown as ClipboardEvent;

test("an image is taken while the pointer is over the area, wherever the focus is", () => {
  for (const target of [body, field, search]) assert.equal(pastedFiles(paste(target), page, area(true)), image);
});

test("away from the area it is taken with the focus on the page or nowhere", () => {
  assert.equal(pastedFiles(paste(body), page, area(false)), image);
  assert.equal(pastedFiles(paste(field), page, area(false)), image);
  assert.equal(pastedFiles(paste(search), page, area(false)), null);
});

test("pasted text is left to the field it goes to", () => {
  assert.equal(pastedFiles(paste(field, [] as unknown as FileList), page, area(true)), null);
  assert.equal(pastedFiles(paste(field, null), page, area(true)), null);
});
