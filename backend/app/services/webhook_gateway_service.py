"""Inbound webhook gateway service with HMAC verification and delivery logging."""
import hashlib
import hmac
import json
import logging
import secrets
import uuid
from datetime import datetime
from typing import Dict, List, Optional


from app import db
from app.exceptions import ConflictError, NotFoundError, ValidationError
from app.models import WebhookEndpoint, WebhookDelivery
from app.utils import safe_http
from app.utils.sensitive_data_filter import mask_payload
from app.utils.slug import unique_slug

logger = logging.getLogger(__name__)

# Kept of requests whose signature did not check out, per endpoint.
MAX_UNVERIFIED_DELIVERIES = 50
UNVERIFIED_PREVIEW_BYTES = 2000
# Same limit as app/api/schemas/event_subscriptions.py.
MAX_RETRY_COUNT = 20


class WebhookGatewayService:
    """Receive, inspect, route, and replay inbound webhooks."""

    @classmethod
    def list_endpoints(cls, workspace_ids: Optional[List[int]]) -> List[Dict]:
        """Endpoints in *workspace_ids*; None means every endpoint (see
        WorkspaceService.list_scope)."""
        query = WebhookEndpoint.query
        if workspace_ids is not None:
            query = query.filter(WebhookEndpoint.workspace_id.in_(workspace_ids))
        return [e.to_dict() for e in query.order_by(WebhookEndpoint.name).all()]

    @classmethod
    def get_endpoint(cls, endpoint_id: int) -> Optional[WebhookEndpoint]:
        return WebhookEndpoint.query.get(endpoint_id)

    @classmethod
    def get_endpoint_by_slug(cls, slug: str) -> Optional[WebhookEndpoint]:
        return WebhookEndpoint.query.filter_by(slug=slug, is_active=True).first()

    @classmethod
    def _unique_slug(cls, name: str) -> str:
        return unique_slug(
            name,
            lambda s: WebhookEndpoint.query.filter_by(slug=s).first() is not None,
            default='endpoint',
        )

    @staticmethod
    def _retry_count(value) -> int:
        """Each retry holds the thread that is receiving the webhook, so the
        number is kept to what event subscriptions allow."""
        try:
            return max(0, min(int(value or 0), MAX_RETRY_COUNT))
        except (TypeError, ValueError):
            raise ValidationError('retry_count must be a number')

    @classmethod
    def create_endpoint(cls, name: str, secret: str = None, forward_url: str = None,
                        filter_paths: List[str] = None, retry_count: int = 3,
                        user_id: int = None, workspace_id: int = None) -> Dict:
        if WebhookEndpoint.query.filter_by(name=name).first():
            raise ConflictError('Endpoint name already exists')
        endpoint = WebhookEndpoint(
            name=name,
            slug=cls._unique_slug(name),
            secret=secret or secrets.token_urlsafe(32),
            forward_url=forward_url,
            retry_count=cls._retry_count(retry_count),
            created_by=user_id,
            workspace_id=workspace_id,
        )
        if filter_paths:
            endpoint.set_filter_paths(filter_paths)
        db.session.add(endpoint)
        db.session.commit()
        return endpoint.to_dict()

    @classmethod
    def update_endpoint(cls, endpoint_id: int, name: str = None, forward_url: str = None,
                        filter_paths: List[str] = None, retry_count: int = None,
                        is_active: bool = None) -> Dict:
        endpoint = cls.get_endpoint(endpoint_id)
        if not endpoint:
            raise NotFoundError('Endpoint not found')
        if name is not None:
            existing = WebhookEndpoint.query.filter(WebhookEndpoint.name == name, WebhookEndpoint.id != endpoint_id).first()
            if existing:
                raise ConflictError('Endpoint name already exists')
            endpoint.name = name
        if forward_url is not None:
            endpoint.forward_url = forward_url
        if filter_paths is not None:
            endpoint.set_filter_paths(filter_paths)
        if retry_count is not None:
            endpoint.retry_count = cls._retry_count(retry_count)
        if is_active is not None:
            endpoint.is_active = is_active
        db.session.commit()
        return endpoint.to_dict()

    @classmethod
    def delete_endpoint(cls, endpoint_id: int) -> Dict:
        endpoint = cls.get_endpoint(endpoint_id)
        if not endpoint:
            raise NotFoundError('Endpoint not found')
        db.session.delete(endpoint)
        db.session.commit()

    @classmethod
    def regenerate_secret(cls, endpoint_id: int) -> Dict:
        endpoint = cls.get_endpoint(endpoint_id)
        if not endpoint:
            raise NotFoundError('Endpoint not found')
        endpoint.secret = secrets.token_urlsafe(32)
        db.session.commit()
        return {'endpoint': endpoint.to_dict(), 'secret': endpoint.secret}

    @classmethod
    def _extract_signature(cls, headers: Dict) -> tuple:
        for key, value in headers.items():
            if key.lower() == 'x-hub-signature-256' and isinstance(value, str):
                return value, 'sha256'
            if key.lower() == 'x-hub-signature' and isinstance(value, str):
                return value, 'sha1'
            if key.lower() == 'x-signature' and isinstance(value, str):
                return value, 'sha256'
        return '', ''

    @classmethod
    def _matches_filters(cls, payload: Dict, filter_paths: List[str]) -> bool:
        """Simple dotted-path filter. Returns True if no filters or any filter matches."""
        if not filter_paths:
            return True
        for path in filter_paths:
            parts = path.strip('.').split('.')
            node = payload
            try:
                for part in parts:
                    if isinstance(node, dict):
                        node = node[part]
                    elif isinstance(node, list) and part.isdigit():
                        node = node[int(part)]
                    else:
                        break
                else:
                    return True
            except (KeyError, IndexError, TypeError):
                continue
        return False

    @classmethod
    def receive(cls, slug: str, payload: bytes, headers: Dict) -> Dict:
        """Receive an inbound webhook, verify signature, log, and optionally forward."""
        endpoint = cls.get_endpoint_by_slug(slug)
        if not endpoint:
            return {'success': False, 'error': 'Endpoint not found'}, 404

        # Case-insensitive: Werkzeug hands headers over as X-Webhook-Event-Id,
        # which neither of the exact spellings once checked here matched.
        event_id = next((v for k, v in headers.items()
                         if k.lower() == 'x-webhook-event-id' and v), None) or str(uuid.uuid4())

        signature_header, algorithm = cls._extract_signature(headers)
        signature_valid = endpoint.verify_signature(payload, signature_header, algorithm)

        if not signature_valid:
            # Logged under a fresh id: event_id is unique, so storing an
            # unauthenticated request under the id it claims would let anyone
            # pre-empt that event and get the real delivery dropped as a
            # duplicate. The claimed id stays visible in the saved headers.
            event_id = str(uuid.uuid4())
            cls._drop_old_unverified(endpoint.id)
        elif WebhookDelivery.query.filter_by(event_id=event_id).first():
            return {'success': True, 'message': 'Duplicate delivery ignored', 'event_id': event_id}, 200

        # Anyone who knows the address can send an unsigned request, so only a
        # start of it is kept: enough to see what a misconfigured sender posts.
        stored = payload if signature_valid else payload[:UNVERIFIED_PREVIEW_BYTES]

        delivery = WebhookDelivery(
            endpoint_id=endpoint.id,
            event_id=event_id,
            payload=stored.decode('utf-8', errors='replace') if stored else None,
            signature_valid=signature_valid,
        )
        delivery.set_headers(mask_payload(headers) if signature_valid else
                             {k: v[:200] for k, v in mask_payload(headers).items()})
        db.session.add(delivery)
        db.session.commit()

        # Reject unconditionally: every endpoint has a secret, so a request with
        # a missing OR wrong signature is equally unauthenticated. The old
        # `and signature_header` clause let unsigned requests through.
        if not signature_valid:
            delivery.status = 'failed'
            delivery.error_message = 'Invalid signature' if signature_header else 'Missing signature'
            delivery.completed_at = datetime.utcnow()
            db.session.commit()
            return {'success': False, 'error': delivery.error_message, 'event_id': event_id}, 401

        try:
            payload_json = json.loads(payload.decode('utf-8', errors='replace')) if payload else {}
        except Exception:
            payload_json = {}

        if not cls._matches_filters(payload_json, endpoint.get_filter_paths()):
            delivery.status = 'filtered'
            delivery.completed_at = datetime.utcnow()
            db.session.commit()
            return {'success': True, 'message': 'Filtered', 'event_id': event_id}, 200

        if endpoint.forward_url:
            forwarded = cls._forward(endpoint, delivery, payload, headers)
            delivery.response_status = forwarded.get('status')
            delivery.response_body = forwarded.get('body', '')[:2000]
            if forwarded.get('success'):
                delivery.status = 'forwarded'
            else:
                delivery.status = 'failed'
                delivery.error_message = forwarded.get('error')
        else:
            delivery.status = 'received'

        delivery.completed_at = datetime.utcnow()
        db.session.commit()
        return {'success': True, 'event_id': event_id, 'status': delivery.status}, 200

    @classmethod
    def _drop_old_unverified(cls, endpoint_id: int) -> None:
        """Make room so unsigned requests never grow the table without end."""
        keep = (db.session.query(WebhookDelivery.id)
                .filter_by(endpoint_id=endpoint_id, signature_valid=False)
                .order_by(WebhookDelivery.id.desc())
                .limit(MAX_UNVERIFIED_DELIVERIES - 1))
        (WebhookDelivery.query
         .filter_by(endpoint_id=endpoint_id, signature_valid=False)
         .filter(WebhookDelivery.id.notin_([row.id for row in keep]))
         .delete(synchronize_session=False))

    @classmethod
    def _forward(cls, endpoint: WebhookEndpoint, delivery: WebhookDelivery,
                 payload: bytes, headers: Dict) -> Dict:
        forward_headers = {
            'Content-Type': headers.get('Content-Type', 'application/json'),
            'X-Webhook-Event-ID': delivery.event_id,
            'X-Webhook-Source': 'serverkit-gateway',
        }
        # Clamped here too: rows saved before the limit existed can hold any number.
        attempts = max(1, cls._retry_count(endpoint.retry_count))
        for attempt in range(attempts):
            try:
                resp = safe_http.post(
                    endpoint.forward_url,
                    data=payload,
                    headers=forward_headers,
                    timeout=30,
                )
                return {
                    'success': 200 <= resp.status_code < 300,
                    'status': resp.status_code,
                    'body': resp.text[:1000]
                }
            except Exception as e:
                if attempt == attempts - 1:
                    return {'success': False, 'error': str(e)}
        return {'success': False, 'error': 'Forward failed'}

    @classmethod
    def list_deliveries(cls, endpoint_id: int, limit: int = 50, status: str = None) -> List[Dict]:
        query = WebhookDelivery.query.filter_by(endpoint_id=endpoint_id)
        if status:
            query = query.filter_by(status=status)
        deliveries = query.order_by(WebhookDelivery.received_at.desc()).limit(limit).all()
        return [d.to_dict() for d in deliveries]

    @classmethod
    def get_delivery(cls, delivery_id: int) -> Optional[WebhookDelivery]:
        return WebhookDelivery.query.get(delivery_id)

    @classmethod
    def replay_delivery(cls, delivery_id: int) -> Dict:
        delivery = cls.get_delivery(delivery_id)
        if not delivery:
            raise NotFoundError('Delivery not found')
        if delivery.signature_valid is False:
            raise ValidationError('This delivery was not signed correctly, so it cannot be replayed')
        endpoint = delivery.endpoint
        if not endpoint or not endpoint.forward_url:
            raise ValidationError('Endpoint has no forward URL')
        payload = (delivery.payload or '').encode('utf-8')
        headers = delivery.get_headers()
        result = cls._forward(endpoint, delivery, payload, headers)
        delivery.response_status = result.get('status')
        delivery.response_body = result.get('body', '')[:2000]
        delivery.status = 'forwarded' if result.get('success') else 'failed'
        delivery.error_message = result.get('error')
        delivery.completed_at = datetime.utcnow()
        db.session.commit()
        return {'forwarded': result.get('success', False), 'delivery': delivery.to_dict()}
