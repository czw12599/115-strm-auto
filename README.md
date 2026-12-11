# 115-strm-auto

自动找 115 网盘最新生成的目录树（文件名带时间戳，如
`根目录20261211152900_目录树.txt`），按里面的路径和文件名生成 STRM 文件，
内容指向 AList 直链，供 Emby 扫描播放。不用手动把目录树改名。

## 原理

1. 通过 AList 接口列出 115 挂载根目录，自动挑最新的一份 `*_目录树.txt`
2. 下载并解析目录树，按媒体文件路径在本地生成同名 `.strm`
3. STRM 内容为 AList 直链：`{ALIST_URL}/d{挂载路径}/{文件路径}`
4. 面板手动选择目录树生成，增量写入、自动删除已不存在的 STRM

## 部署

前提：AList 已挂载 115 网盘，并关闭签名（全局设置与存储设置两处）；
115 根目录已生成目录树。

```bash
mkdir -p 115-strm-auto/strm && cd 115-strm-auto
# 把 docker-compose.yml 放到当前目录，按实际修改 ALIST_URL / ALIST_MOUNT / 卷路径
docker compose up -d
```

镜像：`ghcr.io/czw12599/115-strm-auto:latest`
（国内拉取可用南大镜像加速 `ghcr.nju.edu.cn/czw12599/115-strm-auto:latest`）

## docker-compose.yml

```yaml
services:
  115-strm-auto:
    image: ghcr.nju.edu.cn/czw12599/115-strm-auto:latest
    container_name: 115-strm-auto
    restart: unless-stopped
    ports:
      - "3200:3200"
    environment:
      ALIST_URL: "http://192.168.110.200:5244"
      ALIST_MOUNT: "/115网盘"
      EXCLUDE_LEVELS: "1"
      DELETE_ABSENT: "1"
      TZ: "Asia/Shanghai"
    volumes:
      - /vol2/1000/本地strm/115网盘:/data
```

把上面内容保存为 `docker-compose.yml`，按实际修改 `ALIST_URL`、`ALIST_MOUNT`
和卷路径后执行 `docker compose up -d`。面板地址 `http://<飞牛IP>:3200`。

## 一键拉取 / 更新镜像

```bash
docker pull ghcr.nju.edu.cn/czw12599/115-strm-auto:latest
```

拉完删除旧容器，在项目里重新启动即为新版；面板标题下显示版本号，可确认是否更新成功。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `ALIST_URL` | `http://192.168.110.200:5244` | AList 地址 |
| `ALIST_MOUNT` | `/115` | 115 在 AList 中的挂载路径 |
| `ALIST_TOKEN` | 空 | AList 没开 guest 时填令牌 |
| `STRM_DIR` | `/data` | STRM 输出目录 |
| `INTERVAL_MIN` | `0` | 定时同步间隔分钟，0 为不定时，面板手动生成 |
| `EXCLUDE_LEVELS` | `1` | 生成路径去掉目录树前几层 |
| `DELETE_ABSENT` | `1` | 删除目录树里已不存在的 STRM |
| `MEDIA_EXTENSIONS` | 常见音视频 | 媒体后缀，逗号分隔 |

Emby 媒体库指向 STRM 输出目录即可。

## 面板

浏览器打开 `http://<飞牛IP>:3200`，可查看状态并手动点击「立即生成 STRM」。
