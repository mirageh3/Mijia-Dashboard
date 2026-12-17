#!/usr/bin/env python3
"""米家设备状态看板 - 后端服务（control 分支）
功能：扫码授权（米家APP）+ 实时刷新设备状态 + 开关通断控制

控制范围：仅对已手动加入"设备控制"分组的设备，且仅允许写其规格中
type=bool 且 rw 含 w 的通断属性（即各路开关 on）。配置类（uint）属性一律拒绝。
所有写操作均记录日志。
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

# 依赖自检：缺任何一个就一次性装齐，再重新启动自身
_REQUIRED = {"qrcode": "qrcode", "uvicorn": "uvicorn", "fastapi": "fastapi", "mijiaAPI": "mijiaAPI"}
_missing = [name for module, name in _REQUIRED.items() if importlib.util.find_spec(module) is None]
if _missing:
    print("缺少依赖：" + ", ".join(_missing))
    print("正在自动安装，请稍候…")
    try:
        subprocess.check_call([
            sys.executable, "-m", "pip", "install", "-r",
            str(Path(__file__).resolve().with_name("requirements.txt"))
        ])
    except Exception as exc:
        print(f"自动安装失败：{exc}")
        print("请手动执行：python -m pip install -r requirements.txt")
        sys.exit(1)
    subprocess.check_call([sys.executable, str(Path(__file__).resolve())] + sys.argv[1:])
    sys.exit(0)

import base64
import io
import json
import threading
import time
from datetime import datetime

import qrcode
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from mijiaAPI import get_device_info, mijiaAPI

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(exist_ok=True)

app = FastAPI(title="米家设备状态看板")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

_lock = threading.RLock()
_api = mijiaAPI(auth_data_path=str(DATA_DIR))
_login = {"status": "idle", "qr": None, "message": ""}
_cache = {"devices": [], "updated_at": None, "error": None, "refreshing": False}

# ===== 绿米设备精简读取配置 =====
BATCH_SIZE = 20           # 非绿米设备：单次 get_devices_prop 属性数（原版行为）
LUMI_BATCH_SIZE = 3       # 绿米设备：单次请求属性数（缩小包长）
MAX_PROPS_PER_DEVICE = 3  # 绿米设备每设备最多读取的属性数（bool 通断优先 / rotate 每批数）
REFRESH_SECONDS = 15
_rotate_cursor = {}       # rotate 模式：每台设备当前轮换到的属性下标 {did: int}
_rotate_cursor_mode = None  # 记录上次模式，模式切换时重置游标
_prop_cache = {}            # rotate 模式：{did: {prop_key: 最近一次读取结果}}，用于累积展示全部字段
CONFIG_PATH = DATA_DIR / "config.json"
DEFAULT_CONFIG = {
    "visible_dids": None,
    "pinned_dids": [],
    "device_order": [],
    "card_sizes": {},
    "prop_order": {},
    "pinned_columns": 0,
    "room_columns": {},
    "control_dids": [],        # 加入"设备控制"分组的设备
    "control_columns": 0,      # 设备控制分组每行卡片数，0=自动
    "control_names": {},       # 按键自定义名称：{"did|siid|piid": "名称"}（旧灯卡片）
    "control_fields": {},      # 自定义控制字段：{"did": [{"siid":, "piid":, "label": ""}]}
    "control_order": [],       # 设备控制分组内卡片的自定义顺序（did 列表）
    "read_props_mode": "lean",  # lean=精简(每设备3个,bool优先) / rotate=每轮换3个覆盖全部 / full=读全部
}


def _new_api():
    """重新实例化，重新读取磁盘上的 auth.json（扫码后 token 已落盘）"""
    return mijiaAPI(auth_data_path=str(DATA_DIR))


def _logged_in() -> bool:
    """按本地凭证文件判断登录态，不做网络探测（available 会发请求，容易误判为未登录）"""
    auth_file = DATA_DIR / "auth.json"
    if not auth_file.exists():
        return False
    try:
        data = json.loads(auth_file.read_text(encoding="utf-8"))
        return all(data.get(k) for k in ("serviceToken", "ssecurity", "userId", "cUserId"))
    except Exception:
        return False


def _format_value(value, prop: dict):
    """把原始属性值转成 (显示文本, 简短类型)"""
    if isinstance(value, bool):
        return ("开" if value else "关"), "switch"
    if value is None:
        return "—", "none"
    value_list = prop.get("value-list") or []
    for item in value_list:
        if item.get("value") == value:
            return str(item.get("description", value)), "enum"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip("."), "number"
    return str(value), "text"


def _read_props_mode() -> str:
    """属性读取模式：lean(精简) / full(全部)。读盘获取，改配置后重启服务生效。"""
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
        return cfg.get("read_props_mode", "lean")
    except Exception:
        return "lean"


def _pick_readable(info: dict, mode: str, model: str = "", did: str = "") -> list:
    """挑选要读取的属性。

    精简/轮换只针对绿米（model 含 lumi）设备——掉线问题出在 Aqara 网关及其 Zigbee 子设备；
    其他品牌设备始终读全部可读属性，字段数量不受影响。

    lean  + lumi：bool 通断优先，固定只读前 MAX_PROPS_PER_DEVICE 个（砍掉私有配置类）。
    rotate+ lumi：bool 通断排在轮换队列前面，每次只取 MAX_PROPS_PER_DEVICE 个，
                  游标逐轮推进并回绕，多次刷新后覆盖全部属性；单次包始终很小。
    full  / 非 lumi：读全部可读属性（原版行为）。
    """
    readable = [p for p in info.get("properties", []) if "r" in (p.get("rw") or "")]
    is_lumi = "lumi" in str(model or "").lower()
    if not is_lumi or mode not in ("lean", "rotate"):
        return readable

    # bool 通断属性优先，其余属性随后，构成稳定队列
    bools = [p for p in readable if p.get("type") == "bool"]
    others = [p for p in readable if p.get("type") != "bool"]
    queue = bools + others

    if mode == "lean":
        picked = queue[:MAX_PROPS_PER_DEVICE]
        order = {id(p): i for i, p in enumerate(readable)}
        picked.sort(key=lambda p: order.get(id(p), 0))
        return picked

    # rotate：每轮取连续的 MAX_PROPS_PER_DEVICE 个，游标按取模回绕
    global _rotate_cursor_mode
    if not queue:
        return []
    if _rotate_cursor_mode != mode:      # 模式切换 -> 重置游标与属性缓存
        _rotate_cursor.clear()
        _prop_cache.clear()
        _rotate_cursor_mode = mode
    start = int(_rotate_cursor.get(did, 0)) % len(queue)
    picked = [queue[(start + j) % len(queue)] for j in range(min(MAX_PROPS_PER_DEVICE, len(queue)))]
    _rotate_cursor[did] = (start + len(picked)) % len(queue)
    return picked


def _is_split_child(dev: dict) -> bool:
    """判断是否为米家"拆分设备"产生的子设备（多键开关的每个按键/通道）。

    米家 API 请求带 get_split_device=True，会把多键开关的每个按键拆成独立设备返回。
    子设备的特征：extra.split 里有 parentId（指向物理实体 did）。
    物理实体本身则是 extra.split.subDids + splitFlag=1，不含 parentId。
    仅隐藏子设备，保留物理实体，避免列表里重复出现。
    """
    split = (dev.get("extra") or {}).get("split") or {}
    return bool(split.get("parentId"))


def _read_devices(api) -> list:
    """读取设备状态（只读，绝不调用 set/run_action）"""
    try:
        homes = api.get_homes_list()
        home_names = {}
        did_location = {}
        for h in homes:
            hid = str(h.get("id"))
            home_names[hid] = h.get("name") or "未命名家庭"
            # 米家设备的房间归属不在设备字段里，而在家庭的 roomlist[*].dids 中
            for room in (h.get("roomlist") or []):
                room_id = str(room.get("id") or room.get("iid") or "")
                room_name = room.get("name") or "未命名房间"
                for did in (room.get("dids") or []):
                    did_location[str(did)] = (hid, room_id, room_name)
    except Exception:
        home_names, did_location = {}, {}

    devices = list(api.get_devices_list())
    try:
        shared = api.get_shared_devices_list()
        known = {d.get("did") for d in devices}
        devices.extend(d for d in shared if d.get("did") not in known)
    except Exception:
        pass

    # 过滤拆分设备的子按键（如多键开关的每个键），只保留物理实体本身
    devices = [d for d in devices if not _is_split_child(d)]

    result = []
    for dev in devices:
        did = dev.get("did", "")
        home_id = str(dev.get("home_id") or "")
        location = did_location.get(str(did))
        if location:
            home_id = home_id or location[0]
            room_id, room_name = location[1], location[2]
        else:
            room_id, room_name = "", ("共享设备" if not home_id else "未分配房间")
        item = {
            "did": did,
            "name": dev.get("name") or dev.get("model", "未知设备"),
            "model": dev.get("model", ""),
            "home_id": home_id,
            "home_name": home_names.get(home_id, "共享设备" if not home_id else "未分组"),
            "room_id": room_id,
            "room_name": room_name,
            "props": [],
            "controls": [],   # 可写的通断属性（type=bool 且 rw 含 w），供现有灯卡片使用
            "writable": [],   # 全部可写属性元数据（bool/int/uint/float/string），供自定义控制字段使用
            "error": None,
            "online": False,
        }
        spec_type = dev.get("spec_type")
        if not spec_type:
            item["error"] = "设备未提供 spec_type，无法解析属性"
            result.append(item)
            continue

        try:
            info = get_device_info(spec_type, cache_path=DATA_DIR)
            readable = _pick_readable(info, _read_props_mode(), dev.get("model", ""), did)
            selectors = []
            for p in readable:
                method = p.get("method") or {}
                siid, piid = method.get("siid"), method.get("piid")
                if siid is None or piid is None:
                    continue
                selectors.append({"did": did, "siid": siid, "piid": piid})

            values = []
            is_lumi = "lumi" in str(dev.get("model", "")).lower()
            batch_size = LUMI_BATCH_SIZE if is_lumi else BATCH_SIZE
            for i in range(0, len(selectors), batch_size):
                batch = selectors[i:i + batch_size]
                got = api.get_devices_prop(batch)
                values.extend(got if isinstance(got, list) else [got])

            vmap = {
                (v.get("did"), v.get("siid"), v.get("piid")): v
                for v in values if isinstance(v, dict)
            }

            mode = _read_props_mode()
            rotate_mode = mode == "rotate" and is_lumi

            # 本轮读到的属性 -> prop dict
            just_read = {}
            for p in readable:
                method = p.get("method") or {}
                v = vmap.get((did, method.get("siid"), method.get("piid")), {})
                code = v.get("code", -1)
                raw = v.get("value")
                display, kind = _format_value(raw, p) if code == 0 else ("读取失败", "none")
                prop = {
                    "name": p.get("description") or p.get("name", ""),
                    "key": p.get("name", ""),
                    "value": display,
                    "raw": raw if code == 0 else None,
                    "kind": kind,
                    "code": code,
                }
                just_read[p.get("name", "")] = prop

            # 收集全部可写属性（方案B）：type 为 bool/int/uint/float/string 且 rw 含 w
            # 供"自定义控制字段"使用；其中 bool 仍单独进 controls 以兼容现有灯卡片
            for p in info.get("properties", []):
                if "w" not in (p.get("rw") or ""):
                    continue
                ptype = p.get("type")
                if ptype not in ("bool", "int", "uint", "float", "string"):
                    continue
                method = p.get("method") or {}
                siid, piid = method.get("siid"), method.get("piid")
                if siid is None or piid is None:
                    continue
                v = vmap.get((did, siid, piid), {})
                code = v.get("code", -1)
                raw = v.get("value")
                vl = p.get("value-list") or None
                item["writable"].append({
                    "name": p.get("description") or p.get("name", ""),
                    "key": p.get("name", ""),
                    "siid": siid,
                    "piid": piid,
                    "type": ptype,
                    "range": p.get("range"),            # [min, max, step]
                    "value_list": vl,                   # 枚举值列表 [{value, description, desc_zh_cn}]
                    "value": raw if code == 0 else None,
                    "code": code,
                })
                if ptype == "bool":
                    item["controls"].append({
                        "name": p.get("description") or p.get("name", ""),
                        "key": p.get("name", ""),
                        "siid": siid,
                        "piid": piid,
                        "on": (raw is True) if code == 0 else None,
                        "code": code,
                    })

            if rotate_mode:
                # rotate：把本轮读到的属性累积进本地缓存，展示时按全部可读属性的顺序输出
                slot = _prop_cache.setdefault(did, {})
                slot.update(just_read)
                all_readable = [p for p in info.get("properties", []) if "r" in (p.get("rw") or "")]
                for p in all_readable:
                    key = p.get("name", "")
                    if key in slot:
                        item["props"].append(slot[key])
                    else:
                        # 尚未轮换到：用规格默认名占位，值显示"—"
                        item["props"].append({
                            "name": p.get("description") or key,
                            "key": key,
                            "value": "—",
                            "raw": None,
                            "kind": "none",
                            "code": -1,
                        })
            else:
                item["props"] = list(just_read.values())
            # 云端缓存值即使设备离线也能读成功，必须用米家设备自带的 isOnline 判断
            online_raw = dev.get("isOnline")
            if online_raw is None:
                item["online"] = any(p["code"] == 0 for p in item["props"])
            else:
                item["online"] = online_raw in (True, 1, "1", "true", "True")
        except Exception as exc:
            item["error"] = f"{type(exc).__name__}: {exc}"
            item["online"] = False
        result.append(item)
    return result


def _do_refresh():
    """真正读取全部设备状态（较慢）；防重入，避免并发刷新"""
    with _lock:
        if _cache.get("refreshing"):
            return
        _cache["refreshing"] = True
        _cache["error"] = None
    try:
        devices = _read_devices(_api)
        with _lock:
            _cache.update(devices=devices, updated_at=time.time(), refreshing=False)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[看板][刷新成功] {ts}", flush=True)
        if not devices:
            print("[看板] 警告：设备列表为空，请检查米家账号下是否有设备", flush=True)
    except Exception as exc:
        with _lock:
            _cache["error"] = f"{type(exc).__name__}: {exc}"
            _cache["refreshing"] = False
        print(f"[看板] 读取设备失败: {type(exc).__name__}: {exc}", flush=True)
        import traceback
        traceback.print_exc()


def _refresh(force: bool = False) -> dict:
    """有缓存时一律返回缓存并后台刷新，保证页面始终有卡片；仅首次无缓存才同步等待"""
    now = time.time()
    fresh = _cache["devices"] and _cache["updated_at"] and (now - _cache["updated_at"] < REFRESH_SECONDS)
    if fresh and not force:
        return _snapshot()
    if not _logged_in():
        _cache["error"] = "未登录"
        return _snapshot()
    if _cache["devices"]:
        if not _cache.get("refreshing"):
            threading.Thread(target=_do_refresh, daemon=True).start()
        return _snapshot()
    _do_refresh()
    return _snapshot()


def _snapshot() -> dict:
    return {
        "logged_in": _logged_in(),
        "devices": _cache["devices"],
        "updated_at": datetime.fromtimestamp(_cache["updated_at"]).strftime("%H:%M:%S")
        if _cache["updated_at"] else None,
        "error": _cache["error"],
        "refreshing": bool(_cache.get("refreshing")),
        "refresh_seconds": REFRESH_SECONDS,
    }


def _do_qr_login():
    global _api
    try:
        login_data = _api._get_qr_login_data()
        if login_data.get("refreshed"):
            _login.update(status="success", message="Token 仍有效，无需重新扫码")
            _refresh(force=True)
            return

        qr = qrcode.QRCode(border=2, box_size=8)
        qr.add_data(login_data["loginUrl"])
        qr.make(fit=True)
        image = qr.make_image(fill_color="#111111", back_color="white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        qr_png = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()

        _login.update(status="waiting", qr=qr_png, message="请用米家 APP 扫码并在手机上确认")

        # 必须用同一个实例完成登录：二维码阶段生成的 ua / deviceId 与长轮询必须一致
        _api._complete_qr_login(login_data)
        print(f"[看板] 登录完成，凭证字段: {sorted(_api.auth_data.keys())}", flush=True)
        _login.update(status="success", message="授权成功")
        _refresh(force=True)
    except Exception as exc:
        _login.update(status="failed", message=f"{type(exc).__name__}: {exc}")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/settings")
@app.get("/settings/{section}")
def settings_page(section: str = "index"):
    """独立设置页；section 由前端根据 URL 加载对应子页面片段"""
    return FileResponse(STATIC_DIR / "settings.html")


@app.get("/api/status")
def api_status(force: bool = False):
    with _lock:
        return _refresh(force)


@app.get("/api/devices")
def api_devices():
    """轻量设备列表：只读缓存，不逐台读属性；缓存为空时才同步加载一次"""
    with _lock:
        if not _cache.get("devices") and _logged_in():
            _do_refresh()
        return {
            "logged_in": _logged_in(),
            "devices": _cache.get("devices") or [],
            "updated_at": datetime.fromtimestamp(_cache["updated_at"]).strftime("%H:%M:%S")
            if _cache["updated_at"] else None,
        }


@app.get("/api/config")
def api_get_config():
    """读取完整界面偏好配置"""
    data = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    result = dict(DEFAULT_CONFIG)
    result.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
    return result


@app.post("/api/config")
def api_set_config(body: dict):
    """保存完整界面偏好配置"""
    with _lock:
        data = {k: body.get(k, DEFAULT_CONFIG[k]) for k in DEFAULT_CONFIG}
        CONFIG_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return {"status": "ok", "config": data}


def _validate_control_value(prop: dict, value):
    """按属性 type/range/value-list 校验并规整写入值，返回 (ok, cleaned_value, error)

    复刻 mijiaAPI.devices.mijiaDevice.set 的校验规则。
    """
    ptype = prop.get("type")
    # 枚举（value-list）优先：值必须落在枚举集合内
    value_list = prop.get("value_list") or []

    if ptype == "bool":
        if isinstance(value, bool):
            v = value
        elif isinstance(value, str):
            low = value.strip().lower()
            if low in ("true", "1"):
                v = True
            elif low in ("false", "0"):
                v = False
            else:
                return False, None, "无效的布尔值"
        elif isinstance(value, int) and value in (0, 1):
            v = bool(value)
        else:
            return False, None, "无效的布尔值"
    elif ptype in ("int", "uint"):
        if isinstance(value, bool):
            return False, None, "数值属性不接受布尔值"
        try:
            v = int(value)
        except (TypeError, ValueError):
            return False, None, "无效的整型值"
        if ptype == "uint" and v < 0:
            return False, None, "无符号整数不能为负"
        rng = prop.get("range")
        if rng and isinstance(rng, (list, tuple)) and len(rng) >= 2:
            lo, hi = rng[0], rng[1]
            if v < lo or v > hi:
                return False, None, f"超出范围 {lo}~{hi}"
            step = rng[2] if len(rng) >= 3 else 1
            if isinstance(step, (int, float)) and step not in (0, 1) and (v - lo) % step != 0:
                return False, None, f"不在步长 {step} 的合法取值上"
    elif ptype == "float":
        if isinstance(value, bool):
            return False, None, "数值属性不接受布尔值"
        try:
            v = float(value)
        except (TypeError, ValueError):
            return False, None, "无效的浮点值"
        rng = prop.get("range")
        if rng and isinstance(rng, (list, tuple)) and len(rng) >= 2:
            lo, hi = rng[0], rng[1]
            if v < lo or v > hi:
                return False, None, f"超出范围 {lo}~{hi}"
    elif ptype == "string":
        if not isinstance(value, str):
            return False, None, "需要字符串值"
        v = value
    else:
        return False, None, f"不支持的类型 {ptype}"

    if value_list:
        allowed_values = [it.get("value") for it in value_list]
        # bool 枚举极少见；数值/字符串按原值比对
        if v not in allowed_values:
            return False, None, "不在枚举允许值内"
    return True, v, None


@app.post("/api/control")
def api_control(body: dict):
    """通用属性控制：对已加入控制分组的设备，写入其声明为可写的属性。

    支持 bool / int / uint / float / string，按 type + range + value-list 校验。
    安全约束：
      1. did 必须在 config.control_dids 白名单内
      2. (did, siid, piid) 必须命中当前缓存中该设备的 writable 列表
      3. value 必须通过该属性的类型/范围/枚举校验
    所有写操作（含拒绝）均写日志。
    """
    did = str(body.get("did", ""))
    siid = body.get("siid")
    piid = body.get("piid")
    value = body.get("value")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if not did or isinstance(siid, bool) or isinstance(piid, bool) \
            or not isinstance(siid, int) or not isinstance(piid, int) \
            or value is None:
        print(f"[控制][拒绝] {ts} 参数不合法 did={did} siid={siid} piid={piid} value={value!r}", flush=True)
        return JSONResponse({"ok": False, "error": "参数不合法：did/siid/piid/value 无效"}, status_code=400)

    if not _logged_in():
        print(f"[控制][拒绝] {ts} 未登录 did={did}", flush=True)
        return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)

    with _lock:
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
        except Exception:
            cfg = {}
        control_dids = cfg.get("control_dids", DEFAULT_CONFIG["control_dids"]) or []
        if did not in [str(x) for x in control_dids]:
            print(f"[控制][拒绝] {ts} 设备未加入控制分组 did={did}", flush=True)
            return JSONResponse({"ok": False, "error": "设备未加入设备控制分组"}, status_code=403)

        dev = next((d for d in (_cache.get("devices") or []) if str(d.get("did")) == did), None)
        allowed = None
        if dev:
            allowed = next((c for c in (dev.get("writable") or [])
                            if c.get("siid") == siid and c.get("piid") == piid), None)
        if not allowed:
            print(f"[控制][拒绝] {ts} 属性不在可写白名单 did={did} siid={siid} piid={piid}", flush=True)
            return JSONResponse({"ok": False, "error": "该属性不允许控制"}, status_code=403)

    # 按类型/范围/枚举校验值
    ok_v, cleaned, err = _validate_control_value(allowed, value)
    if not ok_v:
        print(f"[控制][拒绝] {ts} 值校验失败 did={did} {allowed.get('name','')} value={value!r} 原因={err}", flush=True)
        return JSONResponse({"ok": False, "error": f"值不合法：{err}"}, status_code=400)

    cname = allowed.get("name", "")
    try:
        ret = _api.set_devices_prop({"did": did, "siid": siid, "piid": piid, "value": cleaned})
        r = ret[0] if isinstance(ret, list) and ret else (ret if isinstance(ret, dict) else {})
        code = r.get("code", -1)
        ok = code in (0, 1)
        dev_name = dev.get("name") or dev.get("model") or "未知设备"
        key_name = cname or "未命名按键"
        if allowed.get("type") == "bool":
            action = "开启" if cleaned else "关闭"
        else:
            # 枚举值带上名称，与界面显示一致（value_list 里匹配 value 的 description / desc_zh_cn）
            value_name = None
            for item in (allowed.get("value_list") or []):
                if item.get("value") == cleaned:
                    value_name = item.get("desc_zh_cn") or item.get("description")
                    break
            action = f"设为 {cleaned!r}（{value_name}）" if value_name else f"设为 {cleaned!r}"
        print(f"[控制][{'成功' if ok else '失败'}] {ts} "
              f"设备「{dev_name}」(did={did}) 按键「{key_name}」(siid={siid}/piid={piid}) {action}", flush=True)
        if not ok:
            return JSONResponse({"ok": False, "error": f"设备返回错误码 {code}",
                                 "code": code, "raw": r}, status_code=502)
        with _lock:
            _cache["updated_at"] = None
        return {"ok": True, "code": code, "value": cleaned}
    except Exception as exc:
        print(f"[控制][异常] {ts} did={did} {cname} {type(exc).__name__}: {exc}", flush=True)
        return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=500)


@app.get("/api/debug")
def api_debug():
    """诊断接口：浏览器访问 /api/debug 查看登录态与设备读取情况"""
    import traceback
    info = {"logged_in": _logged_in(), "cache_devices": len(_cache.get("devices") or []),
            "cache_error": _cache.get("error"), "cache_updated_at": _cache.get("updated_at")}
    auth_file = DATA_DIR / "auth.json"
    info["auth_file_exists"] = auth_file.exists()
    if auth_file.exists():
        try:
            data = json.loads(auth_file.read_text(encoding="utf-8"))
            info["auth_keys"] = sorted(data.keys())
            info["has_serviceToken"] = bool(data.get("serviceToken"))
        except Exception as exc:
            info["auth_read_error"] = str(exc)
    try:
        info["api_available"] = bool(_api.available)
    except Exception as exc:
        info["api_available_error"] = f"{type(exc).__name__}: {exc}"
    try:
        homes = _api.get_homes_list()
        info["homes_count"] = len(homes)
        info["homes_sample"] = [{k: h.get(k) for k in ("id", "name")} for h in homes[:3]]
        info["rooms_sample"] = [
            {"home": h.get("name"), "rooms": [
                {"id": r.get("id"), "name": r.get("name"),
                 "dids_count": len(r.get("dids") or [])}
                for r in (h.get("roomlist") or [])[:5]
            ]} for h in homes[:2]
        ]
    except Exception as exc:
        info["homes_error"] = f"{type(exc).__name__}: {exc}"
    try:
        devices = _api.get_devices_list()
        info["devices_count"] = len(devices)
        fields = ("did", "name", "model", "spec_type", "home_id", "room_id", "room_name")
        sample_source = _cache.get("devices") or devices
        info["devices_sample"] = [{k: d.get(k) for k in fields} for d in sample_source[:3]]
        info["raw_devices_sample"] = [{k: d.get(k) for k in fields} for d in devices[:3]]
    except Exception as exc:
        info["devices_error"] = f"{type(exc).__name__}: {exc}"
        info["devices_traceback"] = traceback.format_exc()[-1200:]
    return info


@app.post("/api/login/start")
def api_login_start():
    with _lock:
        if _logged_in():
            _refresh(force=True)
            return {"status": "success", "message": "已登录，无需扫码"}
        _login.update(status="starting", qr=None, message="正在获取二维码…")
    threading.Thread(target=_do_qr_login, daemon=True).start()
    return {"status": "starting"}


@app.get("/api/login/status")
def api_login_status():
    return dict(_login)


@app.post("/api/logout")
def api_logout():
    global _api, _login, _cache
    with _lock:
        auth_file = DATA_DIR / "auth.json"
        if auth_file.exists():
            auth_file.unlink()
        _api = _new_api()
        _login = {"status": "idle", "qr": None, "message": ""}
        _cache = {"devices": [], "updated_at": None, "error": None, "refreshing": False}
    return {"status": "ok"}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    print(f"米家设备状态看板: http://localhost:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
