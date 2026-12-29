import { TOKEN_EXPIRY_OPTIONS } from './serverDetailData';
import { useCallback, useState, useEffect, useId } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Server, Tags, KeyRound, Shield, RefreshCw, Trash2 } from 'lucide-react';
import api from '../../services/api';
import { useAuth } from '../../contexts/useAuth.js';
import { useToast } from '../../contexts/useToast.js';
import { useConfirm } from '../../hooks/useConfirm';
import CopyField from '@/components/CopyField';
import { InfoList, InfoItem } from '../InfoList';
import InfoTip from '../InfoTip';
import { DangerZone } from '../DangerZone';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { DetailSettings, DetailSettingsSection } from '@/components/detail/DetailSettings';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Pill } from '../ds';
import Modal from '@/components/Modal';
import { Label } from '@/components/ui/label';
import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue,
} from '@/components/ui/select';
import TagsPanel from '../shared/TagsPanel';
import { useTranslation } from 'react-i18next';
import { KeyIcon, TrashIcon } from './serverDetailShared';
import { toastError } from '@/utils/errorMessage';
import { formatDateTime } from '@/utils/intl';

// Radix Select items cannot carry an empty value; this stands for "no group".
const NO_GROUP = '__none';

// The connection-string InfoTip depends on the server's state, so its copy is
// assembled here rather than inline in the section title.
const connectionStringHelp = (server, t) => {
    const expires = server.registration_expires;
    const isExpired = expires && new Date(expires) < new Date();
    return [
        t('app.serverSettingsTab.generateAFreshConnectionStringTo', 'Generate a fresh connection string to pair (or re-pair) this server. Useful after reinstalling the agent: old credentials are gone, but a new string brings the agent right back to this row.'),
        server.status === 'online' && t('app.serverSettingsTab.onlineRegenerateNote', 'This server is online now; a new string only affects re-pairing.'),
        isExpired && t('app.serverSettingsTab.previousTokenExpired', 'The previous token has expired.'),
    ].filter(Boolean).join(' ');
};

