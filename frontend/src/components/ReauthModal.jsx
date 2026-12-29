import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import Modal from './Modal';
import { FormField } from './FormField';

/** The password prompt of hooks/useReauth.js. */
const ReauthModal = ({ onSubmit, onCancel }) => {
    const { t } = useTranslation();
    const [password, setPassword] = useState('');
    const [error, setError] = useState('');
    const [checking, setChecking] = useState(false);

    const handleSubmit = async () => {
        if (!password) {
            setError(t('common.validation.required', 'This field is required.'));
            return;
        }
        setChecking(true);
        try {
            await onSubmit(password);
        } catch (err) {
            setError(err.message);
            setChecking(false);
        }
    };

    return (
        <Modal
            open
            onClose={onCancel}
            onSubmit={handleSubmit}
            size="sm"
            title={t('app.reauthModal.title', 'Confirm your password')}
            footer={(
                <>
                    <Button type="button" variant="outline" onClick={onCancel}>{t('common.actions.cancel', 'Cancel')}</Button>
                    <Button type="submit" variant="default" disabled={checking}>
                        {checking ? t('app.reauthModal.checking', 'Checking…') : t('common.actions.confirm', 'Confirm')}
                    </Button>
                </>
            )}
        >
            <FormField
                label={t('app.securitySettingsTab.currentPassword', 'Current password')}
                hint={t('app.reauthModal.hint', 'Needed to change how your account can be accessed.')}
                error={error}
                required
            >
                <Input
                    type="password"
                    autoComplete="current-password"
                    value={password}
                    onChange={(e) => { setPassword(e.target.value); setError(''); }}
                    autoFocus
                />
            </FormField>
        </Modal>
    );
};

export default ReauthModal;
