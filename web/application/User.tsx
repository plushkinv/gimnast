import { getLanguage } from '@gimnast/sdk';
import { t } from '@gimnast/project-i18n';
import { useId, useState } from 'react';
import { api, isPreview, loginUrl, type Schemas } from '@gimnast/sdk';
import { OrderForm } from '@gimnast/commerce';
import { data, date, Empty, money, Pager, Section, Status, useAction, useLoad } from './ui';
export function FileLinks({ files }: {
    files: Schemas['FileSnapshot'][];
}) {
    return <>{files.map(file => isPreview
            ? <span className="app-file" key={file.file_id}>{file.file_name}{t("app.7bf8eed537c6")}</span>
            : <a className="app-file" key={file.file_id} href={`/api/v1/files/${encodeURIComponent(file.file_id)}`} download>{file.file_name}</a>)}</>;
}
export function Profile() {
    const account = useLoad(async () => data(await api.GET('/api/v1/account'))), action = useAction();
    const [locale, setLocale] = useState<string>(), [timezone, setTimezone] = useState<string>();
    return <Section title={t("app.9b6ca6d5e075")}>{account.feedback}{action.feedback}{account.value && <>
    {!isPreview && <p><a href={loginUrl}>{t("app.9dbca597cd4f")}</a></p>}
    <p>{[account.value.first_name, account.value.last_name].filter(Boolean).join(' ') || account.value.username || t("app.aecc997d3bc7")} · № {account.value.id}</p>
    <form onSubmit={event => {
                event.preventDefault();
                void action.run('preferences', async () => {
                    account.setValue(data(await api.PUT('/api/v1/account/preferences', { body: { locale: locale ?? account.value!.locale, timezone: timezone ?? account.value!.timezone } })));
                });
            }}><fieldset disabled={action.disabled}><div className="app-fields"><label>{t("app.5bd57038dbad")}<select value={locale ?? account.value.locale ?? getLanguage()} onChange={event => setLocale(event.target.value)}><option value="ru">{t("app.6da140fdd4be")}</option><option value="en">English</option></select></label>
      <label>{t("app.ce2e24e73ac4")}<input value={timezone ?? account.value.timezone ?? 'UTC'} placeholder="Europe/Moscow" onChange={event => setTimezone(event.target.value)} required/></label></div><button type="submit">{t("app.d3257f0c9ba3")}</button></fieldset></form>
  </>}</Section>;
}
export function Forms() {
    const [offset, setOffset] = useState(0), [selected, setSelected] = useState<string>();
    const available = useLoad(async () => data(await api.GET('/api/v1/forms', { params: { query: { offset, limit: 25 } } })), [offset]);
    const sessions = useLoad(async () => data(await api.GET('/api/v1/form-sessions', { params: { query: { offset, limit: 25 } } })), [offset]);
    const action = useAction();
    if (selected)
        return <FormSession id={selected} back={() => { setSelected(undefined); sessions.refresh(); }}/>;
    return <>{action.feedback}<Section title={t("app.eac1ef6e2ca0")}>{available.feedback}{available.value?.items.map(form => <article className="app-row" key={form.id}><div><h3>{form.title}</h3></div><button disabled={action.disabled} onClick={() => void action.run(`form:${form.id}`, async (key) => {
                setSelected(data(await api.POST('/api/v1/forms/{form_id}/start', { params: { path: { form_id: form.id } }, body: { idempotency_key: key } })).form_session_id);
            })}>{t("app.91d52c597c07")}</button></article>)}{!available.value?.items.length && <Empty />}<Pager offset={offset} total={available.value?.total || 0} onChange={setOffset}/></Section>
    <Section title={t("app.3d08a6e4d9c8")}>{sessions.feedback}{sessions.value?.items.map(form => <article className="app-row" key={form.form_session_id}><div><h3>{form.form_key}</h3><Status value={form.status}/><p>{date(form.created_at)}</p></div><button onClick={() => setSelected(form.form_session_id)}>{form.status === 'active' ? t("app.a42aee58d60a") : t("app.6c52453879c1")}</button></article>)}{!sessions.value?.items.length && <Empty />}</Section></>;
}
export function FormSession({ id, back, admin = false }: {
    id: string;
    back(): void;
    admin?: boolean;
}) {
    const form = useLoad(async () => admin ? data(await api.GET('/api/v1/admin/form-sessions/{form_session_id}', { params: { path: { form_session_id: id } } })) : data(await api.GET('/api/v1/forms/{form_session_id}', { params: { path: { form_session_id: id } } })), [id, admin]);
    const action = useAction();
    return <>{form.feedback}{action.feedback}{form.value && <OrderForm form={form.value} disabled={action.disabled || admin} setForm={form.setValue} run={action.run} standalone onComplete={async () => back()}/>}</>;
}
export function Workflows() {
    const [offset, setOffset] = useState(0), [selected, setSelected] = useState<string>();
    const workflows = useLoad(async () => data(await api.GET('/api/v1/workflows', { params: { query: { offset, limit: 25 } } })), [offset]);
    const runs = useLoad(async () => data(await api.GET('/api/v1/workflow-runs', { params: { query: { offset, limit: 25 } } })), [offset]);
    const action = useAction();
    if (selected)
        return <WorkflowRun id={selected} back={() => { setSelected(undefined); runs.refresh(); }}/>;
    return <>{action.feedback}<Section title={t("app.decf01b0006e")}>{workflows.feedback}{workflows.value?.items.map(workflow => <article className="app-row" key={workflow.id}><h3>{workflow.title}</h3><button disabled={action.disabled} onClick={() => void action.run(`workflow:${workflow.id}`, async (key) => {
                setSelected(data(await api.POST('/api/v1/workflows/{workflow_key}/start', { params: { path: { workflow_key: workflow.workflow_key } }, body: { idempotency_key: key } })).run_id);
            })}>{t("app.4bf43dbdc5e2")}</button></article>)}{!workflows.value?.items.length && <Empty />}</Section>
    <Section title={t("app.f20b58d4e9c2")}>{runs.feedback}{runs.value?.items.map(run => <article className="app-row" key={run.run_id}><div><h3>{run.title}</h3><Status value={run.status}/><p>{date(run.created_at)}</p></div><button onClick={() => setSelected(run.run_id)}>{t("app.ea1f40824607")}</button></article>)}{!runs.value?.items.length && <Empty />}<Pager offset={offset} total={runs.value?.total || 0} onChange={setOffset}/></Section></>;
}
export function WorkflowRun({ id, back, admin = false, manage = false }: {
    id: string;
    back(): void;
    admin?: boolean;
    manage?: boolean;
}) {
    const run = useLoad(async () => admin ? data(await api.GET('/api/v1/admin/workflow-runs/{run_id}', { params: { path: { run_id: id } } })) : data(await api.GET('/api/v1/workflow-runs/{run_id}', { params: { path: { run_id: id } } })), [id, admin]);
    const action = useAction(), [value, setValue] = useState(''), [answer, setAnswer] = useState(false), [form, setForm] = useState(false), [note, setNote] = useState('');
    if (form && run.value?.form_session_id)
        return <FormSession id={run.value.form_session_id} back={() => { setForm(false); run.refresh(); }}/>;
    return <Section title={run.value?.title || t("app.a5e51710d3c8")} action={<button onClick={back}>{t("app.1a9fb1f3cf8e")}</button>}>{run.feedback}{action.feedback}{run.value && <>
    <Status value={run.value.status}/><p>{date(run.value.updated_at)}</p>{run.value.telegram_delivery_required && <p>{t("app.8b45852cc119")}</p>}
    <ol>{run.value.steps.map(step => <li key={step.step_key}>{step.step_key} · <Status value={step.status}/></li>)}</ol><FileLinks files={run.value.files}/>
    {run.value.form_session_id && !admin && <button onClick={() => setForm(true)}>{t("app.6d1d6161c168")}</button>}
    {run.value.input && !admin && <form onSubmit={event => {
                    event.preventDefault();
                    void action.run(`input:${run.value!.input!.step_version}:${value}:${answer}`, async () => {
                        const input = run.value!.input!;
                        run.setValue(data(await api.POST('/api/v1/workflow-runs/{run_id}/input', { params: { path: { run_id: id } }, body: { step_key: input.step_key, expected_step_version: input.step_version, value: input.kind === 'confirmation' ? answer : input.kind === 'number' ? Number(value) : value } })));
                    });
                }}><fieldset disabled={action.disabled}>{run.value.input.kind === 'confirmation' ? <label className="app-check"><input type="checkbox" checked={answer} onChange={e => setAnswer(e.target.checked)}/>{t("app.cfd3ba1eb121")}</label> : <label>{t("app.1caf01466874")}<input type={run.value.input.kind === 'number' ? 'number' : 'text'} step="any" value={value} onChange={e => setValue(e.target.value)} required/></label>}<button type="submit">{t("app.6508aa82af4a")}</button></fieldset></form>}
    {admin && manage && run.value.status === 'awaiting_admin' && <form onSubmit={e => { e.preventDefault(); void action.run('decision', async () => { run.setValue(data(await api.POST('/api/v1/admin/workflow-runs/{run_id}/decision', { params: { path: { run_id: id } }, body: { expected_run_version: run.value!.version, note } }))); }); }}><label>{t("app.428b88f4565a")}<textarea value={note} onChange={e => setNote(e.target.value)}/></label><button type="submit" disabled={action.disabled}>{t("app.663498819742")}</button></form>}
    <div className="app-actions"><button onClick={run.refresh}>{t("app.d1005e64bfaf")}</button>{!['completed', 'canceled'].includes(run.value.status) && (!admin || manage) && <button disabled={action.disabled} onClick={() => void action.run('cancel', async () => {
                    run.setValue(admin ? data(await api.POST('/api/v1/admin/workflow-runs/{run_id}/cancel', { params: { path: { run_id: id } }, body: {} })) : data(await api.POST('/api/v1/workflow-runs/{run_id}/cancel', { params: { path: { run_id: id } }, body: {} })));
                })}>{t("app.fd7f36c7de5e")}</button>}{admin && manage && run.value.status === 'failed' && <button disabled={action.disabled} onClick={() => void action.run('retry', async () => { run.setValue(data(await api.POST('/api/v1/admin/workflow-runs/{run_id}/retry', { params: { path: { run_id: id } }, body: {} }))); })}>{t("app.89d85c5eb10e")}</button>}</div>
  </>}</Section>;
}
export function Access() {
    const [offset, setOffset] = useState(0), [history, setHistory] = useState<string>();
    const grants = useLoad(async () => data(await api.GET('/api/v1/accesses', { params: { query: { offset, limit: 25 } } })), [offset]);
    const quotas = useLoad(async () => data(await api.GET('/api/v1/quotas', { params: { query: { offset, limit: 25 } } })), [offset]);
    const action = useAction();
    return <>{action.feedback}<Section title={t("app.5713d9db1e0d")}>{grants.feedback}{grants.value?.items.map(grant => <div className="app-row" key={grant.grant_id}><div><h3>{grant.scope_key}</h3><p>{t("app.5a347316dd36")}{date(grant.expires_at)} · {grant.remaining_uses === null ? t("app.572fead5831b") : t("app.a85f7fd200c0", { p0: grant.remaining_uses })}</p></div><div><Status value={grant.state}/>{grant.remaining_uses !== null && <button disabled={action.disabled || !grant.is_effective || grant.remaining_uses === 0} onClick={() => void action.run(`access:${grant.grant_id}:${grant.remaining_uses}`, async (key) => {
                    await api.POST('/api/v1/accesses/consume', { body: { scope_key: grant.scope_key, amount: 1, idempotency_key: key } });
                    grants.refresh();
                    quotas.refresh();
                })}>{t("app.c2dd678b20a6")}</button>}</div></div>)}{!grants.value?.items.length && <Empty />}<Pager offset={offset} total={grants.value?.total || 0} onChange={setOffset}/></Section>
    <Section title={t("app.ae7c87cb50a2")}>{quotas.feedback}{quotas.value?.items.map(quota => <div className="app-row" key={quota.quota_id}><div><h3>{quota.feature_key}</h3><p>{t("app.f4fdd3e4bc4a")}{quota.remaining}{t("app.e029cc4b39ce")}{quota.quota_limit}</p><Status value={quota.state}/><p>{t("app.6ed25e667981")}{date(quota.reset_at)}</p></div><div className="app-actions"><button onClick={() => setHistory(quota.quota_id)}>{t("app.1417b7792d57")}</button><button disabled={action.disabled || quota.remaining === 0} onClick={() => void action.run(`consume:${quota.quota_id}:${quota.used}`, async (key) => {
                await api.POST('/api/v1/quotas/consume', { body: { feature_key: quota.feature_key, resource_type: quota.resource_type as Schemas['ConsumeQuota']['resource_type'], resource_key: quota.resource_key, amount: 1, idempotency_key: key } });
                quotas.refresh();
                grants.refresh();
            })}>{t("app.583255a5b44f")}</button></div></div>)}{!quotas.value?.items.length && <Empty />}</Section>{history && <QuotaHistory id={history} close={() => setHistory(undefined)}/>}</>;
}
export function QuotaHistory({ id, close, admin = false, compensate = false }: {
    id: string;
    close(): void;
    admin?: boolean;
    compensate?: boolean;
}) {
    const [offset, setOffset] = useState(0), action = useAction();
    const history = useLoad(async () => admin ? data(await api.GET('/api/v1/admin/quotas/{quota_id}/history', { params: { path: { quota_id: id }, query: { offset, limit: 25 } } })) : data(await api.GET('/api/v1/quotas/{quota_id}/history', { params: { path: { quota_id: id }, query: { offset, limit: 25 } } })), [id, offset]);
    return <Section title={t("app.a19c6484932d")} action={<button onClick={close}>{t("app.a7a4033657e8")}</button>}>{history.feedback}{action.feedback}{history.value?.items.map(operation => <div className="app-row" key={operation.operation_id}><div>{operation.operation_type} · {operation.amount}<p>{date(operation.created_at)}</p></div>{compensate && operation.operation_type === 'consume' && <button disabled={action.disabled} onClick={() => void action.run(`compensate:${operation.operation_id}`, async (key) => { await api.POST('/api/v1/admin/quota-operations/{operation_id}/compensate', { params: { path: { operation_id: operation.operation_id } }, body: { idempotency_key: key } }); history.refresh(); })}>{t("app.d7bb54e6d747")}</button>}</div>)}<Pager offset={offset} total={history.value?.total || 0} onChange={setOffset}/></Section>;
}
export function Marketing() {
    const [offset, setOffset] = useState(0), [code, setCode] = useState(''), action = useAction();
    const coupons = useLoad(async () => data(await api.GET('/api/v1/coupons', { params: { query: { offset, limit: 25 } } })), [offset]);
    const referral = useLoad(async () => data(await api.GET('/api/v1/referrals')));
    const rewards = useLoad(async () => data(await api.GET('/api/v1/referrals/rewards', { params: { query: { offset, limit: 25 } } })), [offset]);
    return <>{action.feedback}<Section title={t("app.7c4c9abaf057")}>{coupons.feedback}{coupons.value?.items.map(coupon => <article className="app-row" key={coupon.delivery_id}><div><h3>{coupon.code} · {coupon.discount_percent}%</h3><p>{t("app.5a347316dd36")}{date(coupon.expires_at)}</p></div><Status value={coupon.status}/></article>)}{!coupons.value?.items.length && <Empty />}<Pager offset={offset} total={coupons.value?.total || 0} onChange={setOffset}/></Section>
    <Section title={t("app.b0b0c93a7c1e")}>{referral.feedback}<p>{t("app.abc35186e42b")}<strong>{referral.value?.referral_code || t("app.03d171e7b93e")}</strong></p><p>{t("app.8b05945445b1")}{referral.value?.direct_referrals || 0}</p><button disabled={action.disabled} onClick={() => void action.run('referral', async () => { await api.POST('/api/v1/referrals/code', { body: {} }); referral.refresh(); })}>{t("app.fdc4517d51fe")}</button>
      <form onSubmit={e => { e.preventDefault(); void action.run(`bind:${code}`, async () => { await api.POST('/api/v1/referrals/binding', { body: { referral_code: code } }); referral.refresh(); }); }}><label>{t("app.1228fc4a2f17")}<input value={code} onChange={e => setCode(e.target.value)} required/></label><button disabled={action.disabled} type="submit">{t("app.11d7b9cfab76")}</button></form></Section>
    <Section title={t("app.095deba11a50")}>{rewards.feedback}{rewards.value?.items.map(reward => <div className="app-row" key={reward.id}><span>{money(reward.reward_amount_minor, reward.currency)} · {date(reward.created_at)}</span><Status value={reward.status}/></div>)}{!rewards.value?.items.length && <Empty />}</Section></>;
}
export function Balance() {
    const [offset, setOffset] = useState(0), [amount, setAmount] = useState('100'), [currency, setCurrency] = useState('RUB'), [methods, setMethods] = useState<Schemas['PaymentMethodSnapshot'][]>([]), [payment, setPayment] = useState<Schemas['PaymentAttemptSnapshot']>();
    const balances = useLoad(async () => data(await api.GET('/api/v1/balance'))), action = useAction();
    const history = useLoad(async () => data(await api.GET('/api/v1/balance/history', { params: { query: { offset, limit: 25 } } })), [offset]);
    const payments = useLoad(async () => data(await api.GET('/api/v1/payments', { params: { query: { offset, limit: 25 } } })), [offset]);
    const minor = () => { const digits = new Intl.NumberFormat(getLanguage(), { style: 'currency', currency }).resolvedOptions().maximumFractionDigits ?? 2; return Math.round(Number(amount) * 10 ** digits); };
    return <>{action.feedback}<Section title={t("app.9d4f37971434")}>{balances.feedback}{balances.value?.items.map(balance => <h3 key={balance.currency}>{money(balance.balance_minor, balance.currency)}</h3>)}{!balances.value?.items.length && <p>{t("app.c2490013c3ed")}</p>}
    <form onSubmit={e => { e.preventDefault(); void action.run('methods', async () => { setMethods(data(await api.GET('/api/v1/balance/topup-methods', { params: { query: { amount_minor: minor(), currency } } })).items); }); }}><fieldset disabled={action.disabled}><div className="app-fields"><label>{t("app.82f8e2b34dd3")}<input type="number" min="1" step="0.01" value={amount} onChange={e => { setAmount(e.target.value); setMethods([]); }} required/></label><label>{t("app.6aa14ce33b5a")}<input value={currency} maxLength={3} onChange={e => { setCurrency(e.target.value.toUpperCase()); setMethods([]); }} required/></label></div><button type="submit">{t("app.7d2a1bc3efaf")}</button></fieldset></form>
    <div className="app-actions">{methods.map(method => <button key={method.provider_id} disabled={action.disabled} onClick={() => void action.run(`topup:${currency}:${amount}:${method.provider_id}`, async (key) => {
                const result = data(await api.POST('/api/v1/balance/topups', { body: { amount_minor: minor(), currency, provider_id: method.provider_id, idempotency_key: key } }));
                setPayment(result.intent);
                payments.refresh();
            })}>{method.title}</button>)}</div>{payment && <Payment payment={payment} change={setPayment} refresh={() => { balances.refresh(); history.refresh(); payments.refresh(); }}/>}</Section>
    <Section title={t("app.4d52534b1ff4")}>{history.feedback}{history.value?.items.map(item => <div className="app-row" key={item.operation_id}><span>{money(item.delta_minor, item.currency)} · {item.operation_type}</span><span>{date(item.created_at)}</span></div>)}{!history.value?.items.length && <Empty />}<Pager offset={offset} total={history.value?.total || 0} onChange={setOffset}/></Section>
    <Section title={t("app.e50d0b7888b9")}>{payments.feedback}{payments.value?.items.map(item => <div className="app-row" key={item.public_intent_id}><span>{money(item.amount_minor, item.currency)} · <Status value={item.status}/></span><button onClick={() => setPayment(item)}>{t("app.43fdac596c1d")}</button></div>)}</Section></>;
}
function Payment({ payment, change, refresh }: {
    payment: Schemas['PaymentAttemptSnapshot'];
    change(value: Schemas['PaymentAttemptSnapshot']): void;
    refresh(): void;
}) {
    const action = useAction();
    return <article className="app-card"><h3>{t("app.055376d491bf")}{payment.public_intent_id}</h3><Status value={payment.status}/>{action.feedback}<div className="app-actions">
    {!isPreview && payment.payment_url && <a href={payment.payment_url} rel="noopener noreferrer" target="_blank">{t("app.b5d247f76d22")}</a>}
    <button disabled={action.disabled} onClick={() => void action.run('check', async () => { change(data(await api.POST('/api/v1/payments/{public_intent_id}/check', { params: { path: { public_intent_id: payment.public_intent_id } }, body: {} }))); refresh(); })}>{t("app.0060141d192c")}</button>
    {payment.provider_id === 'demo' && payment.status === 'pending' && <button disabled={action.disabled} onClick={() => void action.run('demo', async () => { change(data(await api.POST('/api/v1/payments/{public_intent_id}/confirm-demo', { params: { path: { public_intent_id: payment.public_intent_id } }, body: {} }))); refresh(); })}>{t("app.abe606127ece")}</button>}</div></article>;
}
export function Support({ admin = false, manage = false }: {
    admin?: boolean;
    manage?: boolean;
}) {
    const [offset, setOffset] = useState(0), [selected, setSelected] = useState<Schemas['SupportThread']>();
    const threads = useLoad(async () => admin ? data(await api.GET('/api/v1/admin/support', { params: { query: { offset, limit: 25 } } })) : data(await api.GET('/api/v1/support', { params: { query: { offset, limit: 25 } } })), [admin, offset]);
    const action = useAction();
    return <>{selected ? <Conversation thread={selected} admin={admin} manage={manage} back={() => { setSelected(undefined); threads.refresh(); }}/> : <>
    <Section title={t("app.3ab916e6e7fe")}>{threads.feedback}{threads.value?.items.map(thread => <article className="app-row" key={thread.id}><div><h3>{t("app.977441c94a5c")}{thread.id}</h3><Status value={thread.status}/><p>{thread.public_order_id ? t("app.a6ad79c23f4d", { p0: thread.public_order_id }) : t("app.ec314a18d55d")} · {date(thread.updated_at)}</p></div><button onClick={() => setSelected(thread)}>{t("app.56beeb984e8e")}</button></article>)}{!threads.value?.items.length && <Empty />}<Pager offset={offset} total={threads.value?.total || 0} onChange={setOffset}/></Section>
    {!admin && <Section title={t("app.cbcad7402b24")}>{action.feedback}<MessageComposer action={action} order submit={async (text, file_ids, key, public_order_id) => { setSelected(data(await api.POST('/api/v1/support', { body: { text, file_ids, idempotency_key: key, public_order_id: public_order_id || null } }))); }}/></Section>}
  </>}</>;
}
function plain(html: string) { return html.replace(/<[^>]*>/g, '').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#x27;|&#39;/g, "'").replace(/&amp;/g, '&'); }
function Conversation({ thread: original, back, admin, manage }: {
    thread: Schemas['SupportThread'];
    back(): void;
    admin: boolean;
    manage: boolean;
}) {
    const [thread, setThread] = useState(original), [offset, setOffset] = useState(0), action = useAction();
    const messages = useLoad(async () => data(await api.GET('/api/v1/support/{thread_id}/messages', { params: { path: { thread_id: thread.id }, query: { offset, limit: 25 } } })), [thread.id, offset]);
    return <Section title={t("app.a722e69a27de", { p0: thread.id })} action={<button onClick={back}>{t("app.1a9fb1f3cf8e")}</button>}>{action.feedback}{messages.feedback}<Status value={thread.status}/><p>{thread.public_order_id && t("app.26e69d734f1b", { p0: thread.public_order_id })}</p>
    <ul className="app-conversation">{messages.value?.items.map(item => <li key={item.id}><strong>{item.sender_type === 'admin' ? t("app.c0b744cf1cb0") : t("app.2a5c42af7c00")}</strong> <small>{date(item.created_at)}</small><p>{plain(item.text_html)}</p><FileLinks files={item.files}/></li>)}</ul><Pager offset={offset} total={messages.value?.total || 0} onChange={setOffset}/>
    <div className="app-actions"><button onClick={messages.refresh}>{t("app.6d0942d44675")}</button>{admin && manage && <><button disabled={action.disabled} onClick={() => void action.run('claim', async () => { await api.POST('/api/v1/admin/support/{thread_id}/claim', { params: { path: { thread_id: thread.id } }, body: {} }); })}>{t("app.9e0a307a0c9d")}</button><button disabled={action.disabled} onClick={() => void action.run('release', async () => { await api.POST('/api/v1/admin/support/{thread_id}/release', { params: { path: { thread_id: thread.id } }, body: {} }); })}>{t("app.f70184f36cf0")}</button></>}
      {(!admin || manage) && <button disabled={action.disabled} onClick={() => void action.run(`status:${thread.status}`, async () => { setThread(data(await api.PUT('/api/v1/support/{thread_id}/status', { params: { path: { thread_id: thread.id } }, body: { expected_status: thread.status, status: thread.status === 'open' ? 'closed' : 'open' } }))); })}>{thread.status === 'open' ? t("app.2cd05df59822") : t("app.3185acb4814d")}</button>}</div>
    {thread.status === 'open' && (!admin || manage) && <MessageComposer action={action} submit={async (text, file_ids, key) => { await api.POST('/api/v1/support/{thread_id}/messages', { params: { path: { thread_id: thread.id } }, body: { text, file_ids, idempotency_key: key } }); messages.refresh(); }}/>}
  </Section>;
}
function MessageComposer({ action, submit, order = false }: {
    action: ReturnType<typeof useAction>;
    order?: boolean;
    submit(text: string, files: string[], key: string, order: string): Promise<void>;
}) {
    const messageId = useId();
    const [text, setText] = useState(''), [files, setFiles] = useState<Schemas['FileSnapshot'][]>([]), [orderId, setOrderId] = useState('');
    return <form onSubmit={e => { e.preventDefault(); void action.run(`message:${text}:${files.map(file => file.file_id).join(',')}:${orderId}`, async (key) => { await submit(text, files.map(file => file.file_id), key, orderId); setText(''); setFiles([]); }); }}><fieldset disabled={action.disabled}>
    {order && <label>{t("app.debd698b9300")}<input value={orderId} onChange={e => setOrderId(e.target.value)}/></label>}<label htmlFor={messageId}>{t("app.3e0ccd92fa15")}</label><textarea id={messageId} value={text} onChange={e => setText(e.target.value)} maxLength={12000} required={!files.length}/>
    <label>{t("app.0aab577528e7")}<input type="file" disabled={files.length >= 10 || action.disabled} onChange={event => {
            const file = event.target.files?.[0];
            if (!file)
                return;
            void action.run(`file:${file.name}:${file.size}:${file.lastModified}`, async () => {
                if (file.size > 20 * 1024 * 1024)
                    throw new Error('file_too_large');
                const body = new FormData();
                body.append('file', file);
                const stored = data(await api.POST('/api/v1/files', { params: { query: { media_type: 'document' } }, body: { file: file as unknown as string }, bodySerializer: () => body }));
                setFiles(current => [...current, stored]);
            });
        }}/></label><ul>{files.map(file => <li key={file.file_id}>{file.file_name} <button type="button" onClick={() => setFiles(current => current.filter(item => item.file_id !== file.file_id))}>{t("app.07cb65087477")}</button></li>)}</ul><button type="submit">{t("app.ceb68a9287da")}</button></fieldset></form>;
}
