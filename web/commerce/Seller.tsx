import { useEffect, useState } from 'react';
import { api, getLanguage, type Schemas } from '@gimnast/sdk';
import { t } from '@gimnast/project-i18n';

type Props = {
    editCatalog: boolean;
    readOrders: boolean;
    providerUrl: string | null;
    disabled: boolean;
    run(label: string, work: (key: string) => Promise<void>): Promise<void>;
    openProduct(id: number): void;
    money(amount: number, currency: string): string;
};

export default function Seller({ editCatalog, readOrders, providerUrl, disabled, run, openProduct, money }: Props) {
    const [groups, setGroups] = useState<Schemas['GroupAdmin'][]>([]);
    const [groupId, setGroupId] = useState(0);
    const [name, setName] = useState('');
    const [price, setPrice] = useState('');
    const [orders, setOrders] = useState<Schemas['OrderSnapshot'][]>([]);
    const [total, setTotal] = useState(0);
    const [offset, setOffset] = useState(0);
    const [reload, setReload] = useState(0);
    const [loading, setLoading] = useState(true);
    const [failed, setFailed] = useState(false);
    const [notice, setNotice] = useState('');
    useEffect(() => {
        let live = true;
        setLoading(true);
        setFailed(false);
        async function load() {
            if (editCatalog) {
                const available: Schemas['GroupAdmin'][] = [];
                let next = 0;
                let count = 0;
                do {
                    const { data } = await api.GET('/api/v1/admin/catalog/groups', { params: { query: { offset: next, limit: 50 } } });
                    if (!data || !live) return;
                    available.push(...data.items.filter(group => !group.is_archived && group.active && group.visible));
                    next += data.items.length;
                    count = data.items.length ? data.total : next;
                } while (next < count);
                if (live) { setGroups(available); setGroupId(previous => available.some(g => g.id === previous) ? previous : available[0]?.id || 0); }
            }
            if (readOrders) {
                const { data } = await api.GET('/api/v1/admin/orders', { params: { query: { fulfillment_status: 'awaiting_admin', offset, limit: 20 } } });
                if (data && live) {
                    setOrders(data.items);
                    setTotal(data.total);
                    if (offset > 0 && !data.items.length) setOffset(Math.max(0, offset - 20));
                }
            }
        }
        void load().catch(() => { if (live) setFailed(true); }).finally(() => { if (live) setLoading(false); });
        return () => { live = false; };
    }, [editCatalog, readOrders, offset, reload]);
    return <div className="shop-seller">
        {failed && <p role="alert">{t('app.412e8f20acbe')} <button onClick={() => setReload(x => x + 1)}>{t('app.603e460bf59c')}</button></p>}
        {loading && <p role="status">{t('app.22a5d9112486')}</p>}
        {editCatalog && <section><h2>{t('shop.add_product')}</h2>
            {!loading && !failed && !groups.length && <p>{t('shop.need_group')}</p>}
            {groups.length > 0 && <form onSubmit={event => {
                event.preventDefault();
                void run(`product:${groupId}:${name}:${price}`, async key => {
                    const { data } = await api.POST('/api/v1/admin/catalog/quick-products', { body: { group_id: groupId, name: name.trim(), price: price.trim(), idempotency_key: key } });
                    if (data) openProduct(data.id);
                });
            }}>
                {groups.length > 1 && <label>{t('shop.group')}<select value={groupId} onChange={event => setGroupId(Number(event.target.value))}>
                    {groups.map(group => <option key={group.id} value={group.id}>{typeof group.name === 'string' ? group.name : group.name[getLanguage()] || Object.values(group.name)[0]}</option>)}
                </select></label>}
                <label>{t('shop.product_name')}<input required maxLength={160} value={name} onChange={event => setName(event.target.value)}/></label>
                <label>{t('shop.product_price')}<input required inputMode="decimal" maxLength={32} value={price} onChange={event => setPrice(event.target.value)}/></label>
                <button disabled={disabled || !name.trim() || !price.trim()}>{t('shop.publish')}</button>
            </form>}
        </section>}
        {providerUrl && <p><a href={providerUrl} target="_blank" rel="noopener noreferrer">{t('shop.providers')}</a></p>}
        {readOrders && <section><h2>{t('shop.to_fulfill')}</h2>
            {!loading && !failed && !total && <p>{t('shop.no_waiting')}</p>}
            <ul>{orders.map(order => <li key={order.public_order_id}><h3>{t('shop.order_number', { id: order.public_order_id })}</h3>
                {order.items.map(item => <p key={item.id}>{item.product_name} · {item.offer_name} × {item.quantity}</p>)}
                <p><strong>{money(order.payable_amount_minor, order.currency)}</strong> · {order.payment_status === 'not_required' ? t('app.545e90762297') : t('shop.paid')}</p>
                {order.can_fulfill_manually && <button disabled={disabled} onClick={() => void run('deliver:' + order.public_order_id, async () => {
                    await api.POST('/api/v1/admin/orders/{public_order_id}/fulfill', { params: { path: { public_order_id: order.public_order_id } }, body: {} });
                    setNotice(t('shop.delivered_order', { id: order.public_order_id })); setReload(x => x + 1);
                })}>{t('shop.finish')}</button>}
            </li>)}</ul>
            {total > 20 && <nav><button disabled={offset === 0} onClick={() => setOffset(offset - 20)}>{t('app.1a9fb1f3cf8e')}</button>
                <span>{offset + 1}–{Math.min(offset + 20, total)} / {total}</span><button disabled={offset + 20 >= total} onClick={() => setOffset(offset + 20)}>{t('app.dc9450d2c273')}</button></nav>}
            <button className="shop-secondary" disabled={loading} onClick={() => setReload(x => x + 1)}>{t('shop.refresh')}</button>
            <p role="status">{notice}</p>
        </section>}
    </div>;
}
