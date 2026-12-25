import type { ReactNode } from "react";
import { hasPermission, useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { t, useLocale } from "@/lib/i18n";
import { ErrorPage } from "./ErrorPage";

export function RequirePermission({
  permission,
  anyOf,
  children,
}: {
  permission?: string;
  /** Any one of these permissions is enough (e.g. source OR connector). */
  anyOf?: string[];
  children: ReactNode;
}) {
  const locale = useLocale();
  const can = useCan(permission ?? "");
  const { user } = useSession();
  const allowed = anyOf
    ? anyOf.some((item) => hasPermission(user, item))
    : can;
  if (!allowed) {
    const names = anyOf?.join(locale === "en-US" ? " or " : " 或 ") ?? permission ?? "";
    return (
      <ErrorPage
        code={403}
        detail={t("page.error.requiredPermission", locale, { permission: names })}
      />
    );
  }
  return <>{children}</>;
}
