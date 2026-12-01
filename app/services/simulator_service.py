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
    protocol: str = "v1"  # "v1" (tsSubCmds) or "v2" (ThingsBoard ENTITY_DATA)


class TelemetryBroker:
    """
    In-memory WebSocket pub/sub broker aligned with BOTH:
    1. ThingsBoard v2 `/api/ws` `ENTITY_DATA` (`{cmdId, update: [{entityId, latest, timeseries}]}`)
    2. ThingsBoard v1 `/api/ws/plugins/telemetry` `tsSubCmds` (`{subscriptionId, data, latestValues}`)
    """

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

    async def publish_telemetry(self, entity_id: str, ts: int, values: Dict[str, Any], entity_type: str = "DEVICE") -> None:
        async with self._lock:
            snapshot = [(ws, list(subs.values())) for ws, subs in self._connections.items()]

        dead: List[WebSocket] = []
        for ws, subs in snapshot:
            for sub in subs:
                if sub.scope != "LATEST_TELEMETRY" or sub.entity_id != entity_id:
                    continue
                matched_keys_vals: Dict[str, Any] = {}
                for k, v in values.items():
                    if sub.keys is None or k in sub.keys:
                        matched_keys_vals[k] = v
                if not matched_keys_vals:
                    continue

                if sub.protocol == "v2":
                    # ThingsBoard v2 ENTITY_DATA incremental update frame
                    frame = {
                        "cmdId": sub.cmd_id,
                        "data": None,
                        "update": [
                            {
                                "entityId": {"entityType": entity_type, "id": entity_id},
                                "latest": {
                                    "TIME_SERIES": {
                                        k: {"ts": ts, "value": str(v) if not isinstance(v, (int, float, bool)) else v}
                                        for k, v in matched_keys_vals.items()
                                    }
                                },
                                "timeseries": {
                                    k: [{"ts": ts, "value": v}] for k, v in matched_keys_vals.items()
                                },
                            }
                        ],
                        "errorCode": 0,
                        "errorMsg": None,
                    }
                else:
                    frame = {
                        "subscriptionId": sub.cmd_id,
                        "errorCode": 0,
                        "errorMsg": None,
                        "data": {k: [[ts, v]] for k, v in matched_keys_vals.items()},
                        "latestValues": {k: ts for k in matched_keys_vals},
                    }
                try:
                    await ws.send_json(frame)
                except Exception:
                    dead.append(ws)
                    break

        for ws in dead:
            await self.unregister(ws)


def _glycol_freezing_point_c(glycol_pct: float) -> float:
    """Manual §8.6 Glycol Freezing Curve: 0%->0°C, 10%->-4°C, 20%->-9°C, 30%->-15°C, 40%->-23°C."""
    if glycol_pct >= 40:
        return -23.0
    if glycol_pct >= 30:
        return -15.0
    if glycol_pct >= 20:
        return -9.0
    if glycol_pct >= 10:
        return -4.0
    return 0.0


