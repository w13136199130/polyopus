import { Link, useNavigate } from "react-router";
import { Button } from "@/components/ui";
import { t, useLocale } from "@/lib/i18n";
import styles from "./ErrorPage.module.css";

type Code = 403 | 404 | 409 | 500;

const META_KEYS: Record<Code, { title: string; body: string }> = {
  403: { title: "page.error.title403", body: "page.error.body403" },
  404: { title: "page.error.title404", body: "page.error.body404" },
  409: { title: "page.error.title409", body: "page.error.body409" },
  500: { title: "page.error.title500", body: "page.error.body500" },
};

export function ErrorPage({
  code,
  detail,
}: {
  code: Code;
  detail?: string;
}) {
  const navigate = useNavigate();
  const locale = useLocale();
  const meta = {
    title: t(META_KEYS[code].title as "page.error.title404", locale),
    body: t(META_KEYS[code].body as "page.error.body404", locale),
  };
  return (
    <div className={styles.wrap} role="alert" data-testid={`error-page-${code}`}>
      <section className={styles.card}>
        <span className={styles.code}>{code}</span>
        <h1>{meta.title}</h1>
        <p>{detail || meta.body}</p>
        <div className={styles.actions}>
          {code === 500 || code === 409 ? (
            <Button size="sm" onClick={() => window.location.reload()}>
              {t("page.error.refresh", locale)}
            </Button>
          ) : null}
          <Button size="sm" variant="secondary" onClick={() => navigate(-1)}>
            {t("page.error.back", locale)}
          </Button>
          <Link to="/chat" className={styles.home}>{t("page.error.home", locale)}</Link>
        </div>
      </section>
    </div>
  );
}
