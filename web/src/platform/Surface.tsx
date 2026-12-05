import { t } from '../i18n';
import { useEffect, useRef, useState } from 'react';
import type { Session } from '../sdk';
import { serveApplication } from './channel';
import { AdminPreview } from './preview/AdminPreview';
import { Failure } from './components/Forms';
import { initialTheme } from './environment';
export function Surface({ session }: {
    session: Session;
}) {
    const [publication, setPublication] = useState(document.documentElement.dataset.gimnastPublication);
    const [failure, setFailure] = useState<unknown>(), [attempt, retry] = useState(0);
    const [theme, setTheme] = useState(initialTheme);
    useEffect(() => {
        const update = () => setTheme(initialTheme());
        window.addEventListener('gimnast:appearance', update);
        return () => window.removeEventListener('gimnast:appearance', update);
    }, []);
    const element = useRef<HTMLDivElement>(null), frame = useRef<HTMLIFrameElement>(null);
    const isolated = Boolean(session.editor_allowed && session.account_id);
    useEffect(() => {
        let active = true, cleanup: (() => void) | undefined;
        const controller = new AbortController();
        setFailure(undefined);
        if (!isolated) {
            void import('../application').then(module => module.mount(element.current!, controller.signal))
                .then(stop => { if (active)
                cleanup = stop;
            else
                stop(); }, error => { if (active)
                setFailure(error); });
            return () => { active = false; controller.abort(); cleanup?.(); };
        }
        if (!publication)
            return;
        const timeout = setTimeout(() => setFailure(new Error('Application frame unavailable')), 20000);
        const receive = (event: MessageEvent) => {
            if (event.source !== frame.current?.contentWindow || event.origin !== 'null' || event.data?.type !== 'gimnast.application.ready')
                return;
            clearTimeout(timeout);
            cleanup?.();
            const channel = new MessageChannel();
            cleanup = serveApplication(channel.port1, session, () => setFailure(new Error('Application failed')), path => { history.pushState(null, '', path); });
            const prefix = 'gimnast.application.' + session.account_id + '.';
            const storage = Object.fromEntries(Object.keys(sessionStorage).filter(key => key.startsWith(prefix)).map(key => [key.slice(prefix.length), sessionStorage.getItem(key)!]));
            frame.current!.contentWindow!.postMessage({ type: 'gimnast.application.connect', context: {
                    session: { ...session, csrf_token: null, editor_allowed: false }, path: location.pathname, storage,
                } }, '*', [channel.port2]);
        };
        window.addEventListener('message', receive);
        return () => { active = false; clearTimeout(timeout); cleanup?.(); window.removeEventListener('message', receive); };
    }, [isolated, publication, attempt, session.account_id, session.csrf_token]);
    return <div className={isolated ? 'system-frame-shell system-ui' : undefined} data-theme={theme}>
    <div className="system-application"><div className="system-ui"><Failure error={failure} retry={() => retry(value => value + 1)}/></div>
      {isolated ? publication && <iframe key={publication + attempt} ref={frame} src={'/__ui__/' + publication + '/application.html'} sandbox="allow-scripts allow-forms" title={t("shell.26b855cc1660")} referrerPolicy="no-referrer"/> : <div ref={element}/>}
    </div>
    {isolated && <div className="admin-review-slot"><AdminPreview account={session.account_id!} onPublication={setPublication}/></div>}
  </div>;
}
