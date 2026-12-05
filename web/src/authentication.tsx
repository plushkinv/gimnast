import { t } from './i18n';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, ApiError, getSession, logout, telegramLoginUrl, type Schemas, type Session } from './sdk';
import './authentication.css';
type Mode = 'login' | 'register' | 'reset' | 'credentials';
const titles: Record<Mode, string> = { login: t("shell.63f5c2c2f95a"), register: t("shell.4c78b1822b88"), reset: t("shell.f603ca812d65"), credentials: t("shell.3b44d9ad2f06") };
const errors: Record<string, string> = {
    phone_invalid: t("shell.29edf839d0ee"),
    password_invalid: t("shell.5476a004a853"),
    phone_in_use: t("shell.481a83468df3"),
    authentication_failed: t("shell.4d678f4205e3"),
    verification_code_invalid: t("shell.e947486b5983"),
    verification_expired: t("shell.1a141c6ebc50"),
    verification_proof_invalid: t("shell.57da9cab67f1"),
    verification_proof_required: t("shell.39bbdbdda801"),
    verification_unavailable: t("shell.719ecc35de14"),
    credentials_changed: t("shell.0deb7407e6cc"),
    reauthentication_required: t("shell.1aab418a4342"),
    rate_limited: t("shell.bf74b855ad84"),
    invalid_request: t("shell.60fd542f1ad0"),
    link_unavailable: t("shell.8b8f0b676c2b"),
    link_invalid: t("shell.200431563c67"),
    link_conflict: t("shell.fca63d66cb31"),
    link_cart_conflict: t("shell.968f0e790191"),
    link_checkout_pending: t("shell.81edf8ed43d9"),
    link_data_conflict: t("shell.fbe98017e6f9"),
    link_operation_pending: t("shell.06f58534988b"),
};
function message(error: unknown) {
    return error instanceof ApiError ? errors[error.code] || t("shell.1f0cb24b2718") : t("shell.2b435eb2dadc");
}
function required<T>(result: {
    data?: T;
}): T {
    if (!result.data)
        throw new Error('Missing response');
    return result.data;
}
export function AccountAccess({ session }: {
    session: Session;
}) {
    const [mode, setMode] = useState<Mode>(session.authenticated ? 'credentials' : 'login');
    const [settings, setSettings] = useState<Schemas['AuthSettings']>();
    const [profile, setProfile] = useState<Schemas['CredentialProfile']>();
    const [manage, setManage] = useState(false);
    const [phone, setPhone] = useState('');
    const [password, setPassword] = useState('');
    const [currentPassword, setCurrentPassword] = useState('');
    const [visible, setVisible] = useState(false);
    const [challenge, setChallenge] = useState<Schemas['VerificationSnapshot']>();
    const [proof, setProof] = useState<string>();
    const [code, setCode] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const alert = useRef<HTMLParagraphElement>(null);
    const [now, setNow] = useState(Date.now());
    useEffect(() => {
        let live = true;
        void Promise.all([api.GET('/api/v1/auth/settings'), session.authenticated ? api.GET('/api/v1/account/credentials') : undefined,
            session.authenticated ? api.GET('/api/v1/account/capabilities') : undefined]).then(([a, b, c]) => {
            if (!live)
                return;
            setSettings(required(a));
            if (b) {
                const value = required(b);
                setProfile(value);
                setPhone(value.phone || '');
            }
            if (c)
                setManage(required(c).permissions.includes('core.system.manage'));
        }).catch(value => { if (live)
            setError(message(value)); });
        return () => { live = false; };
    }, [session.account_id]);
    useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(timer); }, []);
    useEffect(() => { if (error)
        alert.current?.focus(); }, [error]);
    function invalidate() { setChallenge(undefined); setProof(undefined); setCode(''); setError(''); setNotice(''); }
    function switchMode(value: Mode) { setMode(value); setPassword(''); setCurrentPassword(''); invalidate(); }
    async function run(work: () => Promise<void>) {
        setBusy(true);
        setError('');
        setNotice('');
        try {
            await work();
        }
        catch (value) {
            setError(message(value));
        }
        finally {
            setBusy(false);
        }
    }
    const needsProof = mode === 'reset' || (mode !== 'login' && settings?.verification_required && (mode !== 'credentials' || phone !== profile?.phone));
    const verified = Boolean(proof && challenge && now < challenge.expires_at * 1000);
    async function startVerification() {
        await run(async () => {
            setProof(undefined);
            setCode('');
            setChallenge(required(await api.POST('/api/v1/auth/verification', { body: { phone, purpose: mode === 'credentials' ? 'credentials' : mode === 'reset' ? 'reset' : 'register' } })));
        });
    }
    async function verify() {
        if (!challenge)
            return;
        await run(async () => {
            const value = required(await api.POST('/api/v1/auth/verification/{challenge_id}/verify', {
                params: { path: { challenge_id: challenge.challenge_id } }, body: { code: code || null },
            }));
            setChallenge(value);
            setProof(value.proof || undefined);
            if (!value.proof)
                setNotice(t("shell.0f95a5b83f71"));
        });
    }
    async function submit(event: FormEvent) {
        event.preventDefault();
        await run(async () => {
            if (mode === 'login')
                required(await api.POST('/api/v1/auth/login', { body: { phone, password } }));
            else if (mode === 'register')
                required(await api.POST('/api/v1/auth/register', { body: { phone, password, proof } }));
            else if (mode === 'reset') {
                if (!proof)
                    return;
                required(await api.POST('/api/v1/auth/password/reset', { body: { phone, password, proof } }));
                switchMode('login');
                setNotice(t("shell.f656b90e13b2"));
                return;
            }
            else
                required(await api.PUT('/api/v1/account/credentials', { body: { phone, password, current_password: currentPassword || null, proof } }));
            setPassword('');
            setCurrentPassword('');
            invalidate();
            await getSession();
            if (mode === 'credentials') {
                setProfile(required(await api.GET('/api/v1/account/credentials')));
                setNotice(t("shell.5eee72513bf6"));
            }
            else
                location.assign('/');
        });
    }
    return <main className="gimnast-auth">
    <a href="/">{t("shell.8619bd08e2b2")}</a>
    <h1>{titles[mode]}</h1>
    {!session.authenticated && <nav aria-label={t("shell.14dc6236fa02")}>
      <button type="button" disabled={busy} aria-current={mode === 'login' ? 'page' : undefined} onClick={() => switchMode('login')}>{t("shell.8fc9ab2eeb38")}</button>
      <button type="button" disabled={busy} aria-current={mode === 'register' ? 'page' : undefined} onClick={() => switchMode('register')}>{t("shell.9d91b7f27006")}</button>
    </nav>}
    {error && <p role="alert" tabIndex={-1} ref={alert} className="auth-error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {!settings ? <p role="status">{t("shell.6dd5dbacc9a2")}</p> : <>
      {mode !== 'login' && settings.unverified_phone_warning_required && <p className="auth-hint">{t("shell.00cbf29c1a74")}</p>}
      {profile && <p>{t("shell.3427cb3f5721")}{profile.phone || t("shell.f250ed099246")} · {profile.phone_verified ? t("shell.3feb2ba17ee7") : t("shell.d604fa2f9d64")}.</p>}
      <form onSubmit={submit} aria-busy={busy}>
        <fieldset disabled={busy}>
          <label htmlFor="auth-phone">{t("shell.c734ec9718f0")}</label>
          <input id="auth-phone" name="username" type="tel" autoComplete="username" required maxLength={64} value={phone} onChange={e => { setPhone(e.target.value); invalidate(); }} placeholder="+7 900 000-00-00"/>
          {mode === 'credentials' && profile?.has_password && <><label htmlFor="auth-current">{t("shell.d83e5a22c025")}</label><input id="auth-current" name="current-password" type="password" autoComplete="current-password" required maxLength={128} value={currentPassword} onChange={e => setCurrentPassword(e.target.value)}/></>}
          <label htmlFor="auth-password">{mode === 'credentials' || mode === 'reset' ? t("shell.f104cf99dcdb") : t("shell.cb1a2074b3a0")}</label>
          <input id="auth-password" name="password" type={visible ? 'text' : 'password'} autoComplete={mode === 'login' ? 'current-password' : 'new-password'} required minLength={mode === 'login' ? 1 : 8} maxLength={128} value={password} onChange={e => setPassword(e.target.value)} aria-describedby={mode !== 'login' ? 'password-hint' : undefined}/>
          {mode !== 'login' && <small id="password-hint">{t("shell.0437c4e2483f")}</small>}
          <button type="button" aria-pressed={visible} onClick={() => setVisible(!visible)}>{visible ? t("shell.6ea8f406d34f") : t("shell.4aa1465f1f84")}</button>
          {needsProof && <section aria-label={t("shell.32ccb140f74e")}>
            <button type="button" disabled={!phone || Boolean(challenge && now < challenge.resend_at * 1000)} onClick={() => void startVerification()}>{challenge ? t("shell.0b105666e860") : t("shell.d332494ed83c")}</button>
            {challenge && <>
              <p role="status">{verified ? t("shell.43d9b30fc8f6") : now >= challenge.expires_at * 1000 ? t("shell.0161cf8732c9") : challenge.send_state === 'failed' ? t("shell.e13389feb2ab") : challenge.send_state === 'unknown' ? t("shell.0af36a8efbc4") : challenge.method === 'ucaller' ? t("shell.19706c4b098d") : challenge.method === 'smsaero_sms' || challenge.state === 'code_required' ? t("shell.ecf671c944e7") : t("shell.b7434f4eb06f")}</p>
              {!verified && now < challenge.expires_at * 1000 && challenge.send_state !== 'failed' && <>
                {(challenge.code_length || challenge.state === 'code_required') && <><label htmlFor="auth-code">{t("shell.a3ea51126e90")}</label><input id="auth-code" inputMode="numeric" autoComplete="one-time-code" maxLength={challenge.code_length || 32} value={code} onChange={e => setCode(e.target.value)}/></>}
                <button type="button" onClick={() => void verify()}>{t("shell.e4424a6df6f6")}</button>
              </>}
            </>}
          </section>}
          <button className="auth-primary" type="submit" disabled={Boolean(needsProof && !verified)}>{busy ? t("shell.7e4f3baf839f") : mode === 'login' ? t("shell.8fc9ab2eeb38") : mode === 'register' ? t("shell.4c78b1822b88") : t("shell.4119dd076aeb")}</button>
        </fieldset>
      </form>
      {!session.authenticated && <>
        {settings.password_recovery_available ? <button disabled={busy} onClick={() => switchMode('reset')}>{t("shell.891658955503")}</button> : <p className="auth-hint">{t("shell.9144822b3d4b")}</p>}
        {settings.telegram_login_available && <p><a href={telegramLoginUrl}>{t("shell.0d7444c442e1")}</a></p>}
      </>}
      {session.authenticated && <>
        <p>{profile?.telegram_linked ? t("shell.db37b877ad33") : t("shell.2709feda3780")}</p>
        {profile && !profile.telegram_linked && <TelegramLink />}
        <button disabled={busy} onClick={() => void run(logout)}>{t("shell.5690c2e63b9d")}</button>
      </>}
      {manage && <VerificationSettings onSaved={async () => { setSettings(required(await api.GET('/api/v1/auth/settings'))); invalidate(); }}/>}
    </>}
  </main>;
}
function TelegramLink() {
    const [started, setStarted] = useState<Schemas['TelegramLinkStarted']>();
    const [snapshot, setSnapshot] = useState<Schemas['TelegramLinkSnapshot']>();
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    async function run(work: () => Promise<void>) {
        setBusy(true);
        setError('');
        try {
            await work();
        }
        catch (value) {
            setError(message(value));
        }
        finally {
            setBusy(false);
        }
    }
    return <section aria-labelledby="telegram-link-heading">
    <h2 id="telegram-link-heading">{t("shell.4736bdc895ad")}</h2>
    <p>{t("shell.5797b811501c")}</p>
    {error && <p role="alert">{error}</p>}
    <button disabled={busy} onClick={() => void run(async () => {
            setSnapshot(undefined);
            setStarted(required(await api.POST('/api/v1/account/telegram-links', { body: {} })));
        })}>{started ? t("shell.9a885083e026") : t("shell.0822b65c1682")}</button>
    {started && <>
      <p><a href={started.telegram_url} target="_blank" rel="noopener noreferrer">{t("shell.418465cb282e")}</a></p>
      <button disabled={busy} onClick={() => void run(async () => {
                setSnapshot(required(await api.GET('/api/v1/account/telegram-links/{token}', { params: { path: { token: started.token } } })));
            })}>{t("shell.db6b9587d788")}</button>
      {snapshot && <div role="status">
        {snapshot.state === 'pending' ? <p>{t("shell.542173cbe36b")}</p> : <>
          <p>{t("shell.c8935e197cfb")}{snapshot.first_name} {snapshot.last_name} {snapshot.username && `(@${snapshot.username})`} · ID {snapshot.telegram_id}.</p>
          {snapshot.merge && <p>{t("shell.04fa42141c5a")}</p>}
          {snapshot.replaces_credentials && <p>{t("shell.0d3ffb857671")}</p>}
          <p>{t("shell.317c2f44300a")}</p>
          <button className="auth-primary" disabled={busy} onClick={() => void run(async () => {
                        required(await api.POST('/api/v1/account/telegram-links/{token}/confirm', {
                            params: { path: { token: started.token } }, body: { telegram_id: snapshot.telegram_id!, target_account_id: snapshot.target_account_id },
                        }));
                        location.assign('/');
                    })}>{t("shell.6320af39a7cc")}</button>
        </>}
      </div>}
    </>}
  </section>;
}
function VerificationSettings({ onSaved }: {
    onSaved(): Promise<void>;
}) {
    const [settings, setSettings] = useState<Schemas['VerificationConfigurationState']>();
    const [method, setMethod] = useState<Schemas['VerificationConfiguration']['method']>('ucaller');
    const [enabled, setEnabled] = useState(false);
    const [fields, setFields] = useState<Record<string, string>>({});
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const [notice, setNotice] = useState('');
    useEffect(() => {
        void api.GET('/api/v1/admin/auth/verification').then(result => {
            const value = required(result);
            setSettings(value);
            setEnabled(value.enabled);
            setMethod(value.method || 'ucaller');
        }).catch(value => setError(message(value)));
    }, []);
    const names = method === 'ucaller' ? { ucaller_service_id: t("shell.9f79418bd601"), ucaller_secret_key: t("shell.b5f1434c71a9") }
        : { smsaero_email: 'Email SMS Aero', smsaero_api_key: t("shell.3e3dec50d324"), [method === 'smsaero_sms' ? 'smsaero_sms_sign' : 'smsaero_mobile_sign']: t("shell.2087c2ccf644") };
    async function save(event: FormEvent) {
        event.preventDefault();
        setBusy(true);
        setError('');
        setNotice('');
        try {
            setSettings(required(await api.PUT('/api/v1/admin/auth/verification', { body: { enabled, method, fields } })));
            await onSaved();
            setFields({});
            setNotice(t("shell.db022e4a824b"));
        }
        catch (value) {
            setError(message(value));
        }
        finally {
            setBusy(false);
        }
    }
    return <details><summary>{t("shell.0defc5750ee7")}</summary>
    {error && <p role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
    {settings && <form onSubmit={save}><fieldset disabled={busy}>
      <label><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)}/>{t("shell.89a79998c669")}</label>
      <label htmlFor="verification-method">{t("shell.1a97a079f4de")}</label><select id="verification-method" value={method} onChange={e => setMethod(e.target.value as typeof method)}>
        <option value="ucaller">{t("shell.ac07309368a9")}</option><option value="smsaero_sms">SMS Aero — SMS</option><option value="smsaero_mobile">SMS Aero — Mobile ID</option>
      </select>
      {Object.entries(names).map(([key, title]) => <label key={key}>{title}<input type={key.includes('key') ? 'password' : 'text'} autoComplete="off" maxLength={512} value={fields[key] ?? ''} onChange={e => setFields({ ...fields, [key]: e.target.value })} placeholder={settings.fields[key] ? t("shell.79fd5087c12d") : t("shell.011e1ca54824")}/></label>)}
      <p>{settings.available ? t("shell.8e91c4e7405b") : t("shell.c7c40ca04266")}</p>
      <button type="submit">{busy ? t("shell.bd97450c8556") : t("shell.d3257f0c9ba3")}</button>
    </fieldset></form>}
  </details>;
}
