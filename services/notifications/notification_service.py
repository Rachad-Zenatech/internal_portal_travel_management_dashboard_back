from typing import List
import json
import asyncio
from postgresql_db.database import execute, fetch_all, fetch_one
from models.notifications.notification_model import NotificationCreate, NotificationResponse

class NotificationBroadcaster:
    def __init__(self):
        self.listeners = []

    def add_listener(self, queue: asyncio.Queue):
        self.listeners.append(queue)

    def remove_listener(self, queue: asyncio.Queue):
        if queue in self.listeners:
            self.listeners.remove(queue)

    def broadcast(self, notification: NotificationResponse):
        for queue in self.listeners:
            queue.put_nowait(notification)

broadcaster = NotificationBroadcaster()



async def create_notification(data: NotificationCreate) -> NotificationResponse:
    sql = """
        INSERT INTO notifications (user_id, type, title, message, link_url, entity_type, entity_id, sender_name, sender_avatar, attachments, is_read, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, false, now())
        RETURNING *
    """
    # System-generated: the recipient is usually another user, so insert (and RETURNING) outside the caller's RLS identity
    from services.shared.core.auth_service import current_user_id_ctx
    ctx_token = current_user_id_ctx.set(None)
    try:
        row = await execute(
            sql,
            data.user_id,
            data.type,
            data.title,
            data.message,
            data.link_url,
            data.entity_type,
            data.entity_id,
            data.sender_name,
            data.sender_avatar,
            json.dumps(data.attachments) if data.attachments is not None else None
        )
    finally:
        current_user_id_ctx.reset(ctx_token)
    if not row:
        raise Exception("Failed to create notification")

    res = _to_response(row)
    _publish_notification(res)
    return res


async def create_notifications_for_users(data: NotificationCreate, user_ids: List[str]) -> List[NotificationResponse]:
    """Inserts the same notification for many recipients in one statement; data.user_id is ignored."""
    if not user_ids:
        return []
    sql = """
        INSERT INTO notifications (user_id, type, title, message, link_url, entity_type, entity_id, sender_name, sender_avatar, attachments, is_read, created_at)
        SELECT unnest($1::text[]), $2, $3, $4, $5, $6, $7, $8, $9, $10, false, now()
        RETURNING *
    """
    from services.shared.core.auth_service import current_user_id_ctx
    ctx_token = current_user_id_ctx.set(None)
    try:
        rows = await fetch_all(
            sql,
            list(user_ids),
            data.type,
            data.title,
            data.message,
            data.link_url,
            data.entity_type,
            data.entity_id,
            data.sender_name,
            data.sender_avatar,
            json.dumps(data.attachments) if data.attachments is not None else None
        )
    finally:
        current_user_id_ctx.reset(ctx_token)

    results = [_to_response(r) for r in rows]
    for res in results:
        _publish_notification(res)
    return results


def _to_response(row) -> NotificationResponse:
    # row from asyncpg Record, decode json for attachments
    row_dict = dict(row)
    if row_dict.get("attachments") and isinstance(row_dict["attachments"], str):
        row_dict["attachments"] = json.loads(row_dict["attachments"])
    return NotificationResponse(**row_dict)


def _publish_notification(res: NotificationResponse) -> None:
    broadcaster.broadcast(res)

    # Publish notification event to MQTT bus for ecosystem integration
    try:
        from services.notifications.mqtt_presence import publish_travel_event
        publish_travel_event(
            f"travel/notifications/{res.user_id}",
            {
                "eventType": "travel.notification-created",
                "notificationId": res.id,
                "userId": str(res.user_id),
                "type": res.type,
                "title": res.title,
                "message": res.message,
                "linkUrl": res.link_url,
                "entityType": res.entity_type,
                "entityId": res.entity_id,
                "createdAt": res.created_at.isoformat() if hasattr(res.created_at, "isoformat") else str(res.created_at),
            },
        )
    except Exception:
        pass

    # Publish persistent notification event to RabbitMQ events exchange
    try:
        from services.notifications.rabbitmq_service import rabbitmq_manager
        asyncio.create_task(
            rabbitmq_manager.publish_travel_event(
                "notification.created",
                {
                    "eventType": "travel.notification-created",
                    "notificationId": res.id,
                    "userId": str(res.user_id),
                    "type": res.type,
                    "title": res.title,
                    "message": res.message,
                    "linkUrl": res.link_url,
                    "entityType": res.entity_type,
                    "entityId": res.entity_id,
                    "createdAt": res.created_at.isoformat() if hasattr(res.created_at, "isoformat") else str(res.created_at),
                },
            )
        )
    except Exception:
        pass

    # Publish cross-application event to CEO Dashboard (mirroring Admin)
    try:
        from services.notifications.ceo_event_publisher import publish_ceo_event
        publish_ceo_event(
            event_type="travel.notification.created",
            source="travel",
            entity_id=str(res.id),
            data={
                "userId": str(res.user_id),
                "type": res.type,
                "title": res.title,
                "message": res.message,
            },
        )
    except Exception:
        pass


