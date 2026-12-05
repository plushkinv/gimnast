import { t } from '../../i18n';
import { useEffect, useRef, useState } from 'react';
import { ApiError, request } from '../../sdk';
import { loadInput, saveInput } from '../../input-storage';
import { useEditorVoice } from './useEditorVoice';
export type Target = {
    id: string;
    title: string;
    path: string;
    file: string;
};
export type EditorState = {
    dialog_id: string;
    revision: string | null;
    navigation: {
        pages: Target[];
        scenarios: Target[];
    };
    published: string | null;
    publication_verified?: boolean;
    project_exists: boolean;
    enabled: boolean;
    publication_task?: {
        status: string;
        error_code?: string;
    } | null;
    active?: boolean;
    request_id?: number;
    status?: string;
    text?: string;
    attachments?: { file_id: string; filename: string; size_bytes: number; url: string }[];
    attachment_errors?: number;
    candidate_id?: string | null;
    accepted?: boolean;
    submission_id?: string;
    resume_allowed?: boolean;
    local_polling?: boolean;
};
export type Viewed = {
    candidate_id: string | null;
    target: string;
    path: string;
    scenario: string;
    theme: 'light' | 'dark';
};
export type CandidatePreview = {
    id: string;
    revision: string;
    url: string;
    published: boolean;
};
const identity = () => crypto.randomUUID().replaceAll('-', '');
const failure = (error: unknown) => error instanceof ApiError && [401, 403].includes(error.status)
    ? t("shell.919c7e657545") : t("shell.1a01ca8fcd5c");
