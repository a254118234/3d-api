from __future__ import annotations

from typing import Any, Dict, List

# =============================================================================
# 1. ThingsBoard (`guard-energy`) Standard Telemetry Keys & Mode-Aware Diagnosis
#    Strictly aligned with `packages/data-adapter/src/metric-diagnosis.ts`
#    and Air-Cooled Scroll Heat Pump Technical Manual (§4, §6, §7, §8, §9, §11, §17, §18).
#    Zero vendor/model strings, zero Power Quality harmonic/flicker bloat.
# =============================================================================

STANDARD_KEYS: List[Dict[str, Any]] = [
    {
        "code": "sys_run_state",
        "aliasKeys": ["unit_status"],
        "name": "系统运行状态",
        "unit": "",
        "precision": 0,
        "dataType": "INTEGER",
        "category": "hvac_state",
        "modbusReg": "30001",
        "enumMap": {
            "0": "初始化",
            "1": "停机",
            "2": "启动中",
            "3": "关机中",
            "4": "待机",
            "5": "运行",
            "6": "水系统循环",
            "7": "防冻运行",
            "8": "故障停机",
            "9": "手动测试",
        },
        "diagnosis": {
            "normalRange": [{"min": 0, "max": 6, "unit": ""}],
            "faultMeaning": "状态值=7 表示进入冬季板换强制防冻保护；状态值=8 表示触发保护锁死停机",
            "actions": [
                "检查控制器当前报警代码（30044~30063）定位具体回路故障",
                "确认冬季停机期间严禁切断机组主电源与循环水泵联动电源",
            ],
            "faultCodes": ["WT787", "SW754", "RT823", "VF115"],
            "docRef": "风冷热泵运行维护手册 §17 协议表 30001 / §7.7",
        },
    },
    {
        "code": "sys_switch",
        "aliasKeys": ["running"],
        "name": "系统启停命令状态",
        "unit": "",
        "precision": 0,
        "dataType": "INTEGER",
        "category": "hvac_state",
        "modbusReg": "30002 / 40051",
        "diagnosis": None,
    },
    {
        "code": "sys_mode",
        "aliasKeys": ["system_mode"],
        "name": "制冷/制热运行模式",
        "unit": "",
        "precision": 0,
        "dataType": "INTEGER",
        "category": "hvac_state",
        "modbusReg": "30003 / 40052",
        "enumMap": {"0": "制冷", "1": "制热"},
        "diagnosis": None,
    },
    {
        "code": "sys_fault_level",
        "aliasKeys": ["system_fault"],
        "name": "系统故障等级",
        "unit": "",
        "precision": 0,
        "dataType": "INTEGER",
        "category": "alarm",
        "modbusReg": "30004",
        "enumMap": {"0": "无故障", "1": "轻微警告", "2": "停机报警"},
        "diagnosis": {
            "normalRange": [{"min": 0, "max": 0, "unit": ""}],
            "faultMeaning": "等级=1 为降频或维护预警，等级=2 为安全保护动作停机",
            "actions": ["通过 /api/energy/fault-codes 查询对应报警码根因后执行 Modbus 40057/40054 复位"],
            "faultCodes": ["SW753", "SW754", "WT787", "RT823", "VF115"],
            "docRef": "风冷热泵运行维护手册 §17 30004 / §18",
        },
    },
    {
        "code": "water_out_temp",
        "aliasKeys": ["outlet_water_temp_c"],
        "name": "板换出水温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hydronic",
        "modbusReg": "30008 / 30021+100a",
        "diagnosis": {
            "normalRange": [
                {"min": 5.0, "max": 20.0, "unit": "°C", "when": "制冷工况运行中"},
                {"min": 30.0, "max": 60.0, "unit": "°C", "when": "制热工况运行中"},
            ],
            "faultMeaning": "制冷出水 < 5.0°C 存在板换结冰胀裂风险；制热出水超上限易触发高压保护",
            "actions": [
                "制冷出水过低时调大支路平衡阀提升水流量（保证 ≥ 0.09 L/(s·kW)）并核查乙二醇浓度",
                "检查出水温度传感器盲管导热硅脂与接线阻值是否漂移",
            ],
            "faultCodes": ["WT781", "WT782", "WT787", "TH702"],
            "docRef": "风冷热泵运行维护手册 §6.1~§6.2 运行范围表 / §18 WT781",
        },
    },
    {
        "code": "outlet_water_temp_c",
        "aliasKeys": ["water_out_temp"],
        "name": "换热器出水温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hydronic",
        "modbusReg": "30008",
        "diagnosis": {
            "normalRange": [
                {"min": 5.0, "max": 20.0, "unit": "°C", "when": "制冷工况运行中"},
                {"min": 30.0, "max": 60.0, "unit": "°C", "when": "制热工况运行中"},
            ],
            "faultMeaning": "出水温度越出当前制冷/制热允许工作包络线",
            "actions": ["核查冷热模式设定温度（40062/40063）与一次泵循环水流量"],
            "faultCodes": ["WT781", "WT782", "TH702"],
            "docRef": "风冷热泵运行维护手册 §6.1~§6.2",
        },
    },
    {
        "code": "water_in_temp",
        "aliasKeys": ["inlet_water_temp_c"],
        "name": "系统回水(进水)温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hydronic",
        "modbusReg": "30007 / 30020+100a",
        "diagnosis": {
            "normalRange": [
                {"min": 8.0, "max": 30.0, "unit": "°C", "when": "制冷工况运行中"},
                {"min": 15.0, "max": 52.0, "unit": "°C", "when": "制热工况运行中"},
            ],
            "faultMeaning": "开机进水温度超出允许区间或进出水温度探头反接（WT784）",
            "actions": [
                "检查系统水容量是否满足 ≥ 3.5 L/kW（工艺冷却 ≥ 6.5 L/kW）以抑制水温骤变",
                "核对进出水感温包安装位置与回水旁通阀开度",
            ],
            "faultCodes": ["TH701", "WT784"],
            "docRef": "风冷热泵运行维护手册 §6.1~§6.2 / §8.3 水容量要求",
        },
    },
    {
        "code": "inlet_water_temp_c",
        "aliasKeys": ["water_in_temp"],
        "name": "换热器进水温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hydronic",
        "modbusReg": "30007",
        "diagnosis": {
            "normalRange": [
                {"min": 8.0, "max": 30.0, "unit": "°C", "when": "制冷工况运行中"},
                {"min": 15.0, "max": 52.0, "unit": "°C", "when": "制热工况运行中"},
            ],
            "faultMeaning": "回水温度偏离设计负荷区间",
            "actions": ["核查末端盘管负荷及进出水感温包接线"],
            "faultCodes": ["TH701", "WT784"],
            "docRef": "风冷热泵运行维护手册 §6.1~§6.2",
        },
    },
    {
        "code": "water_delta_t_c",
        "aliasKeys": [],
        "name": "进出水换热温差 ΔT",
        "unit": "°C",
        "precision": 2,
        "dataType": "DOUBLE",
        "category": "hydronic",
        "modbusReg": "derived(30007,30008)",
        "diagnosis": {
            "normalRange": [
                {"min": 2.8, "max": 8.0, "unit": "°C", "when": "制冷工况运行中"},
                {"min": 2.8, "max": 8.0, "unit": "°C", "when": "制热工况运行中"},
            ],
            "faultMeaning": "ΔT > 8.0°C 表明水流量严重不足易致板换结冰；ΔT < 2.8°C 表明超流量运行存在冲刷腐蚀风险（稳态推荐 3~7°C）",
            "actions": [
                "温差过大（>8°C）：拆洗进水口 20 目（≤1.0mm）Y 型过滤器，排查气堵与一次泵扬程",
                "温差过小（<2.8°C）：关小定流量平衡阀，将最大水流量限制在 ≤ 0.09 L/(s·kW) 且板换压降 < 100 kPa",
            ],
            "faultCodes": ["WT785", "WT781", "SW753", "WP804"],
            "docRef": "风冷热泵运行维护手册 §6.3 最小/最大水流量 / 调试表 p.102",
        },
    },
    {
        "code": "water_pressure_drop_kpa",
        "aliasKeys": [],
        "name": "板换水侧进出口压降",
        "unit": "kPa",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hydronic",
        "modbusReg": "hydronic_dp",
        "diagnosis": {
            "normalRange": [{"min": 40.0, "max": 85.0, "unit": "kPa"}],
            "faultMeaning": "压降 > 85 kPa（上限 100 kPa）提示板换结垢或 Y 型过滤器堵塞；压降 < 30 kPa 提示流量不足或压差未建立",
            "actions": [
                "关闭机组进出水检修阀排空局部水路，拆洗 20 目不锈钢滤网并复测压差（bar×100=kPa）",
                "当污垢系数超出 0.018 m²·°C/kW 时安排弱酸循环化学清洗板式换热器",
            ],
            "faultCodes": ["WP804", "WP802", "SW753", "WT785"],
            "docRef": "风冷热泵运行维护手册 §4 名义工况 / §9 水侧压降曲线 / §18 WP804",
        },
    },
    {
        "code": "antifreeze_margin_c",
        "aliasKeys": [],
        "name": "板换防冻安全裕度",
        "unit": "K",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hydronic",
        "modbusReg": "derived(water_out,glycol)",
        "diagnosis": {
            "normalRange": [{"min": 5.0, "max": 60.0, "unit": "K"}],
            "faultMeaning": "当前最低水温距防冻液冰点不足 5K，低温停机或除霜工况极易诱发板换冻裂",
            "actions": [
                "按手册 §8.6 浓度表补充乙二醇（10%->-4°C，20%->-9°C，30%->-15°C，40%->-23°C），冰点须低于当地极寒环温 10K",
                "保持机组主电源与板换伴热电加热器常通电，确保水泵受机组联锁自动防冻循环",
            ],
            "faultCodes": ["WT787", "RT831", "WT781"],
            "docRef": "风冷热泵运行维护手册 §7.7 / §8.6 防冻保护表 p.67",
        },
    },
    {
        "code": "glycol_pct",
        "aliasKeys": [],
        "name": "乙二醇防冻液浓度",
        "unit": "%",
        "precision": 0,
        "dataType": "DOUBLE",
        "category": "hydronic",
        "modbusReg": "attr:glycol_pct",
        "diagnosis": {
            "normalRange": [{"min": 0.0, "max": 40.0, "unit": "%"}],
            "faultMeaning": "浓度过高会增大水泵阻力并降低换热系数；冬季低于 0°C 地区未加防冻液存在冻裂风险",
            "actions": ["入冬前使用折射仪标定水系统乙二醇体积浓度并核查水阻修正系数（1.04~1.58）"],
            "faultCodes": ["WT787"],
            "docRef": "风冷热泵运行维护手册 §8.6 乙二醇修正系数表",
        },
    },
    {
        "code": "sys_setpoint",
        "aliasKeys": ["cool_setpoint_c"],
        "name": "出水目标设定温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hvac",
        "modbusReg": "30006 / 40062(冷) / 40063(热)",
        "diagnosis": {
            "normalRange": [
                {"min": 5.0, "max": 25.0, "unit": "°C", "when": "制冷工况运行中"},
                {"min": 15.0, "max": 55.0, "unit": "°C", "when": "制热工况运行中"},
            ],
            "faultMeaning": "设定温度超出 Modbus 40062（50~250 即 5~25°C）或 40063（150~550 即 15~55°C）协议合法区间",
            "actions": ["按工艺/舒适性空调需求在协议合法范围内下发设定值（寄存器放大倍数 ×10）"],
            "faultCodes": [],
            "docRef": "风冷热泵运行维护手册 §17 保持寄存器 40062~40063",
        },
    },
    {
        "code": "power_total",
        "aliasKeys": ["system_power_kw", "power_kw"],
        "name": "机组实时输入功率",
        "unit": "kW",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hvac",
        "modbusReg": "30005",
        "diagnosis": None,
    },
    {
        "code": "system_power_kw",
        "aliasKeys": ["power_total", "power_kw"],
        "name": "主机输入电功率",
        "unit": "kW",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hvac",
        "modbusReg": "30005",
        "diagnosis": None,
    },
    {
        "code": "load_rate",
        "aliasKeys": ["load_capacity_pct"],
        "name": "机组输出负荷百分比",
        "unit": "%",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hvac",
        "modbusReg": "30010",
        "diagnosis": {
            "normalRange": [{"min": 15.0, "max": 100.0, "unit": "%"}],
            "faultMeaning": "单机长期低于 15% 极低负荷易频繁启停，建议群控减机；满载 100% 持续高温需关注排气压力",
            "actions": ["优化多模块群控加减机阈值，保持运行模块处于 45%~85% 高效负载甜区"],
            "faultCodes": ["RP856"],
            "docRef": "风冷热泵运行维护手册 §17 30010 / §11 能量调节",
        },
    },
    {
        "code": "cooling_load_kw",
        "aliasKeys": [],
        "name": "实时制冷量",
        "unit": "kW",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hvac",
        "modbusReg": "derived",
        "diagnosis": None,
    },
    {
        "code": "heating_load_kw",
        "aliasKeys": [],
        "name": "实时制热量",
        "unit": "kW",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "hvac",
        "modbusReg": "derived",
        "diagnosis": None,
    },
    {
        "code": "cop",
        "aliasKeys": [],
        "name": "实时能效比 COP",
        "unit": "",
        "precision": 2,
        "dataType": "DOUBLE",
        "category": "hvac",
        "modbusReg": "derived",
        "diagnosis": {
            "normalRange": [
                {"min": 2.8, "max": 5.8, "unit": "", "when": "制冷工况运行中"},
                {"min": 2.5, "max": 4.8, "unit": "", "when": "制热工况运行中"},
            ],
            "faultMeaning": "COP 显著低于场站基准能效通常由翅片冷凝器脏堵、板换结垢或出水设定温度偏保守导致",
            "actions": [
                "检查风侧翅片换热器积尘情况并逆气流低压水洗（扩散角 25~30°）",
                "在满足末端温湿度前提下适当上调制冷出水设定值（每提升 1°C 约节能 2.5%~3%）",
            ],
            "faultCodes": ["SW754", "RP856", "WP804"],
            "docRef": "风冷热泵运行维护手册 §4 / §13.5 换热器维护",
        },
    },
    {
        "code": "discharge_temp_c",
        "aliasKeys": [],
        "name": "涡旋压缩机排气温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "refrigerant",
        "modbusReg": "30026+100a",
        "diagnosis": {
            "normalRange": [{"min": 45.0, "max": 96.0, "unit": "°C"}],
            "faultMeaning": "排气温度 > 96°C 将触发压缩机过热保护停机；过低（排气过热度 < 5K）存在湿压缩液击风险",
            "actions": [
                "排查电子膨胀阀（EXV）步进开度是否偏小或卡滞、系统 R410A 充注量是否偏少",
                "清理风侧翅片盘管阻挡物，确认曲轴箱冷冻油油位高于视油镜 1/2 线",
            ],
            "faultCodes": ["RT823", "RT827", "AC884", "AC886"],
            "docRef": "风冷热泵运行维护手册 §11.2 / §18 RT823~RT830",
        },
    },
    {
        "code": "discharge_pressure_kpa",
        "aliasKeys": [],
        "name": "冷媒回路排气压力",
        "unit": "kPa",
        "precision": 0,
        "dataType": "DOUBLE",
        "category": "refrigerant",
        "modbusReg": "30022+100a",
        "diagnosis": {
            "normalRange": [{"min": 1600.0, "max": 4050.0, "unit": "kPa"}],
            "faultMeaning": "排气压力逼近或超过 4200 kPa 高压开关动作阈值（SW754 / RP856），压缩比过高",
            "actions": [
                "逆气流清洗风侧翅片盘管，检查轴流风机是否堵转（VF302）或处于过温降频（VW334）",
                "制热工况下核查水侧流量是否过低导致热量无法及时带走",
            ],
            "faultCodes": ["SW754", "RP856", "RP858", "VF302", "VW334"],
            "docRef": "风冷热泵运行维护手册 §11.8 高压开关 4200kPa / §18 SW754",
        },
    },
    {
        "code": "suction_pressure_kpa",
        "aliasKeys": [],
        "name": "冷媒回路吸气压力",
        "unit": "kPa",
        "precision": 0,
        "dataType": "DOUBLE",
        "category": "refrigerant",
        "modbusReg": "30024+100a",
        "diagnosis": {
            "normalRange": [
                {"min": 650.0, "max": 1350.0, "unit": "kPa", "when": "制冷工况运行中"},
                {"min": 420.0, "max": 1150.0, "unit": "kPa", "when": "制热工况运行中"},
            ],
            "faultMeaning": "吸气压力过低（波动稳态应 < 100 kPa）易触发低压保护（RP852）及制冷蒸发防冻停机（RT831）",
            "actions": [
                "制冷吸气压力过低：检查板换水流量与电子膨胀阀动作，排查干燥过滤器或冷媒慢渗漏（AC886）",
                "制热吸气压力过低：检查翅片蒸发器结霜厚度与四通换向阀除霜逻辑",
            ],
            "faultCodes": ["RP852", "RT831", "AC884", "AC886"],
            "docRef": "风冷热泵运行维护手册 §18 RP852 / 调试记录表 p.102",
        },
    },
    {
        "code": "ipm_temp_c",
        "aliasKeys": [],
        "name": "压缩机变频驱动 IPM 温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "drive",
        "modbusReg": "drive_ipm_temp",
        "diagnosis": {
            "normalRange": [{"min": 20.0, "max": 92.0, "unit": "°C"}],
            "faultMeaning": "驱动模块 IPM 温度 > 98°C（IGBT > 120°C）持续 60s 将触发 VF115 硬件过温锁死保护",
            "actions": [
                "立即清理或更换电控箱防尘散热过滤网（手册 §7.1），检查驱动散热风扇转速",
                "核查压缩机三相电流不平衡度是否 < 10%",
            ],
            "faultCodes": ["VF115", "VF104", "VF109"],
            "docRef": "风冷热泵运行维护手册 §7.1 / §18 故障表4 VF115",
        },
    },
    {
        "code": "dc_bus_voltage_v",
        "aliasKeys": [],
        "name": "变频器直流母线电压",
        "unit": "V",
        "precision": 0,
        "dataType": "DOUBLE",
        "category": "drive",
        "modbusReg": "drive_vdc",
        "diagnosis": {
            "normalRange": [{"min": 385.0, "max": 780.0, "unit": "V"}],
            "faultMeaning": "母线 < 385V 触发限频降载、< 372V(14s) 报 VF101 欠压；> 785V(2s) 报 VF102 直流过压",
            "actions": [
                "核查机组进线电源电压是否处于 342~418V（380V±10%）且进线端子压降 ≤ 5%",
                "停机 60s 待母线电容放电恢复正常区间后执行故障复位",
            ],
            "faultCodes": ["VF101", "VF102", "SW751"],
            "docRef": "风冷热泵运行维护手册 §7.2~§7.4 / §18 故障表5~6",
        },
    },
    {
        "code": "pump_freq",
        "aliasKeys": [],
        "name": "内置/联动水泵频率",
        "unit": "Hz",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "pump",
        "modbusReg": "30011",
        "diagnosis": {
            "normalRange": [{"min": 25.0, "max": 50.0, "unit": "Hz"}],
            "faultMeaning": "变频水泵运行频率低于下限无法克服管网静压建立最小流量",
            "actions": ["核查水泵变频器下限频率设定（建议 ≥ 30Hz）及水力模块报警状态（AC895/SW758）"],
            "faultCodes": ["SW758", "AC895", "WP802"],
            "docRef": "风冷热泵运行维护手册 §17 30011 / §18 AC895",
        },
    },
    {
        "code": "ambient_temp",
        "aliasKeys": ["ambient_temp_c"],
        "name": "室外环境干球温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "env",
        "modbusReg": "30009",
        "diagnosis": {
            "normalRange": [
                {"min": 5.0, "max": 48.0, "unit": "°C", "when": "制冷工况运行中"},
                {"min": -25.0, "max": 35.0, "unit": "°C", "when": "制热工况运行中"},
            ],
            "faultMeaning": "超出允许环境温度包络（RP851）；制冷环温 < 5°C 需启用低环温选件并添加防冻液",
            "actions": ["核查机组四周通风百叶是否存在热风回流短路，极端低温确认曲轴箱提前 12h 通电预热"],
            "faultCodes": ["RP851", "TH707"],
            "docRef": "风冷热泵运行维护手册 §6.1~§6.2 / §10.2 开机前预热",
        },
    },
    {
        "code": "ambient_temp_c",
        "aliasKeys": ["ambient_temp"],
        "name": "室外环境干球温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "env",
        "modbusReg": "30009",
        "diagnosis": {
            "normalRange": [
                {"min": 5.0, "max": 48.0, "unit": "°C", "when": "制冷工况运行中"},
                {"min": -25.0, "max": 35.0, "unit": "°C", "when": "制热工况运行中"},
            ],
            "faultMeaning": "室外环温逼近风冷热泵运行包络边界",
            "actions": ["核查冷凝盘管进风温度与机房百叶气流组织"],
            "faultCodes": ["RP851"],
            "docRef": "风冷热泵运行维护手册 §6.1~§6.2",
        },
    },
    {
        "code": "active_power_kw",
        "aliasKeys": ["load_power_kw"],
        "name": "冷热站总进线有功功率",
        "unit": "kW",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "power",
        "modbusReg": "meter_p_total",
        "diagnosis": None,
    },
    {
        "code": "active_energy_kwh",
        "aliasKeys": ["total_energy_kwh"],
        "name": "冷热站累计耗电量",
        "unit": "kWh",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "energy",
        "modbusReg": "meter_ep_total",
        "diagnosis": None,
    },
    {
        "code": "voltage_unbalance_pct",
        "aliasKeys": [],
        "name": "供电三相电压不平衡度",
        "unit": "%",
        "precision": 2,
        "dataType": "DOUBLE",
        "category": "power",
        "modbusReg": "meter_u_unbal",
        "diagnosis": {
            "normalRange": [{"min": 0.0, "max": 2.0, "unit": "%"}],
            "faultMeaning": "热泵手册严禁在电源电压不平衡 > 2.0% 时运行机组，否则产生剧烈负序电流烧毁电机与驱动器",
            "actions": ["核查配电柜 L1/L2/L3 三相接触器触点压降与单相负荷分配，>2.0% 时立即停机检修"],
            "faultCodes": ["SW751", "VF101"],
            "docRef": "风冷热泵运行维护手册 §7.2~§7.3 电气参数不平衡率要求",
        },
    },
    {
        "code": "pv_power_kw",
        "aliasKeys": [],
        "name": "循环水泵运行功率",
        "unit": "kW",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "pump",
        "modbusReg": "pump_kw",
        "diagnosis": None,
    },
    {
        "code": "inverter_temp_c",
        "aliasKeys": [],
        "name": "水泵电机绕组温度",
        "unit": "°C",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "pump",
        "modbusReg": "pump_temp",
        "diagnosis": {
            "normalRange": [{"min": 15.0, "max": 85.0, "unit": "°C"}],
            "faultMeaning": "水泵电机温升过高可能引发热继电器过载断开（SW758/SW759）",
            "actions": ["检查水泵轴承润滑、联轴器同轴度及电机冷却风罩"],
            "faultCodes": ["SW758"],
            "docRef": "风冷热泵运行维护手册 §18 SW758~SW759",
        },
    },
    {
        "code": "ess_soc_pct",
        "aliasKeys": [],
        "name": "末端风阀开度/风量比",
        "unit": "%",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "fan",
        "modbusReg": "ahu_damper_pct",
        "diagnosis": None,
    },
    {
        "code": "ess_power_kw",
        "aliasKeys": [],
        "name": "末端风机运行功率",
        "unit": "kW",
        "precision": 1,
        "dataType": "DOUBLE",
        "category": "fan",
        "modbusReg": "ahu_kw",
        "diagnosis": None,
    },
    {
        "code": "alarm_code",
        "aliasKeys": [],
        "name": "当前控制器报警代码",
        "unit": "",
        "precision": 0,
        "dataType": "STRING",
        "category": "alarm",
        "modbusReg": "30044~30063+100a",
        "diagnosis": None,
    },
]


