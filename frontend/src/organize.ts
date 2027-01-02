// Sorting a folder into people (Consume ▸ Sort a folder): pure helpers, tested in tests/organize.test.ts.

/** How much of a text file the server reads to see whom it is about (organize.HEAD_CHARS). */
export const HEAD_CHARS = 2000;

export interface PlannedPerson {
  name: string;
  relationship: string;
  aliases: string[];
  /** Someone already in Shōgai; null creates them. */
  slug: string | null;
  files: string[];
}

export interface FolderPlan {
  people: PlannedPerson[];
  left_out: { path: string; reason: string }[];
  /** Shōgai data folders in the picked one: not read. */
  skipped: { path: string; reason: string }[];
}

/** The files of a picked folder by path ("Friends/Lan Anh/trip.txt"), hidden ones (.DS_Store, .git/…) left out. */
export function folderFiles(files: Iterable<File>): Map<string, File> {
  const out = new Map<string, File>();
  for (const file of files) {
    const path = file.webkitRelativePath || file.name;
    if (!path.split("/").some((part) => part.startsWith("."))) out.set(path, file);
  }
  return out;
}

const isText = (path: string) => /\.(txt|md|markdown)$/i.test(path);

/**
 * One person's files in uploads of a sensible size. Notes go first, so that the server sees the contact details of
 * all of them together.
 */
export function uploads(paths: string[], size: (path: string) => number, maxFiles = 50, maxBytes = 200e6): string[][] {
  const out: string[][] = [];
  let bytes = 0;
  for (const path of [...paths.filter(isText), ...paths.filter((p) => !isText(p))]) {
    const last = out.at(-1);
    if (!last || last.length >= maxFiles || bytes + size(path) > maxBytes) {
      out.push([path]);
      bytes = size(path);
    } else {
      last.push(path);
      bytes += size(path);
    }
  }
  return out;
}
