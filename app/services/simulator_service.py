from __future__ import annotations

import asyncio
import json
import math
import random
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

from fastapi import WebSocket

from app.db import extract_typed_value, get_conn, now_ms, split_typed_value


@dataclass
class Subscription:
    cmd_id: int
    entity_type: str
    entity_id: str
    keys: Optional[Set[str]]
    scope: str = "LATEST_TELEMETRY"


class TelemetryBroker:
    """In-memory WebSocket pub/sub broker aligned with IoT WS telemetry protocol."""

    def __init__(self) -> None:
        self._connections: Dict[WebSocket, Dict[int, Subscription]] = {}
        self._lock = asyncio.Lock()

    async def register(self, ws: WebSocket) -> None:
        async with self._lock:
            self._connections[ws] = {}

    async def unregister(self, ws: WebSocket) -> None:
        async with self._lock:
            self._connections.pop(ws, None)

    async def update_subscription(self, ws: WebSocket, sub: Subscription, unsubscribe: bool = False) -> None:
        async with self._lock:
            subs = self._connections.get(ws)
            if subs is None:
                return
            if unsubscribe:
                subs.pop(sub.cmd_id, None)
            else:
                subs[sub.cmd_id] = sub

    async def publish_telemetry(self, entity_id: str, ts: int, values: Dict[str, Any]) -> None:
        async with self._lock:
            snapshot = [(ws, list(subs.values())) for ws, subs in self._connections.items()]

        dead: List[WebSocket] = []
        for ws, subs in snapshot:
            for sub in subs:
                if sub.scope != "LATEST_TELEMETRY" or sub.entity_id != entity_id:
                    continue
                matched_data: Dict[str, List[List[Any]]] = {}
                for k, v in values.items():
                    if sub.keys is None or k in sub.keys:
                        matched_data[k] = [[ts, v]]
                if not matched_data:
                    continue
                frame = {
                    "subscriptionId": sub.cmd_id,
                    "errorCode": 0,
                    "errorMsg": None,
                    "data": matched_data,
                    "latestValues": {k: ts for k in matched_data},
                }
                try:
                    await ws.send_json(frame)
                except Exception:
                    dead.append(ws)
                    break

        for ws in dead:
            await self.unregister(ws)


