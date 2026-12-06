import { t } from '@gimnast/project-i18n';
import { useEffect, useRef, useState } from 'react';
import { api, ApiError, isPreview, type Schemas } from '@gimnast/sdk';
type Entry = Schemas['InventoryOffer'];
type Stock = Schemas['StockSnapshot'];
function required<T>(result: {
    data?: T;
}): T { if (result.data === undefined)
    throw new Error('empty_response'); return result.data; }
export function inventoryError(value: unknown): string {
    const messages: Record<string, string> = {
        stock_version_conflict: t("app.1c0ec330fa1e"),
        stock_below_reserved: t("app.ef14211775fe"),
        stock_mode_in_use: t("app.5c4f31661cbd"),
        stock_unavailable: t("app.3009f2964473"),
        stock_reservation_expired: t("app.5af576b7a891"),
        stock_idempotency_conflict: t("app.c17ab64f1124"),
        stock_order_not_paid_shortage: t("app.7b2980e629a8"),
        stock_invalid_duration: t("app.cc5d1181b375"),
    };
    return value instanceof ApiError && messages[value.code] ? messages[value.code]
        : value instanceof ApiError && value.status === 403 ? t("app.8cec8a4b0dd8") : t("app.0c32d011ec48");
}
export default function Inventory() {
    const [access, setAccess] = useState<Schemas['InventoryAccess']>();
    const [entries, setEntries] = useState<Entry[]>([]);
    const [selected, setSelected] = useState<Entry>();
    const [movements, setMovements] = useState<Schemas['StockMovement'][]>([]);
    const [historyOffset, setHistoryOffset] = useState(0);
    const [historyTotal, setHistoryTotal] = useState(0);
    const [offset, setOffset] = useState(0);
    const [total, setTotal] = useState(0);
    const [policy, setPolicy] = useState<Schemas['StockPolicy']>();
    const [seconds, setSeconds] = useState('1800');
    const [busy, setBusy] = useState(false);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const [orderId, setOrderId] = useState('');
    const [order, setOrder] = useState<Schemas['OrderSnapshot']>();
    const running = useRef(false);
    const disabled = busy || isPreview;
    async function work(task: () => Promise<void>) {
        if (running.current || isPreview)
            return;
        running.current = true;
        setBusy(true);
        setError('');
        setNotice('');
        try {
            await task();
        }
        catch (value) {
            setError(inventoryError(value));
        }
        finally {
            running.current = false;
            setBusy(false);
        }
    }
    async function refresh() {
        const [offers, settings] = await Promise.all([api.GET('/api/v1/admin/inventory/offers', { params: { query: { offset, limit: 20 } } }), api.GET('/api/v1/admin/inventory/policy')]);
        setEntries(required(offers).items);
        setTotal(required(offers).total);
        setPolicy(required(settings));
        setSeconds(String(required(settings).reservation_seconds));
    }
    useEffect(() => {
        let live = true;
        setLoading(true);
        void Promise.all([api.GET('/api/v1/admin/inventory/offers', { params: { query: { offset, limit: 20 } } }), api.GET('/api/v1/admin/inventory/policy'), api.GET('/api/v1/admin/inventory/access')])
            .then(([offers, settings, permissions]) => { if (live) {
            setAccess(required(permissions));
            setEntries(required(offers).items);
            setTotal(required(offers).total);
            setPolicy(required(settings));
            setSeconds(String(required(settings).reservation_seconds));
        } })
            .catch(value => { if (live)
            setError(inventoryError(value)); }).finally(() => { if (live)
            setLoading(false); });
        return () => { live = false; };
    }, [offset]);
    useEffect(() => {
        let live = true;
        if (selected)
            void api.GET('/api/v1/admin/inventory/offers/{offer_id}/history', { params: { path: { offer_id: selected.offer.id }, query: { offset: historyOffset, limit: 10 } } })
                .then(result => { if (live) {
                setMovements(required(result).items);
                setHistoryTotal(required(result).total);
            } }).catch(value => { if (live)
                setError(inventoryError(value)); });
        return () => { live = false; };
    }, [selected, historyOffset]);
    return <section className="shop-inventory">
    <p>{t("app.9ed76c65ca10")}</p>
    {error && <p role="alert" className="shop-error">{error}</p>}
    <p role="status">{busy ? t("app.9c27c381dd8b") : notice}</p>
    <button className="shop-secondary" disabled={busy} onClick={() => { setSelected(undefined); void refresh().catch(value => setError(inventoryError(value))); }}>{t("app.38581eed4e14")}</button>
    {loading && <p role="status">{t("app.22a5d9112486")}</p>}
    <div className="shop-lines">{entries.map(entry => <article key={entry.offer.id}><div><h2>{entry.offer.name}{entry.archived ? t("app.12ad51c57546") : ''}</h2>
      <p>{entry.stock.enabled ? t("app.dc6e3710612b", { p0: entry.stock.available, p1: entry.stock.reserved, p2: entry.stock.on_hand }) : t("app.4119450dc2f0")}</p></div>
      <button className="shop-secondary" onClick={() => { setSelected(entry); setHistoryOffset(0); setMovements([]); }}>{t("app.52c108f58b29")}</button></article>)}</div>
    {total > 20 && <nav className="shop-actions" aria-label={t("app.0d635ea815a2")}><button disabled={!offset || loading} onClick={() => setOffset(Math.max(0, offset - 20))}>{t("app.1a9fb1f3cf8e")}</button><span>{offset + 1}–{Math.min(offset + 20, total)}{t("app.e029cc4b39ce")}{total}</span><button disabled={offset + 20 >= total || loading} onClick={() => setOffset(offset + 20)}>{t("app.dc9450d2c273")}</button></nav>}
    {selected && <section className="shop-form"><h2>{selected.offer.name}{t("app.6e6a5755436f")}</h2>
      {access?.can_manage && <StockEditor key={`${selected.offer.id}:${selected.stock.version}`} stock={selected.stock} disabled={disabled} save={async (body) => {
                    await work(async () => {
                        const stock = required(await api.PUT('/api/v1/admin/inventory/offers/{offer_id}', { params: { path: { offer_id: selected.offer.id } }, body }));
                        setSelected({ ...selected, stock });
                        setEntries(current => current.map(entry => entry.offer.id === stock.offer_id ? { ...entry, stock } : entry));
                        setNotice(t("app.369bb80b0292"));
                    });
                }}/>}
      <h3>{t("app.9d444769c920")}</h3><div className="shop-movements">{movements.map(item => <article key={item.id}><p><time>{item.created_at} UTC</time> · {{ adjustment: t("app.a516030435ff"), reserved: t("app.65afece11a04"), released: t("app.37bd46eff01f"), consumed: t("app.ae1c6a41fded") }[item.kind]}</p><p>{t("app.dc0f493acbca")}{item.delta_on_hand}{t("app.ddfe5224a8c0")}{item.delta_reserved}; {item.actor_id ? t("app.710bdb82a181", { p0: item.actor_id }) : t("app.64f8e042cc9c")}</p>{item.kind === 'adjustment' && <p>{item.reason}</p>}</article>)}</div>
      {!movements.length && <p>{t("app.ecc765e563af")}</p>}
      {historyTotal > 10 && <nav className="shop-actions" aria-label={t("app.51f4561f97c3")}><button disabled={!historyOffset} onClick={() => setHistoryOffset(Math.max(0, historyOffset - 10))}>{t("app.0eae17da8800")}</button><button disabled={historyOffset + 10 >= historyTotal} onClick={() => setHistoryOffset(historyOffset + 10)}>{t("app.d6b81dbbd644")}</button></nav>}
    </section>}
    {policy && <form className="shop-form" onSubmit={e => { e.preventDefault(); void work(async () => { const result = required(await api.PUT('/api/v1/admin/inventory/policy', { body: { reservation_seconds: Number(seconds), expected_seconds: policy.reservation_seconds } })); setPolicy(result); setNotice(t("app.0d1bc95dc520")); }); }}>
      <h2>{t("app.27f73ae1a860")}</h2><label htmlFor="stock-seconds">{t("app.65817bb89d2e")}</label><input id="stock-seconds" type="number" min="300" max="86400" step="1" value={seconds} required disabled={disabled || !access?.can_manage} onChange={e => setSeconds(e.target.value)}/><p>{t("app.8726939f9d10")}</p>{access?.can_manage && <button disabled={disabled || Number(seconds) === policy.reservation_seconds}>{t("app.c90da447adc6")}</button>}
    </form>}
    {access?.can_view_orders && <section className="shop-form"><h2>{t("app.bb8959385ff8")}</h2><p>{t("app.77858549a028")}</p>
      <form onSubmit={e => { e.preventDefault(); void work(async () => setOrder(required(await api.GET('/api/v1/admin/inventory/orders/{public_order_id}', { params: { path: { public_order_id: orderId } } })))); }}>
        <label htmlFor="stock-order">{t("app.15b59f1d374e")}</label><input id="stock-order" value={orderId} maxLength={128} required disabled={disabled} onChange={e => { setOrderId(e.target.value); setOrder(undefined); }}/><button className="shop-secondary" disabled={disabled}>{t("app.e24053475f45")}</button>
      </form>
      {order && <div><p>{order.public_order_id} · {order.stock_status === 'shortage' ? t("app.cd1de59ea0f7") : order.stock_status === 'consumed' ? t("app.4ecfbbebef8b") : t("app.743f15b64d6d")}</p><ul>{order.items.map(item => <li key={item.id}>{item.offer_name} × {item.quantity}</li>)}</ul>
        {access?.can_allocate && order.stock_status === 'shortage' && <button disabled={disabled} onClick={() => void work(async () => { setOrder(required(await api.POST('/api/v1/admin/inventory/orders/{public_order_id}/allocate', { params: { path: { public_order_id: order.public_order_id } }, body: { expected_version: order.version } }))); setNotice(t("app.3a170e4f3875")); await refresh(); })}>{t("app.4681707f4a45")}</button>}</div>}
    </section>}
  </section>;
}
function StockEditor({ stock, disabled, save }: {
    stock: Stock;
    disabled: boolean;
    save(body: Schemas['UpdateStock']): Promise<void>;
}) {
    const [enabled, setEnabled] = useState(stock.enabled);
    const [quantity, setQuantity] = useState(String(stock.on_hand));
    const [reason, setReason] = useState('');
    const key = useRef<{
        fingerprint: string;
        key: string;
    } | undefined>(undefined);
    return <form onSubmit={e => {
            e.preventDefault();
            const fingerprint = JSON.stringify([enabled, quantity, reason]);
            if (key.current?.fingerprint !== fingerprint)
                key.current = { fingerprint, key: crypto.randomUUID() };
            void save({ enabled, on_hand: Number(quantity), reason, expected_version: stock.version, idempotency_key: key.current.key });
        }}><label><input type="checkbox" checked={enabled} disabled={disabled} onChange={e => setEnabled(e.target.checked)}/>{t("app.5485f960bae9")}</label>
    <label htmlFor="stock-quantity">{t("app.d6dcc68ae28b")}</label><input id="stock-quantity" type="number" min={stock.reserved} max="1000000000" step="1" required disabled={disabled} value={quantity} onChange={e => setQuantity(e.target.value)}/>
    <label htmlFor="stock-reason">{t("app.034ecde73c90")}</label><textarea id="stock-reason" maxLength={500} required disabled={disabled} value={reason} onChange={e => setReason(e.target.value)}/><p>{t("app.83c21cec4c45")}{stock.version}{t("app.aba7eba9afc8")}{stock.reserved}{t("app.c3f23eb82392")}</p><button disabled={disabled || !reason.trim()}>{t("app.8fe3ff006b1b")}</button>
  </form>;
}
