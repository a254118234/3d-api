from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.db import extract_typed_value, get_conn
from app.services.simulator_service import Subscription, telemetry_broker

router = APIRouter(tags=["WebSocket Telemetry"])


def _parse_keys(raw_keys: Any) -> Optional[Set[str]]:
    if raw_keys is None:
        return None
    if isinstance(raw_keys, str):
        items = {k.strip() for k in raw_keys.split(",") if k.strip()}
        return items or None
    if isinstance(raw_keys, list):
        items = {str(k).strip() for k in raw_keys if str(k).strip()}
        return items or None
    return None


def _fetch_initial_telemetry(entity_id: str, keys: Optional[Set[str]]) -> Dict[str, List[List[Any]]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM ts_kv_latest WHERE entity_id = ?", (entity_id,)).fetchall()
    data: Dict[str, List[List[Any]]] = {}
    for r in rows:
        if keys is not None and r["key"] not in keys:
            continue
        data[r["key"]] = [[r["ts"], extract_typed_value(r)]]
    return data


def _fetch_initial_attributes(entity_type: str, entity_id: str, scope: str, keys: Optional[Set[str]]) -> Dict[str, List[List[Any]]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM attribute_kv
            WHERE entity_type = ? AND entity_id = ? AND attribute_type = ?
            """,
            (entity_type, entity_id, scope),
        ).fetchall()
    data: Dict[str, List[List[Any]]] = {}
    for r in rows:
        if keys is not None and r["attribute_key"] not in keys:
            continue
        data[r["attribute_key"]] = [[r["last_update_ts"], extract_typed_value(r)]]
    return data


@router.websocket("/api/ws/plugins/telemetry")
async def ws_telemetry_endpoint(websocket: WebSocket) -> None:
    """
    ThingsBoard-native WebSocket Telemetry endpoint (/api/ws/plugins/telemetry).
    Supports tsSubCmds and attrSubCmds subscriptions with initial snapshot push + live updates.
    """
    await websocket.accept()
    await telemetry_broker.register(websocket)
    try:
        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict):
                continue

            for cmd in payload.get("tsSubCmds", []) or []:
                cmd_id = int(cmd.get("cmdId", 0))
                entity_type = str(cmd.get("entityType", "DEVICE")).upper()
                entity_id = str(cmd.get("entityId", ""))
                keys = _parse_keys(cmd.get("keys"))
                unsubscribe = bool(cmd.get("unsubscribe", False))

                sub = Subscription(
                    cmd_id=cmd_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    keys=keys,
                    scope="LATEST_TELEMETRY",
                )
                await telemetry_broker.update_subscription(websocket, sub, unsubscribe=unsubscribe)

                if not unsubscribe and entity_id:
                    initial_data = _fetch_initial_telemetry(entity_id, keys)
                    await websocket.send_json(
                        {
                            "subscriptionId": cmd_id,
                            "errorCode": 0,
                            "errorMsg": None,
                            "data": initial_data,
                            "latestValues": {k: v[0][0] for k, v in initial_data.items() if v},
                        }
                    )

            for cmd in payload.get("attrSubCmds", []) or []:
                cmd_id = int(cmd.get("cmdId", 0))
                entity_type = str(cmd.get("entityType", "ASSET")).upper()
                entity_id = str(cmd.get("entityId", ""))
                scope = str(cmd.get("scope", "SERVER_SCOPE")).upper()
                keys = _parse_keys(cmd.get("keys"))
                unsubscribe = bool(cmd.get("unsubscribe", False))

                sub = Subscription(
                    cmd_id=cmd_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    keys=keys,
                    scope=scope,
                )
                await telemetry_broker.update_subscription(websocket, sub, unsubscribe=unsubscribe)

                if not unsubscribe and entity_id:
                    initial_attrs = _fetch_initial_attributes(entity_type, entity_id, scope, keys)
                    await websocket.send_json(
                        {
                            "subscriptionId": cmd_id,
                            "errorCode": 0,
                            "errorMsg": None,
                            "data": initial_attrs,
                            "latestValues": {k: v[0][0] for k, v in initial_attrs.items() if v},
                        }
                    )
    except WebSocketDisconnect:
        await telemetry_broker.unregister(websocket)
    except Exception:
        await telemetry_broker.unregister(websocket)
