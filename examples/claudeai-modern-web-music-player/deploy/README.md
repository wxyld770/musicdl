# 声轨生产部署

线上入口为 [music.5iyeji.xyz](https://music.5iyeji.xyz)。CentOS 主机使用 Nginx 终止 HTTPS，代理到 `127.0.0.1:5082`。systemd 的 `soundtrack.service` 运行本地 Docker 镜像 `soundtrack:production`。镜像内使用 Python 3.12 和 Gunicorn，单进程、多线程运行，以便播放与下载请求能读到同一份内存状态。

## 发布

GitHub Actions 的 [Soundtrack 工作流](../../../.github/workflows/soundtrack.yml) 验证前端脚本和发布工具，构建 Linux AMD64 镜像，在容器中运行测试并检查 `/api/sources`。合并到 `master` 后，CI 将通过测试的 `soundtrack:<提交 SHA>` 导出为 `<提交 SHA>.tar.gz`，作为 `soundtrack-<提交 SHA>` 产物保存 7 天。

生产环境配置如下。

| GitHub 设置 | 值或用途 |
| --- | --- |
| 仓库 Actions 变量 `DEPLOY_ENABLED` | `true` 时发布 |
| Environment `production` | 仅允许 `master` 分支 |
| 环境变量 `SSH_HOST`、`SSH_PORT`、`SSH_USER` | `43.108.47.201`、`22`、`soundtrack-deploy` |
| 环境 secrets `SSH_PRIVATE_KEY`、`SSH_KNOWN_HOSTS` | 专用发布私钥、已核对的服务器 SSH 主机公钥 |

部署作业核对当前 `master`，将镜像包上传到 `/var/lib/soundtrack-deploy/incoming/`。部署账号通过 sudo 调用 `/usr/local/sbin/soundtrack-release`，传入提交 SHA 和压缩包 SHA-256。脚本校验压缩包，切换镜像并检查本机接口；工作流随后检查公网接口。

## 数据与主机配置

账号、会话、收藏和歌单持久化在宿主机 `/var/lib/soundtrack/player.sqlite3`，下载文件在 `/var/lib/soundtrack/downloads/`。备份数据库可使用 SQLite 的在线备份命令，下载文件单独备份。容器运行 UID/GID 由 `/etc/sysconfig/soundtrack` 的 `SOUNDTRACK_UID`、`SOUNDTRACK_GID` 指定，该身份需要能写入数据目录。

抖音搜索默认匹配已收录作品，也支持直接粘贴公开视频的分享链接。要把关键词搜索扩展到 Brave 已索引的抖音公开视频，可将已开通 Web Search 的 API 密钥放入宿主机 `/var/lib/soundtrack/brave-search.key`，限制为仅服务账号可读。自行启动应用时也可设置 `BRAVE_SEARCH_API_KEY`。可播放范围以抖音官方播放器对每个作品的授权为准。

修改发布脚本或服务单元后，管理员从**已核对版本的仓库文件**更新服务器配置。在服务器上进入本示例的 `deploy/` 后执行：

```bash
sudo install -o root -g root -m 0755 update.sh /usr/local/sbin/soundtrack-release
sudo install -o root -g root -m 0644 soundtrack.service /etc/systemd/system/soundtrack.service
sudo systemctl daemon-reload
sudo systemctl restart soundtrack
curl -fsS http://127.0.0.1:5082/api/sources
```

Nginx 的域名、证书路径和 SSE 转发配置见 [nginx.conf](nginx.conf)。修改现有站点后执行 `sudo nginx -t`，通过后执行 `sudo systemctl reload nginx`。

## 重跑与恢复

- **重跑当前版本**。在 Actions → Soundtrack 中选择当前 `master` 的运行并重跑失败作业。若产物已过期，通过 Run workflow 选择 `master` 重新构建。若 `master` 已有更新的提交，旧运行会跳过部署。
- **排查发布失败**。查看 Actions 的首个失败步骤，并在服务器运行 `sudo systemctl status soundtrack`、`sudo journalctl -u soundtrack -n 100`。分别请求 `http://127.0.0.1:5082/api/sources` 和 `https://music.5iyeji.xyz/api/sources` 以定位应用或代理故障。
- **恢复应用**。新镜像未通过本机健康检查时，发布脚本会恢复上一个镜像；首次部署失败时会停止该服务。若要恢复到更早版本，在 `master` 提交回退改动并走正常发布。紧急情况下，管理员也可将已知正常的发布包置于 incoming 目录，通过 `sudo /usr/local/sbin/soundtrack-release <40位提交SHA> <已核对的压缩包SHA256>` 激活，并复查公网接口。镜像回退保留宿主机上的数据。
