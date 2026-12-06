import { getLanguage } from '@gimnast/sdk';
import Seller from './Seller';
import OrderQuestion from './OrderQuestion';
import { t } from '@gimnast/project-i18n';
import { useEffect, useRef, useState } from 'react';
import { api, applicationPath, navigateApplication, ApiError, getBootstrap, isPreview, loginUrl, type Schemas } from '@gimnast/sdk';
import { ArrowLeft, ArrowRight, Check, ChevronRight, Minus, PackageOpen, Plus, ShoppingBasket, Trash2 } from 'lucide-react';
import { CatalogList, ShopHeader, ShopLink, entryCount } from './Storefront';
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
        const units = amount / 10 ** (formatter.resolvedOptions().maximumFractionDigits ?? 2);
        return Number.isInteger(units)
            ? new Intl.NumberFormat(getLanguage(), { style: 'currency', currency, maximumFractionDigits: 0 }).format(units)
            : formatter.format(units);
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
    const [singleGroup, setSingleGroup] = useState(false);
    const [permissions, setPermissions] = useState<string[] | null>(isPreview ? [] : null);
    const editCatalog = !!permissions?.includes('core.catalog.manage');
    const readOrders = !!permissions?.includes('core.orders.view');
    const managePayments = !!permissions?.includes('core.payments.manage');
    const telegramUrl = bootstrap.status === 'ready' ? bootstrap.session.telegram_bot_url : null;
    const providerUrl = managePayments && telegramUrl ? telegramUrl + '?start=shop_providers' : null;
    const [groups, setGroups] = useState<Schemas['GroupSnapshot'][]>([]);
    const [products, setProducts] = useState<Schemas['ProductSnapshot'][]>([]);
    const [offers, setOffers] = useState<Schemas['OfferSnapshot'][]>([]);
    const [product, setProduct] = useState<Schemas['ProductSnapshot']>();
    const [cart, setCart] = useState<Cart>();
    const [confirmClear, setConfirmClear] = useState(false);
    const cartRevision = useRef(0);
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
    const previousPath = useRef(path);
    const errorBox = useRef<HTMLDivElement>(null);
    const limit = 20;
    const isOrder = path.startsWith('/orders/');
    const isProduct = path.startsWith('/products/');
    const isGroup = path.startsWith('/groups/');
    const isCart = path === '/cart';
    const isHistory = path === '/orders';
    const isInventory = path === '/inventory';
    const isSeller = path === '/manage';
    const privatePage = isCart || isOrder || isHistory || isInventory || isSeller;
    const message = (value: unknown) => value instanceof ApiError && value.code.startsWith('stock_') ? inventoryError(value) : value instanceof ApiError && value.code === 'invalid_request'
        ? t("app.6051f44b73f3") : value instanceof ApiError && value.status === 403 ? t("app.1099a31999fb") : t("app.412e8f20acbe");
    const navigate = (next: string) => { if (embedded && next === '/')
        next = '/catalog'; navigateApplication(next); if (!embedded) window.scrollTo(0, 0); currentPath.current = next; setOffset(0); setPath(next); setError(''); setNotice(''); setForm(undefined); };
    const link = (href: string, label: string) => <ShopLink path={href} navigate={navigate}>{label}</ShopLink>;
    function updateCart(value: Cart) {
        cartRevision.current++;
        setCart(value);
    }
    useEffect(() => {
        if (!authenticated || isCart) return;
        let live = true;
        const revision = cartRevision.current;
        void api.GET('/api/v1/cart').then(result => {
            if (live && revision === cartRevision.current) setCart(required(result));
        }).catch(() => { /* The cart screen handles request errors when opened. */ });
        return () => { live = false; };
    }, [authenticated, path]);
    useEffect(() => { const pop = () => { setPath(applicationPath()); setOffset(0); setForm(undefined); }; addEventListener('popstate', pop); return () => removeEventListener('popstate', pop); }, []);
    useEffect(() => {
        if (previousPath.current !== path) heading.current?.focus({ preventScroll: true });
        previousPath.current = path;
        setConfirmClear(false);
    }, [path]);
    useEffect(() => { if (error)
        errorBox.current?.focus(); }, [error]);
    useEffect(() => {
        if (!authenticated || isPreview)
            return;
        let live = true;
        void api.GET('/api/v1/account/capabilities').then(result => {
            if (live) setPermissions(required(result).permissions);
        }).catch(() => { if (live) setPermissions([]); });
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
        setProduct(undefined);
        const params = { query: { offset, limit } };
        async function load() {
            if (privatePage && !authenticated)
                return;
            if (isInventory || isSeller)
                return;
            if (isOrder) {
                await refreshOrder(decodeURIComponent(path.slice(8)));
                return;
            }
            if (isCart) {
                const data = required(await api.GET('/api/v1/cart'));
                if (live)
                    updateCart(data);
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
            let groupId = isGroup ? Number(path.slice(8)) : null;
            if (groupId === null) {
                const first = required(await api.GET('/api/v1/catalog/groups', { params: { query: { offset: 0, limit } } }));
                if (!live) return;
                setSingleGroup(first.total === 1);
                if (first.total === 1) setGroups(first.items);
                if (first.total !== 1) {
                    const page = offset ? required(await api.GET('/api/v1/catalog/groups', { params })) : first;
                    if (live) { setGroups(page.items); setTotal(page.total); }
                    return;
                }
                groupId = first.items[0].id;
            }
            const data = required(await api.GET('/api/v1/catalog/groups/{group_id}/products',
                { params: { ...params, path: { group_id: groupId } } }));
            if (live) { setProducts(data.items); setTotal(data.total); }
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
    const showProducts = isGroup || singleGroup;
    const totals = new Map<string, number>();
    for (const item of cart?.items || []) {
        if (item.offer) totals.set(item.offer.currency, (totals.get(item.offer.currency) || 0) + item.quantity * item.offer.price_minor);
    }
    const title = isSeller ? t("shop.manage") : isInventory ? t("app.7747d3635d2c") : isCart ? t("app.ec1808413ddc") : isHistory ? t("app.13fac71919ff") : isOrder ? t("app.92bdd22fa3f1") : product?.name || (isGroup ? t("app.c88677978b16") : t("app.d0ef3540b088"));
    const catalogue = !privatePage && !isProduct;
    const cover = catalogue && !isGroup;
    const groupTitle = isGroup ? groups.find(group => group.id === Number(path.slice(8)))?.name : undefined;
    const previousOrder = cart?.checkout_public_order_id && !['canceled', 'expired'].includes(cart.checkout_status || '') ? cart.checkout_public_order_id : null;
    const checkoutIssue = cart?.checkout_issue;
    const cartSize = (cart?.items || []).reduce((sum, item) => sum + item.quantity, 0);
    const Main = embedded ? 'section' : 'main';
    const Heading = embedded ? 'h2' : 'h1';
    return <div className={embedded ? 'shop shop-embedded' : 'shop'}>
    <a className="shop-skip" href="#shop-main">{t("app.f35ba214e95d")}</a>
    <ShopHeader path={path} navigate={navigate} seller={editCatalog || readOrders} inventory={inventoryAllowed} authenticated={authenticated} count={cartSize} embedded={embedded}/>
    <Main id="shop-main" aria-label={t("app.23e3c7064746")}>
      {(isProduct || isGroup || isCart || isOrder) && <ShopLink path={isOrder ? '/orders' : isProduct && product && !singleGroup ? '/groups/' + product.group_id : '/'} navigate={navigate} className="shop-back">
          <ArrowLeft size={16} aria-hidden="true"/>{isOrder ? t('app.13fac71919ff') : t('shop.back_catalog')}
      </ShopLink>}
      <div className={cover ? 'shop-cover' : 'shop-heading'}><Heading tabIndex={-1} ref={heading}>{groupTitle || title}</Heading>
        {cover && !loading && !error && total > 0 && <p className="shop-cover-count">{entryCount(total, showProducts)}</p>}
      </div>
      {isPreview && <p className="shop-note">{t("app.dbfec72488c4")}</p>}
      {error && <div className="shop-error" role="alert" tabIndex={-1} ref={errorBox}>{error} <button onClick={() => location.reload()}>{t("app.603e460bf59c")}</button></div>}
      <p className="shop-status" role="status" aria-atomic="true">{busy ? t("app.9c27c381dd8b") : notice}{!busy && notice && isProduct && <ShopLink path="/cart" navigate={navigate}>{t("shop.open_cart")} <ArrowRight size={15} aria-hidden="true"/></ShopLink>}</p>
      {loading && <p role="status">{t("app.22a5d9112486")}</p>}
      {privatePage && !authenticated ? <section className="shop-empty"><h2>{t("app.b2c630d11b49")}</h2><p>{t("app.2bec294268ce")}</p><a className="shop-button" href={loginUrl}>{t("app.8fc9ab2eeb38")}</a></section> : <>
        {isInventory && <Inventory />}
        {isSeller && !permissions && <p role="status">{t("app.22a5d9112486")}</p>}
        {isSeller && permissions && !editCatalog && !readOrders && <p>{t("app.1099a31999fb")}</p>}
        {isSeller && (editCatalog || readOrders) && <Seller editCatalog={editCatalog} readOrders={readOrders} providerUrl={providerUrl} disabled={disabled}
            run={run} openProduct={id => navigate(`/products/${id}`)} money={money}/>}
        {catalogue && !loading && !error && <>{total > 0 ? <>
            {cover && <h2 className="shop-section-heading">{showProducts ? t('shop.all_products') : t('shop.collections')}</h2>}
            <CatalogList entries={showProducts ? products : groups} navigate={navigate} money={money}/>
        </> : <section className="shop-empty"><PackageOpen aria-hidden="true"/><h2>{t("shop.empty")}</h2><p>{editCatalog ? t("shop.empty_owner") : t("shop.empty_visitor")}</p>
            {editCatalog && <button onClick={() => navigate('/manage')}>{t("shop.first")}</button>}</section>}</>}
        {isProduct && product && <div className={product.media_url && !isPreview ? 'shop-detail shop-with-media' : 'shop-detail'}>
          {product.media_url && !isPreview && <div className="shop-detail-media"><CatalogMedia item={product}/></div>}<div className="shop-detail-content">
          {(product.full_description || product.short_description) && <p className="shop-description">{product.full_description || product.short_description}</p>}
          {!authenticated && !isPreview && <p><a href={loginUrl}>{t("shop.sign_in_buy")}</a></p>}
          {total > 1 && <h2 className="shop-section-heading">{t('shop.variants')}</h2>}
          <div className="shop-grid shop-offers">{offers.map(offer => <article key={offer.id} className="shop-offer">
          <div className="shop-offer-head">{(total > 1 || offer.name !== product.name) && <h2>{offer.name}</h2>}<strong className="shop-price">{money(offer.price_minor, offer.currency)}</strong></div>
          {offer.description && <p>{offer.description}</p>}
          {offer.stock_enabled && <p className={offer.available_quantity === 0 ? "shop-stock shop-sold-out" : "shop-stock"}>{offer.available_quantity === 0 ? t("app.bd374f46503b") : t("app.31454e27204d", { p0: offer.available_quantity })}</p>}
          {offer.requires_form && <p className="shop-muted">{t("app.27d35fd7ccda")}</p>}
          <div className="shop-actions"><button disabled={disabled || !authenticated || (offer.stock_enabled && offer.available_quantity === 0)} onClick={() => void run(`add:${offer.id}`, async (key) => {
                        if (!addVersions.current.has(key))
                            addVersions.current.set(key, required(await api.GET('/api/v1/cart')).version);
                        updateCart(required(await api.POST('/api/v1/cart/items', { body: { offer_id: offer.id, quantity: 1, expected_version: addVersions.current.get(key)!, idempotency_key: key } })));
                        setNotice(total === 1 ? t("shop.added") : t("app.b71b428ef5a9", { p0: offer.name }));
                    })}><Plus size={17} aria-hidden="true"/>{t("app.4a252fb127a9")}</button><button className="shop-secondary" disabled={disabled || !authenticated || (offer.stock_enabled && offer.available_quantity === 0)} onClick={() => void run(`buy:${offer.id}`, async (key) => {
                        const result = required(await api.POST('/api/v1/orders', { body: { items: [{ offer_id: offer.id, quantity: 1 }], promo_code: null, idempotency_key: key } }));
                        navigate(`/orders/${result.order.public_order_id}`);
                    })}>{t("app.c1d3b5a1476e")}</button></div>
        </article>)}</div></div></div>}
        {isCart && !loading && cart && <div className="shop-cart-layout"><div className="shop-lines shop-cart-lines">{cart.items.map(item => <article key={item.id}>
          <div className="shop-cart-item-head"><h2>{item.offer?.product_name || item.offer?.name || t('app.4c64138df3b7')}</h2>
            {item.offer?.product_name && item.offer.name !== item.offer.product_name && <p>{item.offer.name}</p>}
            {item.offer && <p>{money(item.offer.price_minor, item.offer.currency)}{t('app.0842f0061b18')}</p>}
            {item.offer?.stock_enabled && (item.offer.available_quantity ?? 0) < item.quantity && <p className="shop-shortage">{t('app.31454e27204d', { p0: item.offer.available_quantity ?? 0 })}</p>}</div>
          <div className="shop-line-total">{item.offer && money(item.quantity * item.offer.price_minor, item.offer.currency)}</div>
          <Quantity value={item.quantity} single={item.offer?.quantity_mode === 'single'} max={item.offer?.stock_enabled ? item.offer.available_quantity ?? undefined : undefined} disabled={disabled || !item.offer} onSave={quantity => void run(`set:${item.id}:${cart.version}:${quantity}`, async (key) => {
                        updateCart(required(await api.PATCH('/api/v1/cart/items/{item_id}', { params: { path: { item_id: item.id } }, body: { quantity, expected_version: cart.version, idempotency_key: key } })));
                    })}/>
          <button className="shop-remove" aria-label={t("app.07cb65087477")} title={t("app.07cb65087477")} disabled={disabled} onClick={() => void run(`remove:${item.id}:${cart.version}`, async (key) => updateCart(required(await api.DELETE('/api/v1/cart/items/{item_id}', { params: { path: { item_id: item.id } }, body: { expected_version: cart.version, idempotency_key: key } }))))}><Trash2 size={18} aria-hidden="true"/></button>
        </article>)}</div>{cart.items.length ? <section className="shop-summary"><h2>{t("shop.subtotal")}</h2>
          {cart.items.every(item => item.offer) ? Array.from(totals, ([currency, amount]) => <strong className="shop-price" key={currency}>{money(amount, currency)}</strong>) : null}
          {checkoutIssue && !previousOrder && <p>{t(checkoutIssue === 'mixed_currency' ? 'shop.mixed_currency' : 'shop.unavailable')}</p>}
          {previousOrder ? <ShopLink path={'/orders/' + previousOrder} navigate={navigate} className="shop-button shop-checkout">{t('shop.previous_order')}</ShopLink> :
          <button className="shop-checkout" disabled={disabled || !!checkoutIssue} onClick={() => void run(`checkout:${cart.version}`, async (key) => {
                        const result = required(await api.POST('/api/v1/cart/checkout', { body: { expected_version: cart.version, idempotency_key: key, promo_code: null, restart: ['canceled', 'expired'].includes(cart.checkout_status || '') } }));
                        navigate(`/orders/${result.order.public_order_id}`);
                    })}>{['canceled', 'expired'].includes(cart.checkout_status || '') ? t("app.5390c387a987") : t("app.3b853f94a6cb")}</button>}
          <ShopLink path="/" navigate={navigate} className="shop-continue">{t('shop.continue_shopping')} <ArrowRight size={15} aria-hidden="true"/></ShopLink>
          {confirmClear && <p>{t('shop.clear_confirm')}</p>}
          {confirmClear ? <div className="shop-actions"><button className="shop-secondary" onClick={() => setConfirmClear(false)}>{t('shop.keep_cart')}</button><button className="shop-clear" disabled={disabled} onClick={() => void run(`clear:${cart.version}`, async (key) => updateCart(required(await api.DELETE('/api/v1/cart', { body: { expected_version: cart.version, idempotency_key: key } }))))}>{t("app.8986af2ea000")}</button></div> : <button className="shop-clear" disabled={disabled} onClick={() => setConfirmClear(true)}>{t("app.8986af2ea000")}</button>}
        </section> : <section className="shop-empty"><ShoppingBasket aria-hidden="true"/><h2>{t("app.cea67e2c7c4f")}</h2><p>{t("app.a0803d9650f8")}</p><ShopLink path="/" navigate={navigate} className="shop-button">{t("app.2120998e2655")}</ShopLink></section>}</div>}
        {isHistory && !loading && <div className="shop-lines shop-history">{orders.map(item => <article key={item.public_order_id}><div><span className="shop-muted">{t('shop.order_number', { id: item.public_order_id })}</span><h2>{link(`/orders/${item.public_order_id}`, item.items.map(line => line.product_name || line.offer_name).join(', '))}</h2>
            <p>{['expired', 'canceled'].includes(item.checkout_status) ? statuses[item.checkout_status] : item.fulfillment_status === 'completed' ? t('shop.fulfilled') : statuses[item.payment_status]}</p></div><strong>{money(item.payable_amount_minor, item.currency)}</strong><ChevronRight size={18} aria-hidden="true"/></article>)}
            {!orders.length && <section className="shop-empty"><PackageOpen aria-hidden="true"/><h2>{t("app.7984ed874f83")}</h2><ShopLink path="/" navigate={navigate} className="shop-button">{t('app.2120998e2655')}</ShopLink></section>}</div>}
        {isOrder && order && <>
          <ol className="shop-steps" aria-label={t("app.66633d6864f4")}><li aria-current={order.checkout_status !== 'completed' ? 'step' : undefined}>{t("app.0dfd67ca03d7")}</li><li aria-current={order.checkout_status === 'completed' && order.payment_status === 'pending' ? 'step' : undefined}>{t("app.599099981297")}</li><li aria-current={['confirmed', 'not_required'].includes(order.payment_status) ? 'step' : undefined}>{t("app.ce12406d3f5a")}</li></ol>
          <p className="shop-order-number">{t("shop.order_number", { id: order.public_order_id })}</p>
          {order.stock_status === 'reserved' && order.stock_expires_at && <p className="shop-note">{t("app.b6be746f2377")}{new Date(order.stock_expires_at.replace(' ', 'T') + 'Z').toLocaleString(getLanguage())}{t("app.6bcf26191e7f")}</p>}
          {order.stock_status === 'released' && <p className="shop-note">{t("app.626a884bf9ef")}</p>}
          {order.stock_status === 'shortage' && <p className="shop-note" role="status">{t("app.887a4e026acb")}</p>}
          <div className="shop-lines">{order.items.map(item => <article key={item.id}><div><h2>{[item.product_name, item.offer_name !== item.product_name && item.offer_name].filter(Boolean).join(" · ")} <span className="shop-muted">× {item.quantity}</span></h2><p>{item.description}</p>{order.checkout_status === "completed" && ["confirmed", "not_required"].includes(order.payment_status) && <p>{statuses[item.fulfillment_status]}</p>}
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
                        })}>{method.label || method.title}</button>)}</div>{!methods.length && <div><p>{t("app.b579424bf351")}</p>{providerUrl && <a href={providerUrl} target="_blank" rel="noopener noreferrer">{t('shop.providers')}</a>}</div>}</>}
            {order.checkout_status === 'completed' && ['confirmed', 'not_required'].includes(order.payment_status) && <><h2>{statuses[order.payment_status]}</h2><p>{order.partially_fulfilled ? t("app.53e4d976758b", { p0: order.fulfilled_item_count, p1: order.items.length }) : order.fulfillment_status === 'completed' ? t('shop.fulfilled') : ['queued', 'running', 'awaiting_admin', 'not_started'].includes(order.fulfillment_status) ? t('shop.processing') : statuses[order.fulfillment_status]}</p></>}
            {['canceled', 'expired'].includes(order.checkout_status) && <p>{t("app.1b0fcec4c686")}{link('/cart', t("app.f3fdd4a63714"))}</p>}
          </section>
          {!!attempts.length && <section><h2>{t("app.1d0f59fc3248")}</h2>{attempts.map(attempt => <article key={attempt.public_intent_id} className="shop-payment"><p>{t("app.db601099ebf5")}{attempt.attempt_number} · {statuses[attempt.status] || attempt.status}</p><div className="shop-actions">
            {attempt.status === 'pending' && attempt.payment_url && ['not_required', 'reserved'].includes(order.stock_status) && <a className="shop-button" href={attempt.payment_url} target="_blank" rel="noopener noreferrer">{t("app.b5d247f76d22")}</a>}
            {['created', 'pending', 'provider_confirmed'].includes(attempt.status) && <button className="shop-secondary" disabled={disabled} onClick={() => void run(`check:${attempt.public_intent_id}`, async () => { await api.POST('/api/v1/payments/{public_intent_id}/check', { params: { path: { public_intent_id: attempt.public_intent_id } }, body: {} }); await refreshOrder(order.public_order_id); })}>{t("app.0060141d192c")}</button>}
          </div></article>)}</section>}
          <OrderQuestion key={order.public_order_id} orderId={order.public_order_id} disabled={disabled} run={run}/>
          <button className="shop-secondary" disabled={busy} onClick={() => void refreshOrder(order.public_order_id).catch(value => setError(message(value)))}>{t("app.83553fb55857")}</button>
        </>}
        {!isOrder && !isCart && !isInventory && !isSeller && total > limit && <nav className="shop-actions" aria-label={t("app.9d8a501639d6")}><button disabled={!offset || loading} onClick={() => setOffset(Math.max(0, offset - limit))}>{t("app.1a9fb1f3cf8e")}</button><span>{offset + 1}–{Math.min(offset + limit, total)}{t("app.e029cc4b39ce")}{total}</span><button disabled={offset + limit >= total || loading} onClick={() => setOffset(offset + limit)}>{t("app.dc9450d2c273")}</button></nav>}
      </>}
    </Main>
  </div>;
}
function Quantity({ value, single, max = 1000000, disabled, onSave }: {
    value: number; single: boolean; max?: number; disabled: boolean; onSave(value: number): void;
}) {
    const [draft, setDraft] = useState(String(value));
    useEffect(() => setDraft(String(value)), [value]);
    if (single) return <span className="shop-single-quantity">{t("shop.single_quantity", { value })}</span>;
    const limit = Math.min(max, 1000000);
    const change = Number(draft);
    return <form className="shop-quantity" onSubmit={event => {
        event.preventDefault();
        if (Number.isInteger(change) && change >= 1 && change <= limit && change !== value) onSave(change);
    }}>
        <div className="shop-stepper"><button type="button" disabled={disabled || value <= 1} aria-label={t('shop.decrease')} onClick={() => onSave(value - 1)}><Minus size={16}/></button>
            <input aria-label={t('app.737f7561bd7f')} type="number" inputMode="numeric" min="1" max={limit} step="1" required value={draft} onChange={event => setDraft(event.target.value)} disabled={disabled}/>
            <button type="button" aria-label={t('shop.increase')} disabled={disabled || value >= limit} onClick={() => onSave(value + 1)}><Plus size={16}/></button></div>
        {change !== value && <button className="shop-secondary" disabled={disabled || change < 1 || change > limit}><Check size={15}/>{t('app.b4d30cae5289')}</button>}
    </form>;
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
