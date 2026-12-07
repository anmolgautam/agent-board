import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./app/app";
import { createFetchAdapter, DataProvider } from "./data";
import { queueReads } from "./data/read-queue";
import { Gallery } from "./gallery";

const root = document.getElementById("root");
if (root === null) throw new Error("missing root");
// One adapter for the whole tab: the data provider and the task source read through the same one.
const adapter = createFetchAdapter(queueReads((...args) => fetch(...args)));
const showGallery = import.meta.env.DEV || import.meta.env.MODE === "gallery";
createRoot(root).render(
  <StrictMode>
    {showGallery && window.location.pathname === "/gallery" ? (
      <Gallery />
    ) : (
      // Live stays off until the SSE track adds a stream endpoint; without one the client only probes a 404.
      <DataProvider adapter={adapter}>
        <App />
      </DataProvider>
    )}
  </StrictMode>,
);
