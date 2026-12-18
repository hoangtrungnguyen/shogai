// Parts of the app the server can turn off, read from GET /api/health. Pure functions, tested in
// tests/features.test.ts.
import type { Health } from "./types";

/**
 * About me and the public page (SHOGAI_PUBLIC_PROFILE; the Mac app turns them off). Undefined until the server has
 * answered, so nothing shows and then vanishes; a server from before the flag says nothing and always has them.
 */
export function publicProfile(health: Pick<Health, "public_profile"> | undefined): boolean | undefined {
  if (!health) return undefined;
  return health.public_profile !== false;
}