class EnergySimulator:
    """
    Topology-driven Multi-Customer HVAC & Power Quality Simulator:
    Dynamically reads all registered devices from `device` + `attribute_kv` across all customers
    instead of hardcoding only customer-001's device IDs.
    """

    def __init__(self, broker: TelemetryBroker, interval_sec: float = 2.0) -> None:
        self.broker = broker
        self.interval_sec = interval_sec
        self._task: Optional[asyncio.Task] = None
        self._tick_count: int = 0
        self._energy_accum_kwh: Dict[str, float] = {
            "dev-meter-001": 184230.5,
            "dev-meter-002": 268400.0,
        }
        self._voltage_sag_count: Dict[str, int] = {
            "dev-meter-001": 2,
            "dev-meter-002": 1,
        }
        self._forced_alarms: Dict[str, Optional[bool]] = {}
        self._device_running: Dict[str, bool] = {}
        self._chiller_mode: Dict[str, int] = {}
        self._chiller_setpoint: Dict[str, float] = {}
        self._running: bool = False

    def set_forced_alarm(self, entity_id: str, active: Optional[bool]) -> None:
        if active is None:
            self._forced_alarms.pop(entity_id, None)
        else:
            self._forced_alarms[entity_id] = active

    def is_device_running(self, entity_id: str) -> bool:
        return self._device_running.get(entity_id, True)

    def set_device_running(self, entity_id: str, running: bool) -> None:
        self._device_running[entity_id] = bool(running)

    def set_chiller_mode(self, entity_id: str, mode: int) -> None:
        self._chiller_mode[entity_id] = 1 if int(mode) == 1 else 0
        self._chiller_setpoint[entity_id] = 45.0 if self._chiller_mode[entity_id] == 1 else 7.0

    def set_chiller_setpoint(self, entity_id: str, setpoint_c: float) -> None:
        mode = self._chiller_mode.get(entity_id, 0)
        if mode == 0:
            self._chiller_setpoint[entity_id] = max(5.0, min(25.0, float(setpoint_c)))
        else:
            self._chiller_setpoint[entity_id] = max(15.0, min(55.0, float(setpoint_c)))

    def create_tb_alarm(
        self,
        originator_id: str,
        originator_type: str,
        alarm_type: str,
        severity: str,
        details: Dict[str, Any],
        customer_id: Optional[str] = None,
    ) -> str:
        ts = now_ms()
        alarm_id = f"alarm-{uuid.uuid4().hex[:10]}"
        with get_conn() as conn:
            if customer_id is None:
                d_row = conn.execute("SELECT customer_id FROM device WHERE id = ?", (originator_id,)).fetchone()
                customer_id = d_row["customer_id"] if d_row else "customer-001"
            existing = conn.execute(
                """
                SELECT id FROM alarm
                WHERE originator_id = ? AND type = ? AND status IN ('ACTIVE_UNACK', 'ACTIVE_ACK')
                LIMIT 1
                """,
                (originator_id, alarm_type),
            ).fetchone()
            if existing:
                conn.execute("UPDATE alarm SET end_ts = ?, details = ? WHERE id = ?", (ts, json.dumps(details, ensure_ascii=False), existing["id"]))
                return existing["id"]
            conn.execute(
                """
                INSERT INTO alarm (id, tenant_id, customer_id, originator_id, originator_type, type, severity, status, start_ts, end_ts, ack_ts, clear_ts, details)
                VALUES (?, 'tenant-001', ?, ?, ?, ?, ?, 'ACTIVE_UNACK', ?, ?, 0, 0, ?)
                """,
                (alarm_id, customer_id, originator_id, originator_type, alarm_type, severity, ts, ts, json.dumps(details, ensure_ascii=False)),
            )
        return alarm_id

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._running = True
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def _sim_chiller(
        self,
        entity_id: str,
        rated_cool_kw: float,
        load_factor: float,
    ) -> Dict[str, Any]:
        running = self.is_device_running(entity_id)
        mode = self._chiller_mode.get(entity_id, 0)
        sp = self._chiller_setpoint.get(entity_id, 7.0 if mode == 0 else 45.0)
        forced_alarm = self._forced_alarms.get(entity_id, False)
        rated_cool_power = rated_cool_kw / 3.25
        rated_heat_kw = rated_cool_kw * 1.03
        rated_heat_power = rated_heat_kw / 3.45

        if not running:
            return {
                "running": False,
                "unit_status": 0,
                "system_mode": mode,
                "system_fault": 2 if forced_alarm else 0,
                "cooling_load_kw": 0.0,
                "heating_load_kw": 0.0,
                "system_power_kw": 0.0,
                "power_kw": 0.0,
                "cop": 0.0,
                "inlet_water_temp_c": 16.2 if mode == 0 else 28.5,
                "outlet_water_temp_c": 16.0 if mode == 0 else 28.0,
                "chilled_supply_temp_c": 16.0,
                "chilled_return_temp_c": 16.2,
                "hot_supply_temp_c": 28.0,
                "cool_setpoint_c": sp,
                "discharge_temp_c": 32.0,
                "alarm_active": bool(forced_alarm),
                "alarm_code": "SW754" if forced_alarm else "NONE",
            }

        lf = max(0.35, min(0.98, load_factor + random.uniform(-0.04, 0.04)))
        if mode == 0:
            cool_kw = round(rated_cool_kw * lf, 1)
            heat_kw = 0.0
            pwr_kw = round(rated_cool_power * (0.18 + 0.82 * lf) + random.uniform(-0.8, 0.8), 2)
            cop = round(cool_kw / max(1.0, pwr_kw), 2)
            out_t = round(sp + random.uniform(-0.25, 0.30), 2)
            in_t = round(out_t + 3.2 + 2.1 * lf, 2)
            dis_t = round(68.0 + 18.0 * lf + (26.0 if forced_alarm else 0.0), 1)
        else:
            cool_kw = 0.0
            heat_kw = round(rated_heat_kw * lf, 1)
            pwr_kw = round(rated_heat_power * (0.20 + 0.80 * lf) + random.uniform(-0.8, 0.8), 2)
            cop = round(heat_kw / max(1.0, pwr_kw), 2)
            out_t = round(sp + random.uniform(-0.4, 0.4), 2)
            in_t = round(out_t - 3.5 - 1.8 * lf, 2)
            dis_t = round(72.0 + 18.0 * lf + (24.0 if forced_alarm else 0.0), 1)

        alarm_active = bool(forced_alarm) or dis_t > 96.0
        alarm_code = "RT823" if dis_t > 96.0 else ("SW754" if forced_alarm else "NONE")
        return {
            "running": True,
            "unit_status": 8 if alarm_active else 1,
            "system_mode": mode,
            "system_fault": 2 if alarm_active else 0,
            "cooling_load_kw": cool_kw,
            "heating_load_kw": heat_kw,
            "system_power_kw": pwr_kw,
            "power_kw": pwr_kw,
            "cop": cop,
            "inlet_water_temp_c": in_t,
            "outlet_water_temp_c": out_t,
            "chilled_supply_temp_c": out_t if mode == 0 else 15.5,
            "chilled_return_temp_c": in_t if mode == 0 else 15.8,
            "hot_supply_temp_c": out_t if mode == 1 else 28.0,
            "cool_setpoint_c": sp,
            "discharge_temp_c": dis_t,
            "alarm_active": alarm_active,
            "alarm_code": alarm_code,
        }

    async def step_once(self) -> Dict[str, Dict[str, Any]]:
        self._tick_count += 1
        ts = now_ms()
        wave = 0.72 + 0.14 * math.sin(self._tick_count * 0.12)

        with get_conn() as conn:
            dev_rows = conn.execute("SELECT id, customer_id, name, type FROM device ORDER BY id ASC").fetchall()
            attr_rows = conn.execute(
                "SELECT entity_id, attribute_key, str_v, long_v, dbl_v, bool_v, json_v FROM attribute_kv WHERE entity_type = 'DEVICE'"
            ).fetchall()

        dev_attrs: Dict[str, Dict[str, Any]] = {}
        for ar in attr_rows:
            dev_attrs.setdefault(ar["entity_id"], {})[ar["attribute_key"]] = extract_typed_value(ar)

        batch: Dict[str, Dict[str, Any]] = {}
        customer_hvac_aux_power: Dict[str, float] = {}

        # Pass 1: Simulate all non-meter devices per customer dynamically
        for idx, d in enumerate(dev_rows):
            did = d["id"]
            cid = d["customer_id"] or "default"
            dtype = d["type"]
            if dtype == "HVAC_HEAT_PUMP":
                rated_kw = float(dev_attrs.get(did, {}).get("rated_cooling_kw") or (300.0 if idx % 2 == 0 else 150.0))
                ch_data = self._sim_chiller(did, rated_kw, wave * (0.94 - (idx % 3) * 0.05))
                batch[did] = ch_data
                customer_hvac_aux_power[cid] = customer_hvac_aux_power.get(cid, 0.0) + ch_data["system_power_kw"]
                if ch_data["alarm_active"]:
                    self.create_tb_alarm(
                        did, "DEVICE", ch_data["alarm_code"], "CRITICAL",
                        {"message": f"{d['name']} 触发 {ch_data['alarm_code']} 故障（排气温度 {ch_data['discharge_temp_c']}℃）", "code": ch_data["alarm_code"]},
                        customer_id=d["customer_id"],
                    )
            elif dtype == "HVAC_PUMP":
                run = self.is_device_running(did)
                pwr = round(19.5 + random.uniform(-0.8, 0.8), 1) if run else 0.0
                batch[did] = {
                    "running": run,
                    "pv_power_kw": pwr,
                    "inverter_temp_c": round((40.5 if run else 27.0) + random.uniform(-0.5, 0.5), 1),
                    "alarm_active": bool(self._forced_alarms.get(did, False)),
                }
                customer_hvac_aux_power[cid] = customer_hvac_aux_power.get(cid, 0.0) + pwr
            elif dtype == "HVAC_FAN":
                run = self.is_device_running(did)
                pwr = round(12.4 + random.uniform(-0.6, 0.6), 1) if run else 0.0
                batch[did] = {
                    "running": run,
                    "ess_soc_pct": round(80.0 + random.uniform(-2.0, 2.0), 1) if run else 0.0,
                    "ess_power_kw": pwr,
                    "alarm_active": bool(self._forced_alarms.get(did, False)),
                }
                customer_hvac_aux_power[cid] = customer_hvac_aux_power.get(cid, 0.0) + pwr
            elif dtype == "ENV_SENSOR":
                batch[did] = {
                    "irradiance_wm2": round(680.0 + 90.0 * math.sin(self._tick_count * 0.06), 1),
                    "ambient_temp_c": round(25.2 + 1.4 * math.sin(self._tick_count * 0.05), 1),
                }

        # Pass 2: Simulate all main power quality meters dynamically summing each customer's real equipment load
        for idx, d in enumerate(dev_rows):
            if d["type"] not in ("POWER_QUALITY_ANALYZER", "SMART_METER"):
                continue
            did = d["id"]
            cid = d["customer_id"] or "default"
            meter_running = self.is_device_running(did)
            equip_kw = customer_hvac_aux_power.get(cid, 120.0)
            base_building_kw = (240.0 if cid == "customer-001" else 330.0) + 32.0 * math.sin(self._tick_count * 0.08 + idx) + random.uniform(-5.0, 5.0)
            total_active_kw = round((base_building_kw + equip_kw) if meter_running else 0.0, 2)
            pf = round(max(0.92, min(0.99, 0.964 + random.uniform(-0.01, 0.01))), 3) if meter_running else 0.0
            apparent_kva = round(total_active_kw / max(0.1, pf), 2) if meter_running else 0.0
            reactive_kvar = round(math.sqrt(max(0.0, apparent_kva * apparent_kva - total_active_kw * total_active_kw)), 2)

            freq = round(50.00 + random.uniform(-0.02, 0.02), 2)
            ua = round(220.4 + random.uniform(-1.3, 1.3), 1)
            ub = round(219.8 + random.uniform(-1.3, 1.3), 1)
            uc = round(221.0 + random.uniform(-1.3, 1.3), 1)

            forced_pq = self._forced_alarms.get(did, False)
            v_unbal = round(2.45 + random.uniform(0.0, 0.25) if forced_pq else 0.78 + random.uniform(-0.2, 0.28), 2)
            i_unbal = round(3.2 + random.uniform(-0.5, 0.6), 2)
            thdu = round(2.2 + random.uniform(-0.25, 0.35) + (3.2 if forced_pq else 0.0), 2)
            thdi = round(6.5 + random.uniform(-0.7, 0.8), 2)
            avg_curr = round((total_active_kw * 1000.0) / (3.0 * 220.0 * max(0.8, pf)), 1) if meter_running else 0.0

            prev_kwh = self._energy_accum_kwh.get(did, 150000.0)
            next_kwh = round(prev_kwh + (total_active_kw * self.interval_sec / 3600.0), 2)
            self._energy_accum_kwh[did] = next_kwh
            pq_alarm = bool(forced_pq) or v_unbal > 2.0 or thdu > 5.0

            if v_unbal > 2.0:
                self.create_tb_alarm(
                    did, "DEVICE", "PQ_UNBALANCE_HIGH", "MAJOR",
                    {"message": f"{d['name']} 监测到三相电压不平衡度 {v_unbal}% 超过 2.0% 保护限值", "value": v_unbal, "limit": 2.0},
                    customer_id=d["customer_id"],
                )

            batch[did] = {
                "running": meter_running,
                "active_power_kw": total_active_kw,
                "load_power_kw": total_active_kw,
                "reactive_power_kvar": reactive_kvar,
                "apparent_power_kva": apparent_kva,
                "power_factor": pf,
                "frequency_hz": freq,
                "ua_v": ua,
                "ub_v": ub,
                "uc_v": uc,
                "ia_a": round(avg_curr * 1.01, 1),
                "ib_a": round(avg_curr * 0.99, 1),
                "ic_a": round(avg_curr * 1.00, 1),
                "voltage_unbalance_pct": v_unbal,
                "current_unbalance_pct": i_unbal,
                "voltage_thd_pct": thdu,
                "current_thd_pct": thdi,
                "realtime_demand_kw": round(total_active_kw * 0.98, 1),
                "active_energy_kwh": next_kwh,
                "total_energy_kwh": next_kwh,
                "voltage_sag_count": self._voltage_sag_count.get(did, 0),
                "alarm_active": pq_alarm,
            }

        write_history = (self._tick_count % 5 == 0)
        with get_conn() as conn:
            for eid, kv in batch.items():
                for k, v in kv.items():
                    typed = split_typed_value(v)
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO ts_kv_latest (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (eid, k, ts, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
                    )
                    if write_history:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO ts_kv (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (eid, k, ts, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
                        )

        for eid, kv in batch.items():
            await self.broker.publish_telemetry(eid, ts, kv)

        return batch

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self.step_once()
            except Exception:
                pass
            await asyncio.sleep(self.interval_sec)


telemetry_broker = TelemetryBroker()
energy_simulator = EnergySimulator(telemetry_broker, interval_sec=2.0)