# =============================================================================
# 2. Model-Level Fault Code Knowledge Base (`ASSET(type="device_model")`)
#    Aligned with ThingsBoard `guard-energy` §33 `faultCodes` attribute schema:
#    `[{codes, code, category, severity, desc, analysis, solution, docRef, modbusResetReg}]`
# =============================================================================

HEAT_PUMP_FAULT_CODES: List[Dict[str, Any]] = [
    {
        "codes": ["CM000", "CM001", "CM002"],
        "code": "CM000",
        "category": "通讯故障",
        "severity": "MAJOR",
        "desc": "主从模块或水力模块 RS485 总线通讯中断",
        "analysis": "从机与主机 A3/GND/B3 三芯屏蔽双绞线断路、星形分叉接线反射或拨码地址 S5 重复",
        "solution": "核查手拉手菊花链拓扑（总长 ≤ 600m），屏蔽层单端接控制柜 PE，确认从机地址 1~15 连续无重码",
        "docRef": "风冷热泵手册 §7.5.3 / §18 CM000",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["CM181", "CM182", "CM183", "CM184"],
        "code": "CM181",
        "category": "通讯故障",
        "severity": "MAJOR",
        "desc": "压缩机变频驱动器内部 Modbus 通讯故障",
        "analysis": "主控板连续 30s 未收到变频驱动板应答帧，或动力电缆与弱电通讯线同槽敷设受电磁干扰",
        "solution": "检查驱动板通讯接插件及供电指示灯，分离强弱电走线；恢复有效帧 60s 后自动回到待机",
        "docRef": "风冷热泵手册 §18 故障表7 CM181",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["CF021", "CF026", "CF061"],
        "code": "CF021",
        "category": "配置故障",
        "severity": "MAJOR",
        "desc": "机组机型拨码或主从机数量配置不匹配",
        "analysis": "主板拨码开关设定、系统模块总数（40003）与实际在线模块不一致",
        "solution": "断电核对主板机型配置与 Modbus 40003（模块数量 1~16）/ 40004（水泵配置 0~3）参数",
        "docRef": "风冷热泵手册 §17 40003~40004 / §18 CF021",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["TH701"],
        "code": "TH701",
        "category": "温度传感器",
        "severity": "MINOR",
        "desc": "系统总进水（回水）温度传感器故障",
        "analysis": "NTC 感温包开路/短路、端子虚接或感温盲管积水导致阻值越界",
        "solution": "使用万用表对比温度-阻值对照表，紧固 AI 端子或更换同规格进水温度传感器",
        "docRef": "风冷热泵手册 §18 TH701",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["TH702", "TH703"],
        "code": "TH702",
        "category": "温度传感器",
        "severity": "MAJOR",
        "desc": "板式换热器出水温度传感器失效",
        "analysis": "出水感温探头损坏、引线破损搭铁或导热硅脂干涸导致采样失真",
        "solution": "立即停机更换出水温度传感器并涂抹导热硅脂，防止防冻保护失灵",
        "docRef": "风冷热泵手册 §18 TH702",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["TH707"],
        "code": "TH707",
        "category": "温度传感器",
        "severity": "MINOR",
        "desc": "室外环境干球温度传感器故障",
        "analysis": "环温探头受雨水侵蚀短路或接插件脱落，影响除霜与防冻判据",
        "solution": "检查机组背部环温探头防护罩与接线，必要时更换环温传感器",
        "docRef": "风冷热泵手册 §18 TH707",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["PR731", "PR732", "PR733", "PR734"],
        "code": "PR731",
        "category": "压力传感器",
        "severity": "CRITICAL",
        "desc": "冷媒回路高/低压压力传感器采样故障",
        "analysis": "压力变送器 0.5~4.5V 信号线断路、5V 供电异常或针阀未顶开",
        "solution": "核查压力传感器三芯航空插头与主板供电，挂接机械歧管压力表比对实测压力",
        "docRef": "风冷热泵手册 §18 PR731~PR734",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["SW751"],
        "code": "SW751",
        "category": "电气开关保护",
        "severity": "CRITICAL",
        "desc": "主电源缺相 / 反相 / 电压不平衡超限保护",
        "analysis": "三相五线制相序错误（相序保护器黄灯熄灭）、输入缺相或三相电压不平衡度 > 2.0%",
        "solution": "核查进线断路器三相电压（342~418V）及电压不平衡率（须 < 2.0%），反相时调换任意两相进线",
        "docRef": "风冷热泵手册 §7.2~§7.3 / §18 SW751",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["SW753"],
        "code": "SW753",
        "category": "水力与流量保护",
        "severity": "CRITICAL",
        "desc": "板换水侧靶式/压差流量开关断开保护",
        "analysis": "循环水泵未先于主机启动、20 目 Y 型过滤器堵塞、系统气堵或靶流开关前后直管段不足 5×DN",
        "solution": "排空拆洗进水口 ≤1.0mm 网眼 Y 型过滤器，打开高点自动排气阀排气，核查水泵联锁信号",
        "docRef": "风冷热泵手册 §2.2.3 / §6.3 / §18 SW753",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["SW754", "SW755"],
        "code": "SW754",
        "category": "高压与冷媒保护",
        "severity": "CRITICAL",
        "desc": "冷媒回路机械式高压保护开关动作（> 4200 kPa）",
        "analysis": "翅片冷凝盘管柳絮积尘脏堵、轴流风机失速、制热水流量不足或 R410A 过量充注",
        "solution": "按 25~30° 扩散角低压逆气流冲洗翅片，检查风机运行与水路阀门；压力回落后等 60s 执行 40057 复位",
        "docRef": "风冷热泵手册 §11.8 / §13.5 / §18 SW754",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["SW758", "SW759"],
        "code": "SW758",
        "category": "水力与流量保护",
        "severity": "MAJOR",
        "desc": "循环水泵电机热过载保护动作",
        "analysis": "管网阀门全开导致超流量大轴功率过载、水泵叶轮卡阻或电机轴承磨损",
        "solution": "调节水泵出口平衡蝶阀使运行电流回到铭牌额定值以内，复位热继电器",
        "docRef": "风冷热泵手册 §18 SW758~SW759",
        "modbusResetReg": "40054",
    },
    {
        "codes": ["SW760", "SW761", "SW762", "SW763"],
        "code": "SW760",
        "category": "冷媒与压缩机保护",
        "severity": "CRITICAL",
        "desc": "涡旋压缩机内置过载保护器断开",
        "analysis": "压缩机电机绕组高温、吸气回液稀释冷冻油或长期超高压缩比运行",
        "solution": "静置冷却待内置双金属片闭合，测量压缩机三相绕组阻值及对地绝缘电阻（> 20MΩ）",
        "docRef": "风冷热泵手册 §18 SW760~SW763",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["SW764", "SW765"],
        "code": "SW764",
        "category": "风机驱动保护",
        "severity": "MAJOR",
        "desc": "冷凝轴流风机过载保护断开",
        "analysis": "风叶受异物或覆冰阻碍、电机电容衰减或绕组局部短路",
        "solution": "断电上锁（LOTO）后清理风叶异物，检测风机三相电流与绕组阻值",
        "docRef": "风冷热泵手册 §18 SW764~SW765",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["WT781"],
        "code": "WT781",
        "category": "水力与防冻保护",
        "severity": "MAJOR",
        "desc": "制冷工况板换出水温度过低保护（< 5.0°C）",
        "analysis": "制冷运行水流量偏小（ΔT > 8.0°C）或末端负荷突降，出水逼近纯水结冰温度",
        "solution": "增大一次水循环流量并清洗 Y 型过滤器；低温工艺工况须按 §8.6 充注乙二醇防冻液",
        "docRef": "风冷热泵手册 §6.1 / §18 WT781",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["WT782"],
        "code": "WT782",
        "category": "水力与防冻保护",
        "severity": "MAJOR",
        "desc": "制热工况板换出水温度过高保护",
        "analysis": "制热设定值偏高且水侧流量不足，导致板换出水温度突破上限（55~60°C）",
        "solution": "调大水路阀门提升水流量，核查制热目标设定温度（40063）是否合理",
        "docRef": "风冷热泵手册 §6.2 / §18 WT782",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["WT784"],
        "code": "WT784",
        "category": "水力与防冻保护",
        "severity": "MINOR",
        "desc": "进水与出水温度传感器接反或管道反接故障",
        "analysis": "制冷运行时检测到出水高于进水，或制热运行时出水低于进水",
        "solution": "对照机组进出水法兰标识（下进上出）核查水路流向与 TH701/TH702 端子插头",
        "docRef": "风冷热泵手册 §8.1 / §18 WT784",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["WT785"],
        "code": "WT785",
        "category": "水力与防冻保护",
        "severity": "MAJOR",
        "desc": "板式换热器循环水流量过低告警（ΔT 过大）",
        "analysis": "多模块并联异程管网水力失调、平衡阀开度过小或滤网堵塞引起进出水温差异常拉大",
        "solution": "按设计水压降（40~85 kPa）逐台标定动态平衡阀，使各模块稳态进出水温差偏差 < 1.0°C",
        "docRef": "风冷热泵手册 §8.2 / §9 / §18 WT785",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["WT787"],
        "code": "WT787",
        "category": "水力与防冻保护",
        "severity": "CRITICAL",
        "desc": "板式换热器防冻保护紧急触发",
        "analysis": "冬季低环温停机期间水温跌近冰点，或切断了主电源导致板换伴热电加热器与强制水泵失效",
        "solution": "冬季严禁拉闸断电！立即恢复水系统循环并按当地极寒温度低 10K 标准补足 20%~40% 乙二醇",
        "docRef": "风冷热泵手册 §7.7 / §8.6 / §18 WT787",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["WP802"],
        "code": "WP802",
        "category": "水力与防冻保护",
        "severity": "MAJOR",
        "desc": "水系统启动压差未能在规定时间内建立",
        "analysis": "系统管网存气气缚、定压补水罐缺水失压或水泵反转",
        "solution": "检查膨胀水箱补水静压与水泵转向，打开机组顶部与管网高点排气阀彻底排气",
        "docRef": "风冷热泵手册 §8.4 / §18 WP802",
        "modbusResetReg": "40054",
    },
    {
        "codes": ["WP804"],
        "code": "WP804",
        "category": "水力与防冻保护",
        "severity": "WARNING",
        "desc": "水侧 Y 型过滤器脏堵压差偏高预警",
        "analysis": "管道焊渣、铁锈或水垢积聚在进水口滤网，导致板换水侧压降突破 85 kPa 预警线",
        "solution": "关闭进出水检修蝶阀，拆洗 20 目（≤1.0~1.2mm）不锈钢滤网并监测水质电导率与硬度",
        "docRef": "风冷热泵手册 §8.5 水质管理 / §9.1 / §18 WP804",
        "modbusResetReg": "40054",
    },
    {
        "codes": ["RT823", "RT824", "RT825", "RT826"],
        "code": "RT823",
        "category": "冷媒与压缩机保护",
        "severity": "CRITICAL",
        "desc": "涡旋压缩机排气温度过高停机保护（> 96°C）",
        "analysis": "电子膨胀阀（EXV）开度受限、吸气过热度偏高、系统微漏缺氟或风侧盘管换热不良",
        "solution": "检查 EXV 步进驱动线圈与过热度控制参数，清理冷凝翅片并核查曲轴箱视油镜油位",
        "docRef": "风冷热泵手册 §11.2 / §18 RT823~RT826",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["RT827", "RT828", "RT829", "RT830"],
        "code": "RT827",
        "category": "冷媒与压缩机保护",
        "severity": "MAJOR",
        "desc": "压缩机排气过热度过低预警（液击风险）",
        "analysis": "电子膨胀阀关死不严或感温包松脱，导致液态冷媒回流压缩机涡旋盘稀释润滑油",
        "solution": "校验吸气温度/压力传感器精度，执行电子膨胀阀断电归零自检，确认曲轴箱油加热器正常",
        "docRef": "风冷热泵手册 §11.5 / §18 RT827~RT830",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["RT831", "RT832"],
        "code": "RT831",
        "category": "水力与防冻保护",
        "severity": "CRITICAL",
        "desc": "制冷工况蒸发饱和温度过低防冻保护",
        "analysis": "板换水侧流量偏低、水垢热阻过大或冷媒充注不足导致蒸发温度跌破防冻阈值",
        "solution": "优先核查板换进出水温差 ΔT 是否超 7°C 并清洗滤网，若水流量正常则检漏补注液态 R410A",
        "docRef": "风冷热泵手册 §1.8 / §18 RT831~RT832",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["RT833", "RT834"],
        "code": "RT833",
        "category": "高压与冷媒保护",
        "severity": "MAJOR",
        "desc": "冷凝饱和温度过高保护",
        "analysis": "夏季极端高温、多台模块间距不足引起热岛回流或风侧换热器严重积灰",
        "solution": "核查多模块安装维护间距（符合手册 §5 导流要求），低压水枪逆风向冲洗翅片",
        "docRef": "风冷热泵手册 §5 安装间距 / §18 RT833",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["RP851"],
        "code": "RP851",
        "category": "运行包络限制",
        "severity": "WARNING",
        "desc": "室外环境温度超出机组允许运行包络",
        "analysis": "制冷环温超 48°C（或无选件低于 5°C）、制热环温低于 -25°C 或高于 35°C",
        "solution": "待环境温度回到工作包络线后自动恢复；严寒地区确认低温制热与防冻伴热配置",
        "docRef": "风冷热泵手册 §6.1~§6.2 / §18 RP851",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["RP852", "RP853"],
        "code": "RP852",
        "category": "高压与冷媒保护",
        "severity": "CRITICAL",
        "desc": "冷媒回路吸气压力过低保护",
        "analysis": "冷媒泄漏、干燥过滤器冰堵/脏堵、电子膨胀阀未打开或冬季翅片严重结霜",
        "solution": "对比过滤器前后温差排查脏堵，检测系统静态平衡压力确认是否泄漏，检查化霜探头",
        "docRef": "风冷热泵手册 §18 RP852~RP853",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["RP856", "RP857"],
        "code": "RP856",
        "category": "高压与冷媒保护",
        "severity": "CRITICAL",
        "desc": "冷媒回路排气压力过高报警",
        "analysis": "冷凝器散热受阻、风机驱动降频（VW334）或冷媒回路混入不凝性空气",
        "solution": "清洗翅片换热器，检查轴流风机转速与水侧流量，确认角阀完全开启",
        "docRef": "风冷热泵手册 §18 RP856~RP857",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["RP858", "RP859", "RP860"],
        "code": "RP858",
        "category": "冷媒与压缩机保护",
        "severity": "MAJOR",
        "desc": "涡旋压缩机运行压缩比超限或建立失败",
        "analysis": "高压过高伴随低压过低走出涡旋盘安全包络，或四通换向阀串气导致压差无法建立",
        "solution": "检查四通换向阀先导电磁线圈及滑块换向压差，核查工况水温是否偏离运行包络",
        "docRef": "风冷热泵手册 §18 RP858~RP863",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["AC883"],
        "code": "AC883",
        "category": "水力维护提醒",
        "severity": "WARNING",
        "desc": "水力系统累计运行保养提醒",
        "analysis": "水泵与水力组件累计运行小时数达到周期性维保设定值",
        "solution": "执行水路滤网清洗、膨胀罐预充氮气压力检查及水质检测后通过 40054 复位提醒",
        "docRef": "风冷热泵手册 §13 预防性维护表 / §18 AC883",
        "modbusResetReg": "40054",
    },
    {
        "codes": ["AC884", "AC885"],
        "code": "AC884",
        "category": "冷媒与压缩机保护",
        "severity": "MAJOR",
        "desc": "电子膨胀阀（EXV）步进电机失步或开路故障",
        "analysis": "EXV 五芯驱动排线接触不良、定子线圈烧断（正常约数十欧姆）或阀针杂质卡死",
        "solution": "测量电子膨胀阀各相绕组阻值，紧固主板 EXV 插座并重新上电听取归零咔哒声",
        "docRef": "风冷热泵手册 §11.5 / §18 AC884~AC885",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["AC886", "AC887"],
        "code": "AC886",
        "category": "高压与冷媒保护",
        "severity": "MAJOR",
        "desc": "冷媒回路工质充注不足 / 慢泄漏诊断报警",
        "analysis": "吸气压力偏低、排气过热度持续偏高且 EXV 已开至满步数仍无法维持过热度",
        "solution": "使用电子卤素检漏仪检测钎焊口与充注阀芯，回收残余工质抽真空后按铭牌定量液态充注 R410A",
        "docRef": "风冷热泵手册 §1.8 / §18 AC886~AC887",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["AC888", "AC889"],
        "code": "AC888",
        "category": "冷媒与压缩机保护",
        "severity": "MAJOR",
        "desc": "四通换向阀换向不到位或串气故障",
        "analysis": "先导电磁阀线圈断电失灵、系统高低压差不足或阀体滑块受焊渣卡滞",
        "solution": "测量四通阀 220V 线圈电压与阻值，监测换向瞬间四根铜管温差判断是否存在高低压串气",
        "docRef": "风冷热泵手册 §11.4 / §18 AC888~AC889",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["AC893", "AC894"],
        "code": "AC893",
        "category": "冷媒与压缩机保护",
        "severity": "MAJOR",
        "desc": "变频压缩机低频连续运行回油不良保护",
        "analysis": "机组长期低频低速运行导致吸气流速不足，曲轴箱油位偏低",
        "solution": "检查均油毛细管与回油电磁阀是否畅通，确认压缩机冷冻油清澈无乳化变黑",
        "docRef": "风冷热泵手册 §18 AC893~AC894",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["AC895"],
        "code": "AC895",
        "category": "水力与流量保护",
        "severity": "CRITICAL",
        "desc": "内置水力模块循环水泵堵转或干转锁死",
        "analysis": "水泵腔体未排气干转、长期停用机械密封粘连或叶轮吸入异物卡死",
        "solution": "断电后盘动水泵轴尾槽解除粘连，拧开泵体排气丝堵注水排气后执行 40054 水力复位",
        "docRef": "风冷热泵手册 §10.1 水泵首次排气 / §18 AC895",
        "modbusResetReg": "40054",
    },
    {
        "codes": ["VF101", "VF201"],
        "code": "VF101",
        "category": "变频驱动保护",
        "severity": "MAJOR",
        "desc": "压缩机变频器直流母线欠压 / 输入缺相保护（< 372V）",
        "analysis": "供电电网跌落、进线接触器单相接触不良导致母线纹波 > 90V(10s) 或 VDC < 372V(14s)",
        "solution": "测量满载时压缩机变频器输入端三相线电压（压降须 ≤ 5%），紧固主回路铜排端子",
        "docRef": "风冷热泵手册 §7.4 / §18 故障表6 VF101",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["VF102", "VF202"],
        "code": "VF102",
        "category": "变频驱动保护",
        "severity": "MAJOR",
        "desc": "压缩机变频器直流母线过压保护（> 785V / 860V）",
        "analysis": "供电电压突升（> 418V）或压缩机急停减速再生能量使直流母线超 785V 持续 2s",
        "solution": "核查配电变压器分接头电压及无功电容投切过电压，停机等待 60s 母线电压平复后复位",
        "docRef": "风冷热泵手册 §18 故障表5 VF102",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["VF104", "VF109", "VF112"],
        "code": "VF104",
        "category": "变频驱动保护",
        "severity": "CRITICAL",
        "desc": "压缩机驱动 IPM 硬件过流 / 失步保护",
        "analysis": "带液启动瞬间冲击转矩过大、U/V/W 输出相间绝缘劣化或永磁转子失步",
        "solution": "确认开机前曲轴箱已连续通电预热 ≥ 12h 驱除液态冷媒，摇测压缩机动力电缆相间及对地绝缘",
        "docRef": "风冷热泵手册 §10.2 12h预热要求 / §18 VF104~VF112",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["VF115", "VF215"],
        "code": "VF115",
        "category": "变频驱动保护",
        "severity": "CRITICAL",
        "desc": "压缩机变频驱动 IPM 模块过温停机保护（> 98°C）",
        "analysis": "电控箱防尘过滤棉积尘堵塞、驱动器冷却风扇停转或高温高负载下散热器热阻增大",
        "solution": "拆洗或更换电控箱进出风防尘滤网（§7.1），检查驱动散热风机运转与导热硅脂状态",
        "docRef": "风冷热泵手册 §7.1 电控箱散热 / §18 故障表4 VF115",
        "modbusResetReg": "40057",
    },
    {
        "codes": ["VF301", "VF302", "VF304", "VW334"],
        "code": "VF302",
        "category": "风机驱动保护",
        "severity": "MAJOR",
        "desc": "EC/变频冷凝风机堵转或模块过温限频（VW334）",
        "analysis": "强逆风或覆冰导致风机启动堵转（连续 3 次锁 10min），或环温过高引发风机驱动器限频",
        "solution": "清除风机护网树叶或覆冰，检查风机变频模块散热片并等待延时解锁后复位",
        "docRef": "风冷热泵手册 §18 VF301~VW336",
        "modbusResetReg": "40057",
    },
]


