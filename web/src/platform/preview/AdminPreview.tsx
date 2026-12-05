import { t } from '../../i18n';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { Check, ChevronDown, Settings } from 'lucide-react';
import { Button } from '../components/Ui';
import { Field } from '../components/Forms';
import { initialTheme } from '../environment';
import { request, getLanguage } from '../../sdk';
import { AdminEditor, EditorIcon } from './AdminEditor';
import { useAdminEditor, type CandidatePreview, type Viewed } from './useAdminEditor';
type Panel = 'cabinet' | 'preview' | 'editor' | 'settings';
export function AdminPreview({ account, onPublication }: {
    account: number;
    onPublication: (id: string) => void;
}) {
    const [panel, setPanel] = useState<Panel>('cabinet'), [pending, setPending] = useState(false);
    const [candidate, setCandidate] = useState<CandidatePreview>();
    const [viewNotice, setViewNotice] = useState(''), [viewError, setViewError] = useState('');
    const [context, setContext] = useState<Viewed>({ candidate_id: null, target: '', path: location.pathname, scenario: '', theme: initialTheme() });
    const viewed = useRef(context);
    viewed.current = context;
    const frame = useRef<HTMLIFrameElement>(null), dialog = useRef<HTMLDialogElement>(null);
    const launch = useRef<HTMLDivElement>(null), fileInput = useRef<HTMLInputElement>(null);
    const closing = useRef(false), started = useRef(false);
    const open = panel !== 'cabinet';
    function select(update: Partial<Viewed>) { setContext(value => ({ ...value, ...update })); }
    function showCandidate(value: CandidatePreview) {
        setCandidate(value);
        select({ candidate_id: value.id });
        setViewError('');
    }
    const editor = useAdminEditor({ account, visible: panel === 'editor', viewed: context, onCandidate: showCandidate });
    const pages = editor.state?.navigation.pages || [], scenarios = editor.state?.navigation.scenarios || [];
    useEffect(() => {
        if (pages.length && !pages.some(page => page.id === context.target)) {
            const page = pages.find(page => page.path === context.path) || pages[0];
            select({ target: page.id, path: page.path });
            if (context.target)
                setViewNotice(t("shell.bbe0171b5af2"));
        }
    }, [editor.state?.revision]);
    useEffect(() => { if (editor.state?.publication_verified && editor.state.published)
        onPublication(editor.state.published); }, [editor.state?.published]);
    function activate(next: 'preview' | 'editor' | 'settings') {
        if (closing.current)
            return;
        if (!open) {
            const page = pages.find(item => item.path === location.pathname);
            if (page)
                select({ target: page.id, path: page.path });
        }
        started.current = true;
        flushSync(() => setPanel(next));
    }
    function close() {
        if (pending)
            return;
        closing.current = true;
        setPanel('cabinet');
        requestAnimationFrame(() => { launch.current?.querySelector<HTMLButtonElement>('[role="switch"]')?.focus({ preventScroll: true }); closing.current = false; });
    }
    useLayoutEffect(() => {
        if (!open) {
            dialog.current?.close();
            return;
        }
        dialog.current?.showModal();
        const previous = document.body.style.overflow;
        document.body.style.overflow = 'hidden';
        const viewport = () => {
            dialog.current?.style.setProperty('--admin-viewport-height', `${window.visualViewport?.height ?? window.innerHeight}px`);
            dialog.current?.style.setProperty('--admin-viewport-top', `${window.visualViewport?.offsetTop ?? 0}px`);
        };
        viewport();
        window.visualViewport?.addEventListener('resize', viewport);
        window.visualViewport?.addEventListener('scroll', viewport);
        return () => { document.body.style.overflow = previous; window.visualViewport?.removeEventListener('resize', viewport); window.visualViewport?.removeEventListener('scroll', viewport); };
    }, [open]);
    useEffect(() => {
        if (!open)
            return;
        const send = () => frame.current?.contentWindow?.postMessage({ type: 'gimnast.preview', context: { ...viewed.current, language: getLanguage() } }, '*');
        const receive = (event: MessageEvent) => {
            if (event.source !== frame.current?.contentWindow || event.origin !== 'null')
                return;
            if (event.data?.type === 'gimnast.preview.ready')
                send();
            if (event.data?.type === 'gimnast.preview.interaction')
                setPanel(value => value === 'editor' ? 'preview' : value);
            if (event.data?.type === 'gimnast.preview.route' && typeof event.data.path === 'string') {
                const page = pages.find(item => item.path === event.data.path);
                if (page)
                    select({ target: page.id, path: page.path });
            }
        };
        send();
        window.addEventListener('message', receive);
        return () => window.removeEventListener('message', receive);
    }, [open, context, candidate?.url, pages]);
    async function openPublished() {
        if (!editor.state?.published)
            return;
        setPending(true);
        setViewError('');
        setViewNotice('');
        try {
            const id = editor.state.published;
            const preview = await request<{
                url: string;
                revision: string;
            }>('customizer/preview', { method: 'POST',
                headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ candidate_id: id }) });
            showCandidate({ id, ...preview, published: true });
        }
        catch {
            setViewError(t("shell.b23b9a6f1774"));
        }
        finally {
            setPending(false);
        }
    }
    const pageTitle = pages.find(page => page.id === context.target)?.title || t("shell.f45edf006851");
    const gear = <EditorIcon label={t("shell.0b3867cbe290")} onClick={() => activate('settings')}><Settings aria-hidden="true"/></EditorIcon>;
    const composer = (expanded: boolean) => <AdminEditor editor={{ ...editor, candidate: candidate && { ...candidate, published: candidate.id === editor.state?.published } }} expanded={expanded} onActivate={() => activate('editor')} onAttach={() => { fileInput.current?.click(); activate('editor'); }} tools={gear} pageTitle={pageTitle} preview={open} onCollapse={() => setPanel('preview')} onExit={close} onTogglePreview={() => open ? close() : activate('preview')} viewNotice={viewNotice} onOpenPublished={() => void openPublished()} loadingPublished={pending} recoveryError={viewError}/>;
    return <>
    <input ref={fileInput} type="file" multiple hidden aria-label={t("shell.9ff6603cd702")} onChange={event => { editor.selectFiles(event.target.files); event.target.value = ''; }}/>
    <div ref={launch} className="admin-preview-launch" data-ui="admin.preview">{!open && composer(false)}</div>
    <dialog ref={dialog} className="admin-preview-dialog system-ui" data-theme={context.theme} onCancel={event => { event.preventDefault(); close(); }} aria-label={t("shell.77d29f107b4e")}>
      {started.current && <div className="admin-preview-page" inert={panel === 'settings'}>
        {candidate ? <iframe ref={frame} src={candidate.url} sandbox="allow-scripts" title={t("shell.2523c3ccdec9")} referrerPolicy="no-referrer"/>
                : <p className="system-loading">{editor.state?.project_exists ? t("shell.1a0360d485b1") : t("shell.09509996cce4")}</p>}
      </div>}
      {open && (panel === 'settings' ? <div className="admin-settings-backdrop"><section className="admin-settings" aria-label={t("shell.0b3867cbe290")}>
        <header className="admin-settings-header"><strong>{t("shell.0b3867cbe290")}</strong>
          <EditorIcon label={t("shell.3e480c438a6f")} disabled={pending} onClick={() => setPanel('preview')}><ChevronDown aria-hidden="true"/></EditorIcon></header>
        <fieldset disabled={pending || editor.busy} className="admin-preview-fields">
          <Field label={t("shell.41006963c76f")}><select value={context.target} onChange={event => { const page = pages.find(item => item.id === event.target.value); if (page)
            select({ target: page.id, path: page.path }); }}>
            {!pages.length && <option value="">{t("shell.7d70bed45c3f")}</option>}{pages.map(page => <option key={page.id} value={page.id}>{page.title}</option>)}</select></Field>
          <Field label={t("shell.ca285db3dd75")}><select value={context.scenario} onChange={event => select({ scenario: event.target.value })}>
            <option value="">{t("shell.10fb83a9e356")}</option>{scenarios.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</select></Field>
          <p className="admin-custom-design">{t("shell.a9593c263557")}</p>
          <Field label={t("shell.63cdb804b343")}><select value={context.theme} onChange={event => select({ theme: event.target.value as Viewed['theme'] })}>
            <option value="light">{t("shell.f0cd3a603372")}</option><option value="dark">{t("shell.1eecfcaa7bdb")}</option></select></Field>
          {editor.state?.project_exists ? <Field label="Mini App"><input type="checkbox" checked={editor.state.enabled} onChange={event => void editor.command('enabled', { enabled: event.target.checked })}/></Field>
                : <Button onClick={() => void editor.command('blank', { operation_id: crypto.randomUUID().replaceAll('-', '') })}>{t("shell.1d6f1378955f")}</Button>}
        </fieldset>
        <p className="admin-settings-hint">{t("shell.93e2c173c4aa")}</p>
        {editor.actionError && <p role="alert">{editor.actionError}</p>}
        <footer className="admin-settings-actions"><Button tone="secondary" className="admin-settings-cancel" disabled={pending} onClick={close}>{t("shell.a0192d5516e1")}</Button>
          <Button disabled={pending} onClick={() => setPanel('preview')}><Check aria-hidden="true"/>{t("shell.ef05d57959cf")}</Button></footer>
      </section></div> : <div className="admin-preview-overlay">{composer(panel === 'editor')}</div>)}
    </dialog>
  </>;
}
