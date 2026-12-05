/** Opaque application frames receive business HTTP, never editor authority. */
import type { Session } from '../sdk';
export const isApplicationFrame = document.documentElement.dataset.gimnastFrame === 'true';
export type FrameContext = { session: Session; path: string; storage: Record<string, string> };
type Reply = { id: number; status?: number; headers?: [string, string][]; body?: ArrayBuffer; error?: string; value?: unknown };
let port: MessagePort | undefined, sequence = 0, context: FrameContext | undefined;
let previewPath = '/';
let scenario = '';
export function previewScenario() { return scenario; }
export function setPreviewScenario(value: string) {
  if (value === scenario) return;
  scenario = value; window.dispatchEvent(new Event('gimnast.preview.context'));
}
const preview = document.documentElement.dataset.gimnastPreview === 'true';
const previewStorage = new Map<string, string>();
let storageAccount = 'anonymous';
export function setApplicationAccount(account: number | null | undefined) { storageAccount = String(account ?? 'anonymous'); }
const pending = new Map<number, { resolve: (value: Reply) => void; reject: (error: Error) => void; timer: ReturnType<typeof setTimeout> }>();
let connect: Promise<FrameContext> | undefined;
export function frameContext(): Promise<FrameContext> {
  if (!isApplicationFrame) throw new Error('Not an application frame');
  return connect ||= new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { window.removeEventListener('message', receive); reject(new Error('Application connection unavailable')); }, 20000);
    const receive = (event: MessageEvent) => {
      if (event.source !== parent || event.origin !== new URL(document.baseURI).origin
          || event.data?.type !== 'gimnast.application.connect' || event.ports.length !== 1 || port) return;
      clearTimeout(timeout); window.removeEventListener('message', receive);
      context = event.data.context; port = event.ports[0];
      port.onmessage = ({ data }: MessageEvent<Reply & { type?: string; path?: string }>) => {
        if (data.type === 'route' && typeof data.path === 'string' && context) {
          context.path = data.path; window.dispatchEvent(new PopStateEvent('popstate')); return;
        }
        const call = pending.get(data.id); if (!call) return;
        pending.delete(data.id); clearTimeout(call.timer);
        if (data.error) call.reject(new Error(data.error)); else call.resolve(data);
      };
      port.start(); resolve(context!);
    };
    window.addEventListener('message', receive); parent.postMessage({ type: 'gimnast.application.ready' }, '*');
  });
}
export async function frameCall(method: string, args: unknown): Promise<Reply> {
  await frameContext();
  if (pending.size >= 32) throw new Error('Too many application requests');
  const id = ++sequence;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('Application request timed out')); }, 60000);
    pending.set(id, { resolve, reject, timer }); port!.postMessage({ id, method, args });
  });
}
export async function frameFetch(input: Request): Promise<Response> {
  const result = await frameCall('http', { url: input.url, method: input.method,
    headers: [...input.headers], body: ['GET', 'HEAD'].includes(input.method) ? null : await input.arrayBuffer() });
  return new Response([204, 205, 304].includes(result.status!) ? null : result.body, { status: result.status, headers: result.headers });
}
export function applicationPath() { return preview ? previewPath : isApplicationFrame ? context?.path || '/' : location.pathname; }
export function setPreviewPath(path: string) { previewPath = path; window.dispatchEvent(new PopStateEvent('popstate')); }
export function navigateApplication(path: string) {
  if (!path.startsWith('/') || path.startsWith('//') || /[\\\x00-\x1f]/.test(path)) throw new Error('Invalid application route');
  if (preview) {
    previewPath = path; parent.postMessage({ type: 'gimnast.preview.route', path }, '*');
  } else if (isApplicationFrame) {
    if (context) context.path = path;
    void frameCall('navigate', { path });
  } else history.pushState(null, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
}
export const applicationStorage = {
  get(key: string): string | null {
    if (preview) return previewStorage.get(key) ?? null;
    return isApplicationFrame ? context && Object.hasOwn(context.storage, key) ? context.storage[key] : null
      : sessionStorage.getItem('gimnast.application.' + storageAccount + '.' + key);
  },
  set(key: string, value: string | null): void {
    if (!key || key.length > 128 || value !== null && value.length > 65536) throw new Error('Invalid application value');
    if (preview) { if (value === null) previewStorage.delete(key); else previewStorage.set(key, value); }
    else if (isApplicationFrame) {
      if (context) { if (value === null) delete context.storage[key]; else Object.defineProperty(context.storage, key, { value, writable: true, configurable: true, enumerable: true }); }
      void frameCall('storage', { key, value });
    } else if (value === null) sessionStorage.removeItem('gimnast.application.' + storageAccount + '.' + key);
    else sessionStorage.setItem('gimnast.application.' + storageAccount + '.' + key, value);
  },
};

export function serveApplication(channel: MessagePort, session: Session, onFailure: () => void, onNavigate: (path: string) => void) {
  const controllers = new Set<AbortController>(); let closed = false;
  const reply = (value: Reply) => { if (!closed) channel.postMessage(value); };
  channel.onmessage = async ({ data }) => {
    const id = data?.id;
    if (!Number.isSafeInteger(id) || id < 1 || controllers.size >= 32) return;
    try {
      if (data.method === 'failed') { onFailure(); return reply({ id }); }
      if (data.method === 'reload') { reply({ id }); location.reload(); return; }
      if (data.method === 'open') {
        const url = new URL(data.args?.url);
        if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw new Error();
        if (url.origin === location.origin && url.pathname.startsWith('/api/')) {
          if (!/^\/api\/v1\/files\/[a-zA-Z0-9_-]+$/.test(url.pathname) || url.search) throw new Error();
          const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store', redirect: 'error' });
          if (!response.ok || response.headers.get('X-Gimnast-Account') !== String(session.account_id)) throw new Error();
          const bytes = await boundedBody(response);
          const file = URL.createObjectURL(new Blob([bytes], { type: response.headers.get('Content-Type') || 'application/octet-stream' }));
          const link = document.createElement('a'); link.href = file; link.download = 'attachment';
          link.click(); setTimeout(() => URL.revokeObjectURL(file), 60000);
        } else if (window.Telegram?.WebApp.openLink) {
          if (url.hostname === 't.me' && window.Telegram.WebApp.openTelegramLink) window.Telegram.WebApp.openTelegramLink(url.href);
          else window.Telegram.WebApp.openLink(url.href);
        } else window.open(url.href, '_blank', 'noopener,noreferrer');
        return reply({ id });
      }
      if (data.method === 'logout') {
        const response = await fetch('/api/v1/auth/logout', { method: 'POST', credentials: 'same-origin', redirect: 'error',
          headers: { 'X-Gimnast-CSRF': session.csrf_token || '' } });
        if (!response.ok) throw new Error();
        reply({ id }); location.reload(); return;
      }
      if (data.method === 'navigate') {
        const path = data.args?.path;
        if (typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//') || /[\\\x00-\x1f]/.test(path)) throw new Error();
        const url = new URL(path, location.origin);
        if (url.pathname === '/__gimnast__/account') { reply({ id }); location.assign(url.href); return; }
        if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/__')) throw new Error();
        onNavigate(url.pathname + url.search + url.hash); return reply({ id });
      }
      if (data.method === 'storage') {
        const { key, value } = data.args || {};
        if (typeof key !== 'string' || !key || key.length > 128 || value !== null && (typeof value !== 'string' || value.length > 65536)) throw new Error();
        const name = 'gimnast.application.' + session.account_id + '.' + key;
        if (value === null) sessionStorage.removeItem(name); else sessionStorage.setItem(name, value);
        return reply({ id });
      }
      if (data.method !== 'http') throw new Error();
      const { url: address, method, headers: supplied, body } = data.args || {};
      const url = new URL(address);
      const path = decodeURIComponent(url.pathname);
      const businessRoute = path.startsWith('/api/v1/') || /^\/extensions\/[a-z][a-z0-9_]*\//.test(path);
      if (url.origin !== location.origin || path !== url.pathname || !businessRoute
          || /^\/api\/v1\/(auth|customizer)(\/|$)/.test(path) || path === '/api/v1/session'
          || !['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'].includes(method)
          || body !== null && (!(body instanceof ArrayBuffer) || body.byteLength > 21 * 1024 * 1024)) throw new Error();
      const headers = new Headers();
      const values = new Headers(supplied);
      for (const key of ['Content-Type', 'Accept', 'Idempotency-Key', 'If-Match', 'If-None-Match', 'X-Gimnast-Application']) if (values.has(key)) headers.set(key, values.get(key)!);
      if (session.csrf_token) headers.set('X-Gimnast-CSRF', session.csrf_token);
      const controller = new AbortController(); controllers.add(controller);
      const timeout = setTimeout(() => controller.abort(), 55000);
      try {
        const response = await fetch(url, { method, headers, body, credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: controller.signal });
        const owner = response.headers.get('X-Gimnast-Account');
        if (owner && owner !== String(session.account_id)) { onFailure(); throw new Error(); }
        const output = new Headers();
        for (const name of ['Content-Type', 'Content-Disposition', 'X-Gimnast-Account']) if (response.headers.has(name)) output.set(name, response.headers.get(name)!);
        reply({ id, status: response.status, headers: [...output], body: await boundedBody(response) });
      } finally { clearTimeout(timeout); controllers.delete(controller); }
    } catch { reply({ id, error: 'Application operation unavailable' }); }
  };
  channel.start();
  const route = () => { if (!closed) channel.postMessage({ type: 'route', path: location.pathname }); };
  window.addEventListener('popstate', route);
  return () => { closed = true; controllers.forEach(controller => controller.abort()); channel.close(); window.removeEventListener('popstate', route); };
}

async function boundedBody(response: Response): Promise<ArrayBuffer> {
  const reader = response.body?.getReader(); if (!reader) return new ArrayBuffer(0);
  const chunks: Uint8Array[] = []; let size = 0;
  try {
    for (;;) {
      const { value, done } = await reader.read(); if (done) break;
      size += value.length; if (size > 32 * 1024 * 1024) throw new Error('Application response exceeds limit');
      chunks.push(value);
    }
  } catch (error) { await reader.cancel(); throw error; }
  const output = new Uint8Array(size); let offset = 0;
  for (const chunk of chunks) { output.set(chunk, offset); offset += chunk.length; }
  return output.buffer;
}
