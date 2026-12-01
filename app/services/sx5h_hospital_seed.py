from __future__ import annotations

import copy
import json
import math
import sqlite3
from typing import Any, Dict, List, Tuple

from app.services.heat_pump_dictionary import (
    HEAT_PUMP_MEASURE_POINTS,
    HEAT_PUMP_RPC_METHODS,
    PUMP_FAN_RPC_METHODS,
)

SX5H_SEED_VERSION = 13


SX5H_ROOF_PLANT_SPEC: Dict[str, Any] = {
    "version": "roof-plant-1",
    "building": "B10",
    "roofY": 41.81,
    "frame": {"origin": [-76.96, -64.19]},
    "plinth": {"sw": [31.09, 0.65], "ne": [45.48, 10.15], "h": 0.3},
    "module": {"size": [1.19, 2.6, 1.18], "face": "north"},
    "modules": [
        {"id": 1, "x": -32.925, "z": -66.99},
        {"id": 2, "x": -35.98, "z": -66.99},
        {"id": 3, "x": -38.79, "z": -66.99},
        {"id": 4, "x": -41.7, "z": -66.99},
        {"id": 5, "x": -44.425, "z": -66.99},
        {"id": 6, "x": -32.925, "z": -72.19},
        {"id": 7, "x": -35.98, "z": -72.19},
    ],
    "towers": [
        {"id": "CT", "x": -50.425, "z": -71.295, "size": [2.34, 5.17, 2.93], "fansN": [6.095, 8.115], "fanR": 0.92}
    ],
    "hideOld": {
        "meshes": ["fan"],
        "maskMaterials": ["metal", "slab", "glass"],
        "yAbove": 41.79,
        "rects": [[-74.6, -67.3, -71.1, -67.2], [-55.2, -31.9, -67.2, -65.45]],
    },
}

SX5H_SURROUNDING_PLAN_SPEC: Dict[str, Any] = {
    "version": "site-plan-2",
    "highlight": {"level": "strong"},
    "focusBuildings": ["B10"],
    "groundExtentM": 16000.0,
    "mountains": {
        "enabled": True,
        "segments": 256,
        "radiusM": 9500.0,
        "skirtM": 2600.0,
        "baseHeightM": 60.0,
        "westPullM": 1500.0,
        "eastPullM": 800.0,
        "westBoostM": 520.0,
        "eastBoostM": 260.0,
    },
    "outer": {
        "grid": False,
        "maxPlots": 70,
        "bands": [
            [-420.0, 90.0, 152.0, 200.0],
            [-420.0, 90.0, -160.0, -118.0],
            [132.0, 170.0, 96.0, 160.0],
        ],
        "farCityPlots": 180,
    },
    "grid": {"step": 160.0, "x0": 109.06, "z0": 123.4},
    "paving": {"minX": -85.71, "maxX": 86.06, "minZ": -98.59, "maxZ": 99.4},
    "sidewalk": 3.0,
    "mask": [-531.0, 89.06, -114.59, 102.4],
    "roads": [
        {
            "name": "学府街",
            "axis": "x",
            "c0": 102.4,
            "dir": 1,
            "from": -1500.0,
            "to": 1500.0,
            "width": 42.0,
            "gaps": [[89.06, 129.06]],
            "strips": [
                [0, 9.5, "asphalt", 2],
                [9.5, 11.5, "green"],
                [11.5, 20.5, "asphalt", 3],
                [20.5, 21.5, "median"],
                [21.5, 30.5, "asphalt", 3],
                [30.5, 32.5, "green"],
                [32.5, 42.0, "asphalt", 2],
                [42.0, 45.0, "walk"],
            ],
        },
        {
            "name": "体育路北段",
            "axis": "z",
            "c0": 89.06,
            "dir": 1,
            "from": -1500.0,
            "to": 102.4,
            "width": 40.0,
            "gaps": [[-111.59, -101.59]],
            "strips": [
                [0, 3.0, "bike"],
                [3.0, 4.5, "green"],
                [4.5, 19.0, "asphalt", 3],
                [19.0, 21.0, "green"],
                [21.0, 35.5, "asphalt", 3],
                [35.5, 37.0, "green"],
                [37.0, 40.0, "bike"],
                [40.0, 43.0, "walk"],
            ],
        },
        {
            "name": "体育路南段",
            "axis": "z",
            "c0": 89.06,
            "dir": 1,
            "from": 147.4,
            "to": 1500.0,
            "width": 40.0,
            "strips": [
                [0, 3.0, "bike"],
                [3.0, 4.5, "green"],
                [4.5, 19.0, "asphalt", 3],
                [19.0, 21.0, "green"],
                [21.0, 35.5, "asphalt", 3],
                [35.5, 37.0, "green"],
                [37.0, 40.0, "bike"],
                [40.0, 43.0, "walk"],
            ],
        },
        {
            "name": "北侧支路",
            "axis": "x",
            "c0": -101.59,
            "dir": -1,
            "from": -531.0,
            "to": 89.06,
            "width": 10.0,
            "strips": [[0, 10.0, "asphalt", 2], [10.0, 13.0, "walk"]],
        },
    ],
    "walks": [
        [-85.71, 89.06, 99.4, 102.4],
        [86.06, 89.06, -101.59, 99.4],
        [-85.71, 86.06, -101.59, -98.59],
        [-531.0, -85.71, 99.4, 102.4],
        [-531.0, -85.71, -101.59, -98.59],
    ],
    "viaduct": {
        "axis": "x",
        "zc": 123.4,
        "width": 22.0,
        "deckY": 8.5,
        "deckT": 1.4,
        "from": -577.0,
        "to": 491.0,
        "ramp": 120.0,
        "pierEvery": 30.0,
        "pierW": [1.6, 1.0],
    },
    "wall": {"x": -85.96, "z0": -101.59, "z1": 102.4, "h": 2.4, "t": 0.3},
    "residential": [
        [-129.71, -82.09, 60, 13.0, 36.2],
        [-129.71, -40.13, 60, 13.0, 34.93],
        [-129.71, 0.81, 60, 13.0, 34.26],
        [-129.71, 41.22, 60, 13.0, 31.22],
        [-129.71, 79.2, 60, 13.0, 35.37],
        [-200.71, -82.09, 42, 13.0, 18.0],
        [-200.71, -51.09, 42, 13.0, 20.18],
        [-200.71, -20.09, 42, 13.0, 18.0],
        [-200.71, 10.91, 42, 13.0, 18.53],
        [-200.71, 41.91, 42, 13.0, 18.0],
        [-200.71, 72.91, 42, 13.0, 22.45],
        [-272.71, -82.09, 54, 13.0, 31.38],
        [-272.71, -43.99, 54, 13.0, 31.4],
        [-272.71, -5.87, 54, 13.0, 34.55],
        [-272.71, 34.77, 54, 13.0, 33.54],
        [-272.71, 74.6, 54, 13.0, 34.33],
        [-350.71, -82.09, 54, 13.0, 52.24],
        [-350.71, -27.3, 54, 13.0, 59.31],
        [-350.71, 33.15, 54, 13.0, 57.7],
        [-404.71, -78.59, 22, 20.0, 18.0],
        [-404.71, -40.59, 22, 20.0, 19.67],
        [-404.71, -2.59, 22, 20.0, 18.0],
        [-404.71, 35.41, 22, 20.0, 23.56],
        [-404.71, 74.26, 22, 20.0, 23.59],
        [-452.71, -82.09, 42, 13.0, 18.0],
        [-452.71, -51.09, 42, 13.0, 19.43],
        [-452.71, -20.09, 42, 13.0, 21.62],
        [-452.71, 10.91, 42, 13.0, 18.0],
        [-452.71, 41.91, 42, 13.0, 18.0],
        [-452.71, 72.91, 42, 13.0, 18.0],
    ],
    "park": {
        "name": "学府公园",
        "outline": [
            [548.2, 92.27], [547.26, -59.68], [501.43, -60.15], [502.38, -29.1], [494.81, -1.82],
            [492.45, 15.12], [483.96, 31.58], [481.59, 56.99], [481.59, 91.79], [162.73, 92.74],
            [141.94, 88.03], [136.32, 71.78], [137.74, 26.15], [171.61, 26.82], [171.61, 17.8],
            [171.61, 6.89], [138.64, 5.71], [142.41, -114.24], [237.84, -111.89], [238.78, -199.86],
            [307.28, -199.39], [310.31, -401.91], [310.55, -450.79], [310.58, -458.11], [446.99, -445.97],
            [478.2, -411.05], [507.37, -371.08], [532.44, -328.43], [553.18, -283.51], [569.38, -236.75],
            [580.87, -188.63], [587.56, -139.61], [589.37, -90.16], [588.73, -40.96], [587.03, 92.03],
        ],
        "lakes": [
            [
                [388.89, -367.67], [400.22, -358.74], [407.78, -347.92], [416.76, -336.63], [428.57, -325.34],
                [438.96, -318.28], [452.66, -311.7], [463.53, -308.88], [476.28, -308.88], [487.62, -314.52],
                [497.54, -324.4], [507.46, -330.99], [515.02, -338.52], [523.81, -343.12], [532.44, -328.43],
                [552.65, -284.65], [551.39, -277.36], [549.98, -266.07], [547.14, -253.84], [548.08, -242.09],
                [550.92, -233.14], [551.86, -225.61], [551.86, -214.33], [555.64, -204.91], [562.73, -194.57],
                [569.34, -181.39], [571.7, -168.7], [570.28, -159.76], [565.09, -151.29], [555.64, -145.64],
                [546.19, -142.82], [540.05, -137.17], [532.5, -131.54], [523.99, -119.77], [514.54, -109.43],
                [507.46, -99.55], [501.31, -86.85], [496.12, -77.9], [490.45, -76.03], [483.37, -78.38],
                [474.39, -78.38], [463.53, -74.62], [450.77, -72.27], [440.38, -70.38], [429.98, -74.62],
                [424.79, -82.14], [423.37, -92.49], [421.48, -99.55], [415.82, -109.43], [408.73, -116.01],
                [400.7, -118.84], [401.17, -125.89], [386.99, -129.65], [373.77, -128.72], [365.27, -128.72],
                [355.82, -130.59], [347.79, -132.48], [341.65, -132.48], [335.5, -133.41], [330.78, -138.12],
                [327.47, -141.88], [327.47, -149.41], [327.95, -159.76], [331.25, -168.7], [334.09, -177.17],
                [337.4, -185.63], [341.65, -191.27], [344.48, -198.33], [344.48, -203.98], [343.54, -213.38],
                [341.18, -222.79], [337.4, -227.5], [337.4, -235.03], [339.76, -242.55], [343.06, -251.02],
                [336.92, -252.9], [347.31, -284.42], [350.15, -284.42], [352.51, -292.89], [352.98, -302.29],
                [352.98, -309.81], [348.73, -318.28], [345.43, -324.4], [344.48, -330.99], [344.01, -343.21],
                [343.54, -350.75], [343.06, -362.97], [343.06, -368.62], [350.15, -373.32], [374.24, -370.5],
            ],
            [
                [330.99, 6.09], [330.99, 10.32], [375.92, 10.32], [375.92, 4.43], [390.52, 4.43],
                [390.52, 21.1], [375.68, 21.1], [375.68, 16.36], [330.74, 16.36], [330.74, 20.59],
                [316.65, 20.59], [316.65, 6.09],
            ],
        ],
    },
}

SX5H_CAMPUS_VIEW_PRESETS: List[Dict[str, Any]] = [
    {"id": "bird", "label": "鸟瞰全景", "pos": [292.0, 168.0, 2.0], "target": [-8.0, -6.0, 2.0], "space": "model"},
    {"id": "b10", "label": "10号住院楼", "pos": [-2.0, 34.0, -18.0], "target": [-54.0, 22.0, -78.0], "space": "model"},
    {"id": "park", "label": "学府公园湖景", "pos": [104.0, 26.0, 44.0], "target": [56.0, 1.0, -6.0], "space": "model"},
    {"id": "east_gate", "label": "东门主入口", "pos": [132.0, 22.0, -45.0], "target": [68.0, 4.0, -47.0], "space": "model"},
]

SX5H_BASEMENT_VIEW_PRESETS: List[Dict[str, Any]] = [
    {"id": "overview", "label": "总览", "pos": [27.0, 18.0, 25.0], "target": [2.0, 3.2, -2.0], "space": "model"},
    {"id": "chiller", "label": "冷机房", "pos": [21.0, 5.5, -3.0], "target": [12.0, 1.4, -10.0], "space": "model"},
    {"id": "pumps", "label": "水泵区", "pos": [19.0, 4.6, 1.0], "target": [10.0, 0.6, -7.5], "space": "model"},
    {"id": "boiler", "label": "锅炉区", "pos": [9.0, 4.8, 19.0], "target": [8.5, 1.3, 9.6], "space": "model"},
    {"id": "mezzanine", "label": "屋面机组", "pos": [2.0, 17.0, -6.0], "target": [-10.5, 9.0, -11.0], "space": "model"},
    {"id": "water", "label": "水处理区", "pos": [23.0, 6.5, 15.0], "target": [14.5, 1.3, 6.2], "space": "model"},
]

PLANT_EQUIPMENT_CATEGORIES: List[Dict[str, Any]] = [
    {"id": "all", "name": "全部", "color": "#94a3b8", "icon": "◈"},
    {"id": "chiller", "name": "冷源主机", "color": "#22d3ee", "icon": "❄"},
    {"id": "module", "name": "模块机组", "color": "#38bdf8", "icon": "▦"},
    {"id": "boiler", "name": "热源锅炉", "color": "#fb923c", "icon": "🔥"},
    {"id": "pump", "name": "水泵机组", "color": "#a3e635", "icon": "⟳"},
    {"id": "cooling", "name": "冷却塔组", "color": "#818cf8", "icon": "≋"},
    {"id": "water", "name": "水处理", "color": "#2dd4bf", "icon": "◍"},
    {"id": "header", "name": "分集水器", "color": "#f472b6", "icon": "≡"},
]

