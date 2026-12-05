import { t } from './i18n';
import { StrictMode, useEffect, useState, useSyncExternalStore } from 'react';
import { createRoot } from 'react-dom/client';
import { getBootstrap, getSession, initialize, isPreview, loginUrl, request, subscribeBootstrap } from './sdk';
import { Surface } from './platform/Surface';
import { AdminPreview } from './platform/preview/AdminPreview';
import { AccountAccess } from './authentication';
import { observeEnvironment } from './platform/environment';
import './shell.css';
import './platform/system.css';
function Shell() {
    const bootstrap = useSyncExternalStore(subscribeBootstrap, getBootstrap);
    const [error, setError] = useState('');
    const [health, setHealth] = useState<{
        infrastructure_ready: boolean;
        project_exists: boolean;
        published: string | null;
    }>();
    const service = location.pathname.startsWith('/__gimnast__');
    const accountPage = location.pathname === '/__gimnast__/account';
    useEffect(() => {
        void initialize().catch(() => { });
        window.Telegram?.WebApp.ready();
        if (service && !accountPage)
            request<typeof health>('health').then(setHealth).catch(() => setError(t("shell.e18a85677118")));
        return observeEnvironment();
    }, []);
    useEffect(() => {
        if (isPreview || bootstrap.status !== 'ready')
            return;
        const timer = setInterval(() => { void getSession().catch(() => { }); }, 15000);
        return () => clearInterval(timer);
    }, [bootstrap.status]);
    if (bootstrap.status === 'pending')
        return <p className="gimnast-notice" role="status">{t("shell.e2449ea8e46e")}</p>;
    if (bootstrap.status === 'error')
        return <p className="gimnast-notice" role="alert">{t("shell.49573e134d63")}</p>;
    const session = bootstrap.session;
    return <>
    {error && <p className="gimnast-notice" role="alert">{error}</p>}
    {accountPage ? <AccountAccess key={session.account_id || 'anonymous'} session={session}/> : service ? <main className="gimnast-service"><h1>{t("shell.737b293f129b")}</h1>
      <p>{health?.project_exists ? t("shell.84a6a36ea067") : t("shell.09509996cce4")}</p>
      <p>{health?.infrastructure_ready ? t("shell.9ba49b62e587") : t("shell.1385f1737b7a")}</p>
      <a href={loginUrl}>{session.authenticated ? t("shell.b263deaaa324") : t("shell.8fc9ab2eeb38")}</a>
      {session.authenticated && !session.editor_allowed && <p>{t("shell.5d6937337457")}</p>}
    </main> : <Surface key={session.account_id || 'anonymous'} session={session}/>}
    {service && session.editor_allowed && session.account_id && <div className="system-ui admin-review-slot"><AdminPreview key={session.account_id} account={session.account_id} onPublication={() => { }}/></div>}
  </>;
}
createRoot(document.getElementById('root')!).render(<StrictMode><Shell /></StrictMode>);
