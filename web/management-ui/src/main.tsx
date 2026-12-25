import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { ThemeProvider, applyThemeToDocument } from "./theme";
import "./styles.css";

applyThemeToDocument();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ThemeProvider>
      <App />
    </ThemeProvider>
  </React.StrictMode>,
);
