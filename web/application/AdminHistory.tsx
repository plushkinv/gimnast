import { t } from '@gimnast/project-i18n';
import { useState } from 'react';
import { api, type Schemas } from '@gimnast/sdk';
import { data, date, Empty, money, Pager, Section, Status, useLoad } from './ui';
import type { Permissions } from './Admin';
export function AccountBalance({ id }: {
    id: number;
}) {
    const [offset, setOffset] = useState(0);
    const balances = useLoad(async () => data(await api.GET('/api/v1/admin/accounts/{account_id}/balance', { params: { path: { account_id: id } } })), [id]);
    const history = useLoad(async () => data(await api.GET('/api/v1/admin/accounts/{account_id}/balance/history', { params: { path: { account_id: id }, query: { offset, limit: 25 } } })), [id, offset]);
    return <Section title={t("app.8ac6323a7d9a")}>{balances.feedback}{history.feedback}{balances.value?.items.map(item => <h3 key={item.currency}>{money(item.balance_minor, item.currency)}</h3>)}
    {history.value?.items.map(item => <p key={item.operation_id}>{date(item.created_at)} · {item.operation_type} · {money(item.delta_minor, item.currency)}{t("app.244563e00af8")}{money(item.balance_after_minor, item.currency)}</p>)}
    {!history.value?.items.length && <Empty />}<Pager offset={offset} total={history.value?.total || 0} onChange={setOffset}/></Section>;
}
type Kind = 'jobs' | 'events' | 'accesses';
type Record = Schemas['JobSnapshot'] | Schemas['EventSnapshot'] | Schemas['AccessSnapshot'];
export function OrderHistory({ id, allowed }: {
    id: string;
    allowed: Permissions;
}) {
    const [kind, setKind] = useState<Kind>(), [offset, setOffset] = useState(0);
    const result = useLoad<{
        items: Record[];
        total: number;
    }>(async () => {
        const params = { path: { public_order_id: id }, query: { offset, limit: 25 } };
        if (kind === 'jobs')
            return data(await api.GET('/api/v1/admin/orders/{public_order_id}/jobs', { params }));
        if (kind === 'events')
            return data(await api.GET('/api/v1/admin/orders/{public_order_id}/events', { params }));
        if (kind === 'accesses')
            return data(await api.GET('/api/v1/admin/orders/{public_order_id}/accesses', { params }));
        return { items: [], total: 0 };
    }, [id, kind, offset]);
    const tabs = [['jobs', t("app.b4d2e669c80c"), 'core.jobs.view'], ['events', t("app.464782da0323"), 'core.events.view'], ['accesses', t("app.a36fdb04d291"), 'core.access.view']] as const;
    return <div><div className="app-actions">{tabs.filter(([, , permission]) => allowed(permission)).map(([key, label]) => <button key={key} aria-pressed={kind === key} onClick={() => { setKind(key); setOffset(0); }}>{label}</button>)}</div>{kind && <>{result.feedback}
    {result.value?.items.map(item => 'job_id' in item ? <p key={item.job_id}>{item.job_type} · <Status value={item.state}/> · {item.progress_percent}% · {item.last_error_code}</p>
                : 'event_ref' in item ? <p key={item.event_ref}>{item.event_type} · <Status value={item.status}/> · {date(item.occurred_at)}</p>
                    : <p key={item.grant_id}>{item.scope_key} · <Status value={item.state}/>{t("app.0afb1c2a3da3")}{date(item.expires_at)}</p>)}
    {!result.value?.items.length && <Empty />}<Pager offset={offset} total={result.value?.total || 0} onChange={setOffset}/></>}</div>;
}
