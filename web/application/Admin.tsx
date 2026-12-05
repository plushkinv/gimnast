import { t } from '@gimnast/project-i18n';
import { Section, type Navigation } from './ui';
import { Accounts, AccessAdmin } from './AdminAccounts';
import { Definitions, Sessions } from './AdminDefinitions';
import { CatalogAdmin, OrdersAdmin, PaymentsAdmin } from './AdminCommerce';
import { MarketingAdmin, BroadcastAdmin } from './AdminMarketing';
import { JobsAdmin, EventsAdmin } from './AdminJobs';
import { Support } from './User';
import { Resources } from './AdminResources';
export type Permissions = (permission: string) => boolean;
export default function Admin({ path, navigate, allowed }: {
    path: string;
    navigate: Navigation;
    allowed: Permissions;
}) {
    const sections = [
        ['accounts', t("app.51819dfefbcf"), allowed('core.users.view') || allowed('core.roles.view')],
        ['resources', t("app.c3cfee75937a"), allowed('core.resources.view')],
        ['catalog', t("app.d0ef3540b088"), allowed('core.catalog.view')], ['orders', t("app.5b1d42386b6d"), allowed('core.orders.view')], ['payments', t("app.e50d0b7888b9"), allowed('core.payments.view')],
        ['forms', t("app.302e9c6f91d9"), allowed('core.forms.view')], ['answers', t("app.cc2c8b675835"), allowed('core.forms.view')],
        ['workflows', t("app.9942b57816ba"), allowed('core.workflows.view')], ['runs', t("app.f74964134d2c"), allowed('core.workflows.view')],
        ['access', t("app.962925109f06"), allowed('core.access.view')], ['marketing', t("app.1c47fda62bc0"), allowed('core.marketing.manage') || allowed('core.promotions.manage')],
        ['broadcast', t("app.12f7ff89bdf6"), allowed('core.marketing.broadcast')], ['jobs', t("app.489f7c936499"), allowed('core.jobs.view')],
        ['events', t("app.210d9860bdff"), allowed('core.events.view')], ['support', t("app.f0012086d52e"), allowed('core.support.manage')],
    ] as const;
    const section = path.split('/')[2] || '', available = sections.filter(item => item[2]);
    const current = available.find(item => item[0] === section);
    return <><nav className="app-tabs" aria-label={t("app.a4bba03c40fd")}>{available.map(([key, title]) => <a key={key} href={`/admin/${key}`} aria-current={section === key ? 'page' : undefined} onClick={e => { e.preventDefault(); navigate(`/admin/${key}`); }}>{title}</a>)}</nav>
    {!section ? <Section title={t("app.ffd1450a5ccb")}><p>{t("app.3838d410d348")}</p></Section> : !current ? <Section title={t("app.77e9bd0c595e")}><p>{t("app.cbe8742c7ce5")}</p></Section> : <>
      {section === 'accounts' && <Accounts allowed={allowed}/>}{section === 'catalog' && <CatalogAdmin manage={allowed('core.catalog.manage')}/>}
      {section === 'orders' && <OrdersAdmin allowed={allowed}/>}{section === 'payments' && <PaymentsAdmin allowed={allowed}/>}
      {section === 'forms' && <Definitions kind="forms" manage={allowed('core.forms.manage')}/>}{section === 'workflows' && <Definitions kind="workflows" manage={allowed('core.workflows.manage')}/>}
      {section === 'answers' && <Sessions kind="forms" manage={allowed('core.forms.manage')}/>}{section === 'runs' && <Sessions kind="workflows" manage={allowed('core.workflows.manage')}/>}
      {section === 'access' && <AccessAdmin manage={allowed('core.access.manage')}/>}{section === 'marketing' && <MarketingAdmin allowed={allowed}/>}
      {section === 'broadcast' && <BroadcastAdmin />}{section === 'jobs' && <JobsAdmin manage={allowed('core.jobs.manage')}/>}{section === 'events' && <EventsAdmin manage={allowed('core.events.manage')}/>}
      {section === 'support' && <Support admin manage/>}
      {section === 'resources' && <Resources manage={allowed('core.resources.manage')}/>}
    </>}</>;
}
