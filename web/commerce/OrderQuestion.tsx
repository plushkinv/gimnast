import { useState } from 'react';
import { api, type Schemas } from '@gimnast/sdk';
import { t } from '@gimnast/project-i18n';

type Props = {
    orderId: string;
    disabled: boolean;
    run(label: string, work: (key: string) => Promise<void>): Promise<void>;
};
function plain(html: string) {
    const template = document.createElement('template');
    template.innerHTML = html;
    return template.content.textContent;
}
export default function OrderQuestion({ orderId, disabled, run }: Props) {
    const [open, setOpen] = useState(false);
    const [text, setText] = useState('');
    const [thread, setThread] = useState<Schemas['SupportThread']>();
    const [messages, setMessages] = useState<Schemas['SupportMessage'][]>([]);
    const [notice, setNotice] = useState('');
    async function readMessages(id: number) {
        const path = { thread_id: id };
        const { data: first } = await api.GET('/api/v1/support/{thread_id}/messages', { params: { path, query: { limit: 25 } } });
        const last = first && first.total > 25
            ? (await api.GET('/api/v1/support/{thread_id}/messages', { params: { path, query: { offset: first.total - 25, limit: 25 } } })).data : first;
        setMessages(last?.items || []);
    }
    return <section className="shop-question"><button className="shop-secondary" aria-expanded={open} disabled={disabled}
        onClick={() => {
            if (open) { setOpen(false); return; }
            void run('order-question', async () => {
                const { data } = await api.GET('/api/v1/support', { params: { query: { public_order_id: orderId, limit: 1 } } });
                const latest = data?.items[0];
                if (latest) await readMessages(latest.id);
                setThread(latest); setOpen(true);
            });
        }}>{t('shop.ask')}</button>
        {open && <><div>{messages.map(message => <p key={message.id}><strong>{message.sender_type === 'admin' ? t('shop.seller') : t('shop.you')}</strong><br/>
            {plain(message.text_html)} {message.files.map(file => <a key={file.file_id} href={`/api/v1/files/${file.file_id}`} download>{file.file_name}</a>)}</p>)}</div>
            <form onSubmit={event => {
                event.preventDefault();
                void run(`message:${thread?.id || 0}:${text}`, async key => {
                    const body = { text: text.trim(), idempotency_key: key };
                    let id = thread?.id;
                    if (thread?.status === 'open') {
                        await api.POST('/api/v1/support/{thread_id}/messages', { params: { path: { thread_id: thread.id } }, body });
                    } else {
                        const { data } = await api.POST('/api/v1/support', { body: { ...body, public_order_id: orderId } });
                        if (!data) return;
                        setThread(data); id = data.id;
                    }
                    setText(''); setNotice(t('shop.sent')); if (id) await readMessages(id);
                });
            }}><label>{t('shop.message')}<textarea required maxLength={12000} value={text} onChange={event => setText(event.target.value)}/></label>
                <button disabled={disabled || !text.trim()}>{t('shop.send')}</button></form>
            <p role="status">{notice}</p>
        </>}
    </section>;
}