export function useAdminEditor({ account, visible, viewed, onCandidate }: {
    account: number;
    visible: boolean;
    viewed: Viewed;
    onCandidate: (candidate: CandidatePreview) => void;
}) {
    const key = 'gimnast.editor.' + account;
    const [state, setState] = useState<EditorState>();
    const [message, setMessage] = useState(() => sessionStorage.getItem(key) || '');
    const [pending, setPending] = useState(() => sessionStorage.getItem(key + '.pending') || '');
    const [files, setFiles] = useState<File[]>([]), [loaded, setLoaded] = useState(false);
    const [busy, setBusy] = useState(false), [refreshing, setRefreshing] = useState(false);
    const [actionError, setActionError] = useState(''), [stateError, setStateError] = useState('');
    const [candidateError, setCandidateError] = useState(''), [inputError, setInputError] = useState('');
    const [notice, setNotice] = useState(''), [candidate, setCandidate] = useState<CandidatePreview>();
    const voice = useEditorVoice(visible);
    const current = useRef({ voice, onCandidate });
    current.current = { voice, onCandidate };
    const mounted = useRef(true), refreshingRef = useRef(false), candidateRef = useRef<string | null>(null);
    const previewCreated = useRef(0);
    const clearedInput = useRef(false);
    const clearPending = () => { setPending(''); sessionStorage.removeItem(key + '.pending'); };
    const accepted = () => { clearedInput.current = true; sessionStorage.removeItem(key); setMessage(''); setFiles([]); current.current.voice.clear(); clearPending(); setNotice(t("shell.62c1c1d83918")); };
    async function refresh(forcePreview = true) {
        if (refreshingRef.current)
            return;
        refreshingRef.current = true;
        setRefreshing(true);
        try {
            const value = await request<EditorState>('customizer/state');
            if (!mounted.current)
                return;
            setState(value);
            setStateError('');
            if (value.publication_task?.status === 'rolled_back' || value.publication_task?.status === 'failed')
                setNotice(t("shell.a8d92d9e50f8"));
            else if (['pending', 'running'].includes(value.publication_task?.status || ''))
                setNotice(t("shell.aae672dd3823"));
            const previous = sessionStorage.getItem(key + '.pending');
            if (previous && value.submission_id === previous) {
                if (value.accepted)
                    accepted();
                else if (value.status === 'outcome_unknown') {
                    clearPending();
                    setActionError(t("shell.hub_outcome_unknown"));
                }
                else if (value.status === 'rejected') {
                    clearPending();
                    setNotice(t("shell.138cdf67901b"));
                }
            }
            const id = value.candidate_id;
            if (id && (forcePreview || candidateRef.current !== id || Date.now() - previewCreated.current > 540000)) {
                try {
                    const preview = await request<{
                        url: string;
                        revision: string;
                    }>('customizer/preview', {
                        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ candidate_id: id }),
                    });
                    if (!mounted.current)
                        return;
                    const next = { id, ...preview, published: id === value.published };
                    candidateRef.current = id;
                    previewCreated.current = Date.now();
                    setCandidate(next);
                    setCandidateError('');
                    current.current.onCandidate(next);
                }
                catch (error) {
                    if (mounted.current)
                        setCandidateError(failure(error));
                }
            }
            else if (id)
                setCandidate(previous => previous && { ...previous, published: id === value.published });
        }
        catch (error) {
            if (mounted.current)
                setStateError(failure(error));
        }
        finally {
            refreshingRef.current = false;
            if (mounted.current)
                setRefreshing(false);
        }
    }
    useEffect(() => {
        mounted.current = true;
        loadInput(account).then(value => { if (mounted.current && value && !clearedInput.current)
            setFiles(value.files); })
            .catch(() => { if (mounted.current)
            setInputError(t("shell.27a6d720f851")); })
            .finally(() => { if (mounted.current)
            setLoaded(true); });
        void refresh(false);
        const timer = setInterval(() => { void refresh(false); }, 2500);
        return () => { mounted.current = false; clearInterval(timer); };
    }, [account]);
    useEffect(() => { sessionStorage.setItem(key, message); }, [key, message]);
    useEffect(() => { if (loaded)
        void saveInput(account, files).catch(() => setInputError(t("shell.410c785ffd0f"))); }, [account, files, loaded]);
    const active = Boolean(state?.active), uncertain = Boolean(pending);
    const capturing = voice.phase !== 'idle', ready = Boolean(state?.dialog_id && loaded && !stateError && !uncertain);
    const canSubmit = ready && !busy && !active && !capturing && Boolean(message.trim() || files.length || voice.clip);
    async function submit() {
        if (!canSubmit || !state)
            return;
        const id = identity(), data = new FormData();
        data.set('text', message);
        data.set('dialog_id', state.dialog_id);
        data.set('submission_id', id);
        data.set('target', viewed.target);
        data.set('view', JSON.stringify(viewed));
        files.forEach(file => data.append('files', file));
        if (voice.clip)
            data.append('voice', voice.clip.file);
        setBusy(true);
        setActionError('');
        setNotice('');
        setPending(id);
        sessionStorage.setItem(key + '.pending', id);
        try {
            const result = await request<{
                accepted: boolean;
                submission_id: string;
            }>('customizer/tasks', { method: 'POST', body: data });
            if (result.accepted && result.submission_id === id)
                accepted();
            else
                setNotice(t("shell.201b01c51a15"));
        }
        catch (error) {
            if (error instanceof ApiError && [400, 401, 403, 409, 413, 415, 422].includes(error.status))
                clearPending();
            setActionError(failure(error));
        }
        finally {
            setBusy(false);
            void refresh(false);
        }
    }
    async function command(name: string, body = {}) {
        if (busy)
            return;
        setBusy(true);
        setActionError('');
        try {
            const result = await request<{
                scheduled?: boolean;
                result?: {
                    success: boolean;
                };
            }>('customizer/' + name, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
            if (result.scheduled)
                setNotice(result.result?.success === false ? t("shell.9683f8181844") : t("shell.c3345d07f6cd"));
            await refresh(false);
        }
        catch (error) {
            setActionError(failure(error));
        }
        finally {
            setBusy(false);
        }
    }
    const canApply = Boolean(candidate && !candidate.published && viewed.candidate_id === candidate.id && state?.candidate_id === candidate.id
        && !['pending', 'running', 'rolled_back', 'failed'].includes(state?.publication_task?.status || '')
        && state.revision === candidate.revision && ready && !busy && !active && !capturing);
    async function apply() {
        if (!canApply || !candidate)
            return;
        const operationKey = key + '.apply.' + candidate.id;
        const operation = sessionStorage.getItem(operationKey) || identity();
        sessionStorage.setItem(operationKey, operation);
        await command('apply', { candidate_id: candidate.id, expected_revision: candidate.revision, operation_id: operation });
    }
    function selectFiles(selection: FileList | null) {
        if (!selection || !ready || busy || active || capturing)
            return;
        const next = [...files, ...Array.from(selection)];
        if (next.length + Number(Boolean(voice.clip)) > 5 || next.some(file => !file.size || file.size > 10 * 1024 * 1024)) {
            setInputError(t("shell.dc6c0062cec2"));
            return;
        }
        setInputError('');
        setFiles(next);
    }
    return { state, message, setMessage, files, voice, busy, ready, active, uncertain, refreshing, notice,
        actionError, stateError, candidateError, inputError, candidate, canSubmit, canApply, apply, submit, refresh,
        latest: state?.text || state?.attachments?.length || state?.attachment_errors || active ? { final: !active && state ? {
            content: state.text || '', attachments: state.attachments, attachmentErrors: state.attachment_errors } : undefined,
            progress: active && state?.text ? { content: state.text, cancel_button_text: undefined } : undefined,
            resume_allowed: state?.resume_allowed, cancel_button_text: undefined } : undefined,
        canRepeat: !uncertain && canSubmit && Boolean(actionError), repeat: submit,
        canAttach: ready && !busy && !active && !capturing && files.length + Number(Boolean(voice.clip)) < 5,
        canRecord: ready && !busy && !active && !capturing && files.length < 5 && !voice.clip,
        microphone: () => { if (ready && !busy && !active && files.length < 5 && !voice.clip)
            void voice.start(); },
        removeFile: (index: number) => { if (!busy && !uncertain && !capturing)
            setFiles(values => values.filter((_, position) => index !== position)); },
        selectFiles, control: (name: 'cancel' | 'resume' | 'new-chat') => command(name), command,
    };
}
export type AdminEditorController = ReturnType<typeof useAdminEditor>;
