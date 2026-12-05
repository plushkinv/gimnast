import { t } from '../../i18n';
import { cloneElement, useId, type ReactElement } from 'react';
import { Button } from './Ui';
export function Field({ label, children }: {
    label: string;
    children: ReactElement;
}) {
    const id = useId();
    return <div className="form-field"><label htmlFor={id}>{label}</label>{cloneElement(children as ReactElement<{
        id: string;
    }>, { id })}</div>;
}
export function Failure({ error, retry }: {
    error: unknown;
    retry?: () => void;
}) {
    if (!error)
        return null;
    return <div role="alert" className="system-failure"><p>{t("shell.3e63e8b75e67")}</p>{retry && <Button onClick={retry}>{t("shell.5189135a6110")}</Button>}</div>;
}
export function Loading() { return <p role="status" className="system-loading">{t("shell.22a5d9112486")}</p>; }
