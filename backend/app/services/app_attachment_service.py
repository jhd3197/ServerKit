"""Attach a service an app uses: storage, cache or queue.

Cache and queue attachments are env references only: the app gets the
service's C1 ``url`` through ``fromService`` under the names its libraries
read (``REDIS_URL``, ``AMQP_URL``/``BROKER_URL``). Storage is the one kind that
provisions something, described below.

"Attach storage" gives an app its own bucket on an installed Garage and a key
that can read and write that bucket only (never the admin token, never another
bucket). The app receives it through the same env-reference doors everything
else uses:

  * ``S3_ENDPOINT`` / ``S3_REGION`` → ``fromService`` (C1 properties), reached
    over the shared service network;
  * ``S3_BUCKET`` / ``S3_ACCESS_KEY_ID`` → plain values;
  * ``S3_SECRET_ACCESS_KEY`` → ``fromSecret``, stored encrypted in an internal
    vault. The ``AWS_*`` names most S3 SDKs read resolve the same way.

Nothing is redeployed here; the caller decides (the new env reaches the app on
its next deploy or restart). Existing settings block attachment. Detach removes
only unchanged settings owned by the attachment. Failed external revocations
remain visible and retryable. Buckets and their objects are always retained.
"""
import re
import uuid
from contextlib import contextmanager
from typing import Dict, Tuple

from sqlalchemy.exc import IntegrityError

from app import db
from app.models.app_attachment import AppAttachment
from app.services.env_service import EnvService

VAULT_SLUG = 'serverkit-attachments'
VAULT_NAME = 'Service attachments'


class AttachmentError(Exception):
    pass


class AttachmentConflict(AttachmentError):
    pass


def _bucket_name(app_name: str) -> str:
    """S3 bucket naming: 3-63 chars of [a-z0-9-], starting and ending alnum."""
    name = re.sub(r'[^a-z0-9-]+', '-', (app_name or '').lower()).strip('-')
    name = re.sub(r'-{2,}', '-', name)[:63].strip('-')
    return name if len(name) >= 3 else f'app-{name}'.strip('-')


def _storage_env(service_name: str, bucket: str, access_key_id: str,
                 secret_ref: str) -> Dict[str, Tuple[str, object]]:
    """key -> ('ref', reference) | ('value', text)."""
    endpoint = ('ref', {'kind': 'service', 'service': service_name, 'property': 'endpoint'})
    region = ('ref', {'kind': 'service', 'service': service_name, 'property': 'region'})
    secret = ('ref', {'kind': 'secret', 'secret': secret_ref})
    return {
        'S3_ENDPOINT': endpoint, 'AWS_ENDPOINT_URL': endpoint,
        'S3_REGION': region, 'AWS_REGION': region,
        'S3_BUCKET': ('value', bucket),
        'S3_ACCESS_KEY_ID': ('value', access_key_id),
        'AWS_ACCESS_KEY_ID': ('value', access_key_id),
        'S3_SECRET_ACCESS_KEY': secret, 'AWS_SECRET_ACCESS_KEY': secret,
    }


# kind -> [(offers(template, engine) -> bool, {env key: source})]. A source is
# the service property to reference, or '=literal' for a fixed value. The env
# depends on what was attached: a Redis used as a queue is still only a
# BROKER_URL, never an AMQP_URL.
def _is_redis(template, engine):
    return engine.get('protocol') == 'redis'


def _is_amqp(template, engine):
    return template.get('id') == 'rabbitmq'


def _is_otel_collector(template, engine):
    return template.get('id') == 'otel-collector'


def _is_jaeger(template, engine):
    return template.get('id') == 'jaeger'


def _is_prometheus(template, engine):
    return template.get('id') == 'prometheus'


def _is_loki(template, engine):
    return template.get('id') == 'loki'


# Kinds that provision a data source on a Grafana consumer
# instead of writing env; which service types each accepts.
GRAFANA_KINDS = {'metrics': _is_prometheus, 'logs': _is_loki}


