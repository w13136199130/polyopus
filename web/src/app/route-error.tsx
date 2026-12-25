import { useRouteError } from "react-router";
import { useSharedUiT } from "@/lib/sharedUiI18n";
import { ErrorPage } from "@/routes/ErrorPage";

/** Route-level crash surface (createBrowserRouter errorElement). */
export function RouteError() {
  const t = useSharedUiT();
  const error = useRouteError();
  const message =
    error instanceof Error ? error.message : String(error ?? t("未知错误"));
  return <ErrorPage code={500} detail={message} />;
}
