// Sorting a folder into people (src/organize.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { folderFiles, uploads } from "../src/organize.ts";

const file = (webkitRelativePath: string) => ({ name: webkitRelativePath.split("/").at(-1), webkitRelativePath }) as File;

describe("folderFiles", () => {
  it("keeps paths and leaves hidden files out", () => {
    const files = folderFiles([file("S/Lan/a.jpg"), file("S/.DS_Store"), file("S/.git/config"), file("S/b.txt")]);
    assert.deepEqual([...files.keys()], ["S/Lan/a.jpg", "S/b.txt"]);
  });
});

describe("uploads", () => {
  it("sends the notes first, in batches by count and size", () => {
    const size = (p: string) => (p.endsWith(".mov") ? 150 : 10);
    assert.deepEqual(uploads(["1.mov", "2.jpg", "a.md", "3.mov", "b.TXT"], size, 3, 200), [
      ["a.md", "b.TXT", "1.mov"],
      ["2.jpg", "3.mov"],
    ]);
  });

  it("sends a file over the limit by itself", () => {
    assert.deepEqual(uploads(["1.mov", "2.mov"], () => 500, 50, 200), [["1.mov"], ["2.mov"]]);
    assert.deepEqual(uploads([], () => 0), []);
  });
});
