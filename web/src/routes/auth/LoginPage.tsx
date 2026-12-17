import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";
import { ApiError } from "@/lib/api/client";
import { useSession } from "@/lib/auth/session";
import styles from "./LoginPage.module.css";

export function LoginPage() {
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
      setError("请输入 MFA 验证码或恢复码");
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
          setError("验证码错误或已过期");
        } else {
          setMfaRequired(true);
          setError("该账号已启用 MFA，请输入验证码或恢复码");
        }
      } else if (apiErr?.code === "LOGIN_LOCKED") {
        const retryAfter = Number(apiErr.details.retryAfter ?? 0);
        setError(retryAfter > 0
          ? `登录失败次数过多，请 ${retryAfter} 秒后重试`
          : "登录失败次数过多，请稍后重试");
      } else {
        setError(
          apiErr?.status === 401
            ? "账号或密码错误"
            : `登录失败：${err instanceof Error ? err.message : String(err)}`,
        );
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className={styles.card} onSubmit={onSubmit} aria-label="登录">
      <h1 className={styles.title}>PolyOpus</h1>
      <p className={styles.sub}>本地多智能体工作台</p>
      <label className={styles.field}>
        用户名
        <input
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          autoComplete="username"
          autoFocus
          required
        />
      </label>
      <label className={styles.field}>
        密码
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
          MFA 验证码
          <input
            value={mfaCode}
            onChange={(e) => setMfaCode(e.target.value)}
            autoComplete="one-time-code"
            inputMode="numeric"
            placeholder="6 位动态码或恢复码"
            autoFocus
            required
          />
        </label>
      ) : null}
      <p className={styles.err} role={error ? "alert" : undefined}>
        {error ?? ""}
      </p>
      <button type="submit" className={styles.submit} disabled={busy}>
        {busy ? "登录中…" : mfaRequired ? "验证并登录" : "登录"}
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
          使用其他账号
        </button>
      ) : null}
    </form>
  );
}
