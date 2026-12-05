import { t } from '../../i18n';
import { useEffect, useLayoutEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from 'react';
import { ArrowUp, Check, ChevronDown, ChevronUp, Expand, LogOut, Mic, MoreHorizontal, Paperclip, Plus, RefreshCw, Square, Trash2, X } from 'lucide-react';
import { Button } from '../components/Ui';
import type { AdminEditorController } from './useAdminEditor';
import { VoiceMessage, VoiceWave, voiceTime } from './VoiceMessage';
import { Answer } from '../../answer';
export function EditorIcon({ label, children, className = '', ...props }: ButtonHTMLAttributes<HTMLButtonElement> & {
    label: string;
}) {
    return <Button tone="quiet" className={'admin-icon ' + className} aria-label={label} title={label} {...props}>{children}</Button>;
}
export function AdminEditor({ editor, expanded, onActivate, onAttach, tools, pageTitle = t("shell.d328e53dc456"), preview = true, onCollapse, onExit, onTogglePreview, viewNotice, onOpenPublished, loadingPublished, recoveryError }: {
    editor: AdminEditorController;
    expanded: boolean;
    onActivate: () => void;
    onAttach: () => void;
    tools: ReactNode;
    pageTitle?: string;
    preview?: boolean;
    onCollapse?: () => void;
    onExit?: () => void;
    onTogglePreview: () => void;
    viewNotice?: string;
    onOpenPublished?: () => void;
    loadingPublished?: boolean;
    recoveryError?: string;
}) {
    const input = useRef<HTMLTextAreaElement>(null), menu = useRef<HTMLDivElement>(null), menuButton = useRef<HTMLButtonElement>(null);
    const header = useRef<HTMLElement>(null);
    const [large, setLarge] = useState(false), [menuOpen, setMenuOpen] = useState(false);
    const focusPending = useRef(expanded);
    const voice = editor.voice, recording = voice.phase === 'recording', requesting = voice.phase === 'requesting';
    useLayoutEffect(() => {
        const element = header.current!;
        const measure = () => {
            const height = `${element.getBoundingClientRect().height}px`;
            element.parentElement?.style.setProperty('--admin-editor-header-height', height);
            element.closest<HTMLDialogElement>('.admin-preview-dialog')?.style.setProperty('--admin-editor-header-height', height);
        };
        const observer = new ResizeObserver(measure);
        observer.observe(element);
        measure();
        return () => observer.disconnect();
    }, []);
    useLayoutEffect(() => { focusPending.current = expanded; if (!expanded)
        setMenuOpen(false); }, [expanded]);
    useLayoutEffect(() => {
        if (expanded && editor.ready && focusPending.current) {
            input.current?.focus({ preventScroll: true });
            focusPending.current = false;
        }
    }, [expanded, editor.ready]);
    useLayoutEffect(() => { if (input.current)
        input.current.style.height = ''; }, [large]);
    useEffect(() => {
        if (!menuOpen)
            return;
        menu.current?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus();
        const outside = (event: PointerEvent) => { if (!menu.current?.contains(event.target as Node) && !menuButton.current?.contains(event.target as Node))
            setMenuOpen(false); };
        document.addEventListener('pointerdown', outside);
        return () => document.removeEventListener('pointerdown', outside);
    }, [menuOpen]);
    const closeMenu = () => { setMenuOpen(false); menuButton.current?.focus(); };
    const status = preview && editor.candidate && <span className="admin-editor-candidate"><span aria-hidden="true">·</span>{editor.candidate.published
            ? <span className="admin-editor-applied"><Check aria-hidden="true"/>{t("shell.a358e81fa2f1")}</span>
            : <span className="admin-editor-draft">{t("shell.65fd24f1cb37")}</span>}</span>;
    return <section className={'admin-editor' + (expanded ? ' admin-editor--expanded' : '')} aria-label={t("shell.14997bba8d06")}>
    <header ref={header} className="admin-editor-header">
      <div className="admin-editor-heading">
        {expanded ? <strong className="admin-editor-page" title={t("shell.ec86c0b0de5c", { p0: pageTitle })}>{t("shell.74ce90eb89a1")}{pageTitle}</strong>
            : <button type="button" className="admin-editor-open admin-editor-page" onClick={onActivate} aria-label={t("shell.da332bf70cc5")} title={t("shell.ec86c0b0de5c", { p0: pageTitle })}>{t("shell.74ce90eb89a1")}{pageTitle}</button>}
        <div className="admin-editor-version">
          <button type="button" className="admin-preview-toggle" role="switch" aria-checked={preview} aria-label={t("shell.32060a34f5be")} disabled={loadingPublished} onClick={onTogglePreview}>{t("shell.32060a34f5be")}<span className="admin-preview-switch" aria-hidden="true"><span /></span>
          </button>{status}
        </div>
      </div>
      {tools}
      <EditorIcon label={expanded ? t("shell.23cd9c04b147") : t("shell.c60c6cbf8608")} onClick={expanded ? onCollapse : onActivate}>
        {expanded ? <ChevronDown aria-hidden="true"/> : <ChevronUp aria-hidden="true"/>}
      </EditorIcon>
    </header>
    {expanded && <>
      <div className="admin-editor-content">
        <div className="admin-editor-answer" aria-live="polite">
          {editor.latest?.final ? <>
            {editor.latest.final.content && <Answer text={editor.latest.final.content}/>}
            {editor.latest.final.attachments?.map(file => <p key={file.file_id}>
              <a href={file.url} download={file.filename}>{t('shell.download_original', { filename: file.filename })}</a>
            </p>)}
            {!!editor.latest.final.attachmentErrors && <p role="status">{t('shell.original_unavailable')}</p>}
          </>
                : editor.latest?.progress ? <Answer text={editor.latest.progress.content}/> : null}
          {editor.active && <div className="admin-editor-task">
            {!editor.latest?.progress && <p>{t("shell.0c36147c6bc9")}</p>}
            <div className="admin-editor-actions">
              <Button tone="secondary" disabled={!editor.ready || editor.busy || recording || requesting} onClick={() => void editor.control('cancel')}>
                <Square aria-hidden="true"/>{editor.latest?.cancel_button_text ?? editor.latest?.progress?.cancel_button_text ?? t("shell.bb54aded6a2a")}
              </Button>
              {editor.latest?.resume_allowed && !editor.latest.final && !editor.state?.local_polling &&
                    <Button tone="secondary" disabled={!editor.ready || editor.busy} onClick={() => void editor.control('resume')}>{t("shell.e1c54025fa37")}</Button>}
            </div>
          </div>}
          {editor.notice && <p role="status">{editor.notice}</p>}
          {viewNotice && <p role="status">{viewNotice}</p>}
        </div>
        {editor.canApply && <div className="admin-editor-apply"><Button onClick={() => void editor.apply()}>{t("shell.e15f960d93eb")}</Button></div>}
        {(editor.actionError || editor.uncertain) && <div className="admin-editor-error" role="alert">
          {editor.actionError && <p>{editor.actionError}</p>}
          {editor.uncertain && <p>{t("shell.5e122c6c7780")}</p>}
          <div className="admin-editor-actions">
            {editor.uncertain && <Button tone="secondary" disabled={editor.busy || editor.refreshing} onClick={() => void editor.refresh()}>{t("shell.83687266bcfe")}</Button>}
            {editor.canRepeat && <Button tone="secondary" onClick={() => void editor.repeat()}>{editor.uncertain ? t("shell.83fecf69fa36") : t("shell.5189135a6110")}</Button>}
          </div>
        </div>}
        {editor.stateError && <div className="admin-editor-error" role="alert"><p>{editor.stateError}</p>
          <Button tone="secondary" disabled={editor.busy || editor.refreshing} onClick={() => void editor.refresh()}>{t("shell.83553fb55857")}</Button></div>}
        {(editor.candidateError || recoveryError) && <div className="admin-editor-error" role="alert"><p>{recoveryError || editor.candidateError}</p>
          <div className="admin-editor-actions">{!recoveryError && <Button tone="secondary" disabled={editor.busy || editor.refreshing || loadingPublished} onClick={() => void editor.refresh()}>{t("shell.62b92aa4ce79")}</Button>}
            {onOpenPublished && <Button tone="secondary" disabled={editor.busy || editor.refreshing || loadingPublished} onClick={onOpenPublished}>{t("shell.a77005381108")}</Button>}
          </div></div>}
      </div>
      <form className="admin-editor-compose" onSubmit={event => { event.preventDefault(); void editor.submit(); }}>
        {editor.files.length > 0 && <ul className="admin-editor-files" aria-label={t("shell.0bf96d81813d")}>{editor.files.map((file, index) => <li key={index}>
          <span>{file.name} · {Math.max(1, Math.ceil(file.size / 1024))}{t("shell.3aca83d61689")}</span>
          <EditorIcon label={t("shell.b11d81605232", { p0: file.name })} disabled={editor.busy || editor.uncertain || recording || requesting} onClick={() => editor.removeFile(index)}><X aria-hidden="true"/></EditorIcon>
        </li>)}</ul>}
        {voice.clip && !recording && <VoiceMessage clip={voice.clip} disabled={editor.busy || editor.uncertain} onRemove={voice.clear}/>}
        {recording ? <div className="admin-voice-recording">
          <div className="admin-editor-voice"><span className="admin-record-dot" aria-hidden="true"/>
            <span className="admin-voice-time">{voiceTime(voice.progress.duration)}</span><VoiceWave peaks={voice.progress.peaks}/>
            <Button tone="quiet" aria-label={t("shell.4d8004276acd")} onClick={() => voice.finish()}><Square aria-hidden="true"/>{t("shell.44e56520e6c7")}</Button>
            <EditorIcon label={t("shell.5f3a315499cb")} onClick={() => voice.finish(false)}><Trash2 aria-hidden="true"/></EditorIcon>
          </div><p className="admin-voice-caption" role="status">{t("shell.0d56a1c3ed63")}</p>
        </div> : <>
          {requesting && <div className="admin-voice-request"><span role="status">{t("shell.75883635ce9d")}</span>
            <Button tone="quiet" onClick={() => voice.finish(false)}>{t("shell.7c47f7292ba4")}</Button></div>}
          <div className="admin-editor-input-well">
            <textarea ref={input} aria-label={t("shell.e8ff6c82dc31")} placeholder={t("shell.6cd981fd9949")} value={editor.message} maxLength={8192} rows={large ? 5 : 2} onChange={event => editor.setMessage(event.target.value)} disabled={!editor.ready || editor.busy || editor.active}/>
            <div className="admin-editor-tools">
              <EditorIcon label={t("shell.4ff253f0c512")} disabled={!editor.canAttach} onClick={onAttach}><Paperclip aria-hidden="true"/></EditorIcon>
              <EditorIcon label={t("shell.395472d82ca8")} disabled={!editor.canRecord} onClick={editor.microphone}><Mic aria-hidden="true"/></EditorIcon>
              <button ref={menuButton} type="button" className="button button--quiet admin-icon" aria-label={t("shell.3b788682d792")} aria-expanded={menuOpen} onClick={() => setMenuOpen(value => !value)}><MoreHorizontal aria-hidden="true"/></button>
              <span className="admin-editor-spacer"/>
              <Button type="submit" aria-label={t("shell.ceb68a9287da")} title={t("shell.ceb68a9287da")} className="admin-icon admin-editor-send" disabled={!editor.canSubmit}><ArrowUp aria-hidden="true"/></Button>
            </div>
          </div>
        </>}
        {voice.notice && <p className="admin-voice-caption" role="status">{voice.notice}</p>}
        {voice.error && <div className="admin-editor-input-error" role="alert"><p>{voice.error}</p><div className="admin-editor-actions">
          <Button tone="quiet" disabled={!editor.canRecord} onClick={editor.microphone}>{t("shell.dc7dbeb80969")}</Button>
          <Button tone="quiet" onClick={() => { voice.dismissError(); input.current?.focus(); }}>{t("shell.debcca29d069")}</Button>
        </div></div>}
        {editor.inputError && <p className="admin-editor-input-error" role="alert">{editor.inputError}</p>}
      </form>
      {menuOpen && <div ref={menu} className="admin-editor-menu" aria-label={t("shell.3b788682d792")} onKeyDown={event => {
                    if (event.key === 'Escape') {
                        event.preventDefault();
                        event.stopPropagation();
                        closeMenu();
                    }
                }}>
        <Button tone="quiet" disabled={editor.busy || editor.refreshing} onClick={() => { closeMenu(); void editor.refresh(); }}><RefreshCw aria-hidden="true"/>{t("shell.83553fb55857")}</Button>
        <Button tone="quiet" disabled={!editor.ready || editor.busy || editor.active || editor.uncertain || recording || requesting} onClick={() => { closeMenu(); void editor.control('new-chat'); }}><Plus aria-hidden="true"/>{t("shell.c44ad59fc33d")}</Button>
        <Button tone="quiet" onClick={() => { closeMenu(); setLarge(value => !value); input.current?.focus(); }}><Expand aria-hidden="true"/>{large ? t("shell.ba58a50aa77a") : t("shell.4f03c70cc09e")}</Button>
        {onExit && <Button tone="quiet" onClick={() => { closeMenu(); onExit(); }}><LogOut aria-hidden="true"/>{t("shell.8f19b9f7e66b")}</Button>}
      </div>}
    </>}
  </section>;
}
