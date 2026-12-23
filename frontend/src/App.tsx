import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import s from "./App.module.css";
import { api } from "./api";
import { History } from "./pages/History";
import { Home } from "./pages/Home";
import { Progress } from "./pages/Progress";
import { Review } from "./pages/Review";
import { Settings } from "./pages/Settings";
import { Summary } from "./pages/Summary";
import { useRoute } from "./router";
import { Banner } from "./ui";

export function App() {
  const route = useRoute();
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, staleTime: Infinity });
  // Remember the open scan, so History and Settings do not lose the way back to it.
  const [scan, setScan] = useState<number | null>(null);
  const current = "scan" in route ? route.scan : null;
  useEffect(() => {
    if (current !== null) setScan(current);
  }, [current]);

  const link = (href: string, label: string, active: boolean) => (
    <a href={href} aria-current={active ? "page" : undefined}>
      {label}
    </a>
  );
  return (
    <div className={s.app}>
      <header className={s.header}>
        <a className={s.brand} href="#/">
          <img src="/icon.svg" alt="" width="22" height="22" />
          PhotoClean
        </a>
        <nav className={s.nav} aria-label="Main">
          {link("#/", "Folders", route.page === "home")}
          {scan !== null && (
            <>
              {link(
                `#/scan/${scan}`,
                "Summary",
                route.page === "summary" || route.page === "progress",
              )}
              {link(`#/scan/${scan}/review`, "Review", route.page === "review")}
            </>
          )}
          {link("#/history", "History", route.page === "history")}
          {link("#/settings", "Settings", route.page === "settings")}
        </nav>
      </header>
      {health.data?.notices.map((n) => (
        <div key={n} className={s.notice}>
          <Banner tone="warn">{n}</Banner>
        </div>
      ))}
      <main className={s.main} data-fill={route.page === "review"}>
        {route.page === "home" && <Home />}
        {route.page === "progress" && <Progress key={route.scan} scan={route.scan} />}
        {route.page === "summary" && <Summary key={route.scan} scan={route.scan} />}
        {route.page === "review" && <Review key={route.scan} scan={route.scan} tab={route.tab} />}
        {route.page === "history" && <History />}
        {route.page === "settings" && <Settings />}
      </main>
    </div>
  );
}
