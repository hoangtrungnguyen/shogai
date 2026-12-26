import { NavLink } from "react-router-dom";

/** The two lists on the Resources page: what you added, and what the scan found in people's notes. */
export function ResourceTabs({ active }: { active: "mine" | "mentioned" }) {
  return (
    <nav className="tabs" aria-label="Resources">
      <NavLink to="/resources" className={() => (active === "mine" ? "active" : "")}>
        My resources
      </NavLink>
      <NavLink to="/resources?tab=mentioned" className={() => (active === "mentioned" ? "active" : "")}>
        Mentioned in notes
      </NavLink>
    </nav>
  );
}