def broadcast_workflow_sync(entity_type: str = "PurchaseRequest", entity_id: str = ""):
    """Broadcast an instant workflow update to all active SSE client streams and MQTT."""
    from datetime import datetime
    sync_event = NotificationResponse(
        id=0,
        user_id="*",
        type="WORKFLOW_SYNC",
        title="Workflow Update",
        message="A request workflow status has changed.",
        link_url=f"/purchasing/requests/{entity_id}" if entity_id else "/purchasing/requests",
        entity_type=entity_type,
        entity_id=str(entity_id),
        sender_name="System",
        sender_avatar=None,
        attachments=None,
        is_read=True,
        read_at=None,
        created_at=datetime.utcnow()
    )
    broadcaster.broadcast(sync_event)

    try:
        from services.notifications.mqtt_presence import publish_travel_event
        publish_travel_event(
            "travel/workflow-sync",
            {
                "eventType": "travel.workflow-sync",
                "entityType": entity_type,
                "entityId": str(entity_id),
            },
        )
    except Exception:
        pass

    try:
        from services.notifications.rabbitmq_service import rabbitmq_manager
        asyncio.create_task(
            rabbitmq_manager.publish_travel_event(
                "workflow.sync",
                {
                    "eventType": "travel.workflow-sync",
                    "entityType": entity_type,
                    "entityId": str(entity_id),
                },
            )
        )
    except Exception:
        pass

    try:
        from services.notifications.ceo_event_publisher import publish_ceo_event
        publish_ceo_event(
            event_type="travel.workflow.sync",
            source="travel",
            entity_id=str(entity_id),
            data={
                "entityType": entity_type,
                "entityId": str(entity_id),
            },
        )
    except Exception:
        pass


async def get_recent_notifications(user_id: str, limit: int = 20) -> List[NotificationResponse]:
    sql = """
        SELECT * FROM notifications
        WHERE user_id = $1
        ORDER BY created_at DESC
        LIMIT $2
    """
    rows = await fetch_all(sql, user_id, limit)
    res = []
    for r in rows:
        d = dict(r)
        if d.get("attachments") and isinstance(d["attachments"], str):
            d["attachments"] = json.loads(d["attachments"])
        res.append(NotificationResponse(**d))
    return res


async def get_unread_count(user_id: str) -> int:
    sql = "SELECT COUNT(*) as count FROM notifications WHERE user_id = $1 AND is_read = false"
    row = await fetch_one(sql, user_id)
    return row["count"] if row else 0


async def mark_notification_as_read(notification_id: int, user_id: str) -> bool:
    sql = """
        UPDATE notifications
        SET is_read = true, read_at = now()
        WHERE id = $1 AND user_id = $2 AND is_read = false
        RETURNING id
    """
    row = await execute(sql, notification_id, user_id)
    return bool(row)


async def mark_all_notifications_as_read(user_id: str) -> bool:
    sql = """
        UPDATE notifications
        SET is_read = true, read_at = now()
        WHERE user_id = $1 AND is_read = false
        RETURNING id
    """
    rows = await fetch_all(sql, user_id)
    return len(rows) > 0


async def clear_read_notifications(user_id: str) -> bool:
    sql = "DELETE FROM notifications WHERE user_id = $1 AND is_read = true RETURNING id"
    rows = await fetch_all(sql, user_id)
    return len(rows) > 0




async def clear_all_notifications(user_id: str) -> bool:
    sql = "DELETE FROM notifications WHERE user_id = $1 RETURNING id"
    rows = await fetch_all(sql, user_id)
    return len(rows) > 0