const ServerSettingsTab = ({ server, onUpdate, onRegenerateToken, onDelete }) => {
    const { t } = useTranslation();
    const { isAdmin } = useAuth();
    const navigate = useNavigate();
    // Section lives in the URL (/servers/:id/settings/:section), same as the
    // service detail page, so it is shareable and survives a refresh.
    const { section: sectionParam } = useParams();
    const settingsGroups = [
        {
            label: t('app.settingsTab.general', 'General'),
            items: [
                { id: 'general', label: t('app.serverSettingsTab.basicInformation', 'Basic information'), icon: Server },
                { id: 'tags', label: t('app.serverSettingsTab.tags', 'Tags'), icon: Tags },
            ],
        },
        {
            label: t('app.serverSettingsTab.connection', 'Connection'),
            items: [
                { id: 'connection', label: t('app.serverSettingsTab.connectionString', 'Connection string'), icon: KeyRound },
                { id: 'allowlist', label: t('app.serverSettingsTab.ipAllowlist', 'IP allowlist'), icon: Shield },
                { id: 'credentials', label: t('app.serverSettingsTab.apiKeyRotation', 'API key rotation'), icon: RefreshCw },
            ],
        },
        {
            label: t('app.settingsTab.advanced', 'Advanced'),
            items: [
                { id: 'danger', label: t('app.serverSettingsTab.removeServer', 'Remove server'), icon: Trash2 },
            ],
        },
    ];
    const settingsItems = settingsGroups.flatMap((group) => group.items);
    const section = settingsItems.some((item) => item.id === sectionParam) ? sectionParam : 'general';
    const setSection = (next) => navigate(`/servers/${server.id}/settings/${next}`, { replace: true });
    const fieldId = useId();
    const { confirm: confirmSettings } = useConfirm();
    const [formData, setFormData] = useState({
        name: server.name || '',
        description: server.description || '',
        hostname: server.hostname || '',
        ip_address: server.ip_address || '',
        group_id: server.group_id || ''
    });
    const [groups, setGroups] = useState([]);
    const [loading, setLoading] = useState(false);
    const [allowedIPs, setAllowedIPs] = useState([]);
    const [newIP, setNewIP] = useState('');
    const [connectionInfo, setConnectionInfo] = useState(null);
    const [rotatingKey, setRotatingKey] = useState(false);
    const toast = useToast();

    const loadSecurityData = useCallback(async () => {
        try {
            const [ipsData, connData] = await Promise.all([
                api.getAllowedIPs(server.id),
                api.getConnectionInfo(server.id),
            ]);
            setAllowedIPs(ipsData.allowed_ips || []);
            setConnectionInfo(connData);
        } catch (err) {
            console.error('Failed to load security data:', err);
        }
    }, [server.id]);

    useEffect(() => {
        loadGroups();
        loadSecurityData();
    }, [loadSecurityData]);

    async function loadGroups() {
        try {
            const data = await api.getServerGroups();
            setGroups(Array.isArray(data) ? data : []);
        } catch (err) {
            console.error('Failed to load groups:', err);
        }
    }


    async function handleAddIP() {
        if (!newIP.trim()) return;
        const updated = [...allowedIPs, newIP.trim()];
        try {
            await api.updateAllowedIPs(server.id, updated);
            setAllowedIPs(updated);
            setNewIP('');
            toast.success(t('app.serverSettingsTab.ipAllowlistUpdated', 'IP allowlist updated'));
        } catch (err) {
            toastError(toast, t('app.serverSettingsTab.invalidIpPattern', 'Enter an IP address or CIDR range, like 192.168.1.0/24.'), err.details?.[0] || err);
        }
    }

    async function handleRemoveIP(ip) {
        const updated = allowedIPs.filter(i => i !== ip);
        try {
            await api.updateAllowedIPs(server.id, updated);
            setAllowedIPs(updated);
            toast.success(t('app.serverSettingsTab.ipRemovedFromAllowlist', 'IP removed from allowlist'));
        } catch (err) {
            toastError(toast, t('app.serverSettingsTab.failedToUpdateAllowlist', "Couldn't update the allowlist."), err);
        }
    }

    async function handleRotateKey() {
        const confirmed = await confirmSettings({ titleKey: 'app.serverSettingsTab.rotateCredentials', title: 'Rotate credentials', messageKey: 'app.serverSettingsTab.rotateApiCredentialsTheAgentMust', message: 'Rotate API credentials? The agent must be online to receive new credentials.', variant: 'warning' });
        if (!confirmed) return;
        setRotatingKey(true);
        try {
            const result = await api.rotateAPIKey(server.id);
            if (result.success) {
                toast.success(t('app.serverSettingsTab.credentialRotationInitiatedAgentWillUpdate', 'Credential rotation initiated. Agent will update shortly.'));
            } else {
                toastError(toast, t('app.serverSettingsTab.failedToRotateCredentials', "Couldn't rotate the credentials."), result.error);
            }
        } catch (err) {
            toastError(toast, t('app.serverSettingsTab.failedToRotateCredentials', "Couldn't rotate the credentials."), err);
        } finally {
            setRotatingKey(false);
        }
    }

    async function handleSubmit(e) {
        e.preventDefault();
        setLoading(true);

        try {
            await api.updateServer(server.id, formData);
            toast.success(t('app.serverSettingsTab.serverUpdatedSuccessfully', 'Server updated'));
            onUpdate();
        } catch (err) {
            toastError(toast, t('app.serverSettingsTab.failedToUpdateServer', "Couldn't update the server."), err);
        } finally {
            setLoading(false);
        }
    }

    function handleChange(e) {
        const { name, value } = e.target;
        setFormData(prev => ({ ...prev, [name]: value }));
    }

    return (
        <DetailSettings
            groups={settingsGroups}
            value={section}
            onValueChange={setSection}
            ariaLabel={t('app.serverSettingsTab.settingsSections', 'Server settings sections')}
        >
            {section === 'general' && (
                <DetailSettingsSection title={t('app.serverSettingsTab.basicInformation', 'Basic information')}>
                    <Card variant="legacy" className="card settings-section">
                        <form onSubmit={handleSubmit} className="settings-form">
                            <p className="hint">{t('app.serverSettingsTab.identityAndGroupingForThisServer', 'Identity and grouping for this server.')}</p>
                            <div className="form-group">
                                <label htmlFor={`${fieldId}-name`}>{t('app.serverSettingsTab.serverName', 'Server name')}</label>
                                <Input
                                    id={`${fieldId}-name`}
                                    type="text"
                                    name="name"
                                    value={formData.name}
                                    onChange={handleChange}
                                    required
                                />
                            </div>

                            <div className="form-group">
                                <label htmlFor={`${fieldId}-description`}>{t('common.labels.description', 'Description')}</label>
                                <Textarea
                                    id={`${fieldId}-description`}
                                    name="description"
                                    value={formData.description}
                                    onChange={handleChange}
                                    rows={3}
                                />
                            </div>

                            <div className="form-row">
                                <div className="form-group">
                                    <label htmlFor={`${fieldId}-hostname`}>{t('app.serverSettingsTab.hostname', 'Hostname')}</label>
                                    <Input
                                        id={`${fieldId}-hostname`}
                                        type="text"
                                        name="hostname"
                                        value={formData.hostname}
                                        onChange={handleChange}
                                    />
                                </div>
                                <div className="form-group">
                                    <label htmlFor={`${fieldId}-ip`}>{t('common.labels.ipAddress', 'IP address')}</label>
                                    <Input
                                        id={`${fieldId}-ip`}
                                        type="text"
                                        name="ip_address"
                                        value={formData.ip_address}
                                        onChange={handleChange}
                                    />
                                </div>
                            </div>

                            <div className="form-group">
                                <label htmlFor="server-settings-group">{t('app.serverSettingsTab.group', 'Group')}</label>
                                <Select
                                    name="group_id"
                                    value={formData.group_id === '' || formData.group_id == null ? NO_GROUP : String(formData.group_id)}
                                    onValueChange={(value) => setFormData(prev => ({ ...prev, group_id: value === NO_GROUP ? '' : value }))}
                                >
                                    <SelectTrigger id="server-settings-group"><SelectValue /></SelectTrigger>
                                    <SelectContent>
                                        <SelectItem value={NO_GROUP}>{t('app.serverSettingsTab.noGroup', 'No group')}</SelectItem>
                                        {groups.map(group => (
                                            <SelectItem key={group.id} value={String(group.id)}>{group.name}</SelectItem>
                                        ))}
                                    </SelectContent>
                                </Select>
                            </div>

                            <Button type="submit" disabled={loading}>
                                {loading ? t('common.saving', 'Saving…') : t('app.serverSettingsTab.saveChanges', 'Save changes')}
                            </Button>
                        </form>
                    </Card>
                </DetailSettingsSection>
            )}

            {section === 'tags' && (
                <DetailSettingsSection title={t('app.serverSettingsTab.tags', 'Tags')}>
                    <Card variant="legacy" className="card settings-section">
                        <p className="hint">
                            {t('app.serverSettingsTab.freeFormLabelsForGroupingAnd', 'Free-form labels for grouping and filtering this server across the panel.')}
                        </p>
                        <TagsPanel resourceType="server" resourceId={server.id} />
                    </Card>
                </DetailSettingsSection>
            )}

            {section === 'connection' && (
                <DetailSettingsSection
                    title={<>
                        {t('app.serverSettingsTab.connectionString', 'Connection string')}
                        <InfoTip>{connectionStringHelp(server, t)}</InfoTip>
                    </>}
                >
                    <Card variant="legacy" className="card settings-section">
                        <p className="hint">{t('app.serverSettingsTab.pairOrRepair', 'Pair or re-pair this server.')}</p>
                        <Button onClick={onRegenerateToken}>
                            <KeyIcon /> {t('app.serverSettingsTab.generateConnectionString', 'Generate connection string')}
                        </Button>
                    </Card>
                </DetailSettingsSection>
            )}

            {section === 'allowlist' && (
                <DetailSettingsSection
                    title={<>
                        {t('app.serverSettingsTab.connectionIpAllowlist', 'Connection and IP allowlist')}
                        <InfoTip>{t('app.serverSettingsTab.restrictWhichIpsCanConnectSupports', 'Restrict which IPs can connect. Supports single IPs, CIDR notation, and wildcards.')}</InfoTip>
                    </>}
                >
                    <Card variant="legacy" className="card settings-section">
                        <p className="hint">{t('app.serverSettingsTab.allowedIps', 'Allowed IPs only.')}</p>

                        {connectionInfo && (
                            <InfoList className="security-info-bar">
                                <InfoItem
                                    label={t('app.serverSettingsTab.connectionIp', 'Connection IP')}
                                    value={connectionInfo.ip_address || 'Not connected'}
                                    mono
                                />
                                {connectionInfo.connected_since && (
                                    <InfoItem
                                        label={t('app.serverSettingsTab.connectedSince', 'Connected since')}
                                        value={formatDateTime(connectionInfo.connected_since)}
                                    />
                                )}
                            </InfoList>
                        )}

                        <div className="subsection">
                            <div className="ip-list">
                                {allowedIPs.length === 0 ? (
                                    <div className="ip-empty">{t('app.serverSettingsTab.noIpRestrictionsAllIpsAllowed', 'No IP restrictions (all IPs allowed)')}</div>
                                ) : (
                                    allowedIPs.map((ip, idx) => (
                                        <div key={idx} className="ip-item">
                                            <code>{ip}</code>
                                            {connectionInfo?.ip_address === ip && (
                                                <Pill kind="green" dot={false}>{t('common.labels.current', 'Current')}</Pill>
                                            )}
                                            {isAdmin && (
                                                <Button variant="unstyled" type="button"
                                                    className="btn-icon danger"
                                                    onClick={() => handleRemoveIP(ip)}
                                                    title={t('common.actions.remove', 'Remove')}
                                                >
                                                    <TrashIcon />
                                                </Button>
                                            )}
                                        </div>
                                    ))
                                )}
                            </div>

                            {isAdmin && (
                                <div className="ip-add-form">
                                    <Input
                                        type="text"
                                        placeholder={t('app.serverSettingsTab.ipAddressOrCidrEG', 'IP address or CIDR (e.g. 192.168.1.0/24)')}
                                        value={newIP}
                                        onChange={(e) => setNewIP(e.target.value)}
                                        onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), handleAddIP())}
                                    />
                                    <Button variant="outline" onClick={handleAddIP}>
                                        {t('common.actions.add', 'Add')}
                                    </Button>
                                </div>
                            )}

                            {connectionInfo?.ip_address && allowedIPs.length > 0 && !allowedIPs.some(ip => {
                                return ip === connectionInfo.ip_address || ip.includes('*') || ip.includes('/');
                            }) && (
                                <div className="security-warning">
                                    {t('app.serverSettingsTab.currentConnectionIp', 'Current connection IP (')}{connectionInfo.ip_address}{t('app.serverSettingsTab.mayBeBlockedByTheseRules', ') may be blocked by these rules.')}
                                </div>
                            )}
                        </div>
                    </Card>
                </DetailSettingsSection>
            )}

            {section === 'credentials' && (
                <DetailSettingsSection
                    title={<>
                        {t('app.serverSettingsTab.apiKeyRotation', 'API key rotation')}
                        <InfoTip>{t('app.serverSettingsTab.rotateTheApiCredentialsUsedBy', 'Rotate the API credentials used by the agent. The agent must be online to receive new credentials.')}</InfoTip>
                    </>}
                >
                    <Card variant="legacy" className="card settings-section">
                        <p className="hint">{t('app.serverSettingsTab.rotateAgentCredentials', 'Rotate agent credentials.')}</p>
                        <div className="key-rotation-actions">
                            <Button
                                variant="outline"
                                onClick={handleRotateKey}
                                disabled={rotatingKey || server.status !== 'online'}
                            >
                                <KeyIcon /> {rotatingKey ? t('app.serverSettingsTab.rotating', 'Rotating…') : t('app.serverSettingsTab.rotateApiKey', 'Rotate API key')}
                            </Button>
                            {server.api_key_last_rotated && (
                                <span className="key-rotation-hint">{t('app.serverSettingsTab.lastRotated', 'Last rotated:')} {formatDateTime(server.api_key_last_rotated)}</span>
                            )}
                        </div>

                        {server.status !== 'online' && (
                            <div className="security-notice">
                                {t('app.serverSettingsTab.serverMustBeOnlineToRotate', 'Server must be online to rotate credentials.')}
                            </div>
                        )}
                    </Card>
                </DetailSettingsSection>
            )}

            {section === 'danger' && (
                <DetailSettingsSection title={t('app.serverSettingsTab.dangerZone', 'Remove server')}>
                    <DangerZone
                        description={t('app.serverSettingsTab.removingThisServerWillDisconnectThe', 'Removing this server will disconnect the agent and delete all associated data.')}
                        action={
                            <Button variant="destructive" onClick={onDelete}>
                                <TrashIcon /> {t('app.serverSettingsTab.removeServer', 'Remove server')}
                            </Button>
                        }
                    />
                </DetailSettingsSection>
            )}
        </DetailSettings>
    );
};

