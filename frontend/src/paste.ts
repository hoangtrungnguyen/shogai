/**
 * The files a paste brings to a page's file area, or null when the paste is not meant for it.
 *
 * ⌘V goes to whatever has the focus, and to the document's body when nothing has. So a paste is the area's when the
 * pointer is over the area (nothing to click first), when the focus is on the page, or when it is nowhere. With the
 * focus elsewhere, such as in a dialog or the sidebar's search, it is left alone.
 */
export function pastedFiles(
  e: Pick<ClipboardEvent, "target" | "clipboardData">,
  page: HTMLElement | null,
  area: HTMLElement | null,
): FileList | null {
  const files = e.clipboardData?.files;
  if (!files?.length || !page) return null;
  const forArea = area?.matches(":hover") || e.target === page.ownerDocument.body || page.contains(e.target as Node | null);
  return forArea ? files : null;
}