# =============================================================================
# 3. ThingsBoard `SERVER_SCOPE` `rpcMethods` & `measurePoints` Definitions
#    Strictly conforms to `packages/data-adapter/src/commands.ts` & `guard-provider.ts`
# =============================================================================

HEAT_PUMP_RPC_METHODS: List[Dict[str, Any]] = [
    {
        "id": "setSystemPower",
        "label": "机组远程启停 (40051)",
        "name": "机组远程启停",
        "params": [{"name": "running", "type": "boolean", "required": True}],
    },
    {
        "id": "setSystemMode",
        "label": "制冷/制热切换 (40052)",
        "name": "制冷/制热切换",
        "params": [{"name": "mode", "type": "number", "required": True}],
    },
    {
        "id": "setSetpoint",
        "label": "出水温度设定 (40062/40063)",
        "name": "出水温度设定",
        "params": [{"name": "setpoint_c", "type": "number", "required": True}],
    },
    {
        "id": "resetAlarm",
        "label": "外机故障远程复位 (40057)",
        "name": "外机故障远程复位",
        "params": [],
    },
    {
        "id": "resetHydronicAlarm",
        "label": "水力模块报警复位 (40054)",
        "name": "水力模块报警复位",
        "params": [],
    },
]

PUMP_FAN_RPC_METHODS: List[Dict[str, Any]] = [
    {
        "id": "setSystemPower",
        "label": "远程启停控制",
        "name": "远程启停控制",
        "params": [{"name": "running", "type": "boolean", "required": True}],
    }
]