CONNECTION_KINDS = {
    'cache': [(_is_redis, {'REDIS_URL': 'url'})],
    'queue': [(_is_amqp, {'AMQP_URL': 'url', 'BROKER_URL': 'url'}),
              (_is_redis, {'BROKER_URL': 'url'})],
    # The standard OpenTelemetry SDK variables.
    'tracing': [(_is_otel_collector, {'OTEL_EXPORTER_OTLP_ENDPOINT': 'otlpEndpoint',
                                      'OTEL_EXPORTER_OTLP_PROTOCOL': '=http/protobuf'})],
    # Collector -> trace store; read by the collector template's config.
    'traces': [(_is_jaeger, {'TRACES_OTLP_ENDPOINT': 'otlpGrpc'})],
}

# Kinds only one consumer template can take.
CONSUMER_ONLY = {'traces': 'otel-collector'}

# One line per kind, shown where the operator decides.
FAILURE_MODES = {
    'storage': 'Objects outlive the app: detaching keeps the bucket and its data.',
    'cache': 'Cached data can be stale; invalidate on write, and never keep the only copy in a cache.',
    'queue': 'A job can be delivered twice; make jobs safe to run again.',
    'metrics': 'Grafana shows what Prometheus kept: past its retention, history is gone.',
    'logs': 'Grafana shows what Loki kept: past its retention, logs are gone.',
    'tracing': 'Spans are sampled and batched: a trace can be partial, and a crash can lose the last batch.',
    'traces': 'Jaeger keeps traces on its own disk; losing that volume loses the history.',
}


