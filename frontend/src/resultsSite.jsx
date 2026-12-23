/* Standalone context-retrieval results site (GitHub Pages): the results page alone, without the
   Tortoise app around it. Built by `npm run build:results`. */
import React from "react";
import { createRoot } from "react-dom/client";
import ContextRetrieval from "./ContextRetrieval";
import "./style.css";

createRoot(document.getElementById("root")).render(
  <main>
    <ContextRetrieval />
  </main>,
);
