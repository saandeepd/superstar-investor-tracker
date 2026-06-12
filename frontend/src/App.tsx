import { useState } from "react";

import { AnalysisView } from "./views/AnalysisView";
import { CollectionView } from "./views/CollectionView";
import { DataView } from "./views/DataView";
import { SettingsView } from "./views/SettingsView";

// The four top-level views of the Web_UI. All four are now implemented:
// Collection (15.2), Data (15.3), Analysis (15.4), and Settings (15.5).
type ViewKey = "collection" | "data" | "analysis" | "settings";

interface NavItem {
  key: ViewKey;
  label: string;
}

const NAV_ITEMS: NavItem[] = [
  { key: "collection", label: "Collection" },
  { key: "data", label: "Data" },
  { key: "analysis", label: "Analysis" },
  { key: "settings", label: "Settings" },
];

function renderView(view: ViewKey) {
  switch (view) {
    case "collection":
      return <CollectionView />;
    case "data":
      return <DataView />;
    case "analysis":
      return <AnalysisView />;
    case "settings":
      return <SettingsView />;
  }
}

export function App() {
  const [activeView, setActiveView] = useState<ViewKey>("collection");

  return (
    <div className="app-shell">
      <header className="app-header">
        <h1>Superstar Investor Tracker</h1>
      </header>
      <nav className="app-nav" aria-label="Primary">
        {NAV_ITEMS.map((item) => (
          <button
            key={item.key}
            type="button"
            className={item.key === activeView ? "nav-button active" : "nav-button"}
            aria-current={item.key === activeView ? "page" : undefined}
            onClick={() => setActiveView(item.key)}
          >
            {item.label}
          </button>
        ))}
      </nav>
      <main className="app-main">{renderView(activeView)}</main>
    </div>
  );
}
