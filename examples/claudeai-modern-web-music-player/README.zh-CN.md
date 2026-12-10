<div align="right">

[English](README.md) · **简体中文**

</div>

# 声轨 · Soundtrack

一个基于 [musicdl](https://github.com/CharlesPikachu/musicdl) 的现代化音乐 **搜索 / 下载 / 播放器**（Web 界面）。
首次打开时默认选中所有已接入的音乐源，包括网易云、QQ、酷狗、千千、喜马拉雅、荔枝 FM、懒人听书、Apple Music 和街声等。在顶部「音乐源」中可以按中英文名称筛选、全选或清空。浏览器会记住手动选择。

## 为什么不会卡死

musicdl 的搜索很慢，因为它会为**每一条结果**实时解析真正的音频直链（多次网络往返）。
如果直接 `music_client.search()` 同步等待，界面会一次性卡住十几到几十秒。本项目用了几个手段规避：

- **逐条流式返回**：后端直接驱动 musicdl 的 `_search`，监听它内部边解析边追加的结果列表，
  每解析出一首就通过 SSE（Server-Sent Events）立刻推给前端 —— 结果是逐条浮现，而不是整页等待。
- 搜索按并发上限分批运行。单个源超时或取消时，后端回收对应的子进程，已返回的结果可以继续使用。
- 直链曲目通过支持 Range 的后端代理播放。Apple Music、街声和 YouTube 使用站内嵌入的平台播放器，播放范围取决于平台、地区和用户在该平台的登录状态。可通过底部按钮手动切歌。
- **下载实时进度**：分块下载，实时显示已下载 MB 与速度。

## 运行

```bash
# 从本仓库根目录运行
python -m pip install setuptools wheel
PYTHONPATH=. python -m pip install --no-build-isolation . -r examples/claudeai-modern-web-music-player/requirements.txt
cd examples/claudeai-modern-web-music-player
python app.py
# 浏览器打开 http://127.0.0.1:5000
```

可用 `PORT=8080 python app.py` 指定端口。下载的文件保存在 `downloads/<源>/` 下。

服务器上的 Docker 镜像、GitHub Actions 发布流程和故障恢复步骤见[生产部署说明](deploy/README.md)。

## 账号与歌单

访客可以搜索和播放音乐。注册后自动登录，点击搜索结果的心形按钮可收藏歌曲，也可以把同一首歌加入多个自建歌单。在「我的音乐」中可以管理收藏和歌单。同一账号在不同设备登录同一台服务器时，可以看到相同的音乐库。

账号、登录会话、收藏和歌单保存在示例目录的 `instance/player.sqlite3`。部署时可以用 `MUSICDL_DB` 指向持久化目录中的数据库文件。通过 HTTPS 反向代理提供服务时，保留原始 Host，并设置 `MUSICDL_COOKIE_SECURE=1`。收藏记录保存歌曲信息，播放时会向原音乐源重新获取音频地址。

> ⚠️ 需要能正常访问各音乐平台的网络环境。本工具仅供学习研究，请尊重版权与各平台条款。

## 使用

- 首页展示所选平台已接入的公开歌单或榜单。点封面查看曲目，点歌名可在站内播放。仅支持关键词搜索的平台也列在音乐源选择器中。
- 顶部输入关键词搜索，结果逐条流式出现。
- 双击曲目可播放。提供直链的结果另有下载按钮；内嵌曲目的播放控件由平台提供。
- 底部播放条：上一首 / 播放暂停 / 下一首、进度拖动、音量、实时频谱。
- 「词」按钮打开同步歌词面板；右下角按钮打开下载列表。
- 快捷键：空格播放/暂停，`Alt+←/→` 上一首/下一首。

## 结构

```
app.py             Flask 后端：流式搜索(SSE) / 音频代理(Range) / 封面代理 / 下载进度(SSE)
static/index.html  界面结构
static/style.css   视觉样式（深色"录音棚"主题）
static/app.js      前端逻辑：流式渲染 / Web Audio 频谱 / 同步歌词 / 下载
```

## 调整

`player_sources.py` 管理搜索源、并发和超时：

- `SOURCE_NAMES` 定义已接入 Web 播放器的源。`discovery.py` 注册有首页歌单或榜单的源。
- `SEARCH_SIZE_PER_SOURCE` —— 每个源尝试解析的歌曲数（越大越慢）。
- `PER_SOURCE_TIMEOUT` —— 单源超时秒数。

平台没有返回可播放地址时，可在其他选中的源搜索同一首歌。新平台需接入浏览器支持的音频格式或平台官方嵌入播放器。

## 致谢

基于 [CharlesPikachu/musicdl](https://github.com/CharlesPikachu/musicdl) 构建。
