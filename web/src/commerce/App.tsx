import { getLanguage } from '@gimnast/sdk';
import { t } from '@gimnast/project-i18n';
import { useEffect, useRef, useState } from 'react';
import { api, applicationPath, navigateApplication, ApiError, getBootstrap, isPreview, loginUrl, type Schemas } from '@gimnast/sdk';
import './shop.css';
import Inventory, { inventoryError } from './Inventory';
type Order = Schemas['OrderSnapshot'];
type Cart = Schemas['CartSnapshot'];
type Form = Schemas['FormSnapshot'];
type Value = Schemas['FormAnswerSnapshot']['value'];
type Field = Schemas['FormFieldSnapshot'];
const statuses: Record<string, string> = { awaiting_form: t("app.028307a67788"), awaiting_confirmation: t("app.73eea4498c67"), completed: t("app.b459ff8f254e"),
    canceled: t("app.23a2a9bfcf74"), expired: t("app.409e310831bd"), pending: t("app.e16636cf0592"), confirmed: t("app.1c42287fd1c3"), not_required: t("app.545e90762297"),
    not_started: t("app.e16636cf0592"), queued: t("app.b22a2454bd69"), running: t("app.599ca07b8dd2"), awaiting_user: t("app.75119d4f63d6"),
    awaiting_admin: t("app.a8c2fc868912"), awaiting_external: t("app.f02cf7b4e091"), failed: t("app.8fd574c3c23f") };
function money(amount: number, currency: string) {
    if (currency === 'XTR')
        return `${amount} XTR`;
    try {
        const formatter = new Intl.NumberFormat(getLanguage(), { style: 'currency', currency });
        return formatter.format(amount / 10 ** (formatter.resolvedOptions().maximumFractionDigits ?? 2));
    }
    catch {
        return `${(amount / 100).toFixed(2)} ${currency}`;
    }
}
function required<T>(result: {
    data?: T;
}): T { if (result.data === undefined)
    throw new Error('empty_response'); return result.data; }