export const TokenModal = ({ server, onClose, onGenerated }) => {
    const { t } = useTranslation();
    const toast = useToast();

    const [expiresIn, setExpiresIn] = useState(7 * 24 * 60 * 60);
    const [generating, setGenerating] = useState(false);
    // Result of the most recent generation in *this* modal session. We
    // don't fall back to server.connection_string because the panel only
    // ever returns the connection string at create/regenerate time — once
    // the modal closes, the value is gone, so showing a stale one would
    // be misleading.
    const [result, setResult] = useState(null);

    async function handleGenerate() {
        setGenerating(true);
        try {
            const data = await api.generateRegistrationToken(server.id, { expires_in: expiresIn });
            setResult(data);
            onGenerated?.(data);
            toast.success(t('app.serverSettingsTab.connectionStringGenerated', 'Connection string generated'));
        } catch (err) {
            toastError(toast, t('app.serverSettingsTab.failedToGenerateConnectionString', "Couldn't generate the connection string."), err);
        } finally {
            setGenerating(false);
        }
    }

    // Download-then-run, not `curl … | sudo bash`: a piped curl failure is
    // invisible (the pipeline reports bash's exit status, so a 404 still exits
    // 0 with nothing installed). See issue #101.
    const linuxScript = result ? `curl -fsSL ${window.location.origin}/api/v1/servers/install.sh -o /tmp/serverkit-agent-install.sh && \\
  sudo bash /tmp/serverkit-agent-install.sh \\
  --server "${window.location.origin}" \\
  --token "${result.registration_token}"` : '';
    const windowsScript = result ? `irm ${window.location.origin}/api/v1/servers/install.ps1 | iex
Install-ServerKitAgent -Server "${window.location.origin}" -Token "${result.registration_token}"` : '';

    return (
        <Modal
            open
            onClose={onClose}
            title={t('app.serverSettingsTab.connectionString', 'Connection string')}
            size="lg"
            footer={!result ? (
                <>
                    <Button variant="outline" onClick={onClose}>{t('common.actions.cancel', 'Cancel')}</Button>
                    <Button onClick={handleGenerate} disabled={generating}>
                        {generating ? t('app.serverSettingsTab.generating', 'Generating…') : t('app.serverSettingsTab.generate', 'Generate')}
                    </Button>
                </>
            ) : (
                <>
                    <Button variant="outline" onClick={() => setResult(null)}>
                        {t('app.serverSettingsTab.generateAnother', 'Generate another')}
                    </Button>
                    <Button onClick={onClose}>{t('common.actions.done', 'Done')}</Button>
                </>
            )}
        >
            {!result && (
                <p className="sk-modal__subtitle">
                    {t('app.serverSettingsTab.generateASinglePasteableStringThe', 'Generate a single pasteable string the agent can consume. The token inside is single-use and burns the moment any agent registers with it.')}
                </p>
            )}

            {!result ? (
                <>
                        <div className="space-y-2">
                            <Label htmlFor="token-expires">{t('app.serverSettingsTab.tokenExpires', 'Token expires')}</Label>
                            <Select value={String(expiresIn)} onValueChange={(v) => setExpiresIn(Number(v))}>
                                <SelectTrigger id="token-expires">
                                    <SelectValue />
                                </SelectTrigger>
                                <SelectContent>
                                    {TOKEN_EXPIRY_OPTIONS.map(opt => (
                                        <SelectItem key={opt.value} value={String(opt.value)}>{opt.label}</SelectItem>
                                    ))}
                                </SelectContent>
                            </Select>
                        </div>
                    </>
                ) : (
                    <>
                        <div className="token-status">
                            <span className="token-status-dot active" />
                            <span>
                                {t('app.serverSettingsTab.activeExpires', 'Active, expires')} {formatDateTime(result.registration_expires)}
                            </span>
                        </div>

                        <div className="server-connection-string">
                            <CopyField
                                label={t('app.serverSettingsTab.connectionString3', 'Connection string')}
                                value={result.connection_string}
                                multiline
                            />
                        </div>

                        <details className="install-fallback">
                            <summary>{t('app.serverSettingsTab.needToInstallTheAgentFirst', 'Need to install the agent first? Use the one-liner installer.')}</summary>
                            <div className="install-tabs install-tabs--after-summary">
                                <CopyField
                                    label={`${t('app.serverSettingsTab.linux', 'Linux')} · ${t('app.serverSettingsTab.curlTarSudoAndSystemd', 'curl, tar, sudo, and systemd')}`}
                                    value={linuxScript}
                                    multiline
                                />
                                <CopyField
                                    label={`${t('app.serverSettingsTab.windowsPowershell', 'Windows (PowerShell)')} · ${t('app.serverSettingsTab.runAsAdministrator', 'Run as administrator')}`}
                                    value={windowsScript}
                                    multiline
                                />
                            </div>
                        </details>
                    </>
                )}
        </Modal>
    );
};

export default ServerSettingsTab;
