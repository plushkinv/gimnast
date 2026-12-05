import { t } from '../i18n';
import { Component, type ReactNode } from 'react';
export class ApplicationBoundary extends Component<{
    children: ReactNode;
    onFailure?: () => void;
}, {
    failed: boolean;
}> {
    state = { failed: false };
    static getDerivedStateFromError() { return { failed: true }; }
    componentDidCatch() { this.props.onFailure?.(); }
    render() { return this.state.failed ? <p role="alert">{t("shell.3e63e8b75e67")}</p> : this.props.children; }
}
