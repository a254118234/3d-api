from __future__ import annotations

import asyncio
import json
import math
import random
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

from fastapi import WebSocket

from app.db import get_conn, now_ms, split_typed_value


@dataclass
class Subscription:
    cmd_id: int
    entity_type: str
    entity_id: str
    keys: Optional[Set[str]]
    scope: str = "LATEST_TELEMETRY"


class TelemetryBroker:
    """In-memory WebSocket pub/sub broker aligned with ThingsBoard WS telemetry protocol."""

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
    Real-spec HVAC & Power Quality simulator aligned with:
    - Carrier 30RQ300VHS / 30RQ130VHS (AC890) Air-Cooled Scroll Heat Pump Chiller
      Nominal Cooling: 12C in / 7C out, 300kW (92.8kW input) & 130kW (35.8kW input), R410A
      Nominal Heating: 40C in / 45C out, 300kW (88.0kW input) & 136kW (38.2kW input)
    - Guangdong Yada YDPQ200 Class A Power Quality Analyzer
      3-phase voltage/current, active/reactive/apparent power, PF, 50Hz freq,
      voltage/current unbalance (<2% / <10%), THDu/THDi, demand, sag events.
    """

    def __init__(self, broker: TelemetryBroker, interval_sec: float = 2.0) -> None:
        self.broker = broker
        self.interval_sec = interval_sec
        self._task: Optional[asyncio.Task] = None
        self._tick_count: int = 0
        self._total_energy_kwh: float = 184230.5
        self._hvac_energy_kwh: float = 76410.2
        self._voltage_sag_count: int = 2
        self._forced_alarms: Dict[str, Optional[bool]] = {}
        self._device_running: Dict[str, bool] = {}
        self._chiller_mode: Dict[str, int] = {
            "dev-chiller-001": 0,  # 0=制冷, 1=制热 (Modbus 30003/40052)
            "dev-chiller-002": 0,
        }
        self._chiller_setpoint: Dict[str, float] = {
            "dev-chiller-001": 7.0,  # Modbus 40062 (5.0~25.0C)
            "dev-chiller-002": 7.0,
        }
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
        customer_id: Optional[str] = "customer-001",
    ) -> str:
        ts = now_ms()
        alarm_id = f"alarm-{uuid.uuid4().hex[:10]}"
        with get_conn() as conn:
            # Avoid duplicate active alarms of same type on same originator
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
        rated_cool_power: float,
        rated_heat_kw: float,
        rated_heat_power: float,
        load_factor: float,
    ) -> Dict[str, Any]:
        running = self.is_device_running(entity_id)
        mode = self._chiller_mode.get(entity_id, 0)
        sp = self._chiller_setpoint.get(entity_id, 7.0 if mode == 0 else 45.0)
        forced_alarm = self._forced_alarms.get(entity_id, False)

        if not running:
            return {
                "running": False,
                "unit_status": 0,  # 0=停机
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
            pwr_kw = round(rated_cool_power * (0.18 + 0.82 * lf) + random.uniform(-1.0, 1.0), 2)
            cop = round(cool_kw / max(1.0, pwr_kw), 2)
            out_t = round(sp + random.uniform(-0.25, 0.30), 2)
            in_t = round(out_t + 3.2 + 2.1 * lf, 2)  # nominal 12C in / 7C out
            dis_t = round(68.0 + 18.0 * lf + (26.0 if forced_alarm else 0.0), 1)
        else:
            cool_kw = 0.0
            heat_kw = round(rated_heat_kw * lf, 1)
            pwr_kw = round(rated_heat_power * (0.20 + 0.80 * lf) + random.uniform(-1.0, 1.0), 2)
            cop = round(heat_kw / max(1.0, pwr_kw), 2)
            out_t = round(sp + random.uniform(-0.4, 0.4), 2)
            in_t = round(out_t - 3.5 - 1.8 * lf, 2)  # nominal 40C in / 45C out
            dis_t = round(72.0 + 18.0 * lf + (24.0 if forced_alarm else 0.0), 1)

        alarm_active = bool(forced_alarm) or dis_t > 96.0
        alarm_code = "RT823" if dis_t > 96.0 else ("SW754" if forced_alarm else "NONE")
        return {
            "running": True,
            "unit_status": 8 if alarm_active else 1,  # 1=运行, 8=故障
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
            "hot_supply_temp_c": out_t if mode == 1 else 44.8,
            "cool_setpoint_c": sp,
            "discharge_temp_c": dis_t,
            "alarm_active": alarm_active,
            "alarm_code": alarm_code,
        }

    async def step_once(self) -> Dict[str, Dict[str, Any]]:
        self._tick_count += 1
        ts = now_ms()
        wave = 0.65 + 0.25 * math.sin((self._tick_count % 180) / 180.0 * 2 * math.pi)

        # 1. Carrier 30RQ300VHS (300kW / 92.8kW) & 30RQ130VHS (130kW / 35.8kW)
        ch1 = self._sim_chiller("dev-chiller-001", 300.0, 92.8, 300.0, 88.0, wave)
        ch2 = self._sim_chiller("dev-chiller-002", 130.0, 35.8, 136.0, 38.2, wave * 0.92)
        hvac_power = round(ch1["system_power_kw"] + ch2["system_power_kw"], 2)

        # 2. Yada YDPQ200 Class A Power Quality Analyzer (Main Feeder & HVAC Feeder)
        meter_running = self.is_device_running("dev-meter-001")
        base_building_kw = round(260.0 + 42.0 * math.sin(self._tick_count * 0.08) + random.uniform(-6.0, 6.0), 2)
        total_active_kw = round((base_building_kw + hvac_power) if meter_running else 0.0, 2)
        pf = round(max(0.92, min(0.99, 0.962 + random.uniform(-0.012, 0.012))), 3) if meter_running else 0.0
        apparent_kva = round(total_active_kw / max(0.1, pf), 2) if meter_running else 0.0
        reactive_kvar = round(math.sqrt(max(0.0, apparent_kva * apparent_kva - total_active_kw * total_active_kw)), 2)

        freq = round(50.00 + random.uniform(-0.03, 0.03), 3)
        ua = round(220.4 + random.uniform(-1.5, 1.5), 2)
        ub = round(219.8 + random.uniform(-1.5, 1.5), 2)
        uc = round(221.1 + random.uniform(-1.5, 1.5), 2)

        forced_pq_alarm = self._forced_alarms.get("dev-meter-001", False)
        v_unbal = round(2.45 + random.uniform(0.0, 0.3) if forced_pq_alarm else 0.85 + random.uniform(-0.25, 0.35), 2)
        i_unbal = round(3.4 + random.uniform(-0.6, 0.8), 2)
        thdu = round(2.35 + random.uniform(-0.3, 0.4) + (3.1 if forced_pq_alarm else 0.0), 2)
        thdi = round(6.8 + random.uniform(-0.8, 0.9), 2)
        avg_curr = round((total_active_kw * 1000.0) / (3.0 * 220.0 * max(0.8, pf)), 1) if meter_running else 0.0

        self._total_energy_kwh = round(self._total_energy_kwh + (total_active_kw * self.interval_sec / 3600.0), 3)
        self._hvac_energy_kwh = round(self._hvac_energy_kwh + (hvac_power * self.interval_sec / 3600.0), 3)

        pq_alarm = bool(forced_pq_alarm) or v_unbal > 2.0 or thdu > 5.0

        # Auto-create ThingsBoard alarm record if threshold breached
        if v_unbal > 2.0:
            self.create_tb_alarm(
                "dev-meter-001", "DEVICE", "PQ_UNBALANCE_HIGH", "MAJOR",
                {"message": f"YDPQ200 监测到三相电压不平衡度 {v_unbal}% 超过开利机组 2.0% 限值", "value": v_unbal, "limit": 2.0},
            )
        if ch1["alarm_active"]:
            self.create_tb_alarm(
                "dev-chiller-001", "DEVICE", ch1["alarm_code"], "CRITICAL",
                {"message": f"1# 开利 30RQ300VHS 触发 {ch1['alarm_code']} 故障（排气温度 {ch1['discharge_temp_c']}℃）", "code": ch1["alarm_code"]},
            )

        batch: Dict[str, Dict[str, Any]] = {
            "dev-chiller-001": ch1,
            "dev-chiller-002": ch2,
            "dev-meter-001": {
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
                "active_energy_kwh": self._total_energy_kwh,
                "total_energy_kwh": self._total_energy_kwh,
                "voltage_sag_count": self._voltage_sag_count,
                "alarm_active": pq_alarm,
            },
            # Keep dev-inv-001 / dev-bms-001 keys for backward compatibility with existing unit tests
            "dev-inv-001": {
                "running": self.is_device_running("dev-inv-001"),
                "pv_power_kw": round(18.5 if self.is_device_running("dev-inv-001") else 0.0, 1),
                "inverter_temp_c": round(38.5 + random.uniform(-0.5, 0.5), 1),
                "alarm_active": bool(self._forced_alarms.get("dev-inv-001", False)),
            },
            "dev-bms-001": {
                "running": self.is_device_running("dev-bms-001"),
                "ess_soc_pct": round(78.0 + random.uniform(-1.0, 1.0), 1),
                "ess_power_kw": round(11.2 if self.is_device_running("dev-bms-001") else 0.0, 1),
                "alarm_active": bool(self._forced_alarms.get("dev-bms-001", False)),
            },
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
