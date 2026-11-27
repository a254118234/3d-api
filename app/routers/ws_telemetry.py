from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.db import extract_typed_value, get_conn
from app.services.simulator_service import Subscription, telemetry_broker

router = APIRouter(tags=["ThingsBoard WebSocket v1 & v2"])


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


def _fetch_initial_telemetry_v1(entity_id: str, keys: Optional[Set[str]]) -> Dict[str, List[List[Any]]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM ts_kv_latest WHERE entity_id = ?", (entity_id,)).fetchall()
    data: Dict[str, List[List[Any]]] = {}
    for r in rows:
        if keys is not None and r["key"] not in keys:
            continue
        data[r["key"]] = [[r["ts"], extract_typed_value(r)]]
    return data


def _fetch_initial_telemetry_v2(entity_id: str, keys: Set[str]) -> Dict[str, Dict[str, Any]]:
    """
    ThingsBoard v2 `ENTITY_DATA` initial snapshot:
    Note per `ws-telemetry.ts` empirical spec: `latestValues: []` returns empty (`{}`).
    """
    if not keys:
        return {}
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM ts_kv_latest WHERE entity_id = ?", (entity_id,)).fetchall()
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        if r["key"] not in keys:
            continue
        val = extract_typed_value(r)
        out[r["key"]] = {
            "ts": r["ts"],
            "value": val,
        }
    return out


def _fetch_initial_attributes(entity_type: str, entity_id: str, scope: str, keys: Optional[Set[str]]) -> Dict[str, List[List[Any]]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM attribute_kv WHERE entity_type = ? AND entity_id = ? AND attribute_type = ?",
            (entity_type, entity_id, scope),
        ).fetchall()
    data: Dict[str, List[List[Any]]] = {}
    for r in rows:
        if keys is not None and r["attribute_key"] not in keys:
            continue
        data[r["attribute_key"]] = [[r["last_update_ts"], extract_typed_value(r)]]
    return data


async def _handle_tb_ws_session(websocket: WebSocket) -> None:
    await websocket.accept()
    await telemetry_broker.register(websocket)
    try:
        while True:
            payload = await websocket.receive_json()
            if not isinstance(payload, dict):
                continue

            # 1. ThingsBoard v2 `ENTITY_DATA` protocol (`packages/data-adapter/src/ws-telemetry.ts`)
            for cmd in payload.get("cmds", []) or []:
                if not isinstance(cmd, dict):
                    continue
                cmd_type = str(cmd.get("type") or "").upper()
                cmd_id = int(cmd.get("cmdId", 0))
                if cmd_type == "ENTITY_DATA_UNSUBSCRIBE":
                    await telemetry_broker.update_subscription(
                        websocket,
                        Subscription(cmd_id=cmd_id, entity_type="DEVICE", entity_id="", keys=set(), protocol="v2"),
                        unsubscribe=True,
                    )
                    continue
                if cmd_type != "ENTITY_DATA":
                    continue

                query = cmd.get("query") or {}
                ef = query.get("entityFilter") or {}
                entity_type = str(ef.get("entityType") or "DEVICE").upper()
                entity_list: List[str] = []
                if ef.get("type") == "singleEntity" and isinstance(ef.get("singleEntity"), dict):
                    sid = ef["singleEntity"].get("id")
                    if sid:
                        entity_list.append(str(sid))
                elif isinstance(ef.get("entityList"), list):
                    entity_list = [str(x) for x in ef["entityList"] if x]

                ts_keys: Set[str] = set()
                for lv in query.get("latestValues") or []:
                    if isinstance(lv, dict) and str(lv.get("type", "TIME_SERIES")).upper() == "TIME_SERIES" and lv.get("key"):
                        ts_keys.add(str(lv["key"]))

                data_entities: List[Dict[str, Any]] = []
                for idx, eid in enumerate(entity_list):
                    # Register subscription for incremental pushes
                    sub = Subscription(
                        cmd_id=cmd_id if idx == 0 else (cmd_id * 1000 + idx),
                        entity_type=entity_type,
                        entity_id=eid,
                        keys=ts_keys,
                        scope="LATEST_TELEMETRY",
                        protocol="v2",
                    )
                    await telemetry_broker.update_subscription(websocket, sub, unsubscribe=False)
                    latest_map = _fetch_initial_telemetry_v2(eid, ts_keys)
                    data_entities.append(
                        {
                            "entityId": {"entityType": entity_type, "id": eid},
                            "latest": {"TIME_SERIES": latest_map},
                        }
                    )

                await websocket.send_json(
                    {
                        "cmdId": cmd_id,
                        "data": {
                            "data": data_entities,
                            "totalPages": 1 if data_entities else 0,
                            "totalElements": len(data_entities),
                            "hasNext": False,
                        },
                        "update": None,
                        "errorCode": 0,
                        "errorMsg": None,
                    }
                )

            # 2. ThingsBoard v1 `tsSubCmds` & `attrSubCmds` protocol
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
                    protocol="v1",
                )
                await telemetry_broker.update_subscription(websocket, sub, unsubscribe=unsubscribe)

                if not unsubscribe and entity_id:
                    initial_data = _fetch_initial_telemetry_v1(entity_id, keys)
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
                    protocol="v1",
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


@router.websocket("/api/ws")
async def ws_tb_v2_endpoint(websocket: WebSocket) -> None:
    """ThingsBoard v2 WebSocket endpoint (`/api/ws?token=...`)."""
    await _handle_tb_ws_session(websocket)


@router.websocket("/api/ws/plugins/telemetry")
async def ws_telemetry_endpoint(websocket: WebSocket) -> None:
    """ThingsBoard v1/v2 Telemetry WebSocket endpoint (`/api/ws/plugins/telemetry`)."""
    await _handle_tb_ws_session(websocket)