export default function App({ embedded = false }: {
    embedded?: boolean;
} = {}) {
    const bootstrap = getBootstrap();
    const authenticated = bootstrap.status === 'ready' && bootstrap.session.authenticated;
    const [inventoryAllowed, setInventoryAllowed] = useState(isPreview);
    const [path, setPath] = useState(embedded && applicationPath() === '/' ? '/catalog' : applicationPath());
    const currentPath = useRef(path);
    currentPath.current = path;
    const [groups, setGroups] = useState<Schemas['GroupSnapshot'][]>([]);
    const [products, setProducts] = useState<Schemas['ProductSnapshot'][]>([]);
    const [offers, setOffers] = useState<Schemas['OfferSnapshot'][]>([]);
    const [product, setProduct] = useState<Schemas['ProductSnapshot']>();
    const [cart, setCart] = useState<Cart>();
    const [orders, setOrders] = useState<Order[]>([]);
    const [order, setOrder] = useState<Order>();
    const [form, setForm] = useState<Form>();
    const [methods, setMethods] = useState<Schemas['PaymentMethodSnapshot'][]>([]);
    const [attempts, setAttempts] = useState<Schemas['PaymentAttemptSnapshot'][]>([]);
    const [loading, setLoading] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const [promo, setPromo] = useState('');
    const [offset, setOffset] = useState(0);
    const [total, setTotal] = useState(0);
    const keys = useRef(new Map<string, string>());
    const addVersions = useRef(new Map<string, number>());
    const running = useRef(false);
    const heading = useRef<HTMLHeadingElement>(null);
    const errorBox = useRef<HTMLDivElement>(null);
    const limit = 20;
    const isOrder = path.startsWith('/orders/');
    const isProduct = path.startsWith('/products/');
    const isGroup = path.startsWith('/groups/');
    const isCart = path === '/cart';
    const isHistory = path === '/orders';
    const isInventory = path === '/inventory';
    const privatePage = isCart || isOrder || isHistory || isInventory;
    const message = (value: unknown) => value instanceof ApiError && value.code.startsWith('stock_') ? inventoryError(value) : value instanceof ApiError && value.code === 'invalid_request'
        ? t("app.6051f44b73f3") : value instanceof ApiError && value.status === 403 ? t("app.1099a31999fb") : t("app.412e8f20acbe");
    const navigate = (next: string) => { if (embedded && next === '/')
        next = '/catalog'; navigateApplication(next); currentPath.current = next; setOffset(0); setPath(next); setError(''); setNotice(''); setForm(undefined); };
    const link = (href: string, label: string) => <a href={href} onClick={event => { if (!event.ctrlKey && !event.metaKey) {
        event.preventDefault();
        navigate(href);
    } }}>{label}</a>;
    useEffect(() => { const pop = () => { setPath(applicationPath()); setOffset(0); setForm(undefined); }; addEventListener('popstate', pop); return () => removeEventListener('popstate', pop); }, []);
    useEffect(() => { heading.current?.focus(); }, [path]);
    useEffect(() => { if (error)
        errorBox.current?.focus(); }, [error]);
    useEffect(() => {
        if (!authenticated || isPreview)
            return;
        let live = true;
        void api.GET('/api/v1/admin/inventory/access').then(result => { if (live)
            setInventoryAllowed(required(result).can_view); }).catch(() => { if (live)
            setInventoryAllowed(false); });
        return () => { live = false; };
    }, [authenticated]);
    async function refreshOrder(id: string) {
        const params = { path: { public_order_id: id } };
        const [current, available, payments] = await Promise.all([
            api.GET('/api/v1/orders/{public_order_id}', { params }),
            api.GET('/api/v1/orders/{public_order_id}/payment-methods', { params }),
            api.GET('/api/v1/orders/{public_order_id}/payments', { params }),
        ]);
        if (currentPath.current !== `/orders/${id}`)
            return;
        setOrder(required(current));
        setMethods(required(available).items);
        setAttempts(required(payments).items);
    }
    useEffect(() => {
        let live = true;
        setLoading(true);
        setError('');
        setOrder(undefined);
        setCart(undefined);
        setProduct(undefined);
        const params = { query: { offset, limit } };
        async function load() {
            if (privatePage && !authenticated)
                return;
            if (isInventory)
                return;
            if (isOrder) {
                await refreshOrder(decodeURIComponent(path.slice(8)));
                return;
            }
            if (isCart) {
                const data = required(await api.GET('/api/v1/cart'));
                if (live)
                    setCart(data);
                return;
            }
            if (isHistory) {
                const data = required(await api.GET('/api/v1/orders', { params }));
                if (live) {
                    setOrders(data.items);
                    setTotal(data.total);
                }
                return;
            }
            if (isProduct) {
                const product_id = Number(path.slice(10));
                const [detail, page] = await Promise.all([api.GET('/api/v1/catalog/products/{product_id}', { params: { path: { product_id } } }),
                    api.GET('/api/v1/catalog/products/{product_id}/offers', { params: { ...params, path: { product_id } } })]);
                if (live) {
                    setProduct(required(detail));
                    setOffers(required(page).items);
                    setTotal(required(page).total);
                }
                return;
            }
            if (isGroup) {
                const data = required(await api.GET('/api/v1/catalog/groups/{group_id}/products', { params: { ...params, path: { group_id: Number(path.slice(8)) } } }));
                if (live) {
                    setProducts(data.items);
                    setTotal(data.total);
                }
                return;
            }
            const data = required(await api.GET('/api/v1/catalog/groups', { params }));
            if (live) {
                setGroups(data.items);
                setTotal(data.total);
            }
        }
        void load().catch(value => { if (live)
            setError(message(value)); }).finally(() => { if (live)
            setLoading(false); });
        return () => { live = false; };
    }, [path, offset, authenticated]);
    async function run(label: string, work: (key: string) => Promise<void>) {
        if (running.current || isPreview)
            return;
        running.current = true;
        setBusy(true);
        setError('');
        setNotice('');
        label = `${path}:${label}`;
        const key = keys.current.get(label) || crypto.randomUUID();
        keys.current.set(label, key);
        try {
            await work(key);
            keys.current.delete(label);
            addVersions.current.delete(key);
        }
        catch (value) {
            setError(message(value));
        }
        finally {
            running.current = false;
            setBusy(false);
        }
    }
    const disabled = busy || isPreview;
    const title = isInventory ? t("app.7747d3635d2c") : isCart ? t("app.ec1808413ddc") : isHistory ? t("app.13fac71919ff") : isOrder ? t("app.92bdd22fa3f1") : product?.name || (isGroup ? t("app.c88677978b16") : t("app.d0ef3540b088"));
    const Main = embedded ? 'section' : 'main';
    const Heading = embedded ? 'h2' : 'h1';
    return <div className="shop">
    <a className="shop-skip" href="#shop-main">{t("app.f35ba214e95d")}</a>
    <header>{!embedded && <a className="shop-brand" href="/" onClick={e => { e.preventDefault(); navigate('/'); }}>{t("app.737b293f129b")}<span>{t("app.23e3c7064746")}</span></a>}
      <nav aria-label={t("app.23e3c7064746")}>{link('/', t("app.d0ef3540b088"))}{link('/cart', t("app.ec1808413ddc"))}{link('/orders', t("app.13fac71919ff"))}{inventoryAllowed && link('/inventory', t("app.7747d3635d2c"))}</nav></header>
    <Main id="shop-main" aria-label={t("app.23e3c7064746")}>
      <div className="shop-heading"><div><p className="shop-eyebrow">{isOrder ? t("app.fddf9e7f68fd") : t("app.93d19c7ce33a")}</p><Heading tabIndex={-1} ref={heading}>{title}</Heading></div>
        {!isPreview && <a className="shop-button" href={loginUrl}>{authenticated ? t("app.aecc997d3bc7") : t("app.8fc9ab2eeb38")}</a>}</div>
      {isPreview && <p className="shop-note">{t("app.dbfec72488c4")}</p>}
      {error && <div className="shop-error" role="alert" tabIndex={-1} ref={errorBox}>{error} <button onClick={() => location.reload()}>{t("app.603e460bf59c")}</button></div>}
      <p className="shop-status" role="status" aria-atomic="true">{busy ? t("app.9c27c381dd8b") : notice}</p>
      {loading && <p role="status">{t("app.22a5d9112486")}</p>}
      {privatePage && !authenticated ? <section className="shop-empty"><h2>{t("app.b2c630d11b49")}</h2><p>{t("app.2bec294268ce")}</p><a className="shop-button" href={loginUrl}>{t("app.8fc9ab2eeb38")}</a></section> : <>
        {isInventory && <Inventory />}
        {!privatePage && !loading && !isProduct && <div className="shop-grid">{(isGroup ? products : groups).map(item => <article key={item.id}>
          <CatalogMedia item={item}/><h2>{link(isGroup ? `/products/${item.id}` : `/groups/${item.id}`, item.name)}</h2><p>{'short_description' in item ? item.short_description : item.description}</p>
        </article>)}{total === 0 && <section className="shop-empty"><h2>{t("app.536e04bfdac8")}</h2><p>{t("app.c9c09f8f8080")}</p></section>}</div>}
        {isProduct && product && <><CatalogMedia item={product}/><p className="shop-description">{product.full_description}</p><div className="shop-grid">{offers.map(offer => <article key={offer.id}>
          <h2>{offer.name}</h2><p>{offer.description}</p><strong className="shop-price">{money(offer.price_minor, offer.currency)}</strong>
          {offer.stock_enabled && <p className="shop-stock">{offer.available_quantity === 0 ? t("app.bd374f46503b") : t("app.31454e27204d", { p0: offer.available_quantity })}</p>}
          {offer.requires_form && <p className="shop-muted">{t("app.27d35fd7ccda")}</p>}
          <div className="shop-actions"><button disabled={disabled || !authenticated || (offer.stock_enabled && offer.available_quantity === 0)} onClick={() => void run(`add:${offer.id}`, async (key) => {
                        if (!addVersions.current.has(key))
                            addVersions.current.set(key, required(await api.GET('/api/v1/cart')).version);
                        required(await api.POST('/api/v1/cart/items', { body: { offer_id: offer.id, quantity: 1, expected_version: addVersions.current.get(key)!, idempotency_key: key } }));
                        setNotice(t("app.b71b428ef5a9", { p0: offer.name }));
                    })}>{t("app.4a252fb127a9")}</button><button className="shop-secondary" disabled={disabled || !authenticated || (offer.stock_enabled && offer.available_quantity === 0)} onClick={() => void run(`buy:${offer.id}`, async (key) => {
                        const result = required(await api.POST('/api/v1/orders', { body: { items: [{ offer_id: offer.id, quantity: 1 }], promo_code: null, idempotency_key: key } }));
                        navigate(`/orders/${result.order.public_order_id}`);
                    })}>{t("app.c1d3b5a1476e")}</button></div>
        </article>)}</div></>}
        {isCart && cart && <><div className="shop-lines">{cart.items.map(item => <article key={`${item.id}:${item.version}`}>
          <div><h2>{item.offer?.name || t("app.4c64138df3b7")}</h2><p>{item.offer && money(item.offer.price_minor, item.offer.currency)}{t("app.0842f0061b18")}</p>{item.offer?.stock_enabled && <p>{t("app.692d2154f11c")}{item.offer.available_quantity}{t("app.dd29e8ecf15c")}</p>}</div>
          <Quantity value={item.quantity} single={item.offer?.quantity_mode === 'single'} disabled={disabled} onSave={quantity => void run(`set:${item.id}:${cart.version}:${quantity}`, async (key) => {
                        setCart(required(await api.PATCH('/api/v1/cart/items/{item_id}', { params: { path: { item_id: item.id } }, body: { quantity, expected_version: cart.version, idempotency_key: key } })));
                    })}/>
          <button className="shop-secondary" disabled={disabled} onClick={() => void run(`remove:${item.id}:${cart.version}`, async (key) => setCart(required(await api.DELETE('/api/v1/cart/items/{item_id}', { params: { path: { item_id: item.id } }, body: { expected_version: cart.version, idempotency_key: key } }))))}>{t("app.07cb65087477")}</button>
        </article>)}</div>{cart.items.length ? <section className="shop-summary"><h2>{t("app.da10b804a7a6")}</h2><p>{t("app.c92dee98613e")}</p>
          <button disabled={disabled || cart.items.some(item => !item.offer)} onClick={() => void run(`checkout:${cart.version}`, async (key) => {
                        const result = required(await api.POST('/api/v1/cart/checkout', { body: { expected_version: cart.version, idempotency_key: key, promo_code: null, restart: ['canceled', 'expired'].includes(cart.checkout_status || '') } }));
                        navigate(`/orders/${result.order.public_order_id}`);
                    })}>{['canceled', 'expired'].includes(cart.checkout_status || '') ? t("app.5390c387a987") : t("app.3b853f94a6cb")}</button>
          <button className="shop-secondary" disabled={disabled} onClick={() => void run(`clear:${cart.version}`, async (key) => setCart(required(await api.DELETE('/api/v1/cart', { body: { expected_version: cart.version, idempotency_key: key } }))))}>{t("app.8986af2ea000")}</button>
        </section> : <section className="shop-empty"><h2>{t("app.cea67e2c7c4f")}</h2><p>{t("app.a0803d9650f8")}</p>{link('/', t("app.2120998e2655"))}</section>}</>}
        {isHistory && !loading && <div className="shop-lines">{orders.map(item => <article key={item.public_order_id}><div><h2>{link(`/orders/${item.public_order_id}`, item.items.map(line => line.offer_name).join(', '))}</h2><p>{statuses[item.payment_status]} · {item.items.length}{t("app.0ac280649c7e")}</p></div><strong>{money(item.payable_amount_minor, item.currency)}</strong></article>)}{!orders.length && <p>{t("app.7984ed874f83")}</p>}</div>}
        {isOrder && order && <>
          <ol className="shop-steps" aria-label={t("app.66633d6864f4")}><li aria-current={order.checkout_status !== 'completed' ? 'step' : undefined}>{t("app.0dfd67ca03d7")}</li><li aria-current={order.checkout_status === 'completed' && order.payment_status === 'pending' ? 'step' : undefined}>{t("app.599099981297")}</li><li aria-current={['confirmed', 'not_required'].includes(order.payment_status) ? 'step' : undefined}>{t("app.ce12406d3f5a")}</li></ol>
          <p className="shop-muted">{order.public_order_id}</p>
          {order.stock_status === 'reserved' && order.stock_expires_at && <p className="shop-note">{t("app.b6be746f2377")}{new Date(order.stock_expires_at.replace(' ', 'T') + 'Z').toLocaleString(getLanguage())}{t("app.6bcf26191e7f")}</p>}
          {order.stock_status === 'released' && <p className="shop-note">{t("app.626a884bf9ef")}</p>}
          {order.stock_status === 'shortage' && <p className="shop-note" role="status">{t("app.887a4e026acb")}</p>}
          <div className="shop-lines">{order.items.map(item => <article key={item.id}><div><h2>{item.offer_name} <span className="shop-muted">× {item.quantity}</span></h2><p>{item.description}</p><p>{statuses[item.fulfillment_status]}</p>
            {item.requires_form && <p>{item.form_status === 'completed' ? t("app.0c2c1e3a82cb") : t("app.e9f8e3c75505")}</p>}
            {item.requires_form && (item.form_session_id || ['awaiting_form', 'awaiting_confirmation'].includes(order.checkout_status)) && <button className="shop-secondary" disabled={busy || (isPreview && !item.form_session_id)} onClick={() => {
                            if (item.form_session_id)
                                void api.GET('/api/v1/forms/{form_session_id}', { params: { path: { form_session_id: item.form_session_id } } }).then(result => setForm(required(result))).catch(value => setError(message(value)));
                            else
                                void run(`form:${item.id}`, async () => setForm(required(await api.POST('/api/v1/orders/{public_order_id}/items/{item_id}/form', { params: { path: { public_order_id: order.public_order_id, item_id: item.id } }, body: {} }))));
                        }}>{item.form_status === 'completed' || isPreview ? t("app.ea7614851bd7") : t("app.ee4f35a7ef32")}</button>}</div><strong>{money(item.payable_amount_minor, order.currency)}</strong></article>)}</div>
          {form && <OrderForm form={form} disabled={disabled} setForm={setForm} run={run} onComplete={async () => { setForm(undefined); await refreshOrder(order.public_order_id); }}/>}
          <section className="shop-summary"><div><p>{t("app.d13b02911c27")}<strong>{money(order.original_amount_minor, order.currency)}</strong></p><p>{t("app.2aed7dd54535")}<strong>{money(order.discount_amount_minor, order.currency)}</strong></p><h2>{t("app.b9a55b7ac0bc")}<strong>{money(order.payable_amount_minor, order.currency)}</strong></h2></div>
            {['awaiting_form', 'awaiting_confirmation'].includes(order.checkout_status) && <><form onSubmit={e => { e.preventDefault(); void run(`promo:${order.quote_version}:${promo}`, async () => setOrder(required(await api.POST('/api/v1/orders/{public_order_id}/promo', { params: { path: { public_order_id: order.public_order_id } }, body: { promo_code: promo, quote_version: order.quote_version } })))); }}>
              <label htmlFor="promo">{t("app.99dbbca32dae")}</label><div className="shop-actions"><input id="promo" value={promo} onChange={e => setPromo(e.target.value)} maxLength={32} autoComplete="off"/><button className="shop-secondary" disabled={disabled || !promo}>{t("app.e15f960d93eb")}</button></div></form>
              <button disabled={disabled || order.checkout_status !== 'awaiting_confirmation'} onClick={() => void run(`confirm:${order.quote_version}`, async () => {
                        await api.POST('/api/v1/orders/{public_order_id}/confirm', { params: { path: { public_order_id: order.public_order_id } }, body: { quote_version: order.quote_version } });
                        await refreshOrder(order.public_order_id);
                    })}>{t("app.c0c32978fbe2")}{money(order.payable_amount_minor, order.currency)}</button>
              <button className="shop-secondary" disabled={disabled} onClick={() => void run('cancel', async () => { setOrder(required(await api.POST('/api/v1/orders/{public_order_id}/cancel', { params: { path: { public_order_id: order.public_order_id } }, body: {} }))); setForm(undefined); })}>{t("app.f21b9607cd00")}</button>
              {order.checkout_status === 'awaiting_form' && <p>{t("app.2944e24f214e")}</p>}</>}
            {order.checkout_status === 'completed' && order.payment_status === 'pending' && <><h2>{t("app.c7c4bcf2b55f")}</h2><div className="shop-actions">{methods.map(method => <button key={method.provider_id} disabled={disabled} onClick={() => void run(`pay:${method.provider_id}:${order.latest_payment_attempt}`, async (key) => {
                            const result = required(await api.POST('/api/v1/orders/{public_order_id}/payments', { params: { path: { public_order_id: order.public_order_id } }, body: { provider_id: method.provider_id, idempotency_key: key, expected_attempt_number: order.latest_payment_attempt } }));
                            await refreshOrder(order.public_order_id);
                            setNotice(result.confirmed ? t("app.d909b7bd8ad4") : t("app.0e734d27f1a9"));
                        })}>{method.label || method.title}</button>)}</div>{!methods.length && <p>{t("app.b579424bf351")}</p>}</>}
            {['confirmed', 'not_required'].includes(order.payment_status) && <><h2>{statuses[order.payment_status]}</h2><p>{order.partially_fulfilled ? t("app.53e4d976758b", { p0: order.fulfilled_item_count, p1: order.items.length }) : statuses[order.fulfillment_status]}</p></>}
            {['canceled', 'expired'].includes(order.checkout_status) && <p>{t("app.1b0fcec4c686")}{link('/cart', t("app.f3fdd4a63714"))}</p>}
          </section>
          {!!attempts.length && <section><h2>{t("app.1d0f59fc3248")}</h2>{attempts.map(attempt => <article key={attempt.public_intent_id} className="shop-payment"><p>{t("app.db601099ebf5")}{attempt.attempt_number} · {statuses[attempt.status] || attempt.status}</p><div className="shop-actions">
            {attempt.status === 'pending' && attempt.payment_url && ['not_required', 'reserved'].includes(order.stock_status) && <a className="shop-button" href={attempt.payment_url} target="_blank" rel="noopener noreferrer">{t("app.b5d247f76d22")}</a>}
            {['created', 'pending', 'provider_confirmed'].includes(attempt.status) && <button className="shop-secondary" disabled={disabled} onClick={() => void run(`check:${attempt.public_intent_id}`, async () => { await api.POST('/api/v1/payments/{public_intent_id}/check', { params: { path: { public_intent_id: attempt.public_intent_id } }, body: {} }); await refreshOrder(order.public_order_id); })}>{t("app.0060141d192c")}</button>}
          </div></article>)}</section>}
          <button className="shop-secondary" disabled={busy} onClick={() => void refreshOrder(order.public_order_id).catch(value => setError(message(value)))}>{t("app.83553fb55857")}</button>
        </>}
        {!isOrder && !isCart && !isInventory && total > limit && <nav className="shop-actions" aria-label={t("app.9d8a501639d6")}><button disabled={!offset || loading} onClick={() => setOffset(Math.max(0, offset - limit))}>{t("app.1a9fb1f3cf8e")}</button><span>{offset + 1}–{Math.min(offset + limit, total)}{t("app.e029cc4b39ce")}{total}</span><button disabled={offset + limit >= total || loading} onClick={() => setOffset(offset + limit)}>{t("app.dc9450d2c273")}</button></nav>}
      </>}
    </Main><footer>{t("app.75a8451a8880")}</footer>
  </div>;
}
function Quantity({ value, single, disabled, onSave }: {
    value: number;
    single: boolean;
    disabled: boolean;
    onSave(value: number): void;
}) {
    const [draft, setDraft] = useState(String(value));
    return <form className="shop-quantity" onSubmit={e => { e.preventDefault(); onSave(Number(draft)); }}><label>{t("app.737f7561bd7f")}<input type="number" min="1" max={single ? 1 : 1000000} step="1" required value={draft} onChange={e => setDraft(e.target.value)} disabled={disabled || single}/></label><button className="shop-secondary" disabled={disabled || single || Number(draft) === value}>{t("app.b4d30cae5289")}</button></form>;
}
export function OrderForm({ form, disabled, setForm, run, onComplete, standalone = false }: {
    form: Form;
    disabled: boolean;
    setForm(value: Form): void;
    run(label: string, work: (key: string) => Promise<void>): Promise<void>;
    onComplete(): Promise<void>;
    standalone?: boolean;
}) {
    const [values, setValues] = useState<Record<string, Value>>({});
    const [fieldError, setFieldError] = useState('');
    useEffect(() => { setValues(Object.fromEntries(form.answers.map(answer => [answer.field_key, answer.value]))); }, [form.form_session_id]);
    const editable = form.status === 'active';
    const put = (field: Field, value: Value) => setValues(current => ({ ...current, [field.key]: value }));
    return <section className="shop-form"><h2>{form.title}</h2><p>{standalone ? t("app.41cd45d57557") : t("app.5ce83e0333f4")}</p>
    {form.fields.map(field => {
            const value = values[field.key];
            const id = `field-${field.key}`;
            const invalid = fieldError === field.key;
            const inputState = { "aria-invalid": invalid, "aria-describedby": invalid ? `${id}-error` : undefined };
            const media = ['photo', 'video', 'audio', 'document'].includes(field.field_type);
            return <form key={field.key} onSubmit={e => {
                    e.preventDefault();
                    setFieldError('');
                    void run(`answer:${form.version}:${field.key}:${JSON.stringify(value)}`, async () => {
                        try {
                            setForm(required(await api.PUT('/api/v1/forms/{form_session_id}/answers/{field_key}', { params: { path: { form_session_id: form.form_session_id, field_key: field.key } }, body: { expected_version: form.version, value: value ?? null } })));
                        }
                        catch (error) {
                            setFieldError(field.key);
                            throw error;
                        }
                    });
                }}><label htmlFor={id}>{field.label}{field.required && ' *'}</label>{field.help_text && <p>{field.help_text}</p>}
        {media ? <><input id={id} {...inputState} type="file" disabled={disabled || !editable} onChange={e => {
                        const file = e.target.files?.[0];
                        if (!file)
                            return;
                        setFieldError('');
                        void run(`upload:${form.version}:${field.key}:${file.name}`, async () => {
                            if (file.size > 20 * 1024 * 1024) {
                                setFieldError(field.key);
                                throw new Error('size');
                            }
                            const body = new FormData();
                            body.append('file', file);
                            const result = required(await api.POST('/api/v1/forms/{form_session_id}/fields/{field_key}/attachments', {
                                params: { path: { form_session_id: form.form_session_id, field_key: field.key }, query: { expected_version: form.version, media_type: field.field_type as 'document' | 'photo' | 'video' | 'audio' } },
                                body: { file: file as unknown as string }, bodySerializer: () => body,
                            }));
                            put(field, result.attachment_id);
                        });
                    }}/><p className="shop-muted">{t("app.764c71ab6d53")}</p>{typeof value === 'string' && <p>{t("app.3532f1ff1ff4")}</p>}{!isPreview && value && typeof value === 'object' && !Array.isArray(value) && 'reference' in value && <AttachmentLink value={value}/>}</>
                    : field.field_type === 'single_choice' ? <select id={id} {...inputState} value={typeof value === 'string' ? value : ''} required={field.required} disabled={disabled || !editable} onChange={e => put(field, e.target.value)}><option value="">{t("app.cbcc2c45175a")}</option>{field.options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select>
                        : field.field_type === 'multi_choice' ? <fieldset id={id}><legend>{field.label}</legend>{field.options.map(option => <label key={option.value}><input type="checkbox" disabled={disabled || !editable} checked={Array.isArray(value) && value.includes(option.value)} onChange={e => put(field, e.target.checked ? [...(Array.isArray(value) ? value : []), option.value] : (Array.isArray(value) ? value : []).filter(item => item !== option.value))}/>{option.label}</label>)}</fieldset>
                            : field.field_type === 'confirmation' ? <input id={id} {...inputState} type="checkbox" checked={value === true} disabled={disabled || !editable} onChange={e => put(field, e.target.checked)}/>
                                : ['contact', 'location'].includes(field.field_type) ? <StructuredField id={id} field={field} value={value} disabled={disabled || !editable} onChange={value => put(field, value)}/>
                                    : field.field_type === 'textarea' ? <textarea id={id} {...inputState} required={field.required} disabled={disabled || !editable} value={typeof value === 'string' ? value : ''} onChange={e => put(field, e.target.value)}/>
                                        : <input id={id} {...inputState} type={field.field_type === 'date' ? 'date' : field.field_type === 'number' ? 'number' : 'text'} step="any" placeholder={field.field_type === 'datetime' ? '2026-10-15 12:30' : undefined} required={field.required} disabled={disabled || !editable} value={typeof value === 'string' || typeof value === 'number' ? value : ''} onChange={e => put(field, e.target.value)}/>}
        {fieldError === field.key && <p role="alert" id={`${id}-error`}>{t("app.79bdaba09c42")}</p>}
        {form.answers.some(answer => answer.field_key === field.key) && <p className="shop-muted">{t("app.f82df9c3e7e3")}</p>}
        {editable && <button className="shop-secondary" disabled={disabled || (media && typeof value !== 'string')}>{t("app.93e6f6f09736")}</button>}
      </form>;
        })}
    <div className="shop-actions">{editable && <><button disabled={disabled} onClick={() => void run(`complete:${form.version}`, async () => { await api.POST('/api/v1/forms/{form_session_id}/complete', { params: { path: { form_session_id: form.form_session_id } }, body: { expected_version: form.version } }); await onComplete(); })}>{t("app.b100336a230c")}</button><button className="shop-secondary" disabled={disabled} onClick={() => void run(`cancel-form:${form.version}`, async () => { await api.POST('/api/v1/forms/{form_session_id}/cancel', { params: { path: { form_session_id: form.form_session_id } }, body: { expected_version: form.version } }); await onComplete(); })}>{standalone ? t("app.eb326c47dbba") : t("app.0bb1ddc3facb")}</button></>}<button className="shop-secondary" onClick={() => void onComplete()}>{standalone ? t("app.1a9fb1f3cf8e") : t("app.c5f5d0e72730")}</button></div>
  </section>;
}
function StructuredField({ id, field, value, disabled, onChange }: {
    id: string;
    field: Field;
    value: Value | undefined;
    disabled: boolean;
    onChange(value: Value): void;
}) {
    const current: Record<string, Value> = value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, Value> : {};
    const keys = field.field_type === 'contact' ? [['phone_number', t("app.822f9fd9ba2d")], ['first_name', t("app.1da7e9372e2f")], ['last_name', t("app.353eafa3bb36")]] : [['latitude', t("app.3dd6edf68bb7")], ['longitude', t("app.fa282f8efb9e")]];
    return <fieldset id={id}><legend>{field.label}</legend>{keys.map(([key, label]) => <label key={key}>{label}<input type={field.field_type === 'location' ? 'number' : key === 'phone_number' ? 'tel' : 'text'} step="any" disabled={disabled} value={String(current[key] ?? '')} onChange={e => onChange({ ...current, [key]: field.field_type === 'location' ? Number(e.target.value) : e.target.value })}/></label>)}</fieldset>;
}
function AttachmentLink({ value }: {
    value: Value;
}) {
    if (!value || typeof value !== 'object' || Array.isArray(value))
        return null;
    const record = value as Record<string, unknown>;
    const reference = record.reference as Record<string, unknown> | undefined;
    if (!reference || reference.provider !== 'core' || typeof reference.token !== 'string')
        return null;
    return <a href={`/api/v1/files/${encodeURIComponent(reference.token)}`} download>{typeof record.file_name === 'string' ? record.file_name : t("app.aa29796d8c3e")}</a>;
}
function CatalogMedia({ item }: {
    item: {
        media_url?: string | null;
        media_type?: string | null;
        name: string;
    };
}) {
    if (!item.media_url || isPreview)
        return null;
    if (item.media_type === 'photo')
        return <img className="shop-media" src={item.media_url} alt={item.name} loading="lazy"/>;
    if (item.media_type === 'video')
        return <video className="shop-media" src={item.media_url} controls preload="metadata"/>;
    return <a href={item.media_url} download>{t("app.94971d267cde")}</a>;
}