class EnergySimulator:
    """
    Topology-driven Multi-Customer Air-Cooled Heat Pump & Hydronic Plant Simulator:
    Synthesizes physically coherent heat pump telemetry aligned with ThingsBoard (`guard-energy`)
    `standardKeys` (Modbus 30001~30011 + module refrigerant/hydronic/VFD registers) and basic plant energy.
    """

    def __init__(self, broker: TelemetryBroker, interval_sec: float = 2.0) -> None:
        self.broker = broker
        self.interval_sec = interval_sec
        self._task: Optional[asyncio.Task] = None
        self._tick_count: int = 0
        self._energy_accum_kwh: Dict[str, float] = {}
        self._forced_alarms: Dict[str, Optional[bool]] = {}
        self._forced_alarm_codes: Dict[str, str] = {}
        self._device_running: Dict[str, bool] = {}
        self._runtime_status: Dict[str, str] = {}
        self._chiller_mode: Dict[str, int] = {}
        self._chiller_setpoint: Dict[str, float] = {}
        self._hydrated_entities: set[str] = set()
        self._running: bool = False

    def _hydrate_device_defaults(self, entity_id: str, attrs: Optional[Dict[str, Any]] = None) -> None:
        if entity_id in self._hydrated_entities:
            return
        if attrs is None:
            try:
                with get_conn() as conn:
                    rows = conn.execute(
                        """
                        SELECT attribute_key, str_v, long_v, dbl_v, bool_v, json_v
                        FROM attribute_kv
                        WHERE entity_type = 'DEVICE' AND entity_id = ?
                          AND attribute_key IN ('initial_status', 'initial_mode', 'initial_setpoint_c', 'initial_energy_kwh')
                        """,
                        (entity_id,),
                    ).fetchall()
                attrs = {r["attribute_key"]: extract_typed_value(r) for r in rows}
            except Exception:
                attrs = {}
        self._hydrated_entities.add(entity_id)
        init_st = str(attrs.get("initial_status") or "").strip().lower()
        if init_st in ("idle", "running", "fault", "alarm", "maint", "standby"):
            if entity_id not in self._runtime_status:
                self._runtime_status[entity_id] = init_st
            if entity_id not in self._device_running:
                self._device_running[entity_id] = init_st in ("running", "alarm")
        if attrs.get("initial_mode") is not None and entity_id not in self._chiller_mode:
            self._chiller_mode[entity_id] = 1 if int(attrs["initial_mode"]) == 1 else 0
        if attrs.get("initial_setpoint_c") is not None and entity_id not in self._chiller_setpoint:
            self._chiller_setpoint[entity_id] = float(attrs["initial_setpoint_c"])
        if attrs.get("initial_energy_kwh") is not None and entity_id not in self._energy_accum_kwh:
            self._energy_accum_kwh[entity_id] = float(attrs["initial_energy_kwh"])

    def set_forced_alarm(self, entity_id: str, active: Optional[bool], code: Optional[str] = None) -> None:
        if active is None:
            self._forced_alarms.pop(entity_id, None)
            self._forced_alarm_codes.pop(entity_id, None)
            if self._runtime_status.get(entity_id) in ("fault", "alarm"):
                self._runtime_status[entity_id] = "running" if self.is_device_running(entity_id) else "idle"
        else:
            self._forced_alarms[entity_id] = active
            if not active:
                self._forced_alarm_codes.pop(entity_id, None)
                if self._runtime_status.get(entity_id) in ("fault", "alarm"):
                    self._runtime_status[entity_id] = "running" if self.is_device_running(entity_id) else "idle"
            else:
                if code:
                    self._forced_alarm_codes[entity_id] = code
                if (code or "SW754") != "WP804":
                    self._device_running[entity_id] = False
                    self._runtime_status[entity_id] = "fault"
                else:
                    self._runtime_status[entity_id] = "alarm"

    def set_runtime_status(self, entity_id: str, status: str) -> None:
        """Set 6-state runtime status: idle | running | fault | alarm | maint | standby."""
        norm = str(status or "running").strip().lower()
        alias = {
            "stop": "idle",
            "stopped": "idle",
            "off": "idle",
            "on": "running",
            "normal": "running",
            "error": "fault",
            "warn": "alarm",
            "warning": "alarm",
            "maintenance": "maint",
            "ready": "standby",
        }
        st = alias.get(norm, norm)
        if st not in ("idle", "running", "fault", "alarm", "maint", "standby"):
            st = "running"
        self._runtime_status[entity_id] = st
        if st == "running":
            self._device_running[entity_id] = True
            self._forced_alarms[entity_id] = False
            self._forced_alarm_codes.pop(entity_id, None)
        elif st == "alarm":
            self._device_running[entity_id] = True
            self._forced_alarms[entity_id] = True
            self._forced_alarm_codes[entity_id] = "WP804"
        elif st == "fault":
            self._device_running[entity_id] = False
            self._forced_alarms[entity_id] = True
            self._forced_alarm_codes[entity_id] = "SW754"
        else:
            # idle | standby | maint
            self._device_running[entity_id] = False
            self._forced_alarms[entity_id] = False
            self._forced_alarm_codes.pop(entity_id, None)

    def get_runtime_status(self, entity_id: str) -> str:
        self._hydrate_device_defaults(entity_id)
        forced_alarm = self._forced_alarms.get(entity_id, False)
        forced_code = self._forced_alarm_codes.get(entity_id, "")
        if forced_alarm:
            return "alarm" if forced_code in ("WP804", "WT787") else "fault"
        explicit = self._runtime_status.get(entity_id)
        if explicit in ("idle", "running", "fault", "alarm", "maint", "standby"):
            return explicit
        return "running" if self.is_device_running(entity_id) else "idle"

    def is_device_running(self, entity_id: str) -> bool:
        self._hydrate_device_defaults(entity_id)
        return self._device_running.get(entity_id, True)

    def get_unit_run_state(self, entity_id: str) -> int:
        """Modbus 30001: 1=停机(idle), 4=备用(standby), 5=运行(running), 6=检修(maint), 7=报警/防冻(alarm), 8=故障(fault)."""
        st = self.get_runtime_status(entity_id)
        if st == "fault":
            return 8
        if st == "alarm":
            return 7
        if st == "maint":
            return 6
        if st == "standby":
            return 4
        if st == "running":
            return 5
        return 1

    def set_device_running(self, entity_id: str, running: bool) -> None:
        flag = bool(running)
        self._device_running[entity_id] = flag
        if flag:
            self._forced_alarms[entity_id] = False
            self._forced_alarm_codes.pop(entity_id, None)
            self._runtime_status[entity_id] = "running"
        else:
            if self._runtime_status.get(entity_id) not in ("standby", "maint", "fault"):
                self._runtime_status[entity_id] = "idle"

    def get_chiller_mode(self, entity_id: str) -> int:
        self._hydrate_device_defaults(entity_id)
        return self._chiller_mode.get(entity_id, 0)

    def set_chiller_mode(self, entity_id: str, mode: int) -> None:
        self._hydrated_entities.add(entity_id)
        self._chiller_mode[entity_id] = 1 if int(mode) == 1 else 0
        self._chiller_setpoint[entity_id] = 45.0 if self._chiller_mode[entity_id] == 1 else 7.0

    def set_chiller_setpoint(self, entity_id: str, setpoint_c: float) -> None:
        self._hydrate_device_defaults(entity_id)
        mode = self._chiller_mode.get(entity_id, 0)
        if mode == 0:
            # Manual §17 40062: 50~250 -> 5.0~25.0°C
            self._chiller_setpoint[entity_id] = max(5.0, min(25.0, float(setpoint_c)))
        else:
            # Manual §17 40063: 150~550 -> 15.0~55.0°C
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
                customer_id = d_row["customer_id"] if d_row else None
            existing = conn.execute(
                """
                SELECT id FROM alarm
                WHERE originator_id = ? AND type = ? AND status IN ('ACTIVE_UNACK', 'ACTIVE_ACK')
                LIMIT 1
                """,
                (originator_id, alarm_type),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE alarm SET end_ts = ?, details = ? WHERE id = ?",
                    (ts, json.dumps(details, ensure_ascii=False), existing["id"]),
                )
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
        ambient_c: float = 25.0,
        glycol_pct: float = 0.0,
    ) -> Dict[str, Any]:
        running = self.is_device_running(entity_id)
        mode = self._chiller_mode.get(entity_id, 0)
        sp = self._chiller_setpoint.get(entity_id, 7.0 if mode == 0 else 45.0)
        forced_alarm = self._forced_alarms.get(entity_id, False)
        forced_code = self._forced_alarm_codes.get(entity_id, "SW754" if forced_alarm else "NONE")
        freeze_pt = _glycol_freezing_point_c(glycol_pct)
        rated_cool_power = rated_cool_kw / 3.25
        rated_heat_kw = rated_cool_kw * 1.03
        rated_heat_power = rated_heat_kw / 3.45

        r_status = self.get_runtime_status(entity_id)
        if not running:
            idle_out = 16.0 if mode == 0 else 28.0
            idle_in = 16.2 if mode == 0 else 28.3
            run_state = self.get_unit_run_state(entity_id)
            fault_lvl = 2 if r_status == "fault" else (1 if r_status == "alarm" else 0)
            return {
                # ThingsBoard standardKeys (Modbus 30001~30011)
                "runtime_status": r_status,
                "sys_run_state": run_state,
                "sys_switch": 0,
                "sys_mode": mode,
                "sys_fault_level": fault_lvl,
                "power_total": 0.0,
                "sys_setpoint": sp,
                "water_in_temp": idle_in,
                "water_out_temp": idle_out,
                "ambient_temp": ambient_c,
                "load_rate": 0.0,
                "pump_freq": 0.0,
                "compressor_state": 2 if r_status == "fault" else 0,
                # Extended hydronic / refrigerant / VFD & backward-compatible aliases
                "running": False,
                "valve_open": False,
                "temperature": idle_out,
                "unit_status": run_state,
                "system_mode": mode,
                "system_fault": fault_lvl,
                "cooling_load_kw": 0.0,
                "heating_load_kw": 0.0,
                "load_capacity_pct": 0.0,
                "system_power_kw": 0.0,
                "power_kw": 0.0,
                "cop": 0.0,
                "inlet_water_temp_c": idle_in,
                "outlet_water_temp_c": idle_out,
                "water_delta_t_c": round(abs(idle_in - idle_out), 2),
                "water_pressure_drop_kpa": 0.0,
                "chilled_supply_temp_c": 16.0,
                "chilled_return_temp_c": 16.2,
                "hot_supply_temp_c": 28.0,
                "cool_setpoint_c": sp,
                "discharge_temp_c": 32.0,
                "suction_pressure_kpa": 1450.0,
                "discharge_pressure_kpa": 1480.0,
                "ipm_temp_c": 31.5,
                "dc_bus_voltage_v": 538.0,
                "voltage_unbalance_pct": 0.65,
                "glycol_pct": glycol_pct,
                "antifreeze_margin_c": round(idle_out - freeze_pt, 1),
                "alarm_active": r_status in ("fault", "alarm") or bool(forced_alarm),
                "alarm_code": forced_code if (forced_alarm or r_status in ("fault", "alarm")) else "NONE",
            }

        lf = max(0.35, min(0.98, load_factor + random.uniform(-0.04, 0.04)))
        low_flow_fault = forced_alarm and forced_code in ("SW753", "WT781", "WT785", "WT787", "RT831")
        strainer_fault = forced_alarm and forced_code == "WP804"
        hp_fault = forced_alarm and forced_code in ("SW754", "RP856")
        ipm_fault = forced_alarm and forced_code == "VF115"
        bus_under_fault = forced_alarm and forced_code == "VF101"
        bus_over_fault = forced_alarm and forced_code == "VF102"

        if mode == 0:
            cool_kw = round(rated_cool_kw * lf, 1)
            heat_kw = 0.0
            pwr_kw = round(rated_cool_power * (0.18 + 0.82 * lf) + random.uniform(-0.8, 0.8), 2)
            cop = round(cool_kw / max(1.0, pwr_kw), 2)
            out_t = round((3.8 if forced_code in ("WT781", "WT787", "RT831") else sp) + random.uniform(-0.20, 0.25), 2)
            delta_t = (8.6 + random.uniform(0.1, 0.5)) if low_flow_fault else (3.6 + 1.8 * lf + random.uniform(-0.15, 0.15))
            in_t = round(out_t + delta_t, 2)
            suction_kpa = round((610.0 if low_flow_fault else 910.0) + random.uniform(-18.0, 18.0), 0)
            discharge_kpa = round((4245.0 if hp_fault else 2850.0 + 420.0 * lf) + random.uniform(-25.0, 25.0), 0)
            dis_t = round(68.0 + 18.0 * lf + (29.0 if (forced_alarm and forced_code == "RT823") else 0.0), 1)
        else:
            cool_kw = 0.0
            heat_kw = round(rated_heat_kw * lf, 1)
            pwr_kw = round(rated_heat_power * (0.20 + 0.80 * lf) + random.uniform(-0.8, 0.8), 2)
            cop = round(heat_kw / max(1.0, pwr_kw), 2)
            out_t = round(sp + random.uniform(-0.35, 0.35), 2)
            delta_t = (8.4 + random.uniform(0.1, 0.4)) if low_flow_fault else (3.8 + 1.6 * lf + random.uniform(-0.15, 0.15))
            in_t = round(out_t - delta_t, 2)
            suction_kpa = round(660.0 + random.uniform(-20.0, 20.0), 0)
            discharge_kpa = round((4230.0 if hp_fault else 3020.0 + 380.0 * lf) + random.uniform(-25.0, 25.0), 0)
            dis_t = round(72.0 + 18.0 * lf + (26.0 if (forced_alarm and forced_code == "RT823") else 0.0), 1)

        water_dp_kpa = round(
            (94.5 if strainer_fault else (24.0 if low_flow_fault else 46.0 + 26.0 * lf)) + random.uniform(-1.8, 1.8),
            1,
        )
        ipm_temp = round((101.4 if ipm_fault else 54.0 + 22.0 * lf) + random.uniform(-0.8, 0.8), 1)
        dc_bus_v = round(
            (354.0 if bus_under_fault else (812.0 if bus_over_fault else 538.0 + random.uniform(-4.0, 4.0))),
            0,
        )
        pump_hz = round(34.0 + 15.0 * lf + random.uniform(-0.4, 0.4), 1)
        load_pct = round(lf * 100.0, 1)
        antifreeze_margin = round(min(in_t, out_t) - freeze_pt, 1)

        alarm_active = bool(forced_alarm) or dis_t > 96.0 or ipm_temp > 98.0 or discharge_kpa >= 4200.0
        if forced_alarm:
            alarm_code = forced_code
        elif dis_t > 96.0:
            alarm_code = "RT823"
        elif ipm_temp > 98.0:
            alarm_code = "VF115"
        elif discharge_kpa >= 4200.0:
            alarm_code = "SW754"
        else:
            alarm_code = "NONE"

        eff_status = "alarm" if alarm_code in ("WP804", "WT787") else ("fault" if alarm_active else "running")
        run_state = 7 if eff_status == "alarm" else (8 if eff_status == "fault" else 5)
        fault_lvl = 1 if eff_status == "alarm" else (2 if eff_status == "fault" else 0)

        return {
            # ThingsBoard standardKeys (Modbus 30001~30011)
            "runtime_status": eff_status,
            "sys_run_state": run_state,
            "sys_switch": 1,
            "sys_mode": mode,
            "sys_fault_level": fault_lvl,
            "power_total": pwr_kw,
            "sys_setpoint": sp,
            "water_in_temp": in_t,
            "water_out_temp": out_t,
            "ambient_temp": ambient_c,
            "load_rate": load_pct,
            "pump_freq": pump_hz,
            "compressor_state": 2 if alarm_active else 1,
            # Extended hydronic / refrigerant / VFD & backward-compatible aliases
            "running": True,
            "valve_open": True,
            "temperature": out_t,
            "unit_status": run_state,
            "system_mode": mode,
            "system_fault": fault_lvl,
            "cooling_load_kw": cool_kw,
            "heating_load_kw": heat_kw,
            "load_capacity_pct": load_pct,
            "system_power_kw": pwr_kw,
            "power_kw": pwr_kw,
            "cop": cop,
            "inlet_water_temp_c": in_t,
            "outlet_water_temp_c": out_t,
            "water_delta_t_c": round(abs(in_t - out_t), 2),
            "water_pressure_drop_kpa": water_dp_kpa,
            "chilled_supply_temp_c": out_t if mode == 0 else 15.5,
            "chilled_return_temp_c": in_t if mode == 0 else 15.8,
            "hot_supply_temp_c": out_t if mode == 1 else 28.0,
            "cool_setpoint_c": sp,
            "discharge_temp_c": dis_t,
            "suction_pressure_kpa": suction_kpa,
            "discharge_pressure_kpa": discharge_kpa,
            "ipm_temp_c": ipm_temp,
            "dc_bus_voltage_v": dc_bus_v,
            "voltage_unbalance_pct": round(0.72 + random.uniform(-0.12, 0.16), 2),
            "glycol_pct": glycol_pct,
            "antifreeze_margin_c": antifreeze_margin,
            "alarm_active": alarm_active,
            "alarm_code": alarm_code,
        }

    async def step_once(self) -> Dict[str, Dict[str, Any]]:
        self._tick_count += 1
        ts = now_ms()
        wave = 0.72 + 0.14 * math.sin(self._tick_count * 0.12)
        ambient_now = round(25.2 + 1.4 * math.sin(self._tick_count * 0.05), 1)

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

        # Pass 1: Simulate all Heat Pumps, Circulation Pumps, Terminal Fans, Water/Header Auxiliaries & Weather Stations
        for idx, d in enumerate(dev_rows):
            did = d["id"]
            cid = d["customer_id"] or "default"
            dtype = d["type"]
            d_attr = dev_attrs.get(did, {})
            self._hydrate_device_defaults(did, d_attr)
            if dtype == "HVAC_HEAT_PUMP":
                rated_kw = float(d_attr.get("rated_cooling_kw") or (300.0 if idx % 2 == 0 else 150.0))
                glycol_pct = float(d_attr.get("glycol_pct") or 20.0)
                ch_data = self._sim_chiller(did, rated_kw, wave * (0.94 - (idx % 3) * 0.05), ambient_c=ambient_now, glycol_pct=glycol_pct)
                batch[did] = ch_data
                customer_hvac_aux_power[cid] = customer_hvac_aux_power.get(cid, 0.0) + ch_data["system_power_kw"]
                if ch_data["alarm_active"] and not self._forced_alarms.get(did):
                    self.create_tb_alarm(
                        did,
                        "DEVICE",
                        ch_data["alarm_code"],
                        "CRITICAL",
                        {
                            "message": f"{d['name']} 触发 {ch_data['alarm_code']} 保护（排气 {ch_data['discharge_temp_c']}°C / IPM {ch_data['ipm_temp_c']}°C）",
                            "code": ch_data["alarm_code"],
                            "modbusResetReg": "40057",
                        },
                        customer_id=d["customer_id"],
                    )
            elif dtype == "HVAC_PUMP":
                run = self.is_device_running(did)
                r_st = self.get_runtime_status(did)
                rated_p = float(dev_attrs.get(did, {}).get("rated_input_power_kw") or 22.0)
                rated_f = float(dev_attrs.get(did, {}).get("rated_flow_m3h") or 200.0)
                pwr = round(rated_p * (0.76 + random.uniform(-0.04, 0.04)), 1) if run else 0.0
                hz = round(46.5 + random.uniform(-0.6, 0.6), 1) if run else 0.0
                batch[did] = {
                    "running": run,
                    "runtime_status": r_st,
                    "sys_run_state": self.get_unit_run_state(did),
                    "valve_open": run,
                    "pv_power_kw": pwr,
                    "power_total": pwr,
                    "pump_freq": hz,
                    "flow_m3h": round(rated_f * (hz / 50.0), 1) if run else 0.0,
                    "pressure_mpa": round(0.32 + random.uniform(-0.015, 0.015), 2) if run else 0.08,
                    "inverter_temp_c": round((40.5 if run else 27.0) + random.uniform(-0.5, 0.5), 1),
                    "alarm_active": r_st in ("fault", "alarm") or bool(self._forced_alarms.get(did, False)),
                }
                customer_hvac_aux_power[cid] = customer_hvac_aux_power.get(cid, 0.0) + pwr
            elif dtype == "HVAC_FAN":
                run = self.is_device_running(did)
                r_st = self.get_runtime_status(did)
                pwr = round(10.6 + random.uniform(-0.5, 0.5), 1) if run else 0.0
                batch[did] = {
                    "running": run,
                    "runtime_status": r_st,
                    "sys_run_state": self.get_unit_run_state(did),
                    "ess_soc_pct": round(82.0 + random.uniform(-2.0, 2.0), 1) if run else 0.0,
                    "ess_power_kw": pwr,
                    "power_total": pwr,
                    "water_in_temp": round(36.2 + random.uniform(-0.3, 0.3), 1) if run else 26.5,
                    "water_out_temp": round(31.6 + random.uniform(-0.3, 0.3), 1) if run else 26.3,
                    "fan_freq_hz": round(47.5 + random.uniform(-0.6, 0.6), 1) if run else 0.0,
                    "alarm_active": r_st in ("fault", "alarm") or bool(self._forced_alarms.get(did, False)),
                }
                customer_hvac_aux_power[cid] = customer_hvac_aux_power.get(cid, 0.0) + pwr
            elif dtype == "PLC_CONTROLLER":
                run = self.is_device_running(did)
                r_st = self.get_runtime_status(did)
                batch[did] = {
                    "running": run,
                    "runtime_status": r_st,
                    "sys_run_state": self.get_unit_run_state(did),
                    "cabinet_door_open": False,
                    "modbus_comm_ok": run,
                    "online_slaves": 9 if run else 0,
                    "vessel_pressure_mpa": round(0.35 + random.uniform(-0.01, 0.01), 2) if run else 0.12,
                    "tank_level_pct": round(78.5 + random.uniform(-1.2, 1.2), 1),
                    "water_hardness_mmol": round(0.018 + random.uniform(-0.003, 0.003), 3),
                    "dosing_rate_lh": round(4.2 + random.uniform(-0.3, 0.3), 1) if run else 0.0,
                    "header_pressure_mpa": round(0.46 + random.uniform(-0.015, 0.015), 2) if run else 0.15,
                    "header_temp_c": round(7.1 + random.uniform(-0.15, 0.15), 1) if "distributor" in did else round(11.9 + random.uniform(-0.15, 0.15), 1),
                    "alarm_active": r_st in ("fault", "alarm") or bool(self._forced_alarms.get(did, False)),
                }
            elif dtype == "ENV_SENSOR":
                batch[did] = {
                    "irradiance_wm2": round(680.0 + 90.0 * math.sin(self._tick_count * 0.06), 1),
                    "ambient_temp_c": ambient_now,
                    "ambient_temp": ambient_now,
                }

        # Pass 2: Simulate basic plant electricity meters (summing real HVAC load, zero PQ harmonic/flicker bloat)
        for idx, d in enumerate(dev_rows):
            if d["type"] not in ("POWER_QUALITY_ANALYZER", "SMART_METER"):
                continue
            did = d["id"]
            cid = d["customer_id"] or "default"
            m_attr = dev_attrs.get(did, {})
            self._hydrate_device_defaults(did, m_attr)
            meter_running = self.is_device_running(did)
            equip_kw = customer_hvac_aux_power.get(cid, 120.0)
            nominal_bldg_kw = float(m_attr.get("base_building_kw") or 240.0)
            base_building_kw = nominal_bldg_kw + 32.0 * math.sin(self._tick_count * 0.08 + idx) + random.uniform(-5.0, 5.0)
            total_active_kw = round((base_building_kw + equip_kw) if meter_running else 0.0, 2)
            pf = round(max(0.93, min(0.99, 0.965 + random.uniform(-0.008, 0.008))), 3) if meter_running else 0.0
            apparent_kva = round(total_active_kw / max(0.1, pf), 2) if meter_running else 0.0
            reactive_kvar = round(math.sqrt(max(0.0, apparent_kva * apparent_kva - total_active_kw * total_active_kw)), 2)

            freq = round(50.00 + random.uniform(-0.02, 0.02), 2)
            ua = round(220.4 + random.uniform(-1.2, 1.2), 1)
            ub = round(219.8 + random.uniform(-1.2, 1.2), 1)
            uc = round(221.0 + random.uniform(-1.2, 1.2), 1)
            forced_meter = self._forced_alarms.get(did, False)
            v_unbal = round(2.36 + random.uniform(0.02, 0.2) if forced_meter else 0.76 + random.uniform(-0.15, 0.2), 2)
            avg_curr = round((total_active_kw * 1000.0) / (3.0 * 220.0 * max(0.8, pf)), 1) if meter_running else 0.0
            prev_kwh = self._energy_accum_kwh.get(did, float(m_attr.get("initial_energy_kwh") or 150000.0))
            next_kwh = round(prev_kwh + (total_active_kw * self.interval_sec / 3600.0), 2)
            self._energy_accum_kwh[did] = next_kwh

            batch[did] = {
                "running": meter_running,
                "active_power_kw": total_active_kw,
                "load_power_kw": total_active_kw,
                "power_total": total_active_kw,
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
                "realtime_demand_kw": round(total_active_kw * 0.98, 1),
                "active_energy_kwh": next_kwh,
                "total_energy_kwh": next_kwh,
                "alarm_active": bool(forced_meter) or v_unbal > 2.0,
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
