import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";
import { ApiError } from "@/lib/api/client";
import { useSession } from "@/lib/auth/session";
import { t, useLocale } from "@/lib/i18n";
import styles from "./LoginPage.module.css";

export function LoginPage() {
  useLocale();
  const { status, login } = useSession();
  const navigate = useNavigate();
  const location = useLocation();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [mfaCode, setMfaCode] = useState("");
  const [mfaRequired, setMfaRequired] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const from =
    (location.state as { from?: string } | null)?.from?.startsWith("/") === true
      ? (location.state as { from: string }).from
      : "/chat";

  if (status === "authed") return <Navigate to={from} replace />;

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    const code = mfaCode.trim();
    if (mfaRequired && !code) {
      setError(t("login.errMfaRequired"));
      return;
    }
    setBusy(true);
    try {
      await login(username, password, mfaRequired ? code : undefined);
      navigate(from, { replace: true });
    } catch (err) {
      const apiErr = err instanceof ApiError ? err : null;
      if (apiErr?.status === 401 && apiErr.details.mfaRequired === true) {
        if (mfaRequired) {
          setError(t("login.errMfaInvalid"));
        } else {
          setMfaRequired(true);
          setError(t("login.errMfaPrompt"));
        }
      } else if (apiErr?.code === "LOGIN_LOCKED") {
        const retryAfter = Number(apiErr.details.retryAfter ?? 0);
        setError(retryAfter > 0
          ? t("login.errLocked", undefined, { seconds: retryAfter })
          : t("login.errLockedNoSeconds"));
      } else {
        setError(
          apiErr?.status === 401
            ? t("login.errCredentials")
            : t("login.errGeneric", undefined, {
              message: err instanceof Error ? err.message : String(err),
            }),
        );
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className={styles.main}>
      <form className={styles.card} onSubmit={onSubmit} aria-label={t("login.formLabel")}>
      <h1 className={styles.title}>{t("login.title")}</h1>
      <p className={styles.sub}>{t("login.subtitle")}</p>
      <label className={styles.field}>
        {t("login.username")}
        <input
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          autoComplete="username"
          autoFocus
          required
        />
      </label>
      <label className={styles.field}>
        {t("login.password")}
        <input
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="current-password"
          required
        />
      </label>
      {mfaRequired ? (
        <label className={styles.field}>
          {t("login.mfa")}
          <input
            value={mfaCode}
            onChange={(e) => setMfaCode(e.target.value)}
            autoComplete="one-time-code"
            inputMode="numeric"
            placeholder={t("login.mfaPlaceholder")}
            autoFocus
            required
          />
        </label>
      ) : null}
      <p className={styles.err} role={error ? "alert" : undefined}>
        {error ?? ""}
      </p>
      <button type="submit" className={styles.submit} disabled={busy}>
        {busy ? t("login.submitting") : mfaRequired ? t("login.verify") : t("login.submit")}
      </button>
      {mfaRequired ? (
        <button
          type="button"
          className={styles.switchAccount}
          onClick={() => {
            setMfaRequired(false);
            setMfaCode("");
            setError(null);
          }}
        >
          {t("login.switchAccount")}
        </button>
      ) : null}
      </form>
    </main>
  );
}