SX5H_BASEMENT_PLANT_ENV: Dict[str, Any] = {
    "defaultTheme": "industrial-dark",
    "loaderSpec": {
        "style": "plant-snowflake",
        "subtitle": "DIGITAL TWIN · REAL-TIME 3D",
    },
    "equipmentCategories": copy.deepcopy(PLANT_EQUIPMENT_CATEGORIES),
    "mezzanineDecks": [
        {
            "id": "deck-modules",
            "label": "二层模块机钢结构格栅平台",
            "cx": -10.0,
            "cz": -9.5,
            "w": 10.0,
            "d": 15.0,
            "deckY": 7.93,
            "columnsX": [-15.0, -11.67, -8.33, -5.0],
            "columnsZ": [-17.0, -13.25, -9.5, -5.75, -2.0],
        },
        {
            "id": "deck-towers",
            "label": "二层冷却塔钢结构格栅平台",
            "cx": -8.5,
            "cz": -21.0,
            "w": 7.0,
            "d": 4.0,
            "deckY": 7.93,
            "columnsX": [-12.0, -8.5, -5.0],
            "columnsZ": [-23.0, -21.0, -19.0],
        },
    ],
    "pipeColorRules": [
        {"medium": "chilled_return", "label": "冷冻水回水管", "spec": "12 ℃ · DN350~DN600", "hex": "#7CB3DD", "prefixes": ["L-101", "L-102", "L-103", "L-104", "L-105", "L-106", "L-158", "L-159", "L-160"]},
        {"medium": "chilled_supply", "label": "冷冻水供水管", "spec": "7 ℃ · DN350~DN600", "hex": "#3E7CA6", "prefixes": ["L-107", "L-108", "L-109", "L-110", "L-111", "L-112", "L-113", "L-114", "L-138", "L-140", "L-142", "L-143", "L-144", "L-145"]},
        {"medium": "heating_water", "label": "采暖热水供回水管", "spec": "70/50 ℃ · DN250~DN400", "hex": "#C8312C", "prefixes": ["L-115", "L-116", "L-117", "L-118", "L-119", "L-120", "L-121", "L-122", "L-123", "L-139"]},
        {"medium": "cooling_water", "label": "冷却水循环管", "spec": "32/37 ℃ · DN350~DN500", "hex": "#1F9A4C", "prefixes": ["L-124", "L-125", "L-126", "L-127", "L-128", "L-129", "L-130", "L-131", "L-141", "L-146", "L-147", "L-148", "L-149", "L-150", "L-151", "L-152", "L-153", "L-154", "L-155", "L-156", "L-157"]},
        {"medium": "exhaust_aux", "label": "锅炉排烟及辅管", "spec": "低氮冷凝烟道 · SUS304", "hex": "#A4ADB4", "prefixes": ["L-132", "L-133", "L-134"]},
        {"medium": "fuel_oil", "label": "燃气及补水辅管", "spec": "市政燃气 / 软化补水", "hex": "#8A5A2F", "prefixes": ["L-135", "L-136", "L-137"]},
    ],
    "flowLoops": [
        {
            "id": "loop-chilled",
            "name": "冷冻水一次/二次供回水环路",
            "color": "#3E7CA6",
            "route": "集水器 → 冷冻水泵(1#~3#) → 900RT磁悬浮主机 / 屋面模块机组 → 分水器 → 10号住院楼立管",
        },
        {
            "id": "loop-cooling",
            "name": "冷却水散热循环环路",
            "color": "#1F9A4C",
            "route": "900RT磁悬浮冷凝器 → 冷却塔泵(1#~3#) → 屋面方形横流冷却塔(1#~2#) → 冷凝器回水",
        },
        {
            "id": "loop-heating",
            "name": "冬季采暖与生活热水环路",
            "color": "#C8312C",
            "route": "低氮真空锅炉(1#~2#) / 热泵制热 → 锅炉循环泵(1#~3#) → 板式换热与分集水器 → 病房采暖立管",
        },
        {
            "id": "loop-makeup",
            "name": "全自动软化定压补水与加药环路",
            "color": "#2dd4bf",
            "route": "市政原水 → 全自动软化水设备 → SUS304水箱 → 真空脱气定压补水装置 / 三路靶向加药 → 系统回水母管",
        },
    ],
    "proceduralLayout": {
        "bounds": [-14.3, 0.0, -22.17, 18.65, 14.09, 22.23],
        "equipment": [
            ["900冷吨", "900冷吨离心机", "chiller", [12.13, 1.34, -12.0], [2.03, 2.67, 4.15], [0.16, 0.52, 0.68, 1.0]],
            ["300KW", "模块机 1#", "module", [-7.8, 8.59, -3.5], [2.6, 1.18, 1.19], [0.22, 0.58, 0.78, 1.0]],
            ["模块机2", "模块机 2#", "module", [-7.8, 8.59, -6.76], [2.6, 1.18, 1.19], [0.22, 0.58, 0.78, 1.0]],
            ["模块机3", "模块机 3#", "module", [-13.0, 8.59, -3.5], [2.6, 1.18, 1.19], [0.22, 0.58, 0.78, 1.0]],
            ["模块机4", "模块机 4#", "module", [-13.0, 8.59, -6.55], [2.6, 1.18, 1.19], [0.22, 0.58, 0.78, 1.0]],
            ["模块机5", "模块机 5#", "module", [-13.0, 8.59, -9.36], [2.6, 1.18, 1.19], [0.22, 0.58, 0.78, 1.0]],
            ["模块机6", "模块机 6#", "module", [-13.0, 8.59, -12.28], [2.6, 1.18, 1.19], [0.22, 0.58, 0.78, 1.0]],
            ["模块机7", "模块机 7#", "module", [-13.0, 8.59, -15.0], [2.6, 1.18, 1.19], [0.22, 0.58, 0.78, 1.0]],
            ["低氮真空锅炉", "真空锅炉 1#", "boiler", [3.21, 1.05, 9.88], [5.5, 2.1, 2.2], [0.76, 0.36, 0.16, 1.0]],
            ["低氮真空锅炉_2", "真空锅炉 2#", "boiler", [13.29, 1.05, 9.88], [5.5, 2.1, 2.2], [0.76, 0.36, 0.16, 1.0]],
            ["冷冻水泵", "冷冻水泵 1#", "pump", [15.0, 0.32, -5.28], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["冷冻水泵_2", "冷冻水泵 2#", "pump", [13.59, 0.32, -5.28], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["冷冻水泵_3", "冷冻水泵 3#", "pump", [12.13, 0.32, -5.28], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["冷却塔泵", "冷却水泵 1#", "pump", [9.47, 0.32, -12.0], [1.3, 0.65, 0.55], [0.20, 0.62, 0.36, 1.0]],
            ["冷却塔泵_2", "冷却水泵 2#", "pump", [9.47, 0.32, -10.55], [1.3, 0.65, 0.55], [0.20, 0.62, 0.36, 1.0]],
            ["冷却塔泵_3", "冷却水泵 3#", "pump", [9.47, 0.32, -9.0], [1.3, 0.65, 0.55], [0.20, 0.62, 0.36, 1.0]],
            ["模块机泵", "模块机泵 1#", "pump", [3.45, 0.32, -5.65], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["模块机泵_2", "模块机泵 2#", "pump", [1.27, 0.32, -5.65], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["模块机泵_3", "模块机泵 3#", "pump", [-0.72, 0.32, -5.65], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["锅炉泵", "锅炉泵 1#", "pump", [-1.0, 0.32, -2.08], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["锅炉泵_2", "锅炉泵 2#", "pump", [0.78, 0.32, -2.08], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["锅炉泵_3", "锅炉泵 3#", "pump", [2.52, 0.32, -2.08], [0.55, 0.65, 1.3], [0.20, 0.62, 0.36, 1.0]],
            ["冷却塔", "冷却塔 1#", "cooling", [-9.7, 9.47, -21.0], [3.15, 2.93, 2.33], [0.32, 0.46, 0.76, 1.0]],
            ["冷却塔_2", "冷却塔 2#", "cooling", [-7.69, 9.47, -21.0], [3.15, 2.93, 2.33], [0.32, 0.46, 0.76, 1.0]],
            ["软化水设备", "软化水设备", "water", [18.0, 0.94, 6.2], [1.3, 1.88, 2.4], [0.22, 0.64, 0.60, 1.0]],
            ["定压补水装置", "定压补水", "water", [10.31, 1.32, 6.18], [4.19, 2.65, 2.37], [0.22, 0.64, 0.60, 1.0]],
            ["不锈钢水箱", "不锈钢水箱", "water", [14.43, 1.38, 6.13], [2.23, 2.75, 2.83], [0.64, 0.70, 0.76, 1.0]],
            ["锅炉加药", "锅炉加药", "water", [7.0, 0.72, 1.0], [2.0, 1.45, 1.09], [0.28, 0.56, 0.64, 1.0]],
            ["磁悬浮加药", "磁悬浮加药", "water", [7.0, 0.72, 3.37], [2.0, 1.45, 1.09], [0.28, 0.56, 0.64, 1.0]],
            ["模块机加药", "模块机加药", "water", [7.0, 0.72, 5.64], [2.0, 1.45, 1.09], [0.28, 0.56, 0.64, 1.0]],
            ["集水器", "集水器", "header", [-0.26, 0.67, 7.19], [3.62, 1.35, 0.71], [0.46, 0.52, 0.60, 1.0]],
            ["分水器", "分水器", "header", [-2.42, 0.67, 4.0], [0.71, 1.35, 3.62], [0.46, 0.52, 0.60, 1.0]],
        ],
        "pipes": [
            ["L-108-1", "#3E7CA6", "chilled_supply", [[12.1, 2.2, -10.0], [12.1, 2.2, 4.0], [-2.4, 2.2, 4.0]]],
            ["L-101-1", "#7CB3DD", "chilled_return", [[-0.2, 2.5, 7.2], [13.5, 2.5, 7.2], [13.5, 2.5, -5.3], [12.1, 2.5, -10.0]]],
            ["L-115-1", "#C8312C", "heating_water", [[3.2, 2.4, 9.8], [-2.4, 2.4, 9.8], [-2.4, 2.4, 4.5]]],
            ["L-124-1", "#1F9A4C", "cooling_water", [[11.2, 2.8, -12.0], [9.5, 2.8, -12.0], [-8.6, 9.2, -21.0]]],
        ],
    },
}


def _build_sx5h_basement_32_equipment_catalog() -> List[Dict[str, Any]]:
    """
    Exact 32 basement & roof-platform equipment items aligned 1:1 with `sx5h_basement_plant.glb`
    and 150 `10hao` engineering specifications, stored declaratively as `DEVICE` entities + `SERVER_SCOPE` `techSpec`.
    """
    items: List[Dict[str, Any]] = [
        # 1. 冷源主机 (1)
        {
            "id": "dev-sx5h-mag-001",
            "nodeName": "900冷吨",
            "name": "磁悬浮变频离心式冷水机组",
            "shortName": "900RT 磁悬浮主机",
            "profileId": "dp-chiller",
            "deviceType": "HVAC_HEAT_PUMP",
            "role": "heat_pump_units",
            "initialStatus": "running",
            "ratedCoolingKw": 3164.0,
            "techSpec": {
                "category": "chiller",
                "categoryName": "冷源主机",
                "categoryColor": "#22d3ee",
                "categoryIcon": "❄",
                "shortName": "900RT 磁悬浮主机",
                "modelSpec": "900冷吨 · 磁悬浮变频双机头",
                "desc": "承担五院夏季基荷供冷主力，无油磁悬浮轴承 + 变频双级压缩，部分负荷 IPLV 达 9.80，杜绝油路衰减。",
                "params": [
                    ["额定制冷量", "900 RT (≈3164 kW)"],
                    ["冷冻水进/出水", "12 / 7 ℃ · 545 m³/h"],
                    ["冷却水进/出水", "32 / 37 ℃ · 660 m³/h"],
                    ["满载性能系数 COP", "6.30 W/W"],
                    ["综合部分负荷 IPLV", "9.80 W/W"],
                    ["压缩机形式", "磁悬浮无油离心 · 双机头"],
                    ["负荷调节范围", "25 ~ 100 % 无级变频"],
                    ["环保冷媒 / 噪声", "R134a / ≤78 dB(A)"],
                ],
                "metricDefs": [
                    {"key": "load_rate", "label": "负荷率", "unit": "%", "max": 100},
                    {"key": "water_out_temp", "label": "冷冻出水", "unit": "℃", "max": 20},
                    {"key": "water_in_temp", "label": "冷冻回水", "unit": "℃", "max": 25},
                    {"key": "power_total", "label": "实时功率", "unit": "kW", "max": 600},
                    {"key": "cop", "label": "实时 COP", "unit": "", "max": 10},
                ],
            },
        },
    ]

    # 2. 模块机组 (7)
    for idx in range(1, 8):
        node_nm = "300KW" if idx == 1 else f"模块机{idx}"
        init_st = "standby" if idx == 5 else ("idle" if idx == 7 else "running")
        items.append({
            "id": f"dev-sx5h-mod-00{idx}",
            "nodeName": node_nm,
            "name": f"风冷涡旋热泵模块机 {idx}#",
            "shortName": f"模块机 {idx}#",
            "profileId": "dp-chiller",
            "deviceType": "HVAC_HEAT_PUMP",
            "role": "heat_pump_units",
            "initialStatus": init_st,
            "ratedCoolingKw": 300.0,
            "techSpec": {
                "category": "module",
                "categoryName": "模块机组",
                "categoryColor": "#38bdf8",
                "categoryIcon": "▦",
                "shortName": f"模块机 {idx}#",
                "modelSpec": "300kW · 低温强热风冷模块",
                "desc": f"布置于 10 号住院楼屋面钢结构平台（{idx}# 机位），承担过渡季调峰与冬季低温空气源热泵采暖。",
                "params": [
                    ["额定制冷 / 制热量", "300 kW / 320 kW"],
                    ["额定输入电功率", "96.0 kW"],
                    ["额定循环水流量", "52.0 m³/h"],
                    ["风机配置", "顶出风低噪轴流风机 × 3"],
                    ["水侧换热器压降", "45 ~ 75 kPa"],
                    ["防冻乙二醇浓度", "25 % (冰点 -12 ℃)"],
                    ["环境运行包络", "-20 ~ +46 ℃"],
                ],
                "metricDefs": [
                    {"key": "load_rate", "label": "加载率", "unit": "%", "max": 100},
                    {"key": "water_out_temp", "label": "出水温度", "unit": "℃", "max": 25},
                    {"key": "water_delta_t_c", "label": "换热温差 ΔT", "unit": "℃", "max": 10},
                    {"key": "power_total", "label": "输入功率", "unit": "kW", "max": 120},
                ],
            },
        })

    # 3. 热源锅炉 (2)
    for idx in (1, 2):
        node_nm = "低氮真空锅炉" if idx == 1 else "低氮真空锅炉_2"
        items.append({
            "id": f"dev-sx5h-boiler-00{idx}",
            "nodeName": node_nm,
            "name": f"{idx}# 全预混低氮真空热水锅炉",
            "shortName": f"低氮锅炉 {idx}#",
            "profileId": "dp-chiller",
            "deviceType": "HVAC_HEAT_PUMP",
            "role": "heat_pump_units",
            "initialStatus": "running" if idx == 1 else "standby",
            "ratedCoolingKw": 2100.0,
            "techSpec": {
                "category": "boiler",
                "categoryName": "热源锅炉",
                "categoryColor": "#fb923c",
                "categoryIcon": "🔥",
                "shortName": f"低氮锅炉 {idx}#",
                "modelSpec": "2.1 MW · 超低氮真空相变",
                "desc": "负压真空腔体相变换热，本体绝无正压爆炸隐患，全预混表面燃烧技术满足太原市区 NOx ≤30 mg/m³ 严苛环保标准。",
                "params": [
                    ["额定产热量", "2.1 MW (180×10⁴ kcal/h)"],
                    ["采暖供 / 回水温度", "70 / 50 ℃"],
                    ["额定循环流量", "90 m³/h"],
                    ["设计热效率", "≥ 94.5 % (冷凝回收)"],
                    ["氮氧化物排放", "NOx ≤ 30 mg/m³"],
                    ["腔体工作压力", "-0.02 ~ -0.08 MPa (负压真空)"],
                ],
                "metricDefs": [
                    {"key": "load_rate", "label": "燃烧负荷", "unit": "%", "max": 100},
                    {"key": "water_out_temp", "label": "热水出水", "unit": "℃", "max": 85},
                    {"key": "water_in_temp", "label": "热水回水", "unit": "℃", "max": 85},
                    {"key": "power_total", "label": "辅机折算功率", "unit": "kW", "max": 650},
                ],
            },
        })

    # 4. 水泵机组 (12: 冷冻泵×3, 冷却泵×3, 模块泵×3, 锅炉泵×3)
    pump_groups = [
        ("chwp", "冷冻水泵", ["冷冻水泵", "冷冻水泵_2", "冷冻水泵_3"], 560.0, 32.0, 75.0, "驱动 900RT 磁悬浮主机冷冻水一次主环路输配", [True, True, True]),
        ("cwp", "冷却水泵", ["冷却塔泵", "冷却塔泵_2", "冷却塔泵_3"], 680.0, 28.0, 75.0, "驱动地下冷凝器至屋面横流冷却塔散热水循环", [True, True, True]),
        ("mpp", "模块机泵", ["模块机泵", "模块机泵_2", "模块机泵_3"], 180.0, 24.0, 18.5, "驱动屋面 7 台风冷模块机组独立水力环路（两用一备）", [True, False, True]),
        ("bp", "锅炉循环泵", ["锅炉泵", "锅炉泵_2", "锅炉泵_3"], 200.0, 26.0, 22.0, "耐高温机械密封热水循环泵，服务冬季采暖与医用热交换（耐温 ≤95℃）", [True, True, False]),
    ]
    for prefix, grp_lbl, node_list, flow_v, head_v, kw_v, desc_txt, run_flags in pump_groups:
        for i_p, (nd_nm, r_flag) in enumerate(zip(node_list, run_flags), start=1):
            items.append({
                "id": f"dev-sx5h-{prefix}-00{i_p}",
                "nodeName": nd_nm,
                "name": f"{grp_lbl} {i_p}#",
                "shortName": f"{grp_lbl} {i_p}#",
                "profileId": "dp-inv",
                "deviceType": "HVAC_PUMP",
                "role": "circulation_pumps",
                "initialStatus": "running" if r_flag else "standby",
                "ratedFlowM3h": flow_v,
                "ratedHeadM": head_v,
                "ratedPowerKw": kw_v,
                "techSpec": {
                    "category": "pump",
                    "categoryName": "水泵机组",
                    "categoryColor": "#a3e635",
                    "categoryIcon": "⟳",
                    "shortName": f"{grp_lbl} {i_p}#",
                    "modelSpec": f"{int(flow_v)}m³/h · H={int(head_v)}m · {kw_v:g}kW",
                    "desc": desc_txt,
                    "params": [
                        ["额定流量", f"{int(flow_v)} m³/h"],
                        ["额定扬程", f"{int(head_v)} m"],
                        ["配套电机功率", f"{kw_v:g} kW (IE4 高效变频)"],
                        ["额定转速", "1480 r/min"],
                        ["变频调速范围", "30 ~ 50 Hz"],
                        ["最高允许介质温度", "≤ 95 ℃" if prefix == "bp" else "≤ 60 ℃"],
                    ],
                    "metricDefs": [
                        {"key": "pump_freq", "label": "运行频率", "unit": "Hz", "max": 50},
                        {"key": "pv_power_kw", "label": "电机功率", "unit": "kW", "max": max(30, kw_v * 1.1)},
                        {"key": "flow_m3h", "label": "实时流量", "unit": "m³/h", "max": flow_v * 1.15},
                        {"key": "inverter_temp_c", "label": "变频器温度", "unit": "℃", "max": 85},
                    ],
                },
            })

    # 5. 冷却塔组 (2)
    for idx, nd_nm in ((1, "冷却塔"), (2, "冷却塔_2")):
        items.append({
            "id": f"dev-sx5h-ct-00{idx}",
            "nodeName": nd_nm,
            "name": f"方形横流超低噪冷却塔 {idx}#",
            "shortName": f"冷却塔 {idx}#",
            "profileId": "dp-inv",
            "deviceType": "HVAC_FAN",
            "role": "terminal_fans",
            "initialStatus": "running",
            "ratedFlowM3h": 700.0,
            "ratedPowerKw": 11.0,
            "techSpec": {
                "category": "cooling",
                "categoryName": "冷却塔组",
                "categoryColor": "#818cf8",
                "categoryIcon": "≋",
                "shortName": f"冷却塔 {idx}#",
                "modelSpec": "700m³/h · 超低噪横流式",
                "desc": "服务于 900RT 磁悬浮离心机水冷散热，配备 Φ2.4m 大弦长铝合金宽叶变频风机与收水器，照顾住院病房夜间静音要求。",
                "params": [
                    ["额定冷却水量", "700 m³/h"],
                    ["进 / 出塔水温", "37 / 32 ℃ (湿球 28 ℃)"],
                    ["设计逼近度", "4.0 ℃"],
                    ["风机叶轮直径", "Φ 2400 mm"],
                    ["风机电机功率", "11.0 kW 变频直驱"],
                    ["飘水损失率", "≤ 0.001 %"],
                ],
                "metricDefs": [
                    {"key": "fan_freq_hz", "label": "风机频率", "unit": "Hz", "max": 50},
                    {"key": "ess_power_kw", "label": "风机功率", "unit": "kW", "max": 15},
                    {"key": "water_in_temp", "label": "进塔水温", "unit": "℃", "max": 45},
                    {"key": "water_out_temp", "label": "出塔水温", "unit": "℃", "max": 40},
                ],
            },
        })

    # 6. 水处理 (6)
    water_specs = [
        (
            "dev-sx5h-wt-softener",
            "软化水设备",
            "全自动双罐软化水设备",
            "软化水装置",
            "15m³/h · 双罐流量再生",
            "采用强酸性钠离子交换树脂双罐一用一备自动切换再生，从源头杜绝真空锅炉与板式换热器结垢。",
            [["额定产水量", "15 m³/h"], ["树脂罐规格", "Φ1000 × 1800 mm × 2"], ["出水残余硬度", "≤ 0.03 mmol/L"], ["工作压力", "0.20 ~ 0.50 MPa"]],
            [{"key": "water_hardness_mmol", "label": "出水硬度", "unit": "mmol/L", "max": 0.1}, {"key": "vessel_pressure_mpa", "label": "供水压力", "unit": "MPa", "max": 0.6}],
        ),
        (
            "dev-sx5h-wt-vessel",
            "定压补水装置",
            "真空脱气变频定压补水装置",
            "定压补水机组",
            "1000L · 0.35MPa 恒压脱气",
            "维持 10 号住院楼 42.2m 水系统静压稳定在 0.35 MPa，并持续析出循环水游离氧防止管网气阻氧蚀。",
            [["隔膜气压罐容积", "1000 L"], ["定压整定值", "0.35 MPa"], ["额定补水流量", "12 m³/h · 扬程 50 m"], ["补水泵功率", "2 × 4.0 kW"]],
            [{"key": "vessel_pressure_mpa", "label": "系统定压", "unit": "MPa", "max": 0.6}, {"key": "tank_level_pct", "label": "缓冲容量", "unit": "%", "max": 100}],
        ),
        (
            "dev-sx5h-wt-tank",
            "不锈钢水箱",
            "SUS304 食品级不锈钢软水箱",
            "不锈钢软水箱",
            "10m³ · SUS304 模压拼装",
            "储存合格除盐软化水，配备超声波液位变送器与高低液位浮球双重联锁保护。",
            [["有效容积", "10.0 m³"], ["箱体材质", "食品级 SUS304 不锈钢"], ["外形尺寸", "2200 × 2800 × 2750 mm"], ["液位低限联锁", "≤ 20 % 停补水泵"]],
            [{"key": "tank_level_pct", "label": "水箱液位", "unit": "%", "max": 100}, {"key": "water_hardness_mmol", "label": "储水硬度", "unit": "mmol/L", "max": 0.1}],
        ),
        (
            "dev-sx5h-wt-bdose",
            "锅炉加药",
            "锅炉系统自动阻垢缓蚀加药装置",
            "锅炉加药装置",
            "2×100L · 计量泵自动投加",
            "针对采暖热水闭式环路自动维持弱碱性 pH 与除氧剂浓度，延长真空锅炉换热管束寿命。",
            [["溶药箱容积", "2 × 100 L (PE 耐腐)"], ["计量泵流量", "0 ~ 9.0 L/h 无级调节"], ["最高投加背压", "1.0 MPa"], ["联锁信号", "与锅炉循环泵同步投切"]],
            [{"key": "dosing_rate_lh", "label": "加药速率", "unit": "L/h", "max": 10}, {"key": "tank_level_pct", "label": "药箱液位", "unit": "%", "max": 100}],
        ),
        (
            "dev-sx5h-wt-mdose",
            "磁悬浮加药",
            "磁悬浮冷机水系统水质稳定加药装置",
            "磁悬浮加药",
            "2×100L · ORP/电导率联锁",
            "在线监测冷却/冷冻水质电导率自动投加杀菌灭藻剂与铜管缓蚀剂，确保磁悬浮冷凝器零生物粘泥附着。",
            [["溶药箱容积", "2 × 100 L"], ["计量泵流量", "0 ~ 9.0 L/h"], ["电导率排污上限", "≤ 1800 μS/cm"], ["药剂类型", "有机膦阻垢剂 + 非氧化杀菌剂"]],
            [{"key": "dosing_rate_lh", "label": "加药速率", "unit": "L/h", "max": 10}, {"key": "tank_level_pct", "label": "药箱液位", "unit": "%", "max": 100}],
        ),
        (
            "dev-sx5h-wt-pdose",
            "模块机加药",
            "屋面模块机乙二醇防冻缓蚀加药装置",
            "模块机加药",
            "2×100L · 防冻缓蚀投加",
            "定期补充乙二醇水系统专用钼酸盐复合缓蚀剂，防止乙二醇酸化腐蚀屋面模块机钎焊板式换热器。",
            [["溶药箱容积", "2 × 100 L"], ["计量泵流量", "0 ~ 9.0 L/h"], ["防冻液冰点控制", "-12 ℃ (25% 乙二醇)"], ["pH 控制区间", "8.0 ~ 9.5"]],
            [{"key": "dosing_rate_lh", "label": "加药速率", "unit": "L/h", "max": 10}, {"key": "tank_level_pct", "label": "药箱液位", "unit": "%", "max": 100}],
        ),
    ]
    for wid, wnode, wname, wshort, wspec, wdesc, wparams, wmetrics in water_specs:
        items.append({
            "id": wid,
            "nodeName": wnode,
            "name": wname,
            "shortName": wshort,
            "profileId": "dp-plc",
            "deviceType": "PLC_CONTROLLER",
            "role": "plc_controllers",
            "initialStatus": "running",
            "techSpec": {
                "category": "water",
                "categoryName": "水处理",
                "categoryColor": "#2dd4bf",
                "categoryIcon": "◍",
                "shortName": wshort,
                "modelSpec": wspec,
                "desc": wdesc,
                "params": wparams,
                "metricDefs": wmetrics,
            },
        })

    # 7. 分集水器 (2)
    header_specs = [
        (
            "dev-sx5h-hdr-collector",
            "集水器",
            "DN600 地下机房总回水集水器",
            "DN600 总集水器",
            "DN600 · L=3600mm · 1.0MPa",
            "汇集 10 号住院楼、门诊楼、手术医技楼各分区空调回水，配备远传温度压力变送器与底部定期排污阀。",
            [["筒体公称直径", "DN600 (无缝钢管)"], ["筒体总长", "3600 mm"], ["设计承压等级", "PN 1.0 MPa"], ["接管回路数", "6 路分区回水 + 平衡旁通"], ["保温结构", "50 mm 橡塑绝热 + 铝皮护壳"]],
        ),
        (
            "dev-sx5h-hdr-distributor",
            "分水器",
            "DN600 地下机房总供水分水器",
            "DN600 总分水器",
            "DN600 · L=3600mm · 1.0MPa",
            "将冷热源产出的 7℃ 冷冻水或采暖热水按病房、手术洁净区、门诊医技区独立计量回路精准分配。",
            [["筒体公称直径", "DN600 (无缝钢管)"], ["筒体总长", "3600 mm"], ["设计承压等级", "PN 1.0 MPa"], ["接管回路数", "6 路独立电动调节供水支路"], ["压差旁通整定", "ΔP = 0.12 MPa 自动泄压"]],
        ),
    ]
    for hid, hnode, hname, hshort, hspec, hdesc, hparams in header_specs:
        items.append({
            "id": hid,
            "nodeName": hnode,
            "name": hname,
            "shortName": hshort,
            "profileId": "dp-plc",
            "deviceType": "PLC_CONTROLLER",
            "role": "plc_controllers",
            "initialStatus": "running",
            "techSpec": {
                "category": "header",
                "categoryName": "分集水器",
                "categoryColor": "#f472b6",
                "categoryIcon": "≡",
                "shortName": hshort,
                "modelSpec": hspec,
                "desc": hdesc,
                "params": hparams,
                "metricDefs": [
                    {"key": "header_temp_c", "label": "母管水温", "unit": "℃", "max": 60},
                    {"key": "header_pressure_mpa", "label": "母管压力", "unit": "MPa", "max": 1.0},
                ],
            },
        })

    return items


SX5H_BASEMENT_32_EQUIPMENT: List[Dict[str, Any]] = _build_sx5h_basement_32_equipment_catalog()


def _seed_tianjiao_device_tech_specs(conn: sqlite3.Connection, ts: int, upsert_attr_fn: Any) -> None:
    """Populate `techSpec` on `customer-001` (`天骄科技园`) devices so L0 equipment directory & tech table work uniformly across ALL sites."""
    for idx in range(1, 10):
        did = f"dev-chiller-00{idx}"
        upsert_attr_fn(
            conn,
            "DEVICE",
            did,
            "SERVER_SCOPE",
            "techSpec",
            {
                "category": "module",
                "categoryName": "模块机组",
                "categoryColor": "#38bdf8",
                "categoryIcon": "▦",
                "shortName": f"模块机 {idx}#",
                "modelSpec": "130kW · 30RBRQ变频涡旋热泵",
                "desc": f"天骄科技园室外集中冷热站 {idx}# 全直流变频涡旋风冷热泵机组（9# 为群控轮值备用机）。",
                "params": [
                    ["额定制冷 / 制热量", "130 kW / 138 kW"],
                    ["额定输入功率", "42.0 kW"],
                    ["额定水流量 / 压降", "22.0 m³/h / 45 kPa"],
                    ["顶部轴流风机", "双轴流变频风机 (2 × 20000 m³/h)"],
                    ["环保冷媒 / 防冻配比", "R410A / 20% 乙二醇"],
                    ["通讯协议", f"Modbus RTU 从站 #{idx}"],
                ],
                "metricDefs": [
                    {"key": "load_rate", "label": "加载容量", "unit": "%", "max": 100},
                    {"key": "water_out_temp", "label": "出水温度", "unit": "℃", "max": 25},
                    {"key": "discharge_temp_c", "label": "排气温度", "unit": "℃", "max": 100},
                    {"key": "power_total", "label": "输入功率", "unit": "kW", "max": 55},
                ],
            },
            ts,
        )
    for idx in (1, 2):
        did = f"dev-inv-00{idx}"
        upsert_attr_fn(
            conn,
            "DEVICE",
            did,
            "SERVER_SCOPE",
            "techSpec",
            {
                "category": "pump",
                "categoryName": "水泵机组",
                "categoryColor": "#a3e635",
                "categoryIcon": "⟳",
                "shortName": f"离心循环泵 {idx}#",
                "modelSpec": "200m³/h · H=32m · 22kW",
                "desc": f"天骄科技园水力输配模块站 {idx}# 立式管道变频离心泵，与主管蝶阀联锁投切。",
                "params": [
                    ["额定流量 / 扬程", "200 m³/h / 32 m"],
                    ["额定功率 / 转速", "22.0 kW / 1450 rpm"],
                    ["控制方式", "压差闭环变频调速"],
                ],
                "metricDefs": [
                    {"key": "pump_freq", "label": "运行频率", "unit": "Hz", "max": 50},
                    {"key": "pv_power_kw", "label": "运行功率", "unit": "kW", "max": 25},
                    {"key": "inverter_temp_c", "label": "电机温度", "unit": "℃", "max": 80},
                ],
            },
            ts,
        )


def seed_tianjiao_rename_and_sx5h_hospital_scenes(
    conn: sqlite3.Connection,
    ts: int,
    upsert_attr_fn: Any,
    split_typed_value_fn: Any,
    campus_widgets: List[Dict[str, Any]],
    chiller_widgets: List[Dict[str, Any]],
    standard_interfaces: List[Dict[str, Any]],
) -> None:
    """
    1. Rename `customer-001` (`asset-park-001`, `inst-sx5h-campus`, `inst-sx5h-chiller`) to 「天骄科技园」 + add geo & `techSpec` attrs.
    2. Provision `customer-002` 「山西省第五人民医院」 with full 3-layer asset hierarchy, **36 site devices** (all 32 basement/roof plant
       equipment across 7 categories + 2 PLCs + 1 inlet meter + 1 weather station), Taiyuan astronomical coordinates, and two 100% declarative pure-GLB 3D scenes:
       - `inst-sx5h-hospital`: 山西省第五人民医院 · 全院区总览 (`/models/sx5h_real_campus.glb` + declarative `campusEnv` & `floorSliceEnabled`)
       - `inst-sx5h-basement`: 山西省第五人民医院 · 10号楼地下冷热源机房 (`/models/sx5h_basement_plant.glb` + declarative `plantEnv`)
    """
    # ==========================================================================
    # Part 1: Rename Customer-001 & its Site/Scenes to 「天骄科技园」 + Geo & TechSpec
    # ==========================================================================
    conn.execute(
        "UPDATE customer SET title = ?, additional_info = ? WHERE id = 'customer-001'",
        (
            "天骄科技园",
            json.dumps(
                {
                    "industry": "科技园区集中冷热源与智慧水力输配",
                    "address": "山西转型综改示范区天骄科技园",
                    "defaultTopologyId": "inst-sx5h-campus",
                },
                ensure_ascii=False,
            ),
        ),
    )
    conn.executemany(
        "UPDATE asset SET name = ?, label = ? WHERE id = ?",
        [
            ("天骄科技园", "天骄科技园", "asset-park-001"),
            ("研发与总部办公空调区", "研发与总部办公空调区", "asset-pv-001"),
            ("用能区域·天骄科技园", "用能区域·天骄", "grp-site-area-001"),
            ("用能区域-研发孵化区·天骄", "研发孵化用能区", "asset-area-inpatient"),
            ("用能区域-总部办公区·天骄", "总部办公用能区", "asset-area-outpatient"),
            ("用能区域-冷热源动力区·天骄", "冷热源与后勤保障区", "asset-area-logistics"),
            ("空间位置·天骄科技园", "空间位置·天骄", "grp-site-space-001"),
            ("用能分项·天骄科技园", "冷热与配电分项·天骄", "grp-site-item-001"),
            ("用能分项-冷热源主机动力·天骄", "冷热源主机动力分项", "asset-item-heatpump"),
            ("用能分项-二次水力输配·天骄", "二次水力输配分项", "asset-item-hydronic"),
            ("用能分项-总进线配电计量·天骄", "总进线配电计量分项", "asset-item-inlet"),
        ],
    )
    upsert_attr_fn(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "address", "山西转型综改示范区天骄科技园", ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "latitude", 37.7625, ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "longitude", 112.5830, ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "city", "太原综改区", ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "timezone", "Asia/Shanghai", ts)
    _seed_tianjiao_device_tech_specs(conn, ts, upsert_attr_fn)

    conn.execute("DELETE FROM dashboard_code_override WHERE dashboard_id NOT IN (SELECT id FROM dashboard)")
    for inst_id, new_title, new_desc, region_lbl in (
        (
            "inst-sx5h-campus",
            "天骄科技园 · 园区冷热源总览",
            "天骄科技园全园区冷热源总览与室外供回水管网三维监控大屏。",
            "天骄科技园",
        ),
        (
            "inst-sx5h-chiller",
            "天骄科技园 · 风冷热泵冷热机柜组",
            "天骄科技园风冷热泵冷热机柜组三维孪生大屏（tianjiao.glb · 1#~9# 模块机、离心泵、PLC 柜与管道水流全量绑定）。",
            "风冷热泵冷热机柜组",
        ),
    ):
        r0 = conn.execute("SELECT title, configuration FROM dashboard WHERE id = ?", (inst_id,)).fetchone()
        if r0:
            cfg0 = json.loads(r0["configuration"] or "{}")
            cur_site_nm = str((cfg0.get("scope") or {}).get("siteName") or "")
            legacy_alias = "\u67d0\u4e09\u7532\u533b\u9662"
            if any(k in (r0["title"] or "") or k in cur_site_nm for k in ("山西省第五人民医院", legacy_alias)):
                cfg0.setdefault("meta", {})["name"] = new_title
                cfg0["meta"]["description"] = new_desc
                if isinstance(cfg0.get("scope"), dict):
                    cfg0["scope"]["siteName"] = "天骄科技园"
                    cfg0["scope"]["regionLabel"] = region_lbl
                if isinstance(cfg0.get("ngxTopologyMeta"), dict):
                    cfg0["ngxTopologyMeta"]["siteName"] = "天骄科技园"
                    if inst_id == "inst-sx5h-campus":
                        cfg0["ngxTopologyMeta"]["rootNames"] = ["天骄科技园"]
                for sc in (cfg0.get("scene3d") or {}).get("scenes") or []:
                    if isinstance(sc, dict):
                        sc["name"] = new_title
                        sc["spatialProxies"] = []
                conn.execute(
                    "UPDATE dashboard SET title = ?, configuration = ? WHERE id = ?",
                    (new_title, json.dumps(cfg0, ensure_ascii=False), inst_id),
                )

    upsert_attr_fn(
        conn,
        "ASSET",
        "inst-sx5h-campus",
        "SERVER_SCOPE",
        "sceneJumps",
        {
            "jumps": [
                {
                    "toId": "inst-sx5h-chiller",
                    "toName": "天骄科技园 · 风冷热泵冷热机柜组",
                    "targets": [
                        {"objectId": "Bldg_HVAC_冷热源风冷热泵机房", "label": "天骄科技园 · 风冷热泵冷热机柜组"},
                        {"objectId": "Bldg_HYD_板式换热与水力输配站", "label": "天骄科技园 · 风冷热泵冷热机柜组"},
                    ],
                }
            ]
        },
        ts,
    )
    upsert_attr_fn(
        conn,
        "ASSET",
        "inst-sx5h-chiller",
        "SERVER_SCOPE",
        "sceneJumps",
        {
            "jumps": [
                {
                    "toId": "inst-sx5h-campus",
                    "toName": "天骄科技园 · 园区冷热源总览",
                    "targets": [{"objectId": "Portal_Campus_Overview", "label": "天骄科技园 · 园区冷热源总览"}],
                }
            ]
        },
        ts,
    )

    # ==========================================================================
    # Part 2: Provision Customer-002 「山西省第五人民医院」 (Hospital + Basement)
    # ==========================================================================
    conn.execute(
        "INSERT OR REPLACE INTO customer (id, tenant_id, title, additional_info) VALUES (?, 'tenant-001', ?, ?)",
        (
            "customer-002",
            "山西省第五人民医院",
            json.dumps(
                {
                    "industry": "三甲综合医院全院区与地下冷热源能源站",
                    "address": "山西省太原市迎泽区双塔西街29号",
                    "defaultTopologyId": "inst-sx5h-hospital",
                },
                ensure_ascii=False,
            ),
        ),
    )

    conn.executemany(
        "INSERT OR REPLACE INTO asset (id, tenant_id, customer_id, asset_profile_id, name, type, label) VALUES (?, 'tenant-001', 'customer-002', ?, ?, ?, ?)",
        [
            ("asset-park-002", "ap-park", "山西省第五人民医院", "综合能源园区", "山西省第五人民医院"),
            ("asset-hvac-002", "ap-hvac", "10号楼地下冷热源机房", "风冷热泵机房", "10号楼地下冷热源机房"),
            ("asset-ess-002", "ap-ess", "地下板换与水处理输配区", "水力模块站", "地下板换与水处理输配区"),
            ("asset-pv-002", "ap-pv", "10号住院楼与门诊医技空调区", "空调末端楼宇", "10号住院楼与门诊医技空调区"),
            ("grp-site-area-002", "ap-grp-lib", "用能区域·山西省第五人民医院", "energy_group_site", "用能区域·五院"),
            ("asset-area-sx5h-inpatient", "ap-grp-lib", "用能区域-住院医疗区·五院", "energy_group_node", "10号与3号住院医疗区"),
            ("asset-area-sx5h-medtech", "ap-grp-lib", "用能区域-门诊手术医技区·五院", "energy_group_node", "门诊手术与放射医技区"),
            ("asset-area-sx5h-basement", "ap-grp-lib", "用能区域-地下冷热源动力区·五院", "energy_group_node", "10号楼地下冷热源动力区"),
            ("grp-site-space-002", "ap-grp-lib", "空间位置·山西省第五人民医院", "energy_group_site", "空间位置·五院"),
            ("grp-site-item-002", "ap-grp-lib", "用能分项·山西省第五人民医院", "energy_group_site", "冷热与配电分项·五院"),
            ("asset-item-sx5h-chiller", "ap-grp-lib", "用能分项-离心机与热泵锅炉动力·五院", "energy_group_node", "冷热源主机与锅炉动力分项"),
            ("asset-item-sx5h-pumps", "ap-grp-lib", "用能分项-冷冻冷却与锅炉泵组·五院", "energy_group_node", "地下多环路水泵输配分项"),
            ("asset-item-sx5h-inlet", "ap-grp-lib", "用能分项-1号开闭所总进线计量·五院", "energy_group_node", "1号开闭所总进线计量分项"),
        ],
    )

    sx5h_dev_rows = [
        (eq["id"], eq["profileId"], eq["name"], eq["deviceType"], eq["shortName"])
        for eq in SX5H_BASEMENT_32_EQUIPMENT
    ] + [
        ("dev-sx5h-plc-001", "dp-plc", "地下机房群控主站 PLC 柜", "PLC_CONTROLLER", "群控主站 PLC 柜"),
        ("dev-sx5h-plc-002", "dp-plc", "软化水与定压补水联锁柜", "PLC_CONTROLLER", "水处理联锁 PLC 柜"),
        ("dev-sx5h-meter-001", "dp-meter", "1号开闭所冷热源总进线电表", "SMART_METER", "1号开闭所总电表"),
        ("dev-sx5h-env-001", "dp-env", "10号住院楼屋面室外气象站", "ENV_SENSOR", "10号楼屋面气象站"),
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO device (id, tenant_id, customer_id, device_profile_id, name, type, label) VALUES (?, 'tenant-001', 'customer-002', ?, ?, ?, ?)",
        sx5h_dev_rows,
    )

    sx5h_rels: List[Tuple[str, str, str, str]] = [
        ("asset-park-002", "ASSET", "asset-hvac-002", "ASSET"),
        ("asset-park-002", "ASSET", "asset-ess-002", "ASSET"),
        ("asset-park-002", "ASSET", "asset-pv-002", "ASSET"),
        ("asset-park-002", "ASSET", "dev-sx5h-env-001", "DEVICE"),
        ("asset-park-002", "ASSET", "dev-sx5h-meter-001", "DEVICE"),
        ("asset-hvac-002", "ASSET", "dev-sx5h-plc-001", "DEVICE"),
        ("asset-hvac-002", "ASSET", "dev-sx5h-plc-002", "DEVICE"),
        ("lib-area-001", "ASSET", "grp-site-area-002", "ASSET"),
        ("grp-site-area-002", "ASSET", "asset-park-002", "ASSET"),
        ("grp-site-area-002", "ASSET", "asset-area-sx5h-inpatient", "ASSET"),
        ("grp-site-area-002", "ASSET", "asset-area-sx5h-medtech", "ASSET"),
        ("grp-site-area-002", "ASSET", "asset-area-sx5h-basement", "ASSET"),
        ("lib-space-001", "ASSET", "grp-site-space-002", "ASSET"),
        ("grp-site-space-002", "ASSET", "asset-hvac-002", "ASSET"),
        ("grp-site-space-002", "ASSET", "asset-ess-002", "ASSET"),
        ("grp-site-space-002", "ASSET", "asset-pv-002", "ASSET"),
        ("lib-item-001", "ASSET", "grp-site-item-002", "ASSET"),
        ("grp-site-item-002", "ASSET", "asset-item-sx5h-chiller", "ASSET"),
        ("grp-site-item-002", "ASSET", "asset-item-sx5h-pumps", "ASSET"),
        ("grp-site-item-002", "ASSET", "asset-item-sx5h-inlet", "ASSET"),
        ("asset-item-sx5h-inlet", "ASSET", "dev-sx5h-meter-001", "DEVICE"),
        ("asset-area-sx5h-basement", "ASSET", "dev-sx5h-meter-001", "DEVICE"),
        ("asset-area-sx5h-basement", "ASSET", "dev-sx5h-env-001", "DEVICE"),
    ]
    for idx, eq in enumerate(SX5H_BASEMENT_32_EQUIPMENT):
        did = eq["id"]
        cat = eq["techSpec"]["category"]
        sx5h_rels.append(("asset-hvac-002", "ASSET", did, "DEVICE"))
        if cat in ("chiller", "module", "boiler", "cooling"):
            sx5h_rels.append(("asset-item-sx5h-chiller", "ASSET", did, "DEVICE"))
            sx5h_rels.append(("asset-area-sx5h-inpatient" if idx < 5 else "asset-area-sx5h-medtech", "ASSET", did, "DEVICE"))
        else:
            sx5h_rels.append(("asset-ess-002", "ASSET", did, "DEVICE"))
            sx5h_rels.append(("asset-item-sx5h-pumps", "ASSET", did, "DEVICE"))
            sx5h_rels.append(("asset-area-sx5h-basement", "ASSET", did, "DEVICE"))

    conn.executemany(
        "INSERT OR REPLACE INTO relation (from_id, from_type, to_id, to_type, relation_type_group, relation_type, additional_info) VALUES (?, ?, ?, ?, 'COMMON', 'Contains', '{}')",
        sx5h_rels,
    )

    for gs_id, gk in (("grp-site-area-002", "area"), ("grp-site-space-002", "space"), ("grp-site-item-002", "item")):
        upsert_attr_fn(conn, "ASSET", gs_id, "SERVER_SCOPE", "siteId", "asset-park-002", ts)
        upsert_attr_fn(conn, "ASSET", gs_id, "SERVER_SCOPE", "groupKind", gk, ts)

    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "address", "山西省太原市迎泽区双塔西街29号", ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "latitude", 37.8081, ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "longitude", 112.5618, ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "city", "太原", ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "timezone", "Asia/Shanghai", ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "weatherSite", "sxwy", ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "weatherProvider", "qweather", ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "qweatherEnabled", True, ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "qweatherLocation", "112.56,37.81", ts)
    upsert_attr_fn(
        conn,
        "ASSET",
        "asset-park-002",
        "SERVER_SCOPE",
        "tariff",
        {"peak": 1.12, "flat": 0.71, "valley": 0.34, "peakHours": [[9, 12], [18, 22]], "valleyHours": [[23, 24], [0, 7]], "currency": "¥"},
        ts,
    )
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "ratedCoolingKw", 7045.0, ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "glycolConcentrationPct", 25.0, ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "minWaterVolumeLPerKw", 4.0, ts)
    upsert_attr_fn(conn, "ASSET", "asset-park-002", "SERVER_SCOPE", "voltageUnbalanceLimitPct", 2.0, ts)

    hp_eqs = [eq for eq in SX5H_BASEMENT_32_EQUIPMENT if eq["role"] == "heat_pump_units"]
    pump_eqs = [eq for eq in SX5H_BASEMENT_32_EQUIPMENT if eq["role"] == "circulation_pumps"]
    fan_eqs = [eq for eq in SX5H_BASEMENT_32_EQUIPMENT if eq["role"] == "terminal_fans"]
    aux_plc_eqs = [eq for eq in SX5H_BASEMENT_32_EQUIPMENT if eq["role"] == "plc_controllers"]

    upsert_attr_fn(conn, "DEVICE", "dev-sx5h-meter-001", "SERVER_SCOPE", "base_building_kw", 330.0, ts)
    upsert_attr_fn(conn, "DEVICE", "dev-sx5h-meter-001", "SERVER_SCOPE", "initial_energy_kwh", 268400.0, ts)

    for idx, eq in enumerate(SX5H_BASEMENT_32_EQUIPMENT, start=1):
        did = eq["id"]
        upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "techSpec", eq["techSpec"], ts)
        upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "nodeName", eq["nodeName"], ts)
        upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "initial_status", eq.get("initialStatus", "running"), ts)
        if eq["techSpec"].get("category") == "boiler":
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "initial_mode", 1, ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "initial_setpoint_c", 55.0, ts)
        if eq["role"] == "heat_pump_units":
            r_kw = float(eq.get("ratedCoolingKw") or 300.0)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rated_cooling_kw", r_kw, ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rated_input_power_kw", round(r_kw / (6.3 if idx == 1 else 3.2), 1), ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "glycol_pct", 25.0, ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "refrigerant", "R134a" if idx == 1 else "R410A", ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "modbus_slave_addr", idx, ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "modelId", "asset-model-vhs-hp", ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rpcMethods", HEAT_PUMP_RPC_METHODS, ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "measurePoints", HEAT_PUMP_MEASURE_POINTS, ts)
        elif eq["role"] == "circulation_pumps":
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rated_flow_m3h", float(eq.get("ratedFlowM3h") or 320.0), ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rated_head_m", float(eq.get("ratedHeadM") or 30.0), ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rated_input_power_kw", float(eq.get("ratedPowerKw") or 37.0), ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rated_speed_rpm", 1480, ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rpcMethods", PUMP_FAN_RPC_METHODS, ts)
        elif eq["role"] == "terminal_fans":
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rated_flow_m3h", 700.0, ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rated_input_power_kw", 11.0, ts)
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rpcMethods", PUMP_FAN_RPC_METHODS, ts)
        else:
            upsert_attr_fn(conn, "DEVICE", did, "SERVER_SCOPE", "rpcMethods", PUMP_FAN_RPC_METHODS, ts)

    hp_keys = [
        "running", "runtime_status", "valve_open", "temperature", "sys_run_state", "sys_switch", "sys_mode",
        "sys_fault_level", "power_total", "sys_setpoint", "water_in_temp", "water_out_temp",
        "ambient_temp", "load_rate", "pump_freq", "compressor_state", "cop", "cooling_load_kw",
        "heating_load_kw", "system_power_kw", "water_delta_t_c", "water_pressure_drop_kpa",
        "discharge_temp_c", "suction_pressure_kpa", "discharge_pressure_kpa", "ipm_temp_c",
        "dc_bus_voltage_v", "glycol_pct", "antifreeze_margin_c", "alarm_active", "alarm_code",
    ]
    pump_keys = ["running", "runtime_status", "sys_run_state", "valve_open", "pv_power_kw", "power_total", "pump_freq", "flow_m3h", "pressure_mpa", "inverter_temp_c", "alarm_active"]
    fan_keys = ["running", "runtime_status", "sys_run_state", "ess_soc_pct", "ess_power_kw", "power_total", "water_in_temp", "water_out_temp", "fan_freq_hz", "alarm_active"]
    plc_keys = ["running", "runtime_status", "sys_run_state", "modbus_comm_ok", "online_slaves", "vessel_pressure_mpa", "tank_level_pct", "water_hardness_mmol", "dosing_rate_lh", "header_pressure_mpa", "header_temp_c", "alarm_active"]

    sx5h_plc_id_order = [eq["id"] for eq in aux_plc_eqs] + ["dev-sx5h-plc-001", "dev-sx5h-plc-002"]

    sx5h_real_bindings: List[Dict[str, Any]] = (
        [
            {
                "id": "ds-sx5h-meter",
                "entityType": "DEVICE",
                "entityId": "dev-sx5h-meter-001",
                "keys": ["running", "active_power_kw", "load_power_kw", "power_total", "power_factor", "frequency_hz", "voltage_unbalance_pct", "realtime_demand_kw", "active_energy_kwh"],
                "alias": "1号开闭所冷热源总进线电表",
                "role": "inlet_meter",
            },
            {
                "id": "ds-sx5h-env",
                "entityType": "DEVICE",
                "entityId": "dev-sx5h-env-001",
                "keys": ["irradiance_wm2", "ambient_temp_c", "ambient_temp"],
                "alias": "10号住院楼屋面室外气象站",
                "role": "env_sensor",
            },
        ]
        + [{"id": f"ds-{eq['id']}", "entityType": "DEVICE", "entityId": eq["id"], "keys": hp_keys, "alias": eq["shortName"], "role": "heat_pump_units"} for eq in hp_eqs]
        + [{"id": f"ds-{eq['id']}", "entityType": "DEVICE", "entityId": eq["id"], "keys": pump_keys, "alias": eq["shortName"], "role": "circulation_pumps"} for eq in pump_eqs]
        + [{"id": f"ds-{eq['id']}", "entityType": "DEVICE", "entityId": eq["id"], "keys": fan_keys, "alias": eq["shortName"], "role": "terminal_fans"} for eq in fan_eqs]
        + [{"id": f"ds-{eq['id']}", "entityType": "DEVICE", "entityId": eq["id"], "keys": plc_keys, "alias": eq["shortName"], "role": "plc_controllers"} for eq in aux_plc_eqs]
        + [
            {"id": "ds-sx5h-plc-1", "entityType": "DEVICE", "entityId": "dev-sx5h-plc-001", "keys": plc_keys, "alias": "群控主站 PLC 柜", "role": "plc_controllers"},
            {"id": "ds-sx5h-plc-2", "entityType": "DEVICE", "entityId": "dev-sx5h-plc-002", "keys": plc_keys, "alias": "水处理联锁 PLC 柜", "role": "plc_controllers"},
        ]
    )
    sx5h_role_bindings = {
        "inlet_meter": ["dev-sx5h-meter-001"],
        "heat_pump_units": [eq["id"] for eq in hp_eqs],
        "circulation_pumps": [eq["id"] for eq in pump_eqs],
        "terminal_fans": [eq["id"] for eq in fan_eqs],
        "plc_controllers": sx5h_plc_id_order,
        "env_sensor": ["dev-sx5h-env-001"],
    }

    def _bind_widgets_to_sx5h(raw_widgets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out_w = copy.deepcopy(raw_widgets)
        for w in out_w:
            props = w.setdefault("props", {})
            role = props.get("role")
            if role == "inlet_meter":
                w["dataSourceIds"] = ["ds-sx5h-meter"]
                props["entityId"] = "dev-sx5h-meter-001"
            elif role == "circulation_pumps":
                w["dataSourceIds"] = [f"ds-{eq['id']}" for eq in pump_eqs[:4]]
                props["entityId"] = "dev-sx5h-chwp-001"
            elif role == "plc_controllers":
                w["dataSourceIds"] = ["ds-sx5h-plc-1", "ds-sx5h-plc-2"]
                props["entityId"] = "dev-sx5h-plc-001"
            elif role == "env_sensor":
                w["dataSourceIds"] = ["ds-sx5h-env"]
                props["entityId"] = "dev-sx5h-env-001"
            else:
                w["dataSourceIds"] = [f"ds-{eq['id']}" for eq in hp_eqs[:6]]
                props["entityId"] = "dev-sx5h-mag-001"
        return out_w

    hospital_object_bindings: List[Dict[str, Any]] = [
        {
            "nodeName": "10号住院楼",
            "bldgKey": "B10",
            "shortName": "10号住院楼",
            "badge": "9F·B1",
            "floorsLabel": "9 层 · 地下 1 层",
            "heightM": 42.2,
            "usage": "B1 地下冷热源中心机房；屋面 7 台风冷模块机与双扇横流冷却塔；标准住院护理病区",
            "bldgCat": "医疗主楼",
            "isFocus": True,
            "label": "10号住院楼（B1 地下冷热源机房 / 屋面模块机与冷却塔）",
            "action": "scene_jump",
            "entryFloor": "B1",
            "targetDashboardId": "inst-sx5h-basement",
            "loadShare": 0.26,
            "hex": "#4ade80",
        },
        {"nodeName": "11号医技楼", "bldgKey": "B11", "shortName": "11号医技楼", "badge": "5F", "floorsLabel": "5 层", "heightM": 23.6, "usage": "检验病理中心、内镜中心与临床医技科室", "bldgCat": "门诊医技", "label": "11号医技楼", "action": "campus_bldg", "loadShare": 0.16, "hex": "#38bdf8"},
        {"nodeName": "9号门诊楼", "bldgKey": "B9", "shortName": "9号门诊楼", "badge": "5F", "floorsLabel": "5 层", "heightM": 24.0, "usage": "急诊大厅、综合专家门诊与药房挂号大厅", "bldgCat": "门诊医技", "label": "9号门诊楼", "action": "campus_bldg", "loadShare": 0.15, "hex": "#38bdf8"},
        {"nodeName": "6号手术楼", "bldgKey": "B6", "shortName": "6号手术楼", "badge": "6F", "floorsLabel": "6 层", "heightM": 27.8, "usage": "百级/万级洁净层流手术部与重症医学科 ICU", "bldgCat": "医疗主楼", "label": "6号手术楼", "action": "campus_bldg", "loadShare": 0.14, "hex": "#38bdf8"},
        {"nodeName": "3号住院楼", "bldgKey": "B3", "shortName": "3号住院楼", "badge": "7F", "floorsLabel": "7 层", "heightM": 29.4, "usage": "内科与外科综合住院病区", "bldgCat": "医疗主楼", "label": "3号住院楼", "action": "campus_bldg", "loadShare": 0.11, "hex": "#38bdf8"},
        {"nodeName": "8号放射楼", "bldgKey": "B8", "shortName": "8号放射楼", "badge": "3F", "floorsLabel": "3 层", "heightM": 14.2, "usage": "3.0T 核磁共振 MRI、螺旋 CT 与数字血管造影 DSA（恒温恒湿空调区）", "bldgCat": "门诊医技", "label": "8号放射楼", "action": "campus_bldg", "loadShare": 0.06, "hex": "#38bdf8"},
        {"nodeName": "1号康复楼", "bldgKey": "B1", "shortName": "1号康复楼", "badge": "4F", "floorsLabel": "4 层", "heightM": 17.6, "usage": "中医康复理疗中心与体检保健区", "bldgCat": "门诊医技", "label": "1号康复楼", "action": "campus_bldg", "loadShare": 0.04, "hex": "#38bdf8"},
        {"nodeName": "2号发热门诊", "bldgKey": "B2", "shortName": "2号发热门诊", "badge": "3F", "floorsLabel": "3 层", "heightM": 12.8, "usage": "负压全新风感染筛查与发热门诊留观楼", "bldgCat": "门诊医技", "label": "2号发热门诊", "action": "campus_bldg", "loadShare": 0.03, "hex": "#38bdf8"},
        {"nodeName": "5号PET-CT室", "bldgKey": "B5", "shortName": "5号PET-CT室", "badge": "2F", "floorsLabel": "2 层", "heightM": 9.6, "usage": "核医学分子影像 PET-CT 精密恒温机房", "bldgCat": "门诊医技", "label": "5号PET-CT室", "action": "campus_bldg", "loadShare": 0.02, "hex": "#38bdf8"},
        {"nodeName": "2号食堂", "bldgKey": "DIN2", "shortName": "2号食堂", "badge": "3F", "floorsLabel": "3 层", "heightM": 13.5, "usage": "营养膳食中心与职工病患餐厅", "bldgCat": "后勤保障", "label": "2号食堂", "action": "campus_bldg", "loadShare": 0.02, "hex": "#38bdf8"},
        {"nodeName": "高压氧舱", "bldgKey": "HBO", "shortName": "高压氧舱", "badge": "2F", "floorsLabel": "2 层", "heightM": 8.8, "usage": "医用多人高压氧治疗舱室", "bldgCat": "门诊医技", "label": "高压氧舱", "action": "campus_bldg", "loadShare": 0.01, "hex": "#38bdf8"},
        {"nodeName": "制氧站", "bldgKey": "OXY", "shortName": "制氧站", "badge": "1F", "floorsLabel": "1 层", "heightM": 5.6, "usage": "全院医用分子筛中心制氧与负压吸引站", "bldgCat": "后勤保障", "label": "医用中心制氧站", "action": "campus_bldg", "loadShare": 0.01, "hex": "#38bdf8"},
        {"nodeName": "污水处理站", "bldgKey": "WWT", "shortName": "污水处理站", "badge": "1F", "floorsLabel": "1 层", "heightM": 5.2, "usage": "医疗废水二级生化消毒处理站", "bldgCat": "后勤保障", "label": "医疗污水处理站", "action": "campus_bldg", "loadShare": 0.01, "hex": "#38bdf8"},
        {"nodeName": "洗消房（按图）", "bldgKey": "DIS", "shortName": "医疗洗消中心", "badge": "1F", "floorsLabel": "1 层", "heightM": 5.4, "usage": "医用织物与周转器具集中洗消房", "bldgCat": "后勤保障", "label": "医疗洗消中心", "action": "campus_bldg", "loadShare": 0.008, "hex": "#38bdf8"},
        {"nodeName": "手术楼低层连接体", "bldgKey": "CON1", "shortName": "手术楼连廊", "badge": "2F", "floorsLabel": "2 层", "heightM": 9.2, "usage": "手术医技与住院楼无障碍医疗转运连廊", "bldgCat": "连廊门卫", "label": "手术楼低层医疗连廊", "action": "campus_bldg", "loadShare": 0.005, "hex": "#38bdf8"},
        {"nodeName": "食堂1F连接体", "bldgKey": "CON2", "shortName": "食堂1F连廊", "badge": "1F", "floorsLabel": "1 层", "heightM": 4.6, "usage": "康复楼与营养食堂一层防风雨连廊", "bldgCat": "连廊门卫", "label": "康复与食堂1F连廊", "action": "campus_bldg", "loadShare": 0.005, "hex": "#38bdf8"},
        {"nodeName": "北门卫 · 入口", "bldgKey": "GN", "shortName": "北门卫·入口", "badge": "1F", "floorsLabel": "1 层", "heightM": 4.2, "usage": "院区北侧车辆与急救绿色通道入口门卫", "bldgCat": "连廊门卫", "label": "北门卫 · 院区入口", "action": "campus_bldg", "loadShare": 0.003, "hex": "#38bdf8"},
        {"nodeName": "南门卫 · 出口", "bldgKey": "GS", "shortName": "南门卫·出口", "badge": "1F", "floorsLabel": "1 层", "heightM": 4.2, "usage": "学府街南侧主出口门卫室", "bldgCat": "连廊门卫", "label": "南门卫 · 院区出口", "action": "campus_bldg", "loadShare": 0.003, "hex": "#38bdf8"},
        {"nodeName": "警务室", "bldgKey": "POL", "shortName": "院区警务室", "badge": "1F", "floorsLabel": "1 层", "heightM": 4.0, "usage": "驻院警务安防联动工作站", "bldgCat": "连廊门卫", "label": "院区警务工作站", "action": "campus_bldg", "loadShare": 0.003, "hex": "#38bdf8"},
        {"nodeName": "1号开闭所", "bldgKey": "SW1", "shortName": "1号开闭所", "badge": "1F", "floorsLabel": "1 层", "heightM": 5.8, "usage": "10kV 双路市电进线开闭所与冷热源总计量柜", "bldgCat": "后勤保障", "label": "1号开闭所总进线计量", "action": "role_drawer", "hmiRole": "inlet_meter", "hmiIndex": 0, "hex": "#f59e0b"},
    ]

    campus_scene_spec: Dict[str, Any] = {
        "id": "scene-sx5h-real-campus",
        "assetId": "asset-park-002",
        "name": "山西省第五人民医院 · 全院区总览",
        "modelType": "glb",
        "splatUrl": "",
        "modelUrl": "/models/sx5h_real_campus.glb",
        "camera": {"position": [292.0, 168.0, 2.0], "target": [-8.0, -6.0, 2.0], "fov": 42.0},
        "spatialProxies": [],
        "hitVolumes": [],
        "overlays": [],
        "floorSliceEnabled": True,
        "viewPresets": copy.deepcopy(SX5H_CAMPUS_VIEW_PRESETS),
        "campusEnv": {
            "geoSkyEnabled": True,
            "weatherSite": "sxwy",
            "weatherProvider": "qweather",
            "qweatherEnabled": True,
            "loaderSpec": {
                "style": "campus-lineart",
                "linesUrl": "/models/sx5h_campus_lines.json",
                "bounds3d": [-85.711, -4.5, -98.592, 89.438, 44.44, 102.278],
                "mode": "B",
            },
            "roofPlant": copy.deepcopy(SX5H_ROOF_PLANT_SPEC),
            "surroundingPlan": copy.deepcopy(SX5H_SURROUNDING_PLAN_SPEC),
            "legendItems": [
                {"color": "#34d399", "text": "重点冷热源机房楼（10号住院楼 B1 地下机房 + 屋顶热泵/冷却塔）"},
                {"color": "#38bdf8", "text": "门急诊医技楼群（点击楼体展开逐层楼板切片）"},
                {"color": "#a78bfa", "text": "住院与康复病房楼（夜间按入住率亮起暖色窗光）"},
                {"color": "#22d3ee", "text": "院区红线脉冲光幕（可在顶栏时段天气菜单切换 关/弱/中/强）"},
                {"color": "#0ea5e9", "text": "周边道路网 · 南中环高架 · 学府公园双湖景"},
            ],
            "propsSpec": {
                "treesEnabled": True,
                "treeGroveRect": [-71.5, -36.0, -50.8, -16.5],
                "carsEnabled": True,
                "carFillRatio": 0.6,
                "streetLampsEnabled": True,
                "windowLitEnabled": True,
                "boundaryGlow": "strong",
            },
        },
    }

    inst_sx5h_hospital: Dict[str, Any] = {
        "schemaVersion": "2.0.0",
        "meta": {
            "id": "inst-sx5h-hospital",
            "name": "山西省第五人民医院 · 全院区总览",
            "kind": "instance",
            "assetPolicy": "pure-glb",
            "readonly": False,
            "revision": 1,
            "sourceTemplateId": "tpl-sx5h-campus",
            "description": "统一L0引擎声明式五院全院区数字孪生（sx5h_real_campus.glb · 20栋建筑名录与3D投影铭牌、逐层楼板切片及侧边楼层牌、院区边界光幕、10号楼屋面7台热泵与双扇冷却塔、学府街高架与学府公园双湖景、实例化树车路灯及夜景窗灯、太原天文日照24h连续滑块与13种天气系统）。",
            "tags": ["sx5h", "hospital-campus", "declarative-campus-env"],
        },
        "scope": {
            "siteId": "asset-park-002",
            "siteName": "山西省第五人民医院",
            "rootAssetId": "asset-park-002",
            "regionLabel": "山西省第五人民医院",
            "groupKind": "area",
        },
        "interfaces": copy.deepcopy(standard_interfaces),
        "runtime": {
            "layout": {"mode": "grid", "cols": 24, "rowHeight": 32, "width": 1920, "height": 1080},
            "dataMode": "real",
            "activeSceneId": "scene-sx5h-real-campus",
        },
        "dataSources": {
            "realBindings": sx5h_real_bindings,
            "roleBindings": sx5h_role_bindings,
            "demoSnapshotRef": "data/demo_snapshot.json",
            "historyWindowMs": 7200000,
            "timeOffsetMs": 0,
        },
        "scene3d": {
            "activeSceneId": "scene-sx5h-real-campus",
            "lruMaxScenes": 2,
            "spatialProxies": [],
            "scenes": [campus_scene_spec],
        },
        "widgets": _bind_widgets_to_sx5h(campus_widgets),
        "objectBindings": hospital_object_bindings,
        "ngxTopologyMeta": {
            "siteId": "asset-park-002",
            "siteName": "山西省第五人民医院",
            "viewType": "area",
            "groupKind": "area",
            "assetPolicy": "pure-glb",
            "roots": ["asset-park-002"],
            "rootNames": ["山西省第五人民医院"],
            "packId": "campus-daynight-v1",
            "packVersion": "1.0.0",
            "stylePack": "campus-daynight-v1@1.0.0",
            "sceneInstance": True,
            "publishState": "published",
            "templateId": "tpl-sx5h-campus",
            "templateVersion": "1.0.0",
            "sourceTemplateRevision": 1,
            "glb": {
                "objectKey": "topology/tenant-001/inst-sx5h-hospital/sx5h_real_campus.glb",
                "fileName": "sx5h_real_campus.glb",
                "url": "/models/sx5h_real_campus.glb",
            },
        },
    }

    role_idx_counters: Dict[str, int] = {"heat_pump_units": 0, "circulation_pumps": 0, "terminal_fans": 0, "plc_controllers": 0}
    basement_object_bindings: List[Dict[str, Any]] = []
    for eq in SX5H_BASEMENT_32_EQUIPMENT:
        r_key = eq["role"]
        r_idx = role_idx_counters[r_key]
        role_idx_counters[r_key] += 1
        basement_object_bindings.append({
            "nodeName": eq["nodeName"],
            "deviceId": eq["id"],
            "shortName": eq["shortName"],
            "category": eq["techSpec"]["category"],
            "modelSpec": eq["techSpec"]["modelSpec"],
            "label": eq["name"],
            "action": "role_drawer",
            "hmiRole": r_key,
            "hmiIndex": r_idx,
            "hex": eq["techSpec"]["categoryColor"],
        })
    basement_object_bindings.append({
        "nodeName": "住院楼",
        "shortName": "返回全院区",
        "label": "10号住院楼供回水总立管（点击返回全院区总览）",
        "action": "scene_jump",
        "targetDashboardId": "inst-sx5h-hospital",
        "hex": "#4ade80",
    })

    basement_scene_spec: Dict[str, Any] = {
        "id": "scene-sx5h-basement",
        "assetId": "asset-hvac-002",
        "name": "山西省第五人民医院 · 10号楼地下冷热源机房",
        "modelType": "glb",
        "splatUrl": "",
        "modelUrl": "/models/sx5h_basement_plant.glb",
        "camera": {"position": [27.0, 18.0, 25.0], "target": [2.0, 3.2, -2.0], "fov": 45.0},
        "spatialProxies": [],
        "hitVolumes": [],
        "overlays": [],
        "viewPresets": copy.deepcopy(SX5H_BASEMENT_VIEW_PRESETS),
        "plantEnv": copy.deepcopy(SX5H_BASEMENT_PLANT_ENV),
    }

    inst_sx5h_basement: Dict[str, Any] = {
        "schemaVersion": "2.0.0",
        "meta": {
            "id": "inst-sx5h-basement",
            "name": "山西省第五人民医院 · 10号楼地下冷热源机房",
            "kind": "instance",
            "assetPolicy": "pure-glb",
            "readonly": False,
            "revision": 1,
            "sourceTemplateId": "tpl-chiller-unit",
            "description": "统一L0引擎声明式地下冷热源机房（sx5h_basement_plant.glb · 7大系统32台实景设备完整技术台账、二层y=8m钢结构平台与隔离联隐、模块机多风机局部轴心保护、112路6色多介质半剖管网与分路图例开关、六态运行筛选与双向Modbus RPC控制闭环）。",
            "tags": ["sx5h", "basement-plant", "declarative-plant-env"],
        },
        "scope": {
            "siteId": "asset-park-002",
            "siteName": "山西省第五人民医院",
            "rootAssetId": "asset-hvac-002",
            "regionLabel": "10号楼地下冷热源机房",
            "groupKind": "space",
        },
        "interfaces": copy.deepcopy(standard_interfaces),
        "runtime": {
            "layout": {"mode": "grid", "cols": 24, "rowHeight": 32, "width": 1920, "height": 1080},
            "dataMode": "real",
            "activeSceneId": "scene-sx5h-basement",
        },
        "dataSources": {
            "realBindings": sx5h_real_bindings,
            "roleBindings": sx5h_role_bindings,
            "demoSnapshotRef": "data/demo_snapshot.json",
            "historyWindowMs": 7200000,
            "timeOffsetMs": 0,
        },
        "scene3d": {
            "activeSceneId": "scene-sx5h-basement",
            "lruMaxScenes": 2,
            "spatialProxies": [],
            "scenes": [basement_scene_spec],
        },
        "widgets": _bind_widgets_to_sx5h(chiller_widgets),
        "objectBindings": basement_object_bindings,
        "ngxTopologyMeta": {
            "siteId": "asset-park-002",
            "siteName": "山西省第五人民医院",
            "viewType": "space",
            "groupKind": "space",
            "assetPolicy": "pure-glb",
            "roots": ["asset-hvac-002"],
            "rootNames": ["10号楼地下冷热源机房"],
            "packId": "hvac-hud-v1",
            "packVersion": "1.0.0",
            "stylePack": "hvac-hud-v1@1.0.0",
            "sceneInstance": True,
            "publishState": "published",
            "templateId": "tpl-chiller-unit",
            "templateVersion": "1.0.25",
            "sourceTemplateRevision": 2,
            "glb": {
                "objectKey": "topology/tenant-001/inst-sx5h-basement/sx5h_basement_plant.glb",
                "fileName": "sx5h_basement_plant.glb",
                "url": "/models/sx5h_basement_plant.glb",
            },
        },
    }

    conn.executemany(
        """
        INSERT OR IGNORE INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
        VALUES (?, 'tenant-001', 'customer-002', ?, 'instance', 0, ?, 1, ?, ?)
        """,
        [
            ("inst-sx5h-hospital", inst_sx5h_hospital["meta"]["name"], "tpl-sx5h-campus", json.dumps(inst_sx5h_hospital, ensure_ascii=False), ts),
            ("inst-sx5h-basement", inst_sx5h_basement["meta"]["name"], "tpl-chiller-unit", json.dumps(inst_sx5h_basement, ensure_ascii=False), ts),
        ],
    )

    # Idempotently upgrade existing `inst-sx5h-hospital` & `inst-sx5h-basement` with v5 declarative specs + 32-equipment bindings
    # while preserving user-customized `widgets` or `learnedSkills`
    legacy_alias = "\u67d0\u4e09\u7532\u533b\u9662"
    legacy_city_alias = "\u67d0\u5e02\u67d0\u533a"
    for d_row in conn.execute("SELECT id, title, configuration FROM dashboard").fetchall():
        raw_t = d_row["title"] or ""
        raw_c = d_row["configuration"] or ""
        if legacy_alias in raw_t or legacy_alias in raw_c or legacy_city_alias in raw_c:
            clean_t = raw_t.replace(legacy_alias, "山西省第五人民医院")
            clean_c = raw_c.replace(legacy_alias, "山西省第五人民医院").replace(legacy_city_alias, "山西省太原市迎泽区")
            conn.execute("UPDATE dashboard SET title = ?, configuration = ? WHERE id = ?", (clean_t, clean_c, d_row["id"]))
    for s_row in conn.execute("SELECT id, payload FROM dashboard_snapshot").fetchall():
        raw_p = s_row["payload"] or ""
        if legacy_alias in raw_p or legacy_city_alias in raw_p:
            clean_p = raw_p.replace(legacy_alias, "山西省第五人民医院").replace(legacy_city_alias, "山西省太原市迎泽区")
            conn.execute("UPDATE dashboard_snapshot SET payload = ? WHERE id = ?", (clean_p, s_row["id"]))

    for target_id, target_doc, target_scene, target_bindings, target_ds in (
        ("inst-sx5h-hospital", inst_sx5h_hospital, campus_scene_spec, hospital_object_bindings, inst_sx5h_hospital["dataSources"]),
        ("inst-sx5h-basement", inst_sx5h_basement, basement_scene_spec, basement_object_bindings, inst_sx5h_basement["dataSources"]),
    ):
        existing_row = conn.execute("SELECT configuration FROM dashboard WHERE id = ?", (target_id,)).fetchone()
        if existing_row:
            ex_cfg = json.loads((existing_row["configuration"] or "{}").replace(legacy_alias, "山西省第五人民医院"))
            ex_cfg.setdefault("meta", {})["name"] = target_doc["meta"]["name"]
            ex_cfg["meta"]["description"] = target_doc["meta"]["description"]
            ex_cfg["scope"] = copy.deepcopy(target_doc["scope"])
            ex_tmeta = ex_cfg.setdefault("ngxTopologyMeta", {})
            ex_tmeta["siteName"] = target_doc["ngxTopologyMeta"]["siteName"]
            ex_tmeta["rootNames"] = copy.deepcopy(target_doc["ngxTopologyMeta"]["rootNames"])
            ex_scenes = (ex_cfg.get("scene3d") or {}).get("scenes") or []
            if not ex_scenes:
                ex_cfg.setdefault("scene3d", {})["scenes"] = [copy.deepcopy(target_scene)]
            else:
                ex_scenes[0]["name"] = target_scene["name"]
                for k_sc in ("floorSliceEnabled", "viewPresets", "campusEnv", "plantEnv", "camera"):
                    if k_sc in target_scene:
                        ex_scenes[0][k_sc] = copy.deepcopy(target_scene[k_sc])
                ex_scenes[0]["spatialProxies"] = []
            ex_cfg["dataSources"] = copy.deepcopy(target_ds)
            ex_binds = list(ex_cfg.get("objectBindings") or [])
            by_node = {b.get("nodeName"): b for b in ex_binds if isinstance(b, dict) and b.get("nodeName")}
            for nb in target_bindings:
                by_node[nb["nodeName"]] = copy.deepcopy(nb)
            ex_cfg["objectBindings"] = list(by_node.values())
            conn.execute(
                "UPDATE dashboard SET title = ?, configuration = ? WHERE id = ?",
                (target_doc["meta"]["name"], json.dumps(ex_cfg, ensure_ascii=False), target_id),
            )

    ch_row = conn.execute("SELECT configuration FROM dashboard WHERE id = 'inst-sx5h-chiller'").fetchone()
    if ch_row:
        ch_cfg = json.loads(ch_row["configuration"] or "{}")
        ch_scenes = (ch_cfg.get("scene3d") or {}).get("scenes") or []
        if ch_scenes:
            ch_pe = ch_scenes[0].setdefault("plantEnv", {})
            ch_pe.setdefault("defaultTheme", "industrial-dark")
            ch_pe["branchUnitByPipe"] = {
                "L-109": 0, "L-120": 0, "L-108": 1, "L-112": 1, "L-107": 2, "L-113": 2,
                "L-106": 3, "L-114": 3, "L-110": 4, "L-115": 4, "L-104": 5, "L-116": 5,
                "L-103": 6, "L-117": 6, "L-102": 7, "L-118": 7, "L-101-4": 8, "L-119": 8,
            }
            conn.execute(
                "UPDATE dashboard SET configuration = ? WHERE id = 'inst-sx5h-chiller'",
                (json.dumps(ch_cfg, ensure_ascii=False),),
            )

    upsert_attr_fn(
        conn,
        "ASSET",
        "inst-sx5h-hospital",
        "SERVER_SCOPE",
        "sceneJumps",
        {
            "jumps": [
                {
                    "toId": "inst-sx5h-basement",
                    "toName": "山西省第五人民医院 · 10号楼地下冷热源机房",
                    "targets": [
                        {
                            "objectId": "10号住院楼",
                            "entryFloor": "B1",
                            "entryNodeId": "B10_B1",
                            "label": "山西省第五人民医院 · 10号楼地下冷热源机房",
                        }
                    ],
                }
            ]
        },
        ts,
    )
    upsert_attr_fn(
        conn,
        "ASSET",
        "inst-sx5h-basement",
        "SERVER_SCOPE",
        "sceneJumps",
        {
            "jumps": [
                {
                    "toId": "inst-sx5h-hospital",
                    "toName": "山西省第五人民医院 · 全院区总览",
                    "targets": [{"objectId": "住院楼", "label": "山西省第五人民医院 · 全院区总览"}],
                }
            ]
        },
        ts,
    )
    upsert_attr_fn(
        conn,
        "ASSET",
        "inst-sx5h-hospital",
        "SERVER_SCOPE",
        "sceneBindings",
        {
            "schemaVersion": "1.0.0",
            "bindings": [
                {
                    "id": "bind-sx5h-inpatient10",
                    "sceneEntityId": "10号住院楼",
                    "deviceId": "dev-sx5h-mag-001",
                    "deviceName": "10号住院楼（B1 地下冷热源站）",
                    "telemetryMappings": [
                        {"field": "供水温度", "telemetryKey": "water_out_temp", "label": "供水温度", "unit": "℃", "displayType": "number"},
                        {"field": "回水温度", "telemetryKey": "water_in_temp", "label": "回水温度", "unit": "℃", "displayType": "number"},
                        {"field": "主机功率", "telemetryKey": "power_total", "label": "主机功率", "unit": "kW", "displayType": "number"},
                    ],
                    "actionMappings": [],
                },
                {
                    "id": "bind-sx5h-inlet1",
                    "sceneEntityId": "1号开闭所",
                    "deviceId": "dev-sx5h-meter-001",
                    "deviceName": "1号开闭所冷热源总进线电表",
                    "telemetryMappings": [
                        {"field": "总有功功率", "telemetryKey": "active_power_kw", "label": "全院总负荷", "unit": "kW", "displayType": "number"},
                    ],
                    "actionMappings": [],
                },
            ],
        },
        ts,
    )
    upsert_attr_fn(
        conn,
        "ASSET",
        "inst-sx5h-basement",
        "SERVER_SCOPE",
        "sceneBindings",
        {
            "schemaVersion": "1.0.0",
            "bindings": [
                {
                    "id": f"bind-basement-{b['nodeName']}",
                    "sceneEntityId": b["nodeName"],
                    "deviceId": b["deviceId"],
                    "deviceName": b["label"],
                    "telemetryMappings": [
                        {"field": "运行状态", "telemetryKey": "running", "label": "运行状态", "displayType": "boolean"},
                    ],
                    "actionMappings": [],
                }
                for b in basement_object_bindings
                if b.get("deviceId")
            ],
        },
        ts,
    )
    has_c2_alarm = conn.execute("SELECT COUNT(*) AS cnt FROM alarm WHERE customer_id = 'customer-002'").fetchone()["cnt"]
    if has_c2_alarm == 0:
        conn.execute(
            """
            INSERT OR IGNORE INTO alarm (id, tenant_id, customer_id, originator_id, originator_type, type, severity, status, assignee_id, start_ts, end_ts, ack_ts, clear_ts, details)
            VALUES ('alarm-sx5h-wp804', 'tenant-001', 'customer-002', 'dev-sx5h-mod-005', 'DEVICE', 'WP804', 'MINOR', 'ACTIVE_ACK', NULL, ?, ?, 0, 0, ?)
            """,
            (
                ts - 720000,
                ts - 360000,
                json.dumps({"message": "10号楼地下机房 模块机 5# 水侧过滤器压差偏高巡检提示（故障码 WP804）", "alarmRef": "WP804", "modbusResetReg": "40054"}, ensure_ascii=False),
            ),
        )

    # Seed initial `ts_kv_latest` + `ts_kv` for all 36 `customer-002` devices (checking `dev-sx5h-wt-softener` for v5)
    has_sx5h_v5_ts = conn.execute(
        "SELECT COUNT(*) AS cnt FROM ts_kv_latest WHERE entity_id = 'dev-sx5h-wt-softener'"
    ).fetchone()["cnt"]
    if has_sx5h_v5_ts == 0:
        latest_c2: Dict[Tuple[str, str], Tuple[int, Any]] = {}
        for i in range(6, -1, -1):
            p_ts = ts - i * 600_000
            phase = (6 - i) / 6.0
            amb_t = round(23.8 + 1.4 * phase, 1)
            rows_c2: List[Tuple[str, str, Any]] = [
                ("dev-sx5h-env-001", "irradiance_wm2", round(620.0 + 140.0 * math.sin(phase * math.pi), 1)),
                ("dev-sx5h-env-001", "ambient_temp_c", amb_t),
                ("dev-sx5h-env-001", "ambient_temp", amb_t),
                ("dev-sx5h-plc-001", "running", True),
                ("dev-sx5h-plc-001", "runtime_status", "running"),
                ("dev-sx5h-plc-001", "sys_run_state", 5),
                ("dev-sx5h-plc-001", "modbus_comm_ok", True),
                ("dev-sx5h-plc-001", "online_slaves", 16),
                ("dev-sx5h-plc-001", "alarm_active", False),
                ("dev-sx5h-plc-002", "running", True),
                ("dev-sx5h-plc-002", "runtime_status", "running"),
                ("dev-sx5h-plc-002", "sys_run_state", 5),
                ("dev-sx5h-plc-002", "modbus_comm_ok", True),
                ("dev-sx5h-plc-002", "online_slaves", 8),
                ("dev-sx5h-plc-002", "alarm_active", False),
            ]
            sum_kw = 0.0
            for f_idx, eq in enumerate(fan_eqs):
                fdid = eq["id"]
                f_kw = round(9.4 + f_idx * 0.4 + 0.3 * math.sin(phase * math.pi), 2)
                sum_kw += f_kw
                rows_c2.extend([
                    (fdid, "running", True),
                    (fdid, "runtime_status", "running"),
                    (fdid, "sys_run_state", 5),
                    (fdid, "ess_soc_pct", 82.0 - f_idx * 3.0),
                    (fdid, "ess_power_kw", f_kw),
                    (fdid, "power_total", f_kw),
                    (fdid, "fan_freq_hz", 47.5),
                    (fdid, "water_in_temp", 36.2),
                    (fdid, "water_out_temp", 31.7),
                    (fdid, "alarm_active", False),
                ])
            for p_idx, eq in enumerate(pump_eqs):
                pdid = eq["id"]
                init_st = eq["initialStatus"]
                is_run = init_st == "running"
                r_p = float(eq.get("ratedPowerKw") or 37.0)
                r_f = float(eq.get("ratedFlowM3h") or 320.0)
                p_kw = round((r_p * 0.76 + 1.1 * math.sin(phase * math.pi + p_idx * 0.2)) if is_run else 0.0, 2)
                sum_kw += p_kw
                rows_c2.extend([
                    (pdid, "running", is_run),
                    (pdid, "runtime_status", init_st),
                    (pdid, "sys_run_state", 5 if is_run else 4),
                    (pdid, "valve_open", is_run),
                    (pdid, "pv_power_kw", p_kw),
                    (pdid, "power_total", p_kw),
                    (pdid, "pump_freq", 47.2 if is_run else 0.0),
                    (pdid, "flow_m3h", round(r_f * 0.94, 1) if is_run else 0.0),
                    (pdid, "pressure_mpa", 0.32 if is_run else 0.08),
                    (pdid, "inverter_temp_c", round(41.0 + p_kw * 0.08, 1) if is_run else 26.5),
                    (pdid, "alarm_active", False),
                ])
            for eq in aux_plc_eqs:
                adid = eq["id"]
                is_dist = "distributor" in adid
                rows_c2.extend([
                    (adid, "running", True),
                    (adid, "runtime_status", "running"),
                    (adid, "sys_run_state", 5),
                    (adid, "modbus_comm_ok", True),
                    (adid, "online_slaves", 6),
                    (adid, "vessel_pressure_mpa", 0.35),
                    (adid, "tank_level_pct", 78.5),
                    (adid, "water_hardness_mmol", 0.018),
                    (adid, "dosing_rate_lh", 4.2),
                    (adid, "header_pressure_mpa", 0.46),
                    (adid, "header_temp_c", 7.1 if is_dist else 11.9),
                    (adid, "alarm_active", False),
                ])
            for h_idx, eq in enumerate(hp_eqs):
                hdid = eq["id"]
                init_st = eq["initialStatus"]
                is_run = init_st == "running"
                is_boiler = eq["techSpec"]["category"] == "boiler"
                r_kw = float(eq.get("ratedCoolingKw") or 300.0)
                load_r = round(76.0 - (h_idx % 5) * 3.0 + 2.4 * math.sin(phase * math.pi + h_idx * 0.3), 1) if is_run else 0.0
                out_load = round(r_kw * (load_r / 100.0), 1) if is_run else 0.0
                cop_base = 6.15 if h_idx == 0 else (18.0 if is_boiler else 3.38)
                pwr_kw = round(out_load / cop_base, 2) if is_run else 0.0
                cop_v = round(out_load / pwr_kw, 2) if (is_run and pwr_kw > 0 and not is_boiler) else 0.0
                out_t = round((58.5 if is_boiler else 6.9) + (h_idx % 3) * 0.1, 2) if is_run else (28.0 if is_boiler else 16.0)
                in_t = round(out_t - 11.5 if is_boiler else out_t + 4.9, 2) if is_run else (27.6 if is_boiler else 16.2)
                dp_kpa = round(61.0 + load_r * 0.15, 1) if is_run else 0.0
                r_code = 5 if is_run else (4 if init_st == "standby" else 1)
                sum_kw += pwr_kw
                rows_c2.extend([
                    (hdid, "running", is_run),
                    (hdid, "runtime_status", init_st),
                    (hdid, "valve_open", is_run),
                    (hdid, "temperature", out_t),
                    (hdid, "sys_run_state", r_code),
                    (hdid, "unit_status", r_code),
                    (hdid, "sys_switch", 1 if is_run else 0),
                    (hdid, "sys_mode", 1 if is_boiler else 0),
                    (hdid, "system_mode", 1 if is_boiler else 0),
                    (hdid, "sys_fault_level", 0),
                    (hdid, "system_fault", 0),
                    (hdid, "power_total", pwr_kw),
                    (hdid, "system_power_kw", pwr_kw),
                    (hdid, "power_kw", pwr_kw),
                    (hdid, "cooling_load_kw", 0.0 if is_boiler else out_load),
                    (hdid, "heating_load_kw", out_load if is_boiler else 0.0),
                    (hdid, "load_rate", load_r),
                    (hdid, "load_capacity_pct", load_r),
                    (hdid, "pump_freq", 47.0 if is_run else 0.0),
                    (hdid, "cop", cop_v),
                    (hdid, "water_in_temp", in_t),
                    (hdid, "water_out_temp", out_t),
                    (hdid, "inlet_water_temp_c", in_t),
                    (hdid, "outlet_water_temp_c", out_t),
                    (hdid, "water_delta_t_c", round(abs(in_t - out_t), 2)),
                    (hdid, "water_pressure_drop_kpa", dp_kpa),
                    (hdid, "sys_setpoint", 58.0 if is_boiler else 7.0),
                    (hdid, "cool_setpoint_c", 58.0 if is_boiler else 7.0),
                    (hdid, "ambient_temp", amb_t),
                    (hdid, "discharge_temp_c", 72.5 if is_run else 28.0),
                    (hdid, "discharge_pressure_kpa", 2960.0 if is_run else 1420.0),
                    (hdid, "suction_pressure_kpa", 920.0 if is_run else 1410.0),
                    (hdid, "ipm_temp_c", 59.5 if is_run else 27.5),
                    (hdid, "dc_bus_voltage_v", 540.0),
                    (hdid, "voltage_unbalance_pct", 0.68),
                    (hdid, "glycol_pct", 25.0),
                    (hdid, "antifreeze_margin_c", round(out_t - (-12.0), 1)),
                    (hdid, "alarm_active", False),
                    (hdid, "alarm_code", "NONE"),
                ])
            tot_meter_kw = round(330.0 + sum_kw, 2)
            rows_c2.extend([
                ("dev-sx5h-meter-001", "running", True),
                ("dev-sx5h-meter-001", "active_power_kw", tot_meter_kw),
                ("dev-sx5h-meter-001", "load_power_kw", tot_meter_kw),
                ("dev-sx5h-meter-001", "power_total", tot_meter_kw),
                ("dev-sx5h-meter-001", "power_factor", 0.975),
                ("dev-sx5h-meter-001", "frequency_hz", 50.00),
                ("dev-sx5h-meter-001", "voltage_unbalance_pct", 0.68),
                ("dev-sx5h-meter-001", "realtime_demand_kw", round(tot_meter_kw * 0.98, 1)),
                ("dev-sx5h-meter-001", "active_energy_kwh", round(268400.0 + (6 - i) * 35.0, 2)),
                ("dev-sx5h-meter-001", "total_energy_kwh", round(268400.0 + (6 - i) * 35.0, 2)),
            ])
            for eid, k, v in rows_c2:
                typed = split_typed_value_fn(v)
                conn.execute(
                    "INSERT OR REPLACE INTO ts_kv (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (eid, k, p_ts, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
                )
                latest_c2[(eid, k)] = (p_ts, v)
        for (eid, k), (l_ts, v) in latest_c2.items():
            typed = split_typed_value_fn(v)
            conn.execute(
                "INSERT OR REPLACE INTO ts_kv_latest (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (eid, k, l_ts, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
            )

    upsert_attr_fn(conn, "TENANT", "tenant-001", "SERVER_SCOPE", "sx5hSeedVersion", SX5H_SEED_VERSION, ts)


def ensure_sx5h_seed_up_to_date(conn: sqlite3.Connection) -> bool:
    """
    Idempotently upgrades live `tb_mock.db` on the fly if `sx5hSeedVersion < SX5H_SEED_VERSION`
    (for instance when `uvicorn` has been running continuously without a process restart).
    """
    row = conn.execute(
        """
        SELECT long_v FROM attribute_kv
        WHERE entity_type = 'TENANT' AND entity_id = 'tenant-001' AND attribute_type = 'SERVER_SCOPE' AND attribute_key = 'sx5hSeedVersion'
        """
    ).fetchone()
    cur_ver = int(row["long_v"]) if (row and row["long_v"] is not None) else 0
    if cur_ver >= SX5H_SEED_VERSION:
        return False

    from app.db import (
        STANDARD_INTERFACES,
        _upsert_attr,
        build_declarative_compressor_diag_widgets,
        build_declarative_hydronic_antifreeze_widgets,
        now_ms,
        split_typed_value,
    )

    seed_tianjiao_rename_and_sx5h_hospital_scenes(
        conn=conn,
        ts=now_ms(),
        upsert_attr_fn=_upsert_attr,
        split_typed_value_fn=split_typed_value,
        campus_widgets=build_declarative_hydronic_antifreeze_widgets(),
        chiller_widgets=build_declarative_compressor_diag_widgets(),
        standard_interfaces=STANDARD_INTERFACES,
    )
    return True
