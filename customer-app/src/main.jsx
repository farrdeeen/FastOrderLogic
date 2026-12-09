import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import "./styles.css";

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/c/sw.js", { scope: "/c/" }).catch(() => {});
}

createRoot(document.getElementById("root")).render(<App />);
