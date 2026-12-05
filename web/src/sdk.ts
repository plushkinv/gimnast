import { t } from './i18n';
import { getLanguage } from './localization';
export { getLanguage, translate } from './localization';
export type { Catalogs } from './localization';
/** Public DTO boundary. Server authority is never accepted from the browser. */
import createClient from 'openapi-fetch';
import type { components, paths } from './api.generated';
import { commercePreview } from './commerce-preview';
import { applicationPreview } from './application-preview';
import { frameCall, frameContext, frameFetch, isApplicationFrame, setApplicationAccount, previewScenario } from './platform/channel';
import { fixtureResponse } from './preview-contract';
export { applicationPath, applicationStorage, navigateApplication } from './platform/channel';
export type Schemas = components['schemas'];
export type Session = components['schemas']['Session'];
export type Bootstrap = {
    status: 'pending';
} | {
    status: 'ready';
    session: Session;
} | {
    status: 'error';
    error: unknown;
};
export type Module = components['schemas']['Module'];
export class ApiError extends Error {
    constructor(public status: number, public code: string) { super(code); }
}
export const isPreview = document.documentElement.dataset.gimnastPreview === 'true';
let session: Session = { language: getLanguage(), authenticated: false, editor_allowed: false, account_id: null, auth_kind: null, csrf_token: null };
let bootstrap: Bootstrap = { status: 'pending' };
const subscribers = new Set<() => void>();
export const getBootstrap = (): Bootstrap => bootstrap;
export function subscribeBootstrap(listener: () => void): () => void {
    subscribers.add(listener);
    return () => { subscribers.delete(listener); };
}
function updateBootstrap(value: Bootstrap): void {
    bootstrap = value;
    for (const listener of subscribers)
        listener();
}
const fixtures: Record<string, unknown> = {
    '/api/v1/account': { id: 1, username: 'preview', first_name: t("shell.32060a34f5be"), last_name: null, locale: getLanguage(), timezone: 'UTC', is_banned: false },
    ...commercePreview,
    ...applicationPreview,
};
const previewData: {
    modules: Module[];
    reads: Record<string, unknown>;
} = isPreview
    ? JSON.parse(document.getElementById('gimnast-preview-data')?.textContent || '{"modules":[],"reads":{}}')
    : { modules: [], reads: {} };