HEAT_PUMP_MEASURE_POINTS: List[Dict[str, str]] = [
    {"standardField": "sys_run_state", "deviceField": "reg_30001", "label": "系统运行状态", "unit": ""},
    {"standardField": "sys_switch", "deviceField": "reg_30002", "label": "启停状态", "unit": ""},
    {"standardField": "sys_mode", "deviceField": "reg_30003", "label": "运行模式", "unit": ""},
    {"standardField": "sys_fault_level", "deviceField": "reg_30004", "label": "故障等级", "unit": ""},
    {"standardField": "power_total", "deviceField": "reg_30005", "label": "主机实时功率", "unit": "kW"},
    {"standardField": "sys_setpoint", "deviceField": "reg_30006", "label": "出水设定温度", "unit": "°C"},
    {"standardField": "water_in_temp", "deviceField": "reg_30007", "label": "系统进水温度", "unit": "°C"},
    {"standardField": "water_out_temp", "deviceField": "reg_30008", "label": "系统出水温度", "unit": "°C"},
    {"standardField": "ambient_temp", "deviceField": "reg_30009", "label": "室外环境温度", "unit": "°C"},
    {"standardField": "load_rate", "deviceField": "reg_30010", "label": "输出负荷比", "unit": "%"},
    {"standardField": "pump_freq", "deviceField": "reg_30011", "label": "水泵运行频率", "unit": "Hz"},
    {"standardField": "water_delta_t_c", "deviceField": "calc_delta_t", "label": "进出水温差 ΔT", "unit": "°C"},
    {"standardField": "water_pressure_drop_kpa", "deviceField": "ai_water_dp", "label": "板换水侧压降", "unit": "kPa"},
    {"standardField": "discharge_temp_c", "deviceField": "reg_30126", "label": "压缩机排气温度", "unit": "°C"},
    {"standardField": "discharge_pressure_kpa", "deviceField": "reg_30122", "label": "回路排气压力", "unit": "kPa"},
    {"standardField": "suction_pressure_kpa", "deviceField": "reg_30124", "label": "回路吸气压力", "unit": "kPa"},
    {"standardField": "ipm_temp_c", "deviceField": "vfd_ipm_temp", "label": "变频驱动 IPM 温度", "unit": "°C"},
    {"standardField": "dc_bus_voltage_v", "deviceField": "vfd_dc_bus", "label": "变频直流母线电压", "unit": "V"},
    {"standardField": "antifreeze_margin_c", "deviceField": "calc_freeze_margin", "label": "板换防冻裕度", "unit": "K"},
    {"standardField": "alarm_code", "deviceField": "reg_30144_ascii", "label": "控制器报警代码", "unit": ""},
]


