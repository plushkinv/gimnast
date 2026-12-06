import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { ArrowUpRight, ChevronRight, LayoutGrid, Package, ShoppingBag, ShoppingBasket, SlidersHorizontal, UserRound } from 'lucide-react';
import { getLanguage, isPreview, loginUrl, type Schemas } from '@gimnast/sdk';
import { t } from '@gimnast/project-i18n';

type Navigate = (path: string) => void;

function localClick(event: MouseEvent<HTMLAnchorElement>, path: string, navigate: Navigate) {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
    navigate(path);
}

export function ShopLink({ path, navigate, children, className }: {
    path: string; navigate: Navigate; children: ReactNode; className?: string;
}) {
    return <a href={path} className={className} onClick={event => localClick(event, path, navigate)}>{children}</a>;
}

export function ShopHeader({ path, navigate, seller, inventory, authenticated, count, embedded }: {
    path: string; navigate: Navigate; seller: boolean; inventory: boolean; authenticated: boolean; count: number; embedded: boolean;
}) {
    const menu = useRef<HTMLDetailsElement>(null);
    useEffect(() => {
        if (menu.current) menu.current.open = false;
    }, [path]);
    useEffect(() => {
        function closeOutside(event: PointerEvent) {
            if (menu.current && !menu.current.contains(event.target as Node)) menu.current.open = false;
        }
        document.addEventListener('pointerdown', closeOutside);
        return () => document.removeEventListener('pointerdown', closeOutside);
    }, []);
    const routes = [
        { url: '/', label: t('app.d0ef3540b088'), Icon: LayoutGrid, active: ['/', '/catalog'].includes(path) || /^\/(groups|products)\//.test(path) },
        { url: '/cart', label: t('app.ec1808413ddc'), Icon: ShoppingBasket, active: path === '/cart' },
        { url: '/orders', label: t('app.13fac71919ff'), Icon: Package, active: path === '/orders' || path.startsWith('/orders/') },
    ];
    return <header className="shop-header">
        {!embedded && <ShopLink path="/" navigate={navigate} className="shop-brand"><span className="shop-mark"><ShoppingBag aria-hidden="true" size={22}/></span>{t('app.23e3c7064746')}</ShopLink>}
        <nav className="shop-nav" aria-label={t('app.23e3c7064746')}>{routes.map(({ url, label, Icon, active }) =>
            <a key={url} href={url} onClick={event => localClick(event, url, navigate)} aria-current={active ? 'page' : undefined} aria-label={url === '/cart' && count ? t('shop.cart_count', { count }) : undefined}>
                <span className="shop-nav-icon"><Icon size={20} aria-hidden="true"/>{url === '/cart' && count > 0 && <span className="shop-count" aria-hidden="true">{count > 99 ? "99+" : count}</span>}</span><span>{label}</span>
            </a>)}</nav>
        <div className="shop-tools">{(seller || inventory) && <details ref={menu} className="shop-tools-menu" onKeyDown={event => {
            if (event.key === 'Escape' && menu.current?.open) {
                menu.current.open = false;
                menu.current.querySelector('summary')?.focus();
            }
        }}>
            <summary aria-label={t('shop.tools')} title={t('shop.tools')}><SlidersHorizontal size={19} aria-hidden="true"/><span>{t('shop.staff')}</span></summary>
            <div className="shop-menu-panel">{seller && <ShopLink path="/manage" navigate={navigate}>{t('shop.manage')}</ShopLink>}
                {inventory && <ShopLink path="/inventory" navigate={navigate}>{t('app.7747d3635d2c')}</ShopLink>}</div>
        </details>}
        {!embedded && !isPreview && <a className="shop-account" href={loginUrl} aria-label={authenticated ? t('app.aecc997d3bc7') : t('app.8fc9ab2eeb38')} title={authenticated ? t('app.aecc997d3bc7') : t('app.8fc9ab2eeb38')}><UserRound size={20} aria-hidden="true"/></a>}</div>
    </header>;
}

type Entry = Schemas['GroupSnapshot'] | Schemas['ProductSnapshot'];

export function entryCount(count: number, products: boolean) {
    const category = new Intl.PluralRules(getLanguage()).select(count);
    const stem = products ? 'shop.product_count_' : 'shop.group_count_';
    return t(stem + (['one', 'few', 'many'].includes(category) ? category : 'other'), { count });
}

export function CatalogList({ entries, navigate, money }: {
    entries: Entry[]; navigate: Navigate; money: (amount: number, currency: string) => string;
}) {
    const [failedPhotos, setFailedPhotos] = useState<Set<string>>(() => new Set());
    return <div className="shop-grid shop-catalog">{entries.map(item => {
        const product = 'group_id' in item;
        const path = product ? '/products/' + item.id : '/groups/' + item.id;
        const description = product ? item.short_description : item.description;
        const photo = !isPreview && item.media_type === 'photo' && item.media_url && !failedPhotos.has(item.media_url) ? item.media_url : null;
        return <article key={item.id} className={photo ? 'shop-photo-card' : 'shop-type-card'}>
            <div className="shop-card-body">
                {photo && <div className="shop-photo"><img src={photo} alt="" loading="lazy" decoding="async" onError={() => setFailedPhotos(current => new Set(current).add(photo))}/></div>}
                <div className="shop-card-info"><h2><ShopLink path={path} navigate={navigate}>{item.name}</ShopLink></h2>
                    {description && <p>{description}</p>}
                    {product && item.sold_out && <strong className="shop-card-state">{t("app.bd374f46503b")}</strong>}
                    {product && item.min_price_minor != null && item.price_currency && <strong className="shop-card-price">{item.price_varies && t('shop.from')}{money(item.min_price_minor, item.price_currency)}</strong>}
                </div>
                <span className="shop-card-arrow" aria-hidden="true">{photo ? <ArrowUpRight size={17}/> : <ChevronRight size={18}/>}</span>
            </div>
        </article>;
    })}</div>;
}
