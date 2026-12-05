import { t } from '@gimnast/project-i18n';
import { CatalogMediaEditor } from './Media';
import { useState } from 'react';
import { api, type Schemas } from '@gimnast/sdk';
import { data, date, Empty, localized, money, Pager, Section, Status, useAction, useLoad } from './ui';
import { FormSession } from './User';
import type { Permissions } from './Admin';
import { OrderHistory } from './AdminHistory';
type CatalogRecord = Schemas['GroupAdmin'] | Schemas['ProductAdmin'] | Schemas['OfferAdmin'];
export function CatalogAdmin({ manage }: {
    manage: boolean;
}) {
    const [kind, setKind] = useState<'groups' | 'products' | 'offers'>('groups'), [offset, setOffset] = useState(0), [selected, setSelected] = useState<CatalogRecord>();
    const list = useLoad(async () => kind === 'groups' ? data(await api.GET('/api/v1/admin/catalog/groups', { params: { query: { offset, limit: 25 } } })) : kind === 'products' ? data(await api.GET('/api/v1/admin/catalog/products', { params: { query: { offset, limit: 25 } } })) : data(await api.GET('/api/v1/admin/catalog/offers', { params: { query: { offset, limit: 25 } } })), [kind, offset]);
    const settings = useLoad(async () => data(await api.GET('/api/v1/admin/catalog/settings'))), action = useAction();
    const [key, setKey] = useState(''), [name, setName] = useState(''), [description, setDescription] = useState(''), [fullDescription, setFullDescription] = useState(''), [parent, setParent] = useState(''), [amount, setAmount] = useState('0'), [currency, setCurrency] = useState('RUB'), [visible, setVisible] = useState(true), [active, setActive] = useState(true), [sort, setSort] = useState(0), [quantity, setQuantity] = useState<Schemas['CreateOffer']['quantity_mode']>('single'), [limit, setLimit] = useState(''), [form, setForm] = useState(''), [workflow, setWorkflow] = useState(''), [access, setAccess] = useState('{"grants":[],"quotas":[]}'), [metadata, setMetadata] = useState('{}');
    const edit = (item?: CatalogRecord) => { setSelected(item); setKey(item ? 'offer_key' in item ? item.offer_key : 'product_key' in item ? item.product_key : item.group_key : ''); setName(item ? localized(item.name) : ''); setDescription(item ? localized('product_key' in item ? item.short_description : item.description) : ''); setFullDescription(item && 'full_description' in item ? localized(item.full_description) : ''); setParent(item ? 'product_id' in item ? String(item.product_id) : 'group_id' in item ? String(item.group_id) : '' : ''); setAmount(item && 'price_minor' in item ? String(item.price_minor) : '0'); setCurrency(item && 'currency' in item ? item.currency : 'RUB'); setActive(item?.active ?? true); setVisible(item?.visible ?? true); setSort(item?.sort_order || 0); setQuantity(item && 'quantity_mode' in item ? item.quantity_mode : 'single'); setLimit(item && 'purchase_limit' in item && item.purchase_limit ? String(item.purchase_limit) : ''); setForm(item && 'pre_payment_form_revision_id' in item && item.pre_payment_form_revision_id ? String(item.pre_payment_form_revision_id) : ''); setWorkflow(item && 'fulfillment_workflow_revision_id' in item && item.fulfillment_workflow_revision_id ? String(item.fulfillment_workflow_revision_id) : ''); setAccess(JSON.stringify(item && 'access_config' in item ? item.access_config : { grants: [], quotas: [] }, null, 2)); setMetadata(JSON.stringify(item && 'metadata' in item ? item.metadata : {}, null, 2)); };
    async function save() {
        const flags = { name, active, visible, sort_order: sort };
        if (kind === 'groups') {
            const body = { ...flags, description };
            if (selected)
                await api.PUT('/api/v1/admin/catalog/groups/{group_id}', { params: { path: { group_id: selected.id } }, body: { ...body, expected_version: selected.version } });
            else
                await api.POST('/api/v1/admin/catalog/groups', { body: { ...body, group_key: key } });
        }
        else if (kind === 'products') {
            const body = { ...flags, group_id: Number(parent), short_description: description, full_description: fullDescription, metadata: JSON.parse(metadata) };
            if (selected)
                await api.PUT('/api/v1/admin/catalog/products/{product_id}', { params: { path: { product_id: selected.id } }, body: { ...body, expected_version: selected.version } });
            else
                await api.POST('/api/v1/admin/catalog/products', { body: { ...body, product_key: key } });
        }
        else {
            const body = { ...flags, product_id: Number(parent), description, price_minor: Number(amount), currency, quantity_mode: quantity, purchase_limit: limit ? Number(limit) : null, pre_payment_form_revision_id: form ? Number(form) : null, fulfillment_workflow_revision_id: workflow ? Number(workflow) : null, access_config: JSON.parse(access) };
            if (selected)
                await api.PUT('/api/v1/admin/catalog/offers/{offer_id}', { params: { path: { offer_id: selected.id } }, body: { ...body, expected_version: selected.version } });
            else
                await api.POST('/api/v1/admin/catalog/offers', { body: { ...body, offer_key: key } });
        }
        list.refresh();
        edit();
    }
    return <>{action.feedback}<Section title={t("app.c32d6475aad4")}>{settings.feedback}{settings.value && <label className="app-check"><input type="checkbox" checked={settings.value.enabled} disabled={!manage || action.disabled} onChange={e => { const enabled = e.target.checked; void action.run('catalog-enabled', async () => { settings.setValue(data(await api.PUT('/api/v1/admin/catalog/settings', { body: { enabled } }))); }); }}/>{t("app.57ea8106fe3d")}</label>}<div className="app-actions">{(['groups', 'products', 'offers'] as const).map((value, i) => <button key={value} onClick={() => { setKind(value); setOffset(0); edit(); }}>{[t("app.cd8c58735108"), t("app.cf928bcc8d5f"), t("app.0d635ea815a2")][i]}</button>)}</div>{list.feedback}{list.value?.items.map(item => <div className="app-row" key={item.id}><div><h3>{localized(item.name)} · № {item.id}</h3><p>{'price_minor' in item ? money(item.price_minor, item.currency) : item.is_archived ? t("app.34886925697b") : item.visible ? t("app.b3a3941764c9") : t("app.3576a0a1aa31")}</p></div><button onClick={() => edit(item)}>{t("app.ea1f40824607")}</button></div>)}{!list.value?.items.length && <Empty />}<Pager offset={offset} total={list.value?.total || 0} onChange={setOffset}/></Section>
    <Section title={selected ? t("app.5f37b929adfb", { p0: selected.id, p1: selected.version }) : t("app.6a30aeb4a74c")} action={<button onClick={() => edit()}>{t("app.8e860067f70a")}</button>}><form onSubmit={e => { e.preventDefault(); void action.run(`catalog:${kind}:${selected?.id || key}`, save); }}><fieldset disabled={!manage || action.disabled}><div className="app-fields"><label>{t("app.248f99a1d270")}<input value={key} onChange={e => setKey(e.target.value)} disabled={!!selected} required/></label><label>{t("app.0918b4ba9268")}<input value={name} onChange={e => setName(e.target.value)} required/></label>{kind !== 'groups' && <label>{kind === 'products' ? t("app.f92e6e694500") : t("app.706a9627e276")}<input type="number" min="1" value={parent} onChange={e => setParent(e.target.value)} required/></label>}<label>{t("app.2b89fb9670a8")}<input type="number" value={sort} onChange={e => setSort(Number(e.target.value))}/></label></div><label>{t("app.b3680f2cba5f")}<textarea value={description} onChange={e => setDescription(e.target.value)}/></label><div className="app-actions"><label className="app-check"><input type="checkbox" checked={active} onChange={e => setActive(e.target.checked)}/>{t("app.68505b6d0475")}</label><label className="app-check"><input type="checkbox" checked={visible} onChange={e => setVisible(e.target.checked)}/>{t("app.4ae0c537b7c7")}</label></div>
      {kind === 'products' && <><label>{t("app.909f24aac85a")}<textarea value={fullDescription} onChange={e => setFullDescription(e.target.value)}/></label><label>{t("app.58b93b11b7be")}<textarea value={metadata} onChange={e => setMetadata(e.target.value)}/></label></>}
      {kind === 'offers' && <><div className="app-fields"><label>{t("app.2b0e29462d5e")}<input type="number" min="0" step="1" value={amount} onChange={e => setAmount(e.target.value)} required/></label><label>{t("app.6aa14ce33b5a")}<input value={currency} onChange={e => setCurrency(e.target.value.toUpperCase())} required/></label><label>{t("app.0bdc04dd329b")}<input type="number" min="1" value={limit} onChange={e => setLimit(e.target.value)}/></label><label>{t("app.737f7561bd7f")}<select value={quantity} onChange={e => setQuantity(e.target.value as Schemas['CreateOffer']['quantity_mode'])}>{['single', 'workflow', 'access_duration', 'access_capacity'].map(mode => <option key={mode}>{mode}</option>)}</select></label><label>{t("app.2f895f9d376e")}<input type="number" min="1" value={form} onChange={e => setForm(e.target.value)}/></label><label>{t("app.3d604f3c763c")}<input type="number" min="1" value={workflow} onChange={e => setWorkflow(e.target.value)}/></label></div><label>{t("app.22c79b6f61c2")}<textarea value={access} onChange={e => setAccess(e.target.value)}/></label></>}
      <button type="submit">{t("app.d547619e11d5")}</button></fieldset></form>{selected && kind !== 'offers' && 'has_media' in selected && <CatalogMediaEditor kind={kind} record={selected} disabled={!manage || action.disabled} changed={value => { setSelected(value); list.refresh(); }}/>}{selected && manage && <button disabled={action.disabled} onClick={() => void action.run(`archive:${selected.id}`, async () => { const body = { archived: !selected.is_archived, expected_version: selected.version }; if (kind === 'groups')
        await api.PUT('/api/v1/admin/catalog/groups/{group_id}/archive', { params: { path: { group_id: selected.id } }, body });
    else if (kind === 'products')
        await api.PUT('/api/v1/admin/catalog/products/{product_id}/archive', { params: { path: { product_id: selected.id } }, body });
    else
        await api.PUT('/api/v1/admin/catalog/offers/{offer_id}/archive', { params: { path: { offer_id: selected.id } }, body }); list.refresh(); edit(); })}>{selected.is_archived ? t("app.d314390d1ef9") : t("app.1137508af8ff")}</button>}</Section>
  </>;
}
export function OrdersAdmin({ allowed }: {
    allowed: Permissions;
}) {
    const [offset, setOffset] = useState(0), [selected, setSelected] = useState<string>(), [account, setAccount] = useState(''), [filter, setFilter] = useState<number>();
    const list = useLoad(async () => data(await api.GET('/api/v1/admin/orders', { params: { query: { offset, limit: 25, user_id: filter } } })), [offset, filter]);
    return selected ? <OrderDetail id={selected} allowed={allowed} back={() => { setSelected(undefined); list.refresh(); }}/> : <Section title={t("app.5b1d42386b6d")}><form onSubmit={e => { e.preventDefault(); setFilter(account ? Number(account) : undefined); setOffset(0); }}><label>{t("app.56d357783070")}<input type="number" min="1" value={account} onChange={e => setAccount(e.target.value)}/></label><button type="submit">{t("app.be6156b8e4de")}</button></form>{list.feedback}{list.value?.items.map(order => <div className="app-row" key={order.public_order_id}><div><h3>{order.public_order_id}</h3><p>{order.items.length}{t("app.9b92e6f8dedc")}{money(order.payable_amount_minor, order.currency)}</p><Status value={order.payment_status}/> <Status value={order.fulfillment_status}/></div><button onClick={() => setSelected(order.public_order_id)}>{t("app.c8eb114cc0dd")}</button></div>)}{!list.value?.items.length && <Empty />}<Pager offset={offset} total={list.value?.total || 0} onChange={setOffset}/></Section>;
}
function OrderDetail({ id, back, allowed }: {
    id: string;
    back(): void;
    allowed: Permissions;
}) {
    const order = useLoad(async () => data(await api.GET('/api/v1/admin/orders/{public_order_id}', { params: { path: { public_order_id: id } } })), [id]);
    const forms = useLoad(async () => allowed('core.forms.view') ? data(await api.GET('/api/v1/admin/orders/{public_order_id}/forms', { params: { path: { public_order_id: id } } })) : { items: [], total: 0 }, [id]);
    const payments = useLoad(async () => allowed('core.payments.view') ? data(await api.GET('/api/v1/admin/orders/{public_order_id}/payments', { params: { path: { public_order_id: id } } })) : { items: [], total: 0 }, [id]);
    const action = useAction(), [form, setForm] = useState<string>();
    if (form)
        return <FormSession id={form} admin back={() => setForm(undefined)}/>;
    return <Section title={t("app.a6ad79c23f4d", { p0: id })} action={<button onClick={back}>{t("app.1a9fb1f3cf8e")}</button>}>{order.feedback}{action.feedback}{order.value && <><h3>{money(order.value.payable_amount_minor, order.value.currency)}</h3><Status value={order.value.checkout_status}/> <Status value={order.value.payment_status}/>
    {order.value.items.map(item => <article className="app-row" key={item.id}><div><h3>{item.offer_name}</h3><p>{item.quantity}{t("app.c511baa0ab4b")}{money(item.payable_amount_minor, order.value!.currency)}</p><Status value={item.fulfillment_status}/><p>{item.workflow_run_id && t("app.389639a07db5", { p0: item.workflow_run_id })}</p></div></article>)}
    {allowed('core.orders.manage') && ['awaiting_form', 'awaiting_confirmation'].includes(order.value.checkout_status) && <button disabled={action.disabled} onClick={() => void action.run('cancel', async () => { order.setValue(data(await api.POST('/api/v1/admin/orders/{public_order_id}/cancel', { params: { path: { public_order_id: id } }, body: {} }))); })}>{t("app.d774410af4e9")}</button>}
    <OrderHistory id={id} allowed={allowed}/>
    {allowed('core.forms.view') && <><h3>{t("app.62550bd8dd9d")}</h3>{forms.feedback}{forms.value?.items.map(item => <div className="app-row" key={item.form_session_id}><span>{item.form_key} · <Status value={item.status}/></span><button onClick={() => setForm(item.form_session_id)}>{t("app.e3fa138ad417")}</button></div>)}</>}
    {allowed('core.payments.view') && <><h3>{t("app.527369637c83")}</h3>{payments.feedback}{payments.value?.items.map(item => <p key={item.public_intent_id}>{item.provider_id} · {money(item.amount_minor, item.currency)} · <Status value={item.status}/></p>)}</>}
  </>}</Section>;
}
export function PaymentsAdmin({ allowed }: {
    allowed: Permissions;
}) {
    const [offset, setOffset] = useState(0), [selected, setSelected] = useState<Schemas['PaymentAdmin']>();
    const list = useLoad(async () => data(await api.GET('/api/v1/admin/payments', { params: { query: { offset, limit: 25 } } })), [offset]);
    const providers = useLoad(async () => data(await api.GET('/api/v1/admin/payments/providers'))), action = useAction();
    return <>{action.feedback}<Section title={t("app.e50d0b7888b9")} action={allowed('core.payments.manage') && <button disabled={action.disabled} onClick={() => void action.run('recover', async () => { await api.POST('/api/v1/admin/payments/recovery', { body: {} }); list.refresh(); })}>{t("app.a3b7e58ddca3")}</button>}>{list.feedback}{list.value?.items.map(payment => <div className="app-row" key={payment.public_intent_id}><div><h3>{money(payment.amount_minor, payment.currency)} · № {payment.user_id}</h3><Status value={payment.status}/><p>{payment.provider_id} · {date(payment.created_at)}</p></div><button onClick={() => setSelected(payment)}>{t("app.da4da4e3527c")}</button></div>)}{!list.value?.items.length && <Empty />}<Pager offset={offset} total={list.value?.total || 0} onChange={setOffset}/></Section>{selected && <PaymentDetail payment={selected} close={() => setSelected(undefined)}/>}
    <Section title={t("app.6ab243ee1427")}>{providers.feedback}{providers.value?.items.map(provider => <Provider key={provider.provider_id} provider={provider} manage={allowed('core.payments.manage')} refresh={providers.refresh}/>)}</Section></>;
}
function PaymentDetail({ payment, close }: {
    payment: Schemas['PaymentAdmin'];
    close(): void;
}) {
    const effects = useLoad(async () => data(await api.GET('/api/v1/admin/payments/{public_intent_id}/effects', { params: { path: { public_intent_id: payment.public_intent_id } } })), [payment.public_intent_id]);
    return <Section title={t("app.924060632e41", { p0: payment.public_intent_id })} action={<button onClick={close}>{t("app.a7a4033657e8")}</button>}><Status value={payment.status}/><p>{t("app.16c9f4f0f420")}{payment.provider_id} · {payment.provider_status || t("app.7dc9d6b26c0f")}</p><p>{t("app.01a5088f539f")}{payment.last_error_code || t("app.43e5ab70f691")}</p>{effects.feedback}{effects.value?.items.map(effect => <p key={effect.effect_key}>{effect.effect_key} · <Status value={effect.status}/></p>)}</Section>;
}
function Provider({ provider, manage, refresh }: {
    provider: Schemas['ProviderDiagnostic'];
    manage: boolean;
    refresh(): void;
}) {
    const action = useAction(), [patch, setPatch] = useState<Record<string, string | boolean>>({}), [review, setReview] = useState<Schemas['ProviderReview']>();
    async function save(confirmation?: string) { const result = data(await api.PUT('/api/v1/admin/payments/providers/{provider_id}', { params: { path: { provider_id: provider.provider_id } }, body: { patch, confirmation } })); if (result.review)
        setReview(result.review);
    else {
        setPatch({});
        setReview(undefined);
        refresh();
    } }
    return <article className="app-card"><h3>{provider.title}</h3><p>{provider.enabled ? t("app.0b8162990567") : t("app.5a577d905660")} · {provider.configured ? t("app.0a7069890317") : t("app.246f6eaed1c1")} · {provider.currencies.join(', ')}</p>{action.feedback}{provider.configuration && <form onSubmit={e => { e.preventDefault(); void action.run(`provider:${provider.provider_id}`, () => save()); }}><fieldset disabled={!manage || action.disabled}>{Object.entries(provider.configuration.fields).map(([key, value]) => typeof value === 'boolean' ? <label className="app-check" key={key}><input type="checkbox" checked={Boolean(patch[key] ?? value)} onChange={e => { setReview(undefined); setPatch({ ...patch, [key]: e.target.checked }); }}/>{key}</label> : <label key={key}>{key}{typeof value === 'object' && value.configured && t("app.059540238350")}<input type={typeof value === 'object' ? 'password' : 'text'} autoComplete="off" value={String(patch[key] ?? (typeof value === 'string' ? value : ''))} onChange={e => { setReview(undefined); setPatch({ ...patch, [key]: e.target.value }); }}/></label>)}<button type="submit">{t("app.d5c911ec8d62")}</button></fieldset></form>}
    {review && <div className="app-error"><h3>{t("app.6448b13a812a")}</h3><p>{t("app.af30f63a54d3")}{review.total}{t("app.7fdf587421a5")}</p>{review.items.map(item => <p key={item.intent_id}>{item.intent_id} · {money(item.charge_amount_minor, item.charge_currency)}</p>)}<button disabled={action.disabled} onClick={() => void action.run('provider-confirm', () => save(review.confirmation))}>{t("app.5981ce1c084f")}</button></div>}</article>;
}