# =============================================================================
# 4. Preset Reusable Micro-Widgets (Mapped 1:1 to ThingsBoard `widget_type`)
#    Bundle Alias: `heat_pump_diagnostics`
#    Zero hardcoded device IDs (`dev-*`), zero vendor/model strings, zero PQ bloat!
# =============================================================================

PRESET_HEAT_PUMP_WIDGET_TYPES: List[Dict[str, Any]] = [
    {
        "plugin_id": "HydronicDeltaTEnvelopeWidget",
        "alias": "hydronic_delta_t_envelope",
        "title": "进出水温差 ΔT 与板换压降包络诊断",
        "slot": "left",
        "description": "依据风冷热泵手册 §6.3 与 §9 校验进出水温差（2.8~8.0°C，稳态 3~7°C）及板换压降（40~85kPa），联动识别 WT781/WT785/WP804 风险",
        "manifest": {
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["heat_pump_units"],
            "usesSiteAttrs": ["waterDeltaTMinC", "waterDeltaTMaxC", "platePressureDropRangeKpa"],
            "usesStandardKeys": ["water_delta_t_c", "water_pressure_drop_kpa", "water_out_temp"],
        },
        "source_code": """// 风冷热泵手册 §6.3 & §9：水侧温差 ΔT 与板换压降包络诊断微件（零设备ID硬编码）
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  if (!units.length) {
    return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载风冷热泵主机</div>`;
  }
  const avgDt = ctx.roleAvg("heat_pump_units", "water_delta_t_c");
  const avgDp = ctx.roleAvg("heat_pump_units", "water_pressure_drop_kpa");
  const modeVal = units[0].sys_mode ?? units[0].system_mode ?? 0;
  const dtJudge = ctx.diagnose ? ctx.diagnose("water_delta_t_c", avgDt, modeVal) : { verdict: avgDt >= 2.8 && avgDt <= 8.0 ? "ok" : "high" };
  const dpJudge = ctx.diagnose ? ctx.diagnose("water_pressure_drop_kpa", avgDp, modeVal) : { verdict: avgDp >= 40 && avgDp <= 85 ? "ok" : "high" };
  const dtColor = dtJudge.verdict === "ok" ? "#4ade80" : "#f87171";
  const dpColor = dpJudge.verdict === "ok" ? "#38bdf8" : "#fbbf24";
  const hint = avgDt > 8.0 ? "⚠ 温差>8°C：排查流量不足(WT785/WT781)" : avgDt > 0 && avgDt < 2.8 ? "⚠ 温差<2.8°C：超流量冲刷风险" : avgDp > 85 ? "⚠ 压降偏高：建议拆洗20目Y型滤网(WP804)" : "✓ 水力温差与板换压降处于手册推荐甜区";

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">平均换热温差 ΔT (2.8~8°C)</div>
          <div style="font-size:16px;font-weight:700;color:${dtColor};">${ctx.formatNum(avgDt, 2)} °C</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">板换水压降 (40~85kPa)</div>
          <div style="font-size:16px;font-weight:700;color:${dpColor};">${ctx.formatNum(avgDp, 1)} kPa</div>
        </div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:10.5px;color:#cbd5e1;">
        <span>${hint}</span>
        <button data-action="open_drawer" data-role="heat_pump_units" data-index="0" style="padding:2px 7px;font-size:10px;background:#0284c7;color:#fff;border:none;border-radius:4px;cursor:pointer;">水力核查</button>
      </div>
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "AntifreezeGlycolGuardWidget",
        "alias": "antifreeze_glycol_guard",
        "title": "板换冬季防冻裕度与乙二醇核查",
        "slot": "left",
        "description": "依据风冷热泵手册 §7.7 与 §8.6 冰点表实时计算板换最低水温距防冻液冰点安全裕度，防范 WT787/RT831 冻裂停机",
        "manifest": {
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["heat_pump_units", "env_sensor"],
            "usesSiteAttrs": [],
            "usesStandardKeys": ["antifreeze_margin_c", "glycol_pct", "ambient_temp"],
        },
        "source_code": """// 风冷热泵手册 §7.7 & §8.6：板换防冻裕度与乙二醇浓度校核微件
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  const env = ctx.roleFirst("env_sensor");
  if (!units.length) {
    return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载风冷热泵主机</div>`;
  }
  const minMargin = Math.min(...units.map((u) => Number(u.antifreeze_margin_c ?? 12.0)));
  const glycol = Number(units[0].glycol_pct ?? 0);
  const amb = Number(env.ambient_temp_c ?? units[0].ambient_temp ?? 22.0);
  const freezePt = glycol >= 40 ? -23 : glycol >= 30 ? -15 : glycol >= 20 ? -9 : glycol >= 10 ? -4 : 0;
  const safe = minMargin >= 5.0 && (amb > 2.0 || glycol >= 20);
  const col = minMargin < 5.0 ? "#f87171" : safe ? "#4ade80" : "#fbbf24";

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;">
        <span style="color:#94a3b8;">环温 ${ctx.formatNum(amb, 1)}°C · 乙二醇 ${ctx.formatNum(glycol, 0)}% (冰点 ${freezePt}°C)</span>
        <span style="font-weight:700;color:${col};">裕度 ${ctx.formatNum(minMargin, 1)}K</span>
      </div>
      <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;font-size:10.5px;color:#cbd5e1;line-height:1.4;">
        ${minMargin < 5.0 ? "⚠ 逼近 WT787/RT831 防冻线：严禁切断主电源与伴热带，立即复核流量与防冻液！" : "● 满足手册 §8.6 板换防冻安全裕度（冬季停机请保持主电源常通）"}
      </div>
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "CompressorDriveThermalWidget",
        "alias": "compressor_drive_thermal",
        "title": "压缩机排气过热与变频 IPM 温升诊断",
        "slot": "right",
        "description": "依据风冷热泵手册 §11 与 §18 实时监控涡旋压缩机最高排气温度（≤96°C）、高压裕度（4200kPa）与变频 IPM 温升（≤98°C）",
        "manifest": {
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["heat_pump_units"],
            "usesSiteAttrs": ["dischargeTempLimitC", "ipmTempLimitC", "highPressureSwitchKpa"],
            "usesStandardKeys": ["discharge_temp_c", "discharge_pressure_kpa", "ipm_temp_c", "dc_bus_voltage_v"],
        },
        "source_code": """// 风冷热泵手册 §11 & §18：涡旋压缩机排气温度/高压裕度与变频 IPM 温升诊断微件
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  if (!units.length) {
    return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载风冷热泵主机</div>`;
  }
  const maxDis = Math.max(...units.map((u) => Number(u.discharge_temp_c ?? 0)));
  const maxP = Math.max(...units.map((u) => Number(u.discharge_pressure_kpa ?? 0)));
  const maxIpm = Math.max(...units.map((u) => Number(u.ipm_temp_c ?? 0)));
  const disLim = Number((ctx.siteAttrs && ctx.siteAttrs.dischargeTempLimitC) ?? 96.0);
  const ipmLim = Number((ctx.siteAttrs && ctx.siteAttrs.ipmTempLimitC) ?? 98.0);
  const hpLim = Number((ctx.siteAttrs && ctx.siteAttrs.highPressureSwitchKpa) ?? 4200.0);
  const hpMargin = Math.max(0, hpLim - maxP);

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:5px;">
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
          <div style="font-size:10px;color:#94a3b8;">最高排气</div>
          <div style="font-size:14px;font-weight:700;color:${maxDis > disLim ? "#f87171" : "#fb923c"};">${ctx.formatNum(maxDis, 1)}°C</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
          <div style="font-size:10px;color:#94a3b8;">IPM 温升</div>
          <div style="font-size:14px;font-weight:700;color:${maxIpm > ipmLim ? "#f87171" : "#4ade80"};">${ctx.formatNum(maxIpm, 1)}°C</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
          <div style="font-size:10px;color:#94a3b8;">距高压开关</div>
          <div style="font-size:14px;font-weight:700;color:${hpMargin < 250 ? "#f87171" : "#38bdf8"};">${ctx.formatNum(hpMargin, 0)}kPa</div>
        </div>
      </div>
      <div style="font-size:10px;color:#94a3b8;">保护红线：RT823 排气>${disLim}°C · VF115 IPM>${ipmLim}°C · SW754 高压>${hpLim}kPa</div>
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "HeatPumpFaultCodeAdvisorWidget",
        "alias": "heat_pump_fault_advisor",
        "title": "风冷热泵手册故障码根因与复位指引",
        "slot": "right",
        "description": "直接消费平台型号级 faultCodes 字典（§18），自动解析主机实时报警码的故障机理、排查步骤与 Modbus 40057/40054 复位寄存器",
        "manifest": {
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["heat_pump_units"],
            "usesSiteAttrs": [],
            "usesFaultCodes": True,
        },
        "source_code": """// 对齐 ThingsBoard `/api/energy/fault-codes` 型号字典：实时解析热泵报警码根因与排障指引
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  const faultIdx = units.findIndex((u) => u.alarm_code && u.alarm_code !== "NONE");
  const activeUnit = faultIdx >= 0 ? units[faultIdx] : null;
  const code = activeUnit ? String(activeUnit.alarm_code) : "SW754";
  const entry = (ctx.lookupFault && ctx.lookupFault(code)) || {};
  const isLive = Boolean(activeUnit);

  return `
    <div style="display:flex;flex-direction:column;gap:5px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;font-weight:700;color:${isLive ? "#f87171" : "#38bdf8"};">
          ${isLive ? `⚠ 实时故障 [${code}] · ${activeUnit.displayName}` : `📖 手册预案速查 [${code}]（当前群控无故障）`}
        </span>
        <span style="font-size:10px;color:#94a3b8;">复位:${entry.modbusResetReg || "40057"}</span>
      </div>
      <div style="background:rgba(15,23,42,0.62);border-radius:6px;padding:6px 8px;font-size:10.5px;line-height:1.4;">
        <div style="color:#f8fafc;font-weight:600;">${entry.desc || "高压开关动作保护"}</div>
        <div style="color:#94a3b8;margin-top:2px;">机理：${entry.analysis || "翅片冷凝盘管积尘或风机风量不足"}</div>
        <div style="color:#7dd3fc;margin-top:2px;">处置：${entry.solution || "逆气流清洗翅片，60s后下发40057复位"}</div>
      </div>
      ${isLive ? `<button data-action="open_drawer" data-role="heat_pump_units" data-index="${faultIdx}" style="padding:4px 8px;font-size:10.5px;background:#dc2626;color:#fff;border:none;border-radius:5px;cursor:pointer;">打开故障主机控台执行复位 →</button>` : ""}
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "PeakValleyTariffPlugin",
        "alias": "peak_valley_tariff_cost",
        "title": "冷热站分时电价与单冷量电费核算",
        "slot": "left",
        "description": "结合场站 SERVER_SCOPE 分时电价属性（tariff）与冷热源群控实时冷热量/功率，核算每小时电费及单方冷热量电成本",
        "manifest": {
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["inlet_meter", "heat_pump_units"],
            "usesSiteAttrs": ["tariff"],
        },
        "source_code": """// 读取场站 SERVER_SCOPE 分时电价属性与热泵群控负荷，跨客户零改码复用
export function render(ctx) {
  const meter = ctx.roleFirst("inlet_meter");
  const hvacKw = ctx.roleSum("heat_pump_units", "system_power_kw");
  const totalKw = Number(meter.active_power_kw ?? meter.load_power_kw ?? hvacKw);
  const thermalKw = ctx.roleSum("heat_pump_units", "cooling_load_kw") + ctx.roleSum("heat_pump_units", "heating_load_kw");
  const t = (ctx.siteAttrs && ctx.siteAttrs.tariff) || {};
  const peak = Number(t.peak ?? 1.15);
  const flat = Number(t.flat ?? 0.72);
  const valley = Number(t.valley ?? 0.35);
  const hour = new Date().getHours();
  const isPeak = (hour >= 9 && hour < 12) || (hour >= 18 && hour < 22);
  const isValley = hour >= 23 || hour < 7;
  const price = isPeak ? peak : isValley ? valley : flat;
  const periodLabel = isPeak ? `峰段 ${peak}元` : isValley ? `谷段 ${valley}元` : `平段 ${flat}元`;
  const periodColor = isPeak ? "#f87171" : isValley ? "#4ade80" : "#fbbf24";
  const unitThermalCost = thermalKw > 0 ? (hvacKw * price) / thermalKw : 0;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;color:#94a3b8;">当前分时电价</span>
        <span style="font-size:11px;font-weight:700;color:${periodColor};">${periodLabel}/kWh</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.55);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">主机群每小时电费</div>
          <div style="font-size:16px;font-weight:700;color:#fbbf24;">¥ ${ctx.formatNum(hvacKw * price, 1)}</div>
        </div>
        <div style="background:rgba(15,23,42,0.55);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">单位冷热成本</div>
          <div style="font-size:16px;font-weight:700;color:#38bdf8;">¥ ${ctx.formatNum(unitThermalCost, 2)}/kWh冷</div>
        </div>
      </div>
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "HvacEfficiencyCard",
        "alias": "hvac_cluster_cop_efficiency",
        "title": "冷热源群控 COP 能效诊断与节电调优",
        "slot": "right",
        "category": "能效与电费",
        "description": "动态聚合区域内任意台数风冷热泵主机实时 COP，对比场站 SERVER_SCOPE 基准 COP 核算实时节电功率并联动首台调优控台",
        "manifest": {
            "kind": "l2_widget",
            "category": "能效与电费",
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["heat_pump_units"],
            "usesSiteAttrs": ["baselineCop"],
            "usesStandardKeys": ["cop", "system_power_kw"],
        },
        "source_code": """// L2 沙箱微件：动态聚合任意台数冷热源主机 COP 与节电功率，支持白名单角色控台联动
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  if (!units.length) return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载风冷热泵主机</div>`;
  const avgCop = ctx.roleAvg("heat_pump_units", "cop");
  const baseCop = Number((ctx.siteAttrs && ctx.siteAttrs.baselineCop) ?? 2.85);
  const savingPct = avgCop > 0 ? Math.max(-20, ((avgCop - baseCop) / baseCop) * 100) : 0;
  const totalPwr = ctx.roleSum("heat_pump_units", "system_power_kw");
  const savedKw = savingPct > 0 ? totalPwr * (savingPct / 100) : 0;
  const barW = Math.max(8, Math.min(100, (avgCop / 4.5) * 100));
  const good = avgCop >= baseCop;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;color:#94a3b8;">群控均效 (${units.length}台) vs 基准 ${baseCop}</span>
        <span style="font-size:12px;font-weight:700;color:${good ? "#4ade80" : "#fbbf24"};">COP ${ctx.formatNum(avgCop, 2)} (${savingPct >= 0 ? "+" : ""}${ctx.formatNum(savingPct, 1)}%)</span>
      </div>
      <div style="height:7px;background:rgba(148,163,184,0.18);border-radius:4px;overflow:hidden;">
        <div style="height:100%;width:${barW}%;background:linear-gradient(90deg,#38bdf8,#4ade80);"></div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;">
        <span style="color:#cbd5e1;">较基准实时节电 <strong style="color:#4ade80;">${ctx.formatNum(savedKw, 1)} kW</strong></span>
        <button data-action="open_drawer" data-role="heat_pump_units" data-index="0" style="padding:2px 8px;font-size:10px;background:#0284c7;color:#fff;border:none;border-radius:4px;cursor:pointer;">首台调优 →</button>
      </div>
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "MultiModuleWaterBalanceWidget",
        "alias": "multi_module_water_balance",
        "title": "1#~9# 多模块出水均衡与偏流诊断",
        "slot": "left",
        "category": "水力与防冻",
        "description": "依据手册 §8.2 并联异程管网水力平衡规范，实时校核运行中各模块出水温度极差（应 <1.0K）与单机加载均衡度",
        "manifest": {
            "kind": "l2_widget",
            "category": "水力与防冻",
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["heat_pump_units"],
            "usesStandardKeys": ["water_out_temp", "load_rate"],
        },
        "source_code": """// 风冷热泵手册 §8.2：多模块并联出水温度极差 (<1.0K) 与加载均衡诊断微件
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units").filter((u) => u.running !== false && Number(u.sys_run_state ?? 5) !== 1);
  if (!units.length) return `<div style="font-size:11px;color:#94a3b8;">当前无运行中的热泵模块机</div>`;
  const temps = units.map((u) => Number(u.water_out_temp ?? u.outlet_water_temp_c ?? 7.0));
  const spread = temps.length > 1 ? Math.max(...temps) - Math.min(...temps) : 0;
  const ok = spread <= 1.0;
  const chips = units.slice(0, 6).map((u) => {
    const t = Number(u.water_out_temp ?? u.outlet_water_temp_c ?? 7.0);
    return `<div style="background:rgba(15,23,42,0.62);border-radius:5px;padding:3px 5px;font-size:10px;display:flex;justify-content:space-between;">
      <span style="color:#94a3b8;">${(u.displayName || "").replace("风冷热泵", "")}</span>
      <strong style="color:#38bdf8;">${ctx.formatNum(t, 1)}°C</strong>
    </div>`;
  }).join("");

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;">
        <span style="color:#94a3b8;">在线 ${units.length} 台模块出水极差 (限 1.0K)</span>
        <span style="font-weight:700;color:${ok ? "#4ade80" : "#fbbf24"};">${ctx.formatNum(spread, 2)} K ${ok ? "均衡" : "偏流"}</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:4px;">${chips}</div>
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "PumpValveFlowInterlockWidget",
        "alias": "pump_valve_flow_interlock",
        "title": "立式离心泵频率与电动阀水流联锁",
        "slot": "left",
        "category": "水力与防冻",
        "description": "监测一次循环立式管道离心泵运行频率（30~50Hz）、轴功率、绕组温升及主管/支路电动蝶阀联锁投运状态，防范 SW753 断流",
        "manifest": {
            "kind": "l2_widget",
            "category": "水力与防冻",
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["circulation_pumps", "heat_pump_units"],
            "usesStandardKeys": ["pump_freq", "pv_power_kw", "inverter_temp_c"],
        },
        "source_code": """// 手册 §6.3 & §10.1：循环水泵提前启动联锁、运行频率与电机温升监测微件
export function render(ctx) {
  const pumps = ctx.roleList("circulation_pumps");
  if (!pumps.length) return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载循环水泵</div>`;
  const runPumps = pumps.filter((p) => p.running !== false);
  const totalKw = ctx.roleSum("circulation_pumps", "pv_power_kw");
  const avgFreq = ctx.roleAvg("circulation_pumps", "pump_freq");
  const maxTemp = Math.max(...pumps.map((p) => Number(p.inverter_temp_c ?? 40)));
  const interlockOk = runPumps.length > 0 && avgFreq >= 30;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:5px;">
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
          <div style="font-size:10px;color:#94a3b8;">投运泵数</div>
          <div style="font-size:14px;font-weight:700;color:${interlockOk ? "#4ade80" : "#f87171"};">${runPumps.length}/${pumps.length} 台</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
          <div style="font-size:10px;color:#94a3b8;">泵组均频</div>
          <div style="font-size:14px;font-weight:700;color:#38bdf8;">${ctx.formatNum(avgFreq, 1)} Hz</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
          <div style="font-size:10px;color:#94a3b8;">泵总功/温升</div>
          <div style="font-size:13px;font-weight:700;color:#fbbf24;">${ctx.formatNum(totalKw, 1)}kW·${ctx.formatNum(maxTemp, 0)}°C</div>
        </div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:10.5px;color:#cbd5e1;">
        <span>${interlockOk ? "✓ 水泵-电动阀水流联锁正常 (靶流闭合)" : "⚠ 流量联锁预警：请先启泵建压再投主机"}</span>
        <button data-action="open_drawer" data-role="circulation_pumps" data-index="0" style="padding:2px 7px;font-size:10px;background:#0f766e;color:#fff;border:none;border-radius:4px;cursor:pointer;">水泵控台</button>
      </div>
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "PlcModbusMasterSlaveWidget",
        "alias": "plc_modbus_master_slave",
        "title": "群控 PLC 主从站 Modbus 通讯健康卡",
        "slot": "right",
        "category": "群控与通讯",
        "description": "依据手册 §7.5.3 与 §17 监控主从模块 RS485 菊花链（9600 8N1）在线从站台数、通讯帧状态与 CM000/CM181 掉站风险",
        "manifest": {
            "kind": "l2_widget",
            "category": "群控与通讯",
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["heat_pump_units"],
            "usesStandardKeys": ["sys_run_state", "alarm_code"],
        },
        "source_code": """// 手册 §7.5.3 & §17：Modbus RTU 9600 8N1 群控主从站在线拓扑健康微件
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  const total = units.length;
  const commFaults = units.filter((u) => /^CM/i.test(String(u.alarm_code || "")));
  const runningCnt = units.filter((u) => Number(u.sys_run_state ?? 5) === 5 || u.running === true).length;
  const healthy = commFaults.length === 0;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;">
        <span style="color:#94a3b8;">Modbus RTU (9600 8N1 · 菊花链)</span>
        <span style="font-weight:700;color:${healthy ? "#4ade80" : "#f87171"};">${healthy ? "● 轮询正常" : "⚠ 掉站告警"}</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 8px;">
          <div style="font-size:10px;color:#94a3b8;">在线受控模块</div>
          <div style="font-size:15px;font-weight:700;color:#38bdf8;">${total - commFaults.length} / ${total} 台</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 8px;">
          <div style="font-size:10px;color:#94a3b8;">当前加载运行</div>
          <div style="font-size:15px;font-weight:700;color:#c084fc;">${runningCnt} 台出力</div>
        </div>
      </div>
    </div>
  `;
}
""",
    },
    {
        "plugin_id": "CarbonEmissionEnergyRollupWidget",
        "alias": "carbon_emission_energy_rollup",
        "title": "冷热站累计电耗与标煤碳排折算卡",
        "slot": "left",
        "category": "能效与电费",
        "description": "结合总进线电表累计有功电能（kWh）与场站碳排因子（0.5703 kgCO₂/kWh、0.1229 kgce/kWh）实时核算冷热站折标煤与碳排放量",
        "manifest": {
            "kind": "l2_widget",
            "category": "能效与电费",
            "bundleAlias": "heat_pump_diagnostics",
            "requiredRoles": ["inlet_meter", "heat_pump_units"],
            "usesSiteAttrs": ["carbonFactorKgPerKwh"],
            "usesStandardKeys": ["active_energy_kwh", "active_power_kw"],
        },
        "source_code": """// 冷热源总进线电能、折标煤 (tce) 与 CO2 碳排放核算微件
export function render(ctx) {
  const m = ctx.roleFirst("inlet_meter");
  const kwh = Number(m.active_energy_kwh ?? m.total_energy_kwh ?? 0);
  const kw = Number(m.active_power_kw ?? ctx.roleSum("heat_pump_units", "system_power_kw"));
  const co2Factor = Number((ctx.siteAttrs && ctx.siteAttrs.carbonFactorKgPerKwh) ?? 0.5703);
  const tce = (kwh * 0.1229) / 1000.0;
  const co2Tons = (kwh * co2Factor) / 1000.0;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;">
        <span style="color:#94a3b8;">累计总耗电 ${ctx.formatNum(kwh / 1000, 2)} MWh</span>
        <span style="color:#38bdf8;font-weight:600;">实时 ${ctx.formatNum(kw, 1)} kW</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">折合标准煤</div>
          <div style="font-size:15px;font-weight:700;color:#4ade80;">${ctx.formatNum(tce, 2)} tce</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">累计碳排放</div>
          <div style="font-size:15px;font-weight:700;color:#fbbf24;">${ctx.formatNum(co2Tons, 2)} tCO₂</div>
        </div>
      </div>
    </div>
  `;
}
""",
    },
]


# =============================================================================
# 5. Historical Declarative Semantic Cards (`L1` Standard Cards)
#    Collected into the Reusable Widget Library (`l1:*`) so ZERO prior work is lost!
# =============================================================================

PRESET_DECLARATIVE_L1_WIDGETS: List[Dict[str, Any]] = [
    {
        "plugin_id": "l1:hvac-hydronic-envelope-card",
        "title": "水侧换热温差 ΔT 与板换压降包络卡",
        "slot": "left",
        "category": "水力与防冻",
        "description": "L1 标准声明式卡片：实时展示进/出水均温、换热温差 ΔT（2.8~8.0°C）、板换最高压降（≤100kPa）与循环水泵均频",
        "manifest": {
            "kind": "l1_declarative",
            "category": "水力与防冻",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["heat_pump_units", "circulation_pumps"],
            "widgetSpec": {
                "type": "hvac-hydronic-envelope-card",
                "title": "水侧换热温差 ΔT 与板换压降包络",
                "slot": "left",
                "layout": {"x": 0, "y": 0, "w": 6, "h": 8, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["heat_pump_units", "circulation_pumps"],
                "props": {"deltaTMin": 2.8, "deltaTMax": 8.0, "dpRange": [40.0, 85.0]},
            },
        },
        "source_code": "// L1 Declarative Widget: hvac-hydronic-envelope-card\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:hvac-antifreeze-guard-card",
        "title": "板换冬季防冻裕度与乙二醇校核卡",
        "slot": "left",
        "category": "水力与防冻",
        "description": "L1 标准声明式卡片：基于手册 §8.6 乙二醇浓度-冰点曲线，校核防冻温度裕度、室外环温与冬季曲轴箱 12h 预热要求",
        "manifest": {
            "kind": "l1_declarative",
            "category": "水力与防冻",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["heat_pump_units", "env_sensor"],
            "widgetSpec": {
                "type": "hvac-antifreeze-guard-card",
                "title": "板换冬季防冻裕度与乙二醇校核",
                "slot": "left",
                "layout": {"x": 0, "y": 8, "w": 6, "h": 7, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["heat_pump_units", "env_sensor"],
                "props": {"minMarginK": 5.0},
            },
        },
        "source_code": "// L1 Declarative Widget: hvac-antifreeze-guard-card\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:compressor-refrigerant-card",
        "title": "冷媒吸排气压力与变频 IPM 诊断卡",
        "slot": "left",
        "category": "压缩机与变频",
        "description": "L1 标准声明式卡片：集中监控 R410A 涡旋压缩机最高排气温度（≤96°C）、高低压侧压力（≤4200kPa）、IPM 温升与直流母线电压",
        "manifest": {
            "kind": "l1_declarative",
            "category": "压缩机与变频",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["heat_pump_units"],
            "widgetSpec": {
                "type": "compressor-refrigerant-card",
                "title": "冷媒吸排气压力与变频 IPM 诊断",
                "slot": "left",
                "layout": {"x": 0, "y": 0, "w": 6, "h": 8, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["heat_pump_units"],
                "props": {"hpLimitKpa": 4200.0, "ipmLimitC": 98.0, "dischargeLimitC": 96.0},
            },
        },
        "source_code": "// L1 Declarative Widget: compressor-refrigerant-card\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:manual-fault-diagnostic-card",
        "title": "风冷热泵手册 §18 故障码诊断卡",
        "slot": "right",
        "category": "压缩机与变频",
        "description": "L1 标准声明式卡片：自动联查 39 类手册 §18 报警代码（SW754/RT823/VF115/WT787/WP804 等）的故障机理、处置步骤与复位寄存器",
        "manifest": {
            "kind": "l1_declarative",
            "category": "压缩机与变频",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["heat_pump_units"],
            "widgetSpec": {
                "type": "manual-fault-diagnostic-card",
                "title": "风冷热泵手册故障码诊断与复位指引",
                "slot": "right",
                "layout": {"x": 18, "y": 0, "w": 6, "h": 8, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["heat_pump_units"],
                "props": {"defaultPreviewCode": "SW754"},
            },
        },
        "source_code": "// L1 Declarative Widget: manual-fault-diagnostic-card\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:hvac-cluster-overview",
        "title": "风冷热泵主机群控总览卡",
        "slot": "right",
        "category": "群控与通讯",
        "description": "L1 标准声明式卡片：汇总在线运行台数、制冷/制热模式、群控总冷热量、平均 COP 与供回水均温",
        "manifest": {
            "kind": "l1_declarative",
            "category": "群控与通讯",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["heat_pump_units"],
            "widgetSpec": {
                "type": "hvac-cluster-overview",
                "title": "风冷热泵主机群控指标",
                "slot": "right",
                "layout": {"x": 18, "y": 0, "w": 6, "h": 6, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["heat_pump_units"],
                "props": {"showModeBadge": True},
            },
        },
        "source_code": "// L1 Declarative Widget: hvac-cluster-overview\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:load-rate-gauge",
        "title": "装机负载率圆环与最高排气监测卡",
        "slot": "right",
        "category": "压缩机与变频",
        "description": "L1 标准声明式卡片：SVG 环形仪表展示核定装机负载率百分比，并高亮追踪最高排气温度模块机与活跃告警状态",
        "manifest": {
            "kind": "l1_declarative",
            "category": "压缩机与变频",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["heat_pump_units"],
            "widgetSpec": {
                "type": "load-rate-gauge",
                "title": "装机负载率与最高排气温度",
                "slot": "right",
                "layout": {"x": 18, "y": 6, "w": 6, "h": 5, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["heat_pump_units"],
                "props": {"dischargeWarnTempC": 92.0},
            },
        },
        "source_code": "// L1 Declarative Widget: load-rate-gauge\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:power-quality-overview",
        "title": "冷热站总用电与供电对称概览卡",
        "slot": "left",
        "category": "能效与电费",
        "description": "L1 标准声明式卡片：展示冷热站总有功功率、热泵群功率、供电频率/功率因数、累计电耗及手册 §7.2 要求的三相电压不平衡度（<2%）",
        "manifest": {
            "kind": "l1_declarative",
            "category": "能效与电费",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["inlet_meter", "heat_pump_units"],
            "widgetSpec": {
                "type": "power-quality-overview",
                "title": "冷热站总用电与供电对称概览",
                "slot": "left",
                "layout": {"x": 0, "y": 0, "w": 6, "h": 7, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["inlet_meter", "heat_pump_units"],
                "props": {"showUnbalance": True, "showDemand": True},
            },
        },
        "source_code": "// L1 Declarative Widget: power-quality-overview\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:three-phase-balance-card",
        "title": "进线三相电压与电流对称度卡",
        "slot": "left",
        "category": "能效与电费",
        "description": "L1 标准声明式卡片：实时监测 L1/L2/L3 三相相电压（380V±10%）与三相运行电流对称性，预防 SW751 缺相逆相保护",
        "manifest": {
            "kind": "l1_declarative",
            "category": "能效与电费",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["inlet_meter"],
            "widgetSpec": {
                "type": "three-phase-balance-card",
                "title": "三相电压与电流对称度监测",
                "slot": "left",
                "layout": {"x": 0, "y": 8, "w": 6, "h": 7, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["inlet_meter"],
                "props": {},
            },
        },
        "source_code": "// L1 Declarative Widget: three-phase-balance-card\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:load-trend-chart",
        "title": "总负荷 vs 热泵群控功率趋势图",
        "slot": "left",
        "category": "能效与电费",
        "description": "L1 标准声明式卡片：双面积曲线实时对比冷热站总进线负荷与风冷热泵群控电功率动态走势",
        "manifest": {
            "kind": "l1_declarative",
            "category": "能效与电费",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["inlet_meter", "heat_pump_units"],
            "widgetSpec": {
                "type": "load-trend-chart",
                "title": "总负荷 vs 热泵群控功率趋势",
                "slot": "left",
                "layout": {"x": 0, "y": 14, "w": 6, "h": 6, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["inlet_meter", "heat_pump_units"],
                "props": {"maxPoints": 24},
            },
        },
        "source_code": "// L1 Declarative Widget: load-trend-chart\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:energy-breakdown-bars",
        "title": "冷热站分项用电横向分布条形卡",
        "slot": "left",
        "category": "能效与电费",
        "description": "L1 标准声明式卡片：横向对比总进线、各台风冷热泵模块机、循环水泵组及其他辅助负荷的实时电功率占比",
        "manifest": {
            "kind": "l1_declarative",
            "category": "能效与电费",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["inlet_meter", "heat_pump_units", "circulation_pumps"],
            "widgetSpec": {
                "type": "energy-breakdown-bars",
                "title": "冷热站分项用电动态分布",
                "slot": "left",
                "layout": {"x": 0, "y": 13, "w": 6, "h": 7, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["inlet_meter", "heat_pump_units", "circulation_pumps"],
                "props": {"showOtherLoad": True},
            },
        },
        "source_code": "// L1 Declarative Widget: energy-breakdown-bars\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:alarm-ticker-card",
        "title": "区域实时设备告警与一键确认复位流",
        "slot": "right",
        "category": "告警与远控",
        "description": "L1 标准声明式卡片：按严重等级（CRITICAL/MAJOR/WARNING/MINOR）滚动展示活跃设备告警，支持一键 ACK 确认与 Clear 复位",
        "manifest": {
            "kind": "l1_declarative",
            "category": "告警与远控",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["heat_pump_units", "circulation_pumps", "inlet_meter"],
            "widgetSpec": {
                "type": "alarm-ticker-card",
                "title": "区域实时设备告警",
                "slot": "right",
                "layout": {"x": 18, "y": 11, "w": 6, "h": 5, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["heat_pump_units", "circulation_pumps", "inlet_meter"],
                "props": {"maxItems": 8},
            },
        },
        "source_code": "// L1 Declarative Widget: alarm-ticker-card\nexport function render() { return ''; }\n",
    },
    {
        "plugin_id": "l1:controlled-devices-card",
        "title": "受控设备按能力动态远程控台卡",
        "slot": "right",
        "category": "告警与远控",
        "description": "L1 标准声明式卡片：自动汇聚当前区域具备远程启停、冷热切换、出水设定值调节与 40057 故障复位能力的受控设备列表",
        "manifest": {
            "kind": "l1_declarative",
            "category": "告警与远控",
            "bundleAlias": "heat_pump_declarative",
            "requiredRoles": ["heat_pump_units", "circulation_pumps"],
            "widgetSpec": {
                "type": "controlled-devices-card",
                "title": "受控设备（按能力动态控台）",
                "slot": "right",
                "layout": {"x": 18, "y": 16, "w": 6, "h": 6, "zIndex": 2},
                "dataSourceIds": [],
                "roleBindings": ["heat_pump_units", "circulation_pumps"],
                "props": {"onlyControllable": True},
            },
        },
        "source_code": "// L1 Declarative Widget: controlled-devices-card\nexport function render() { return ''; }\n",
    },
]

