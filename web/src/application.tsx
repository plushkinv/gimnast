import { t } from './i18n';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from '@gimnast/project';
import { initialize, isPreview } from './sdk';
import { ApplicationBoundary } from './platform/ApplicationBoundary';
import { frameCall, isApplicationFrame, navigateApplication, setPreviewPath, setPreviewScenario, previewScenario } from './platform/channel';
export async function mount(element: HTMLElement, signal?: AbortSignal) {
    await initialize();
    if (signal?.aborted)
        return () => { };
    const root = createRoot(element);
    const render = () => root.render(<StrictMode><ApplicationBoundary key={previewScenario()} onFailure={() => { if (isApplicationFrame)
        void frameCall('failed', {}); }}><App /></ApplicationBoundary></StrictMode>);
    render();
    if (isPreview)
        window.addEventListener('gimnast.preview.context', render);
    return () => { window.removeEventListener('gimnast.preview.context', render); root.unmount(); };
}
if (isApplicationFrame || isPreview)
    void mount(document.getElementById('root')!).catch(() => {
        document.getElementById('root')!.textContent = t("shell.3e63e8b75e67");
    });
if (isPreview) {
    window.addEventListener('message', event => {
        if (event.source !== parent || event.origin !== new URL(document.baseURI).origin || event.data?.type !== 'gimnast.preview')
            return;
        const context = event.data.context;
        if (typeof context?.path !== 'string' || !context.path.startsWith('/') || !['light', 'dark'].includes(context.theme))
            return;
        document.documentElement.dataset.theme = context.theme;
        if (typeof context.language === 'string' && /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$/.test(context.language)) {
            document.documentElement.dataset.gimnastLanguage = context.language;
            document.documentElement.lang = context.language;
        }
        document.documentElement.style.colorScheme = context.theme;
        setPreviewPath(context.path);
        setPreviewScenario(typeof context.scenario === 'string' ? context.scenario : '');
    });
    parent.postMessage({ type: 'gimnast.preview.ready' }, '*');
    window.addEventListener('pointerdown', () => parent.postMessage({ type: 'gimnast.preview.interaction' }, '*'));
}
if (isApplicationFrame)
    document.addEventListener('click', event => {
        const link = (event.target as Element)?.closest<HTMLAnchorElement>('a[href]');
        if (!link || event.defaultPrevented || link.getAttribute('href')?.startsWith('#'))
            return;
        const url = new URL(link.href);
        if (url.origin === new URL(document.baseURI).origin && !url.pathname.startsWith('/api/')) {
            event.preventDefault();
            navigateApplication(url.pathname + url.search + url.hash);
        }
        else if (['https:', 'http:'].includes(url.protocol)) {
            event.preventDefault();
            void frameCall('open', { url: url.href }).catch(() => {
                const notice = document.createElement('p');
                notice.setAttribute('role', 'alert');
                notice.textContent = t("shell.b0770629dd37");
                link.after(notice);
            });
        }
    });
