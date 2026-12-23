import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, Route, Routes } from "react-router-dom";
import { ModelSetup } from "./components/ModelSetup";
import { Sidebar } from "./components/Sidebar";
import { AdvisorPage } from "./pages/AdvisorPage";
import { CirclePage } from "./pages/CirclePage";
import { ConsumePage } from "./pages/ConsumePage";
import { MePage } from "./pages/MePage";
import { ModelsPage } from "./pages/ModelsPage";
import { PeoplePage } from "./pages/PeoplePage";
import { PersonPage } from "./pages/PersonPage";
import { RequestsPage } from "./pages/RequestsPage";
import { ResourcePage } from "./pages/ResourcePage";
import { ResourcesPage } from "./pages/ResourcesPage";
import { ReviewPage } from "./pages/ReviewPage";
import { UsagePage } from "./pages/UsagePage";
import { AppProvider } from "./state";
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

function App() {
  return (
    <AppProvider>
      <div className="app">
        <Sidebar />
        <main className="main">
          <Routes>
            <Route path="/" element={<PeoplePage />} />
            <Route path="/people/:slug" element={<PersonPage />} />
            <Route path="/people/:slug/review" element={<ReviewPage />} />
            <Route path="/circle" element={<CirclePage />} />
            <Route path="/consume" element={<ConsumePage />} />
            <Route path="/advisor" element={<AdvisorPage />} />
            <Route path="/resources" element={<ResourcesPage />} />
            <Route path="/resources/:slug" element={<ResourcePage />} />
            <Route path="/me" element={<MePage />} />
            <Route path="/requests" element={<RequestsPage />} />
            <Route path="/usage" element={<UsagePage />} />
            <Route path="/models" element={<ModelsPage />} />
            <Route path="*" element={<NotFound />} />
          </Routes>
        </main>
      </div>
      <ModelSetup />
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
