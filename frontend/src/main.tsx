import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { ApiError } from "./api";
import "./global.css";
import { toastBus, ToastProvider } from "./ui";

const client = new QueryClient({
  queryCache: new QueryCache({
    onError: (err) => toastBus.dispatchEvent(new CustomEvent("error", { detail: err.message })),
  }),
  defaultOptions: {
    queries: {
      staleTime: 2000,
      refetchOnWindowFocus: "always", // another tab may have changed decisions
      retry: (n, err) => n < 1 && !(err instanceof ApiError && err.status >= 400),
    },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <ToastProvider>
        <App />
      </ToastProvider>
    </QueryClientProvider>
  </StrictMode>,
);
