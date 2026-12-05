import { t } from '@gimnast/project-i18n';
import { useEffect, useRef, useState } from 'react';
import { api, applicationPath, navigateApplication, getBootstrap, isPreview, loginUrl, logout, type Schemas } from '@gimnast/sdk';
import Commerce from '@gimnast/commerce';
import { data, useLoad, Section } from './ui';
import { Profile, Forms, Workflows, Access, Marketing, Balance, Support } from './User';
import Admin from './Admin';
import './application.css';
export default function App() {
    const authenticated = getBootstrap().status === 'ready' && (getBootstrap() as {
        session: Schemas['Session'];
    }).session.authenticated;
    const [path, setPath] = useState(applicationPath());
    const heading = useRef<HTMLHeadingElement>(null);
    const capabilities = useLoad(async () => authenticated ? data(await api.GET('/api/v1/account/capabilities')).permissions : [], [authenticated]);
    const modules = useLoad(async () => data(await api.GET('/api/v1/modules')).modules);
    const allowed = (permission: string) => capabilities.value?.includes(permission) || false;
    const enabled = (module: string) => modules.value?.some(item => item.id === module && item.enabled) || false;
    const navigate = (next: string) => { navigateApplication(next); setPath(next); };
    useEffect(() => { const pop = () => setPath(applicationPath()); addEventListener('popstate', pop); return () => removeEventListener('popstate', pop); }, []);
    useEffect(() => { heading.current?.focus(); }, [path]);
    const navigation = [['/', t("app.bd3a5be11e2a"), true], ['/profile', t("app.359497aff53e"), enabled('account')], ['/forms', t("app.5590a53a369d"), enabled('forms')],
        ['/workflows', t("app.35e17838db65"), enabled('workflows')], ['/access', t("app.9280ce689fb0"), enabled('access')], ['/support', t("app.f0012086d52e"), enabled('support')],
        ['/marketing', t("app.74124f6703dc"), enabled('marketing')], ['/balance', t("app.bf66030005c2"), enabled('catalog')], ['/catalog', t("app.23e3c7064746"), enabled('catalog')],
        ['/admin', t("app.a4bba03c40fd"), capabilities.value?.some(permission => /^core\.(users|roles|resources|catalog|orders|payments|forms|workflows|access|quotas|marketing|support|jobs|events|broadcast)\./.test(permission))]] as const;
    const link = (href: string, title: string) => <a href={href} aria-current={path === href ? 'page' : undefined} onClick={event => { if (!event.metaKey && !event.ctrlKey) {
        event.preventDefault();
        navigate(href);
    } }}>{title}</a>;
    const shop = /^(\/catalog|\/cart|\/orders|\/products|\/groups|\/inventory)(\/|$)/.test(path);
    const title = navigation.find(item => item[0] === path)?.[1] || (path.startsWith('/admin') ? t("app.a4bba03c40fd") : shop ? t("app.23e3c7064746") : t("app.26b855cc1660"));
    return <div className="gimnast-app"><a href="#application-main" className="app-skip">{t("app.0ebff3642a23")}</a>
    <header className="app-header"><a href="/" onClick={e => { e.preventDefault(); navigate('/'); }} className="app-brand"><span aria-hidden="true">{t("app.7f4fb8f55f34")}</span>{t("app.d1d497c8b6c2")}<small>{t("app.26b855cc1660")}</small></a>
      {authenticated ? <button onClick={() => void logout()} disabled={isPreview}>{t("app.5690c2e63b9d")}</button> : <a href={loginUrl}>{t("app.8fc9ab2eeb38")}</a>}</header>
    <div className="app-layout"><nav className="app-nav" aria-label={t("app.66fd25705d28")}>{navigation.filter(item => item[2]).map(([href, label]) => <span key={href}>{link(href, label)}</span>)}</nav>
      <main id="application-main" className="app-main"><div className="app-eyebrow">{t("app.6df5d2174484")}</div><h1 tabIndex={-1} ref={heading}>{title}</h1>
        {isPreview && <p className="app-preview">{t("app.8b7ed0d0045f")}</p>}{modules.feedback}{capabilities.feedback}
        {!authenticated && !shop ? <Section title={t("app.7c8bdeebac54")}><p>{t("app.f0ff6de2eb6f")}</p><a className="app-button" href={loginUrl}>{t("app.8fc9ab2eeb38")}</a></Section> : <>
          {path === '/' && <><p className="app-lead">{t("app.ddf4b5954b7f")}</p><div className="app-grid">{navigation.filter(item => item[2] && !['/', '/profile', '/admin'].includes(item[0])).map(([href, label]) => <article className="app-card" key={href}><h2>{link(href, label)}</h2><p>{t("app.a29489c32ea5")}</p></article>)}</div></>}
          {path === '/profile' && <Profile />}{path === '/forms' && <Forms />}{path === '/workflows' && <Workflows />}
          {path === '/access' && <Access />}{path === '/marketing' && <Marketing />}{path === '/balance' && <Balance />}
          {path === '/support' && <Support />}{path.startsWith('/admin') && <Admin path={path} navigate={navigate} allowed={allowed}/>}
          {shop && <Commerce embedded/>}
        </>}
      </main></div></div>;
}
