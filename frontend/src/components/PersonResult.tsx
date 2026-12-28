import type { PersonHit } from "../search";
import { isOrg } from "../subjects";
import type { PersonSummary } from "../types";
import { DEFAULT_PRIORITY } from "../util";
import { Avatar } from "./Avatar";
import { Highlight } from "./Highlight";
import { Icon } from "./Icon";

/** A person listed without a search (recent people, everyone). */
export const asHit = (person: PersonSummary): PersonHit => ({ person, score: 0, field: "name", ranges: [] });

/** One row of search results: avatar, name (matched part marked), the alias that matched or the relationship. Also for
 * an organization (subjects.asPerson). */
export function PersonResult({ hit, avatar = 28 }: { hit: PersonHit; avatar?: number }) {
  const p = hit.person;
  const byAlias = hit.field === "alias" && hit.alias;
  const detail = p.relationship || p.tags.slice(0, 3).join(", ");
  return (
    <>
      <Avatar person={p} size={avatar} />
      <span className="pr-text min0">
        <span className="pr-name truncate">
          <Highlight text={p.name} ranges={byAlias ? [] : hit.ranges} />
        </span>
        {(byAlias || detail) && (
          <span className="pr-sub truncate">
            {byAlias && (
              <>
                aka <Highlight text={hit.alias!} ranges={hit.ranges} />
                {detail && " · "}
              </>
            )}
            {detail}
          </span>
        )}
      </span>
      {isOrg(p.slug) && (
        <span className="pr-kind" title="Organization">
          <Icon name="org" size={15} />
        </span>
      )}
      {p.properties.priority < DEFAULT_PRIORITY && (
        <span className="prio" title="Priority (1 = highest)">
          P{p.properties.priority}
        </span>
      )}
      {p.properties.follow_up && (
        <span className="follow on" title="Follow up">
          <Icon name="flag" size={12} />
        </span>
      )}
    </>
  );
}