class AppAttachmentService:

    @staticmethod
    def live_app(app_id):
        from app.models.application import Application
        return Application.query_active().filter_by(id=app_id).first()

    @staticmethod
    def list_for_app(app):
        return AppAttachment.query.filter_by(app_id=app.id).order_by(AppAttachment.id).all()

    @staticmethod
    def get(app, attachment_id):
        return AppAttachment.query.filter_by(id=attachment_id, app_id=app.id).first()

    @staticmethod
    def _provisioner(service_app):
        from app.services.service_connection_service import _template_for
        template = _template_for(service_app) or {}
        connection = template.get('connection') if isinstance(template.get('connection'), dict) else {}
        return connection.get('provisioner')

    @classmethod
    def storage_services(cls):
        """Installed services that can hand out per-app buckets."""
        from app.models.application import Application
        return [a for a in Application.query_active().order_by(Application.name).all()
                if cls._provisioner(a) == 'garage']

    @staticmethod
    def _connection_env(service_app, kind):
        """``{env key: source}`` ``service_app`` fills for ``kind``, or None
        when it does not offer that kind."""
        from app.services.service_connection_service import _template_for
        from app.services.template_service import TemplateService
        template = _template_for(service_app) or {}
        engine = TemplateService.engine_metadata(template) or {}
        for offers, env in CONNECTION_KINDS.get(kind, []):
            if offers(template, engine):
                return env
        return None

    @staticmethod
    def _template_and_engine(app_row):
        from app.services.service_connection_service import _template_for
        from app.services.template_service import TemplateService
        template = _template_for(app_row) or {}
        return template, TemplateService.engine_metadata(template) or {}

    @classmethod
    def kinds_for(cls, app_row):
        """What ``app_row`` can attach: every app takes cache / storage / queue;
        a Grafana install also takes metrics and logs data sources."""
        kinds = ['cache', 'storage', 'queue', 'tracing']
        template_id = cls._template_and_engine(app_row)[0].get('id')
        if template_id == 'grafana':
            kinds += list(GRAFANA_KINDS)
        kinds += [k for k, only in CONSUMER_ONLY.items() if only == template_id]
        return kinds

    @classmethod
    def is_grafana(cls, app_row):
        return cls._template_and_engine(app_row)[0].get('id') == 'grafana'

    @classmethod
    def services_for(cls, kind):
        """Installed services an app can attach as ``kind``."""
        if kind == 'storage':
            return cls.storage_services()
        if kind in GRAFANA_KINDS:
            from app.models.application import Application
            return [a for a in Application.query_active().order_by(Application.name).all()
                    if GRAFANA_KINDS[kind](*cls._template_and_engine(a))]
        from app.models.application import Application
        return [a for a in Application.query_active().order_by(Application.name).all()
                if cls._connection_env(a, kind)]

    @staticmethod
    def consumer_options(app):
        """Only names and key provenance leave the service. Never preview values."""
        from app.services.compose_env_service import ComposeEnvService

        services = ComposeEnvService.service_definitions(app)
        targets = {}
        for name, spec in services.items():
            if not isinstance(spec, dict) or spec.get('network_mode'):
                continue
            env = spec.get('environment') or {}
            # Compose accepts either mappings or a list of KEY=value strings.
            targets[name] = (set(env) if isinstance(env, dict) else
                             {str(item).split('=', 1)[0] for item in env})
        view = EnvService.get_effective_env_view(app.id)
        if not view['complete']:
            raise AttachmentConflict('Could not verify the existing environment')
        keys = {entry['key'] for entry in view['env_vars']}
        if (app.compose_file or services) and not targets:
            raise AttachmentConflict('No readable Compose service can join the shared network')
        return list(targets), {'managed': keys, 'compose': targets}

    @classmethod
    def preview(cls, service_app, kind, existing_keys):
        if kind == 'storage':
            keys = list(_storage_env('', '', '', ''))
        elif kind in GRAFANA_KINDS:
            return {'env_keys': [], 'conflicts': []}
        elif service_app is None:
            # First provider is the default offered for one-click install.
            keys = list(CONNECTION_KINDS[kind][0][1])
        else:
            keys = list(cls._connection_env(service_app, kind) or {})
        return {
            'env_keys': keys,
            'conflicts': sorted(existing_keys['managed'].intersection(keys)),
            'target_conflicts': {
                name: sorted(values.intersection(keys))
                for name, values in existing_keys['compose'].items()
            },
        }

    @staticmethod
    def _existing(app, service_app, kind, target_service=None):
        if service_app.id == app.id:
            raise AttachmentError('A service cannot be attached to itself')
        if service_app.server_id != app.server_id:
            raise AttachmentError('Both services must run on the same server')
        if app.server_id and kind in ('storage', *GRAFANA_KINDS):
            raise AttachmentError('This provisioner requires a local service')
        existing = AppAttachment.query.filter_by(app_id=app.id, kind=kind).first()
        if existing is not None:
            if existing.details.get('cleanup_pending'):
                raise AttachmentConflict('Retry cleanup before attaching again')
            if existing.service_app_id != service_app.id:
                raise AttachmentConflict(f'This app already has {kind} attached. Detach it first.')
            if target_service and existing.details.get('target_service') != target_service:
                raise AttachmentConflict('This attachment targets another service')
        return existing

    @classmethod
    def _prepare(cls, app, service_app, kind, target_service):
        targets, existing = cls.consumer_options(app)
        if not target_service and len(targets) == 1:
            target_service = targets[0]
        if (targets or target_service) and target_service not in targets:
            raise AttachmentError('Choose a consumer service from this Compose project')
        plan = cls.preview(service_app, kind, existing)
        conflicts = set(plan['conflicts']).union(plan['target_conflicts'].get(target_service, []))
        if conflicts:
            raise AttachmentConflict('Existing settings would be replaced: ' + ', '.join(sorted(conflicts)))
        return target_service

    @staticmethod
    def _write_env(row, env, target, user_id, batch_id):
        revisions = {}
        for name, (mode, value) in env.items():
            write = EnvService.set_env_reference if mode == 'ref' else EnvService.set_env_var
            var, created, error = write(row.app_id, name, value, user_id=user_id,
                                        target_service=target, batch_id=batch_id, commit=False)
            if error:
                raise AttachmentError(f'Could not set {name}: {error}')
            if not created:
                # An edit landed after preview. Roll back the whole batch.
                raise AttachmentConflict(f'The setting {name} changed. Try again.')
            revisions[name] = EnvService.owned_revision(var)
        row.details = {**row.details, 'env_keys': list(env),
                       'target_service': target, 'env_revisions': revisions}

    @classmethod
    @contextmanager
    def _provision(cls, app, service_app, kind, admin=None):
        """Own the local transaction and compensate only resources we created."""
        identity = dict(app_id=app.id, service_app_id=service_app.id, kind=kind)
        row = AppAttachment(**identity)
        try:
            db.session.add(row)
            # Claim the unique app/kind pair before issuing any external key.
            db.session.flush()
            yield row
            db.session.commit()
        except Exception as exc:
            details = row.details if row.details_json else {}
            db.session.rollback()
            if details.get('access_key_id') or details.get('datasource_uid'):
                pending = AppAttachment(**identity)
                pending.details = cls._pending(details)
                if cls._revoke(pending, admin):
                    db.session.add(pending)
                    db.session.commit()
                    raise AttachmentError('Provisioning failed. Retry cleanup in Attached services.') from exc
            if isinstance(exc, AttachmentError):
                raise
            if isinstance(exc, IntegrityError):
                raise AttachmentConflict('Settings changed during attachment. Refresh and retry.') from exc
            raise AttachmentError('Service setup failed. Local changes were rolled back.') from exc

    @classmethod
    def attach(cls, app, service_app, kind, user_id=None, target_service=None):
        if kind == 'storage':
            return cls.attach_storage(app, service_app, user_id=user_id, target_service=target_service)
        if kind in GRAFANA_KINDS:
            return cls.attach_grafana_source(app, service_app, kind)
        if kind not in CONNECTION_KINDS:
            raise AttachmentError(f'Unknown attachment kind: {kind}')
        return cls.attach_connection(app, service_app, kind, user_id=user_id, target_service=target_service)

    @classmethod
    def attach_connection(cls, app, service_app, kind, user_id=None, target_service=None):
        existing = cls._existing(app, service_app, kind, target_service)
        if existing is not None:
            return existing, False
        only = CONSUMER_ONLY.get(kind)
        if only and cls._template_and_engine(app)[0].get('id') != only:
            raise AttachmentError(f'Only a {only} install can attach {kind}')
        sources = cls._connection_env(service_app, kind)
        if not sources:
            raise AttachmentError(f'{service_app.name} cannot be used as a {kind}')
        target = cls._prepare(app, service_app, kind, target_service)
        env = {}
        for name, source in sources.items():
            if source.startswith('='):
                env[name] = ('value', source[1:])
            else:
                env[name] = ('ref', {'kind': 'service', 'service': service_app.name, 'property': source})
        batch = EnvService.begin_attachment_batch(app.id, user_id)
        with cls._provision(app, service_app, kind) as row:
            cls._write_env(row, env, target, user_id, batch)
        return row, True

    @classmethod
    def attach_storage(cls, app, service_app, user_id=None, admin=None, target_service=None):
        from app.services.garage_admin import GarageAdmin, GarageError

        existing = cls._existing(app, service_app, 'storage', target_service)
        if existing is not None:
            return existing, False
        if cls._provisioner(service_app) != 'garage':
            raise AttachmentError(f'{service_app.name} is not an object storage service')
        target = cls._prepare(app, service_app, 'storage', target_service)
        admin = admin or GarageAdmin(service_app.name)
        bucket = _bucket_name(app.name)
        try:
            admin.ensure_layout()
            bucket_id = admin.ensure_bucket(bucket)
        except GarageError as exc:
            raise AttachmentError('Storage bucket setup failed') from exc

        batch = EnvService.begin_attachment_batch(app.id, user_id)
        with cls._provision(app, service_app, 'storage', admin) as row:
            key = admin.create_key(f'serverkit-{app.name}')
            row.details = {'bucket': bucket, 'bucket_id': bucket_id, 'access_key_id': key['access_key_id']}
            admin.allow(bucket_id, key['access_key_id'])
            secret_name = f'app-{app.id}-{uuid.uuid4().hex}.s3-secret-key'
            secret = cls._store_secret(secret_name, key['secret_access_key'], user_id)
            row.details = {**row.details, 'secret_name': secret_name,
                           'secret_revision': EnvService.owned_revision(secret)}
            env = _storage_env(service_app.name, bucket, key['access_key_id'],
                               f'{VAULT_SLUG}/{secret_name}')
            cls._write_env(row, env, target, user_id, batch)
        return row, True

    @classmethod
    def attach_grafana_source(cls, app, service_app, kind, grafana=None):
        from app.services.grafana_provisioner import GrafanaError, GrafanaProvisioner
        from app.services.service_connection_service import ServiceConnectionService

        existing = cls._existing(app, service_app, kind)
        if existing is not None:
            return existing, False
        if not cls.is_grafana(app):
            raise AttachmentError(f'Only a Grafana install can attach {kind}')
        if not GRAFANA_KINDS[kind](*cls._template_and_engine(service_app)):
            raise AttachmentError(f'{service_app.name} cannot be used as {kind}')
        url, error = ServiceConnectionService.resolve(service_app, 'url')
        if error:
            raise AttachmentError(error)
        try:
            grafana = grafana or GrafanaProvisioner.for_app(app)
        except GrafanaError as exc:
            raise AttachmentError('Could not connect to Grafana') from exc
        with cls._provision(app, service_app, kind, grafana) as row:
            uid = grafana.upsert_datasource(kind, service_app.name, url)
            row.details = {'datasource_uid': uid, 'env_keys': []}
            if kind == 'metrics':
                grafana.import_dashboard(uid)
        return row, True

    @staticmethod
    def _pending(details):
        pending = {k: details[k] for k in ('bucket', 'access_key_id', 'datasource_uid') if k in details}
        return {**pending, 'cleanup_pending': True, 'env_keys': []}

    @staticmethod
    def _revoke(attachment, admin):
        from app.services.garage_admin import GarageAdmin
        from app.services.grafana_provisioner import GrafanaProvisioner

        details = attachment.details
        try:
            if details.get('access_key_id'):
                (admin or GarageAdmin(attachment.service_app.name)).delete_key(details['access_key_id'])
            elif details.get('datasource_uid'):
                (admin or GrafanaProvisioner.for_app(attachment.application)).delete_datasource(
                    details['datasource_uid'])
        except Exception:
            resource = 'Key could not be revoked' if details.get('access_key_id') else 'Data source could not be removed'
            return resource + '. Retry cleanup when the service is available.'
        return None

    @classmethod
    def detach(cls, attachment, user_id=None, admin=None):
        details = attachment.details
        warnings = []
        try:
            if not details.get('cleanup_pending'):
                batch = EnvService.begin_attachment_batch(attachment.app_id, user_id)
                revisions = details.get('env_revisions') or {}
                kept = [key for key in details.get('env_keys', [])
                        if not EnvService.remove_owned(attachment.app_id, key, revisions.get(key),
                                                       user_id, batch)]
                if kept:
                    warnings.append('Kept edited or unverified settings: ' + ', '.join(kept))
                if details.get('secret_name') and not cls._delete_secret(
                        details['secret_name'], details.get('secret_revision')):
                    warnings.append('Kept the edited or unverified vault secret.')
                if details.get('access_key_id') or details.get('datasource_uid'):
                    # Commit a retry record before crossing the provider boundary.
                    attachment.details = cls._pending(details)
                    db.session.commit()
            warning = cls._revoke(attachment, admin)
            if warning:
                warnings.append(warning)
            else:
                db.session.delete(attachment)
                db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        return ' '.join(warnings) or None

    # -- internal vault ----------------------------------------------------------

    @staticmethod
    def _vault(user_id=None):
        from app.models.secret_vault import SecretVault
        vault = SecretVault.query.filter_by(slug=VAULT_SLUG).first()
        if vault is None:
            vault = SecretVault(name=VAULT_NAME, slug=VAULT_SLUG, created_by=user_id,
                                description='Keys ServerKit created when attaching a service to an app')
            db.session.add(vault)
            db.session.flush()
        return vault

    @classmethod
    def _store_secret(cls, name, value, user_id=None):
        from app.services.secret_vault_service import SecretService
        return SecretService.upsert_internal_secret(
            cls._vault(user_id).id, name, value,
            description='S3 secret key for an attached storage bucket', commit=False)

    @staticmethod
    def _delete_secret(name, revision):
        from app.models.secret_vault import Secret, SecretVault
        vault = SecretVault.query.filter_by(slug=VAULT_SLUG).first()
        if vault is None:
            return True
        query = Secret.query.filter_by(vault_id=vault.id, name=name)
        secret = query.populate_existing().first()
        if not secret:
            return True
        if not revision or EnvService.owned_revision(secret) != revision:
            return False
        return bool(query.filter_by(id=secret.id, updated_at=secret.updated_at,
                                    encrypted_value=secret.encrypted_value).delete(
                                        synchronize_session='fetch'))
