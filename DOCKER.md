# Docker 版（基于 v2.0.0）

容器内已安装全部 Python 依赖，无需在宿主机装 Python 或 pip。

## 运行

```bash
# 在项目目录执行
docker compose up -d --build
```

浏览器打开 `http://localhost:8765`，点右上角 ⚙ 扫码授权即可。

## 数据持久化

`docker-compose.yml` 把宿主机的 `./data` 挂到容器的 `/app/data`，里面保存：

- `auth.json`：扫码授权凭证
- `config.json`：首页显示偏好
- 设备规格缓存 JSON

**容器重建、镜像升级都不会丢登录态和设置**。首次运行前目录不存在时 Docker 会自动创建。

## 常用命令

```bash
docker compose logs -f            # 查看日志（含扫码/刷新状态）
docker compose restart            # 重启
docker compose down               # 停止并删除容器（data 目录保留）
docker compose up -d --build      # 重新构建并启动
docker compose ps                 # 查看状态
```

## 自定义端口

改 `docker-compose.yml` 里的端口映射，例如改成 9000：

```yaml
ports:
  - "9000:8765"
```

容器内部仍监听 8765，不用改其他配置。

## 注意事项

- 镜像基于 `python:3.12-slim` 并安装了 `tzdata`，时区设为 `Asia/Shanghai`。米家 API 对时区和系统时间敏感，不要去掉这部分。
- 如果以后升级了 mijiaAPI 依赖，先在非 Docker 环境验证，再改 `requirements.txt` 重建镜像。
- 本容器只在本地/内网使用，不要把 8765 端口直接暴露到公网。
