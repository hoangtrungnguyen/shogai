import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, Route, Routes } from "react-router-dom";
import { ConsentDialog } from "./components/ConsentDialog";
import { ModelSetup } from "./components/ModelSetup";
import { QuickFeedback } from "./components/QuickFeedback";
import { UpdateDialog } from "./components/UpdateDialog";
import { FeedbackProvider } from "./feedbackState";
import { publicProfile } from "./features";
import { Sidebar } from "./components/Sidebar";
import { AdvisorPage } from "./pages/AdvisorPage";
import { CirclePage } from "./pages/CirclePage";
import { ConsumePage } from "./pages/ConsumePage";
import { MePage } from "./pages/MePage";
import { ModelsPage } from "./pages/ModelsPage";
import { OrganizePage } from "./pages/OrganizePage";
import { OrgPage } from "./pages/OrgPage";
import { PeoplePage } from "./pages/PeoplePage";
import { PersonPage } from "./pages/PersonPage";
import { RequestsPage } from "./pages/RequestsPage";
import { ResourcePage } from "./pages/ResourcePage";
import { ResourcesPage } from "./pages/ResourcesPage";
import { ReviewPage } from "./pages/ReviewPage";
import { SettingsPage } from "./pages/SettingsPage";
import { UsagePage } from "./pages/UsagePage";
import { AppProvider, usePeople } from "./state";
import { UpdateProvider } from "./updateState";
import "./styles.css";

function NotFound() {
  return (
    <div className="page narrow empty-state">
      <div className="enso" aria-hidden="true" />
      <h2>Nothing here</h2>
      <p>
        <Link to="/">Back to your circle</Link>
      </p>
    </div>
  );
}

/** About me, unless the server has the public profile off (SHOGAI_PUBLIC_PROFILE=off); nothing until it has said. */
function MeRoute() {
  const on = publicProfile(usePeople().health);
  if (on === undefined) return null;
  return on ? <MePage /> : <NotFound />;
}

function App() {
  // The Mac app's model setup screen: undefined until it has decided, so the consent dialog never covers it.
  const [setupOpen, setSetupOpen] = useState<boolean>();
  return (
    <AppProvider>
      <UpdateProvider>
        <FeedbackProvider>
          <div className="app">
            <Sidebar />
            <main className="main">
              <Routes>
                <Route path="/" element={<PeoplePage />} />
                <Route path="/people/:slug" element={<PersonPage />} />
                <Route path="/people/:slug/review" element={<ReviewPage />} />
                <Route path="/orgs/:slug" element={<OrgPage />} />
                <Route path="/orgs/:slug/review" element={<ReviewPage org />} />
                <Route path="/circle" element={<CirclePage />} />
                <Route path="/consume" element={<ConsumePage />} />
                <Route path="/consume/folder" element={<OrganizePage />} />
                <Route path="/advisor" element={<AdvisorPage />} />
                <Route path="/resources" element={<ResourcesPage />} />
                <Route path="/resources/:slug" element={<ResourcePage />} />
                <Route path="/me" element={<MeRoute />} />
                <Route path="/requests" element={<RequestsPage />} />
                <Route path="/usage" element={<UsagePage />} />
                <Route path="/models" element={<ModelsPage />} />
                <Route path="/settings" element={<SettingsPage />} />
                <Route path="*" element={<NotFound />} />
              </Routes>
            </main>
          </div>
          <ModelSetup onVisibleChange={setSetupOpen} />
          <ConsentDialog blocked={setupOpen !== false} />
          <QuickFeedback />
          <UpdateDialog />
        </FeedbackProvider>
      </UpdateProvider>
    </AppProvider>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <App />
    </BrowserRouter>
  </StrictMode>,
);
