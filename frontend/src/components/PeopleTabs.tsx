import { NavLink } from "react-router-dom";
import { usePeople } from "../state";

/** The two lists on the People page. */
export function PeopleTabs({ active }: { active: "people" | "orgs" }) {
  const { people, orgs } = usePeople();
  return (
    <nav className="tabs" aria-label="People and organizations">
      <NavLink to="/" className={() => (active === "people" ? "active" : "")}>
        People{people.length > 0 && ` · ${people.length}`}
      </NavLink>
      <NavLink to="/?tab=orgs" className={() => (active === "orgs" ? "active" : "")}>
        Organizations{orgs.length > 0 && ` · ${orgs.length}`}
      </NavLink>
    </nav>
  );
}
