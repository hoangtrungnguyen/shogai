/**
 * People and organizations by their ref, which the API uses wherever either can be meant (jobs, search hits, the
 * advisor's focus): a person goes by their slug, an organization by "orgs/<slug>".
 *
 * Keep this module free of runtime imports: its tests run it in Node (`npm test`).
 */
import type { OrgSummary, PersonSummary } from "./types";

const ORGS = "orgs/";

export const orgRef = (slug: string): string => ORGS + slug;

export const isOrg = (ref: string): boolean => ref.startsWith(ORGS);

/** Where it is in the app, and under /api in the API: "/people/an-pham", "/orgs/harbor-labs". */
export const subjectPath = (ref: string): string =>
  isOrg(ref) ? `/orgs/${encodeURIComponent(ref.slice(ORGS.length))}` : `/people/${encodeURIComponent(ref)}`;

/** What a sentence calls them: someone by the last word of their name, an organization by all of it. */
export const shortName = (ref: string, name: string): string =>
  isOrg(ref) ? name : (name.trim().split(/\s+/).pop() ?? name);

/** An organization as the lists of people take one (search, pickers): under its ref, and nobody ranked it. */
export const asPerson = (org: OrgSummary): PersonSummary => ({
  ...org,
  slug: org.ref,
  properties: {
    priority: 4, // DEFAULT_PRIORITY (util.ts)
    follow_up: false,
    phone: null,
    email: null,
    linkedin: null,
    facebook: null,
    instagram: null,
    github: null,
    blog: null,
    related_webs: [],
  },
  open_follow_ups: 0,
  next_follow_up: null,
});
