import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ShieldAlert } from 'lucide-react';
import api from '../../services/api';
import { Button } from '@/components/ui/button';
import { useToast } from '../../contexts/useToast.js';
import { useAuth } from '../../contexts/useAuth.js';
import { toastError } from '@/utils/errorMessage';

// Shown when a start was refused because the compose project asks for something
// outside its own containers (a server folder, the Docker socket, privileged
// mode). Only a panel admin can allow it, and only the list shown here.
export default function HostAccessCard({ app, onChange }) {
    const { t } = useTranslation();
    const toast = useToast();
    const { isAdmin } = useAuth();
    const [saving, setSaving] = useState(false);
    const items = app.host_access_requested || [];

    if (!items.length) return null;

    async function allow() {
        setSaving(true);
        try {
            await api.allowAppHostAccess(app.id, items);
            toast.success(t('app.hostAccess.allowed', 'Access allowed. Start or deploy the service again.'));
        } catch (err) {
            toastError(toast, t('app.hostAccess.couldntAllow', "Couldn't allow the access."), err);
        } finally {
            setSaving(false);
            onChange?.();
        }
    }

    return (
        <section className="host-access" aria-labelledby="host-access-title">
            <h3 id="host-access-title" className="host-access__title">
                <ShieldAlert size={16} aria-hidden="true" />
                {t('app.hostAccess.title', 'This service asks for access to the server')}
            </h3>
            <p className="host-access__hint">
                {isAdmin
                    ? t('app.hostAccess.hintAdmin', 'People who are not admins can change this service. Whoever can change it can use this access, so allow it only if you trust them with the server.')
                    : t('app.hostAccess.hint', 'It was not started. A panel admin has to allow this first, or you can remove it from the compose file.')}
            </p>
            <ul className="host-access__list">
                {items.map((item) => <li key={item}>{item}</li>)}
            </ul>
            {isAdmin && (
                <Button size="sm" onClick={allow} disabled={saving}>
                    {saving ? t('app.hostAccess.allowing', 'Allowing…') : t('app.hostAccess.allow', 'Allow this access')}
                </Button>
            )}
        </section>
    );
}
