# kanju-proxy Python 版移植架构（目标：Altare Python 容器，与 komari 共存）

## 约束
- 容器镜像 yolks:python_3.14，无 Node，无第三方 pip 包（用标准库）
- 端口：33818=komari（不动），33847=看剧聚合（已分配）
- app.py 里加线程启动，komari 的 main() 一行不动

## 目录（部署到容器 /home/container/kanju/）
```
kanju/
  server.py          # 主 HTTP server（我负责）
  upstream.py        # 签名+上游客户端（子agent）
  accounts_pool.py   # 账号池（子agent）
  cms.py             # CMS采集（子agent）
  codec.py           # 编码嗅探（子agent）
  relay.py           # 媒体中继（子agent）
  lines.py           # 线路解析（子agent）
  imgproxy.py        # 海报代理（我负责，简单）
  data/              # accounts.json 等运行时数据
  public/            # 前端静态（直接复制原项目）
```

## API 契约（前端只认这些，必须精确）
- GET  /api/health                 -> {ok,ts,upstream,accounts}
- GET  /api/home?cursor=           -> {ok,sections:[{id,title,subtitle,type,cards:[{id,title,kind,year,area,remarks,poster,heat,playable,playState,groups}]}],nextCursor,sourceStatuses}
- GET  /api/rank?kind=&genre=&limit= -> {ok,kind,genre,items:[卡片]}
- GET  /api/search?q=&page=&limit= -> {ok,keyword,items:[卡片],suggest,pagination,sourceStatuses}
- GET  /api/movie/:id 或 ?id=      -> {ok,movie:{...},episodes:[],episodeCount,variants,seasons,playbackGroups}
- GET  /api/episodes/:id?offset=   -> {ok,episodes:[],pagination}
- GET  /api/play/:token?mid=&ep=   -> {ok,url,kind,provider,lines:[],...}
- GET  /api/probe?url=             -> {ok,url,...}
- GET  /api/cms/home|search|detail|play|sites
- GET  /api/accounts               -> {ok,accounts:[],...}
- POST /api/accounts/refresh
- GET  /api/session, POST /api/session/switch
- GET  /api/danmaku?episode=&from=&to=
- GET  /relay/:token               -> 媒体中继（Range/referer/m3u8重写）
- GET  /img/:token?b64=1           -> 海报代理
- POST /api/hb                     -> {ok,ts}
- 静态：/ /style.css /app.js 等 -> public/

## 卡片字段归一化（关键，前端 cardHtml 读这些）
upstream 给 poster_url/content_kind -> 前端读 poster/kind
同 title+year 去重，优先有 poster 的

## 数据文件
- data/accounts.json = {"accounts":[],"nextId":1}
- 无账号时首页/排行可访问，播放失败（需补号）