export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
    await initialize();
    if (bootstrap.status === 'error')
        throw bootstrap.error;
    return fetchRequest<T>(path, options);
}
async function fetchRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
    if (isPreview)
        throw new ApiError(403, 'preview_network_disabled');
    const headers = new Headers(options.headers);
    if (session.csrf_token)
        headers.set('X-Gimnast-CSRF', session.csrf_token);
    const input = new Request(new URL('/api/v1/' + path, document.baseURI), { ...options, headers });
    const response = isApplicationFrame ? await frameFetch(input)
        : await fetch(input, { credentials: 'same-origin', cache: 'no-store', redirect: 'error' });
    checkAccount(response);
    const result = await response.json();
    if (!response.ok)
        throw new ApiError(response.status, result.error || 'request_failed');
    return result as T;
}
function checkAccount(response: Response): void {
    const account = response.headers.get('X-Gimnast-Account');
    if (session.authenticated && account && account !== String(session.account_id)) {
        clearEditorInput();
        const error = new ApiError(401, 'account_changed');
        updateBootstrap({ status: 'error', error });
        location.reload();
        throw error;
    }
}
async function apiFetch(input: Request): Promise<Response> {
    await initialize();
    if (bootstrap.status === 'error')
        throw bootstrap.error;
    if (isPreview) {
        if (input.method !== 'GET' && input.method !== 'HEAD')
            throw new ApiError(403, 'preview_actions_disabled');
        const custom = fixtureResponse((await import('@gimnast/project-preview')).default, previewScenario(), input);
        if (custom) {
            if (!custom.ok) {
                const error = await custom.json();
                throw new ApiError(custom.status, error.error || 'request_failed');
            }
            return custom;
        }
        const url = new URL(input.url);
        url.searchParams.sort();
        const key = url.pathname + (url.searchParams.size ? '?' + url.searchParams : '');
        let value: unknown;
        if (url.pathname === '/api/v1/modules')
            value = { contract_version: 1, modules: previewData.modules };
        else if (url.pathname === '/api/v1/session')
            value = { language: getLanguage(), authenticated: true, account_id: 1, editor_allowed: false, auth_kind: null, csrf_token: null };
        else if (key in fixtures)
            value = fixtures[key];
        else if (key in previewData.reads)
            value = previewData.reads[key];
        else if ([...url.searchParams.keys()].every(name => ['offset', 'limit', 'search', 'state', 'status', 'include_archived', 'user_id'].includes(name))) {
            const source = (fixtures[url.pathname] ?? previewData.reads[url.pathname]) as {
                items?: unknown[];
            } | undefined;
            const offset = Number(url.searchParams.get('offset') || 0);
            const limit = Number(url.searchParams.get('limit') || 50);
            if (!Array.isArray(source?.items) || !Number.isInteger(offset) || offset < 0 || offset > 100000
                || !Number.isInteger(limit) || limit < 1 || limit > 50
                || url.searchParams.getAll('offset').length > 1 || url.searchParams.getAll('limit').length > 1)
                throw new ApiError(404, 'public_preview_projection_unavailable');
            // A preview can page only the captured projection, without fetching data.
            const items = source.items.filter(item => {
                if (!item || typeof item !== 'object')
                    return true;
                const row = item as Record<string, unknown>;
                const search = url.searchParams.get('search')?.trim().toLowerCase();
                const status = url.searchParams.get('status') || url.searchParams.get('state');
                const owner = url.searchParams.get('user_id');
                return (!search || JSON.stringify(row).toLowerCase().includes(search))
                    && (!status || status === 'all' || row.status === status || row.state === status)
                    && (!owner || String(row.user_id ?? row.account_id) === owner);
            });
            value = { items: items.slice(offset, offset + limit), total: items.length };
        }
        else
            throw new ApiError(404, 'public_preview_projection_unavailable');
        return new Response(JSON.stringify(structuredClone(value)), { headers: { 'Content-Type': 'application/json' } });
    }
    const headers = new Headers(input.headers);
    if (session.csrf_token)
        headers.set('X-Gimnast-CSRF', session.csrf_token);
    if (document.documentElement.dataset.gimnastPublication)
        headers.set('X-Gimnast-Application', document.documentElement.dataset.gimnastPublication);
    const response = isApplicationFrame ? await frameFetch(new Request(input, { headers }))
        : await fetch(new Request(input, { headers, credentials: 'same-origin', cache: 'no-store', redirect: 'error' }));
    checkAccount(response);
    if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        if (result.error === 'application_version_changed') {
            if (isApplicationFrame)
                void frameCall('reload', {});
            else
                location.reload();
        }
        throw new ApiError(response.status, result.error || 'request_failed');
    }
    return response;
}
/** Business routes and operands are inferred from the generated Python contract. */
export const api = createClient<paths>({ baseUrl: new URL(document.baseURI).origin, fetch: apiFetch });
/** Native extension routes retain the same session, CSRF and preview boundary. */
export function extensionClient<Paths extends {}>() {
    return createClient<Paths>({ baseUrl: new URL(document.baseURI).origin, fetch: apiFetch });
}
export async function getSession(): Promise<Session> {
    await initialize();
    try {
        const value = await loadSession();
        updateBootstrap({ status: 'ready', session: value });
        return value;
    }
    catch (error) {
        updateBootstrap({ status: 'error', error });
        throw error;
    }
}
async function loadSession(): Promise<Session> {
    if (isPreview)
        return { language: getLanguage(), authenticated: true, account_id: 1, editor_allowed: false, auth_kind: null, csrf_token: null };
    if (isApplicationFrame)
        return session = (await frameContext()).session;
    session = await fetchRequest<Session>('session');
    const language = session.language || 'ru';
    if (language !== getLanguage()) {
        document.documentElement.dataset.gimnastLanguage = language;
        document.documentElement.lang = language;
        location.reload();
    }
    const previous = sessionStorage.getItem('gimnast.account');
    const current = String(session.account_id || 'anonymous');
    if (previous && previous !== current)
        clearEditorInput();
    sessionStorage.setItem('gimnast.account', current);
    setApplicationAccount(session.account_id);
    return session;
}
function clearEditorInput(): void {
    for (const key of Object.keys(sessionStorage))
        if (key.startsWith('gimnast.editor.'))
            sessionStorage.removeItem(key);
    indexedDB.deleteDatabase('gimnast-editor');
}
let initialization: Promise<Session> | undefined;
export function initialize(initData: string | undefined = window.Telegram?.WebApp.initData): Promise<Session> {
    return initialization ||= initializeOnce(initData).then(value => {
        updateBootstrap({ status: 'ready', session: value });
        return value;
    }, error => {
        updateBootstrap({ status: 'error', error });
        throw error;
    });
}
async function initializeOnce(initData?: string): Promise<Session> {
    if (!isPreview && initData)
        await fetchRequest('auth/mini-app', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ init_data: initData }) });
    return loadSession();
}
export async function modules(): Promise<{
    modules: Module[];
}> {
    const result = await api.GET('/api/v1/modules');
    return result.data!;
}
export const loginUrl = '/__gimnast__/account';
export const telegramLoginUrl = '/api/v1/auth/telegram';
export async function logout(): Promise<void> {
    if (isApplicationFrame) {
        await frameCall('logout', {});
        return;
    }
    await request('auth/logout', { method: 'POST' });
    clearEditorInput();
    session = { language: getLanguage(), authenticated: false, editor_allowed: false, account_id: null, auth_kind: null, csrf_token: null };
    location.reload();
}
