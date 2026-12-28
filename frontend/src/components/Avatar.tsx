import { useState } from "react";
import { imageUrl } from "../api";
import { isOrg } from "../subjects";
import { initials, inkColor } from "../util";

interface Props {
  /** A person, or an organization, whose logo is square. */
  person: { slug: string; ref?: string; name: string; avatar: string | null };
  size?: number;
}

export function Avatar({ person, size = 40 }: Props) {
  const [broken, setBroken] = useState(false);
  const ref = person.ref ?? person.slug;
  const cls = `avatar${isOrg(ref) ? " org" : ""}`;
  const style = { width: size, height: size, fontSize: Math.round(size * 0.38) };
  if (person.avatar && !broken) {
    return (
      <img
        className={cls}
        src={imageUrl(ref, person.avatar)}
        style={style}
        alt=""
        onError={() => setBroken(true)}
      />
    );
  }
  return (
    <span className={`${cls} mono`} style={{ ...style, ["--avatar-ink" as string]: inkColor(person.name) }} aria-hidden="true">
      {initials(person.name)}
    </span>
  );
}
