import { t } from '@gimnast/project-i18n';
import { useState } from 'react';
import { api, type Schemas } from '@gimnast/sdk';
import { data, useAction } from './ui';
async function upload(file: File, photo = false) {
    if (file.size > 20 * 1024 * 1024)
        throw new Error(t("app.74371b132b3c"));
    const media_type = photo || file.type.startsWith('image/') ? 'photo' : file.type.startsWith('video/') ? 'video' : 'document';
    const body = new FormData();
    body.append('file', file);
    return data(await api.POST('/api/v1/files', { params: { query: { media_type } }, body: { file: file as unknown as string }, bodySerializer: () => body }));
}
export function CatalogMediaEditor({ kind, record, changed, disabled }: {
    kind: 'groups' | 'products';
    record: Schemas['GroupAdmin'] | Schemas['ProductAdmin'];
    changed(value: Schemas['GroupAdmin'] | Schemas['ProductAdmin']): void;
    disabled: boolean;
}) {
    const action = useAction();
    async function save(file_id: string | null) {
        changed(data(await api.PUT('/api/v1/admin/catalog/{kind}/{item_id}/media', {
            params: { path: { kind, item_id: record.id } }, body: { expected_version: record.version, file_id }
        })).record);
    }
    return <fieldset disabled={disabled || action.disabled}><legend>{t("app.c9d896bfbc74")}</legend>{action.feedback}
    <p>{record.has_media ? t("app.93560f3c554f") : t("app.983d6fcde618")}</p>
    <label>{t("app.9118f8917d68")}<input type="file" onChange={e => {
            const file = e.target.files?.[0];
            if (file)
                void action.run('catalog-media', async () => { await save((await upload(file)).file_id); });
        }}/></label>{record.has_media && <button onClick={() => void action.run('remove-media', () => save(null))}>{t("app.0950ccbd1bfb")}</button>}
  </fieldset>;
}
const choices = {
    tone: ['friendly_professional', 'professional', 'friendly', 'empathetic', 'formal', 'informal'],
    address: ['polite_you', 'informal_you', 'neutral'], emoji_level: ['none', 'low', 'medium', 'high'],
    length: ['compact', 'standard', 'detailed'], headline: ['none', 'bold', 'emoji_bold'],
    paragraphs: ['short', 'standard'], cta: ['direct_calm', 'direct', 'soft', 'none'],
} as const;
const labels = { tone: t("app.9c521243682a"), address: t("app.c1b39557b6aa"), emoji_level: t("app.cbe5295c7390"), length: t("app.f3954de2d85f"), headline: t("app.5f77cb92e071"), paragraphs: t("app.a9886b74c1e4"), cta: t("app.a786639640dc") };
export function BroadcastMediaStyle({ state, changed }: {
    state: Schemas['BroadcastState'];
    changed(value: Schemas['BroadcastState']): void;
}) {
    const action = useAction(), [style, setStyle] = useState<Schemas['BroadcastStyle']>(), [scope, setScope] = useState<'default' | 'one_off'>('default');
    const version = { expected_stage_revision: state.stage_revision, expected_generation: state.generation! };
    const value = style || state.style;
    async function photo(file_id: string | null) { changed(data(await api.PUT('/api/v1/admin/broadcast/draft/photo', { body: { ...version, file_id } }))); }
    return <>{action.feedback}<fieldset disabled={action.disabled}><legend>{t("app.4d1ed50c9cef")}</legend>
    <label>{t("app.f9a68c2e3557")}<input type="file" accept="image/png,image/jpeg,image/webp,image/gif" onChange={e => {
            const file = e.target.files?.[0];
            if (file)
                void action.run('photo', async () => { await photo((await upload(file, true)).file_id); });
        }}/></label>{state.material.has_photo && <button onClick={() => void action.run('remove-photo', () => photo(null))}>{t("app.d4a87631cdcf")}</button>}
    </fieldset><details><summary>{t("app.81798500df73")}</summary><form onSubmit={e => {
            e.preventDefault();
            void action.run('style', async () => {
                changed(data(await api.PUT('/api/v1/admin/broadcast/draft/style', { body: { ...version, style_scope: scope, style_patch: value } })));
                setStyle(undefined);
            });
        }}><fieldset disabled={action.disabled}>
      <label>{t("app.94c9a70a782f")}<select value={scope} onChange={e => setScope(e.target.value as typeof scope)}><option value="default">{t("app.fd0560ebbf83")}</option><option value="one_off">{t("app.85b42c53fe6b")}</option></select></label>
      {Object.entries(choices).map(([key, options]) => <label key={key}>{labels[key as keyof typeof labels]}<select value={value[key as keyof typeof choices]} onChange={e => setStyle({ ...value, [key]: e.target.value })}>{options.map(option => <option key={option}>{option}</option>)}</select></label>)}
      <label className="app-check"><input type="checkbox" checked={value.use_lists} onChange={e => setStyle({ ...value, use_lists: e.target.checked })}/>{t("app.17a809c5efd1")}</label>
      <label>{t("app.629fefa73bab")}<textarea value={value.custom_instructions} maxLength={1000} onChange={e => setStyle({ ...value, custom_instructions: e.target.value })}/></label>
      <button>{t("app.1cdfeb1863d8")}</button>
    </fieldset></form></details>{state.style_rewrite_required && <p role="status">{t("app.15b03d8290b5")}</p>}</>;
}
