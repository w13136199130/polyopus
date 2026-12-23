/** O-25: hide admin entries whose backend reports supported:false. */

type AppTabKey =
  | "env" | "observability" | "backup" | "https"
  | "captcha" | "passkeys" | "appconfig" | "updates";

type SecurityTabKey =
  | "approval" | "files" | "pii" | "command" | "skill" | "audit";

export interface AppTabSupport {
  observability: { supported?: boolean };
  https?: { supported: boolean };
  captcha: { supported?: boolean };
  passkeys: { supported?: boolean };
  update: { supported?: boolean };
}

export function appTabVisible(
  key: AppTabKey,
  snapshot?: AppTabSupport,
): boolean {
  if (!snapshot) return key === "env" || key === "backup" || key === "appconfig";
  switch (key) {
    case "observability":
      return snapshot.observability.supported === true;
    case "https":
      return snapshot.https?.supported === true;
    case "captcha":
      return snapshot.captcha.supported === true;
    case "passkeys":
      return snapshot.passkeys.supported === true;
    case "updates":
      return snapshot.update.supported === true;
    default:
      return true;
  }
}

export interface SecurityTabSupport {
  security: { skillScan: { supported?: boolean } };
}

export function securityTabVisible(
  key: SecurityTabKey,
  snapshot: SecurityTabSupport | undefined,
  canAudit: boolean,
): boolean {
  if (key === "audit") return canAudit;
  if (key === "skill") return snapshot?.security.skillScan.supported === true;
  return true;
}
