# 米家设备状态看板

一个本地运行的网页，扫码授权后实时展示米家设备状态。**只读，不含任何控制指令**。
如需控制功能，请转到control分支。https://github.com/mirageh3/Mijia-Dashboard/tree/control

## 运行（依赖全自动安装，无需手动 pip）

- **Windows**：双击 `start-windows.bat`（或 `一键启动.bat`，两者功能相同；英文名版本避免部分解压工具中文乱码）
- **Mac / Linux**：终端执行 `chmod +x start.sh && ./start.sh`

脚本会自动检测缺失的依赖、一次性装齐，然后启动服务。即使直接运行 `python server.py`，缺失依赖时它也会自动安装并重启，不需要逐个看报错手动装。

浏览器打开 http://localhost:8765 ，点击"用米家 APP 扫码"，手机上确认授权即可。

授权数据保存在 `data/auth.json`，扫码一次后多个月内无需重复扫码（token 自动刷新）；失效后页面会重新出现二维码。

## 首页分组与自定义设置

- 设备按米家账号中的**家庭 → 房间 → 设备**三级树状层级展示（未分配房间的设备归入"未分配房间"，共享设备单独一组）。房间归属来自家庭的 `roomlist[*].dids`——**设备本身不带 room_id 字段**。
- 首页与设置菜单中的家庭、房间标题均可**点击折叠 / 展开**（默认全部展开）。
- 在线状态取自米家设备自带的 **`isOnline` 字段**，不再用属性读取结果推断——云端缓存即使设备离线也可能返回成功值。

右上角 **⚙ 设置** 进入**独立设置页面**（不再是弹窗），五个子菜单各自有独立 URL，按需加载，不在一个页面里全部加载：

| URL | 设置项 | 作用 |
|---|---|---|
| `/settings` | 设置概览 | 五个子项的入口 |
| `/settings/devices` | 选择首页显示的设备 | 按家庭 / 房间勾选，带**全选 / 全不选**按钮 |
| `/settings/pinned` | 置顶设备 | 置顶区单独显示，同时保留在原房间分组 |
| `/settings/size` | 卡片大小 | 小（收起显示 3 项）/ 中（5 项）/ 大（12 项且加宽） |
| `/settings/order` | 设备卡片排序 | **拖动**调整设备顺序 |
| `/settings/fields` | 字段显示顺序 | 按型号**拖动**属性字段，靠上的收起时优先可见 |

首页卡片在 **✎ 编辑布局** 模式下也能直接置顶、改尺寸、拖动排序、拖动字段，操作即时保存到同一份配置。置顶区还会出现"每排显示 N 张卡片"的下拉（1–6 个或自动），**只影响置顶区宽度**，房间分组的卡片布局不变。每个房间标题下也有独立的"本房间每排显示"下拉，按"家庭 / 房间"分别保存，各房间互不影响。

## 故障排查

扫码后界面无数据时，在浏览器打开 `http://localhost:8765/api/debug`，会返回：

- `auth_file_exists` / `has_serviceToken`：凭证是否完整落盘
- `homes_count` / `devices_count`：米家账号是否读到了家庭和设备
- `rooms_sample`：每个家庭的房间列表及房间内设备数量（房间归属的数据来源）
- `devices_sample`：看板解析后的家庭 / 房间归属；`raw_devices_sample` 是米家原始设备字段
- `*_error`：具体报错内容

同时运行服务的终端窗口会打印 `[看板] 读取设备失败` 的完整堆栈，把这两项内容发出来即可定位。

## 说明

- 数据来源：mijiaAPI 通过米家云接口读取属性（`datasource=1`，云端缓存值）。刷新间隔默认 15 秒，改 `server.py` 里的 `REFRESH_SECONDS` 即可。
- 设备属性自动识别：根据每台设备的 `spec_type` 从 miot-spec.org 拉取规格，缓存在 `data/` 目录，只读取标记为可读的属性。
- 支持家庭内设备 + 共享设备；卡片默认展开 5 项，点"展开全部"看完整属性。
- 布局自适应，手机浏览器同样可用。

## 安全

- 后端只调用 `get_devices_list`、`get_devices_prop` 等读取接口，**没有** `set_devices_prop`、`run_action`、`run_scene` 等写操作。
- `auth.json` 等同于账号凭证，不要外传或提交到代码仓库；`data/` 目录已加入 `.gitignore`。
- 建议只在自己的电脑/家庭内网运行，不要直接暴露到公网。

## 目录

```
start-windows.bat      Windows 一键装依赖并启动（英文名）
一键启动.bat           Windows 一键装依赖并启动（中文名）
start.sh              Mac / Linux 一键装依赖并启动
server.py             后端服务 + API（自带依赖自检）
static/index.html      首页（看板 + 编辑布局）
static/settings.html   设置页框架（独立 URL）
static/settings/*.html 五个子菜单页面片段
demo.html             离线界面演示（双击即可查看，不需要后端）
data/auth.json        扫码授权凭证（运行时生成）
data/*.json           设备规格缓存（运行时生成）
```
