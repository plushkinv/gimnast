import { getLanguage } from '@gimnast/sdk';
import { t } from '@gimnast/project-i18n';
import { useEffect, useRef, useState, type DependencyList, type ReactNode } from 'react';
import { ApiError, isPreview } from '@gimnast/sdk';
export function data<T>(result: {
    data?: T;
}): T { if (result.data === undefined)
    throw new Error('empty_response'); return result.data; }
export function message(error: unknown): string {
    if (error instanceof ApiError) {
        if (error.code === 'quota_exhausted')
            return t("app.c659b9e05db5");
        if (error.code === 'quota_unavailable')
            return t("app.856951aec0e0");
        if (error.code === 'preview_actions_disabled')
            return t("app.43d812c453a6");
        if (error.status === 403)
            return t("app.2365adc85ad8");
        if (error.status === 404)
            return t("app.f8a8127d5c82");
        if (error.status === 409 || error.code === 'conflict')
            return t("app.17b4d33e3531");
        if (error.status === 400 || error.status === 422)
            return t("app.237f3d3e2e9c");
    }
    return t("app.c3565285ef8f");
}
export function ErrorNotice({ error }: {
    error?: unknown;
}) {
    const ref = useRef<HTMLDivElement>(null);
    useEffect(() => { if (error)
        ref.current?.focus(); }, [error]);
    return error ? <div className="app-error" role="alert" tabIndex={-1} ref={ref}>{message(error)}</div> : null;
}
export function useAction() {
    const [busy, setBusy] = useState(false), [error, setError] = useState<unknown>(), [notice, setNotice] = useState('');
    const keys = useRef(new Map<string, string>());
    async function run(label: string, work: (key: string) => Promise<void>) {
        if (busy)
            return;
        if (isPreview) {
            setError(new ApiError(403, 'preview_actions_disabled'));
            return;
        }
        setBusy(true);
        setError(undefined);
        setNotice('');
        const key = keys.current.get(label) || crypto.randomUUID();
        keys.current.set(label, key);
        try {
            await work(key);
            keys.current.delete(label);
            setNotice(t("app.7c719c2d1f2b"));
        }
        catch (value) {
            setError(value);
        }
        finally {
            setBusy(false);
        }
    }
    return { run, busy, disabled: busy || isPreview, feedback: <><ErrorNotice error={error}/><p className="app-notice" role="status">{notice}</p></> };
}
export function useLoad<T>(load: () => Promise<T>, dependencies: DependencyList = []) {
    const [value, setValue] = useState<T>(), [error, setError] = useState<unknown>(), [loading, setLoading] = useState(true), [version, setVersion] = useState(0);
    useEffect(() => {
        let live = true;
        setLoading(true);
        setError(undefined);
        void load().then(result => { if (live)
            setValue(result); }, reason => { if (live)
            setError(reason); }).finally(() => { if (live)
            setLoading(false); });
        return () => { live = false; };
    }, [...dependencies, version]);
    return { value, setValue, loading, refresh: () => setVersion(v => v + 1),
        feedback: <><ErrorNotice error={error}/>{error && <button type="button" onClick={() => setVersion(v => v + 1)}>{t("app.298e41327fee")}</button>}{loading && <p role="status">{t("app.db491ef5033f")}</p>}</> };
}
export function Section({ title, children, action }: {
    title: string;
    children: ReactNode;
    action?: ReactNode;
}) {
    return <section className="app-section"><div className="app-section-heading"><h2>{title}</h2>{action}</div>{children}</section>;
}
export function Pager({ offset, total, onChange }: {
    offset: number;
    total: number;
    onChange(value: number): void;
}) {
    return total > 25 ? <nav className="app-actions" aria-label={t("app.9d8a501639d6")}><button disabled={!offset} onClick={() => onChange(Math.max(0, offset - 25))}>{t("app.1a9fb1f3cf8e")}</button><span>{offset + 1}–{Math.min(total, offset + 25)}{t("app.e029cc4b39ce")}{total}</span><button disabled={offset + 25 >= total} onClick={() => onChange(offset + 25)}>{t("app.dc9450d2c273")}</button></nav> : null;
}
export function Empty({ children = t("app.2ce1f37d53a8") }: {
    children?: ReactNode;
}) { return <p className="app-muted">{children}</p>; }
export function money(amount: number, currency: string) { try {
    const format = new Intl.NumberFormat(getLanguage(), { style: 'currency', currency });
    return format.format(amount / 10 ** (format.resolvedOptions().maximumFractionDigits ?? 2));
}
catch {
    return `${amount} ${currency}`;
} }
export function date(value: string | null) { return value ? new Date(value.endsWith('Z') || value.includes('+') ? value : value.replace(' ', 'T') + 'Z').toLocaleString(getLanguage()) : '—'; }
export function localized(value: string | Record<string, string> | null | undefined) {
    if (typeof value === 'string') return value;
    const language = getLanguage();
    for (const code of new Set([language, language.split('-')[0], ...Object.keys(value || {}).sort()])) {
        if (value && Object.hasOwn(value, code)) return value[code];
    }
    return '';
}
const labels: Record<string, string> = { active: t("app.68505b6d0475"), open: t("app.a26855d237c7"), closed: t("app.bf70b0668665"), draft: t("app.65fd24f1cb37"), archived: t("app.34886925697b"), completed: t("app.b459ff8f254e"), canceled: t("app.23a2a9bfcf74"), failed: t("app.bf22dfeeba8b"), pending: t("app.e16636cf0592"), confirmed: t("app.1c42287fd1c3"), queued: t("app.b22a2454bd69"), running: t("app.599ca07b8dd2"), awaiting_user: t("app.a4cf7cb50a6e"), awaiting_admin: t("app.6b15021998a0"), awaiting_external: t("app.6b36c447f518"), expired: t("app.ac8274036a1b"), exhausted: t("app.1076abebc29d"), revoked: t("app.b3c2f9ac9f6b"), paused: t("app.6fb053a9e613"), available: t("app.460806a5f3b0"), used: t("app.2b4b809f71a1"), reserved: t("app.e492fac0db33") };
export function Status({ value }: {
    value: string;
}) { return <span className="app-status">{labels[value] || value}</span>; }
export type Navigation = (path: string) => void;
