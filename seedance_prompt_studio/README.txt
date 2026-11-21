Seedance Prompt Studio（本地版）
================================

功能
----
1. 商品资料录入：填写商品名称、选择类目，然后在“我的提示词”一栏里写清楚商品外观、真实卖点、目标用户、使用场景、痛点、价格和必须避免的内容（一栏写完，不再拆分多个字段）。
2. 参考素材：最多 9 张图片（JPEG / PNG / WebP，单张建议不超过 6 MB）和最多 3 段视频（MP4 / WebM / MOV，单段建议不超过 20 MB），提交 KOKO 任务时作为参考图 / 参考视频。
3. DeepSeek 母提示词裂变：支持 10 / 20 / 30 / 50 / 100 条；先粘贴一条母提示词，每条结果都会单独调用一次 DeepSeek API，以母提示词为首要依据进行创意裂变，保留核心主题、商品事实和硬性限制，变化钩子、场景、动作、镜头顺序、运镜和表达方式，并参考已有结果避免重复。
4. 提示词编辑、复制、多选、删除、TXT / CSV 导出。
5. 视频生成支持两个服务商，可在「视频生成中心 → 服务商」切换：
   - KOKO OpenAPI：按条扣积分，批量提交、查询、下载成片。
   - NonLinear（nonlinear.diy）：按秒扣 credits，支持先「报价」确认花费，提交时冻结、成功才扣、失败退款。
6. 提示词 AI 接口与视频接口相互独立：提示词生成使用 DeepSeek，视频生成使用 KOKO 或 NonLinear。

NonLinear 接入说明
------------------
- API Base：https://nonlinear.diy/api，文档：https://nonlinear.diy/developers
- 密钥与团队池建议统一在服务端配置（见下一节）；未配置时可在「接口设置 → NonLinear」粘贴 nl_live_... 密钥，点「查询余额」加载可用模型。
- 提示词长度：没有全局 2000 字符限制了，改为**按模型上限**校验，上限读取自模型列表的 `max_prompt_chars`（如 Seedance 2.0 系列 30000、Seedance 2.5 6000、MiniMax H3 7000、Wan 3.0 20000、Wan 3.0 Beta / Alpha 5000）。提示词卡片显示「当前字数 / 该模型上限」，超限标红；切换模型后会自动重算。
- 提交时若选中的提示词超过当前模型上限，会弹窗列出超限条目并询问是否用 DeepSeek 自动压缩到上限内；选择取消即中止提交，不会向上游发起请求。压缩保留商品事实、镜头顺序与时长结构，压得过短会自动再扩写回细节。
- 「压缩超限提示词」按钮：按当前所选模型的上限，手动压缩选中且超限的提示词；未选择 NonLinear 模型时不可用。
- 若服务商元数据里没有 `max_prompt_chars`（或没有上限），工具不拦截，由上游决定。
- 不能把一条提示词拆成多批提交：每次生成只接受一条提示词，拆开只会得到多段互不连贯的视频，而不是更长的成片。要么压缩提示词，要么改用 KOKO（上限 8000 / 15000 字符）。
- 模型列表来自 GET /models（只显示 kind=video 且 available 的模型），单价是 credits/秒，时长为该模型允许的秒数区间。
- 分辨率、画面比例、参考素材上限都从模型的 pricing 元数据读取：pricing.resolutions 决定可选分辨率，每个分辨率的 sizes 决定可用比例，max_images / max_videos 决定素材上限。
- 若模型没有 pricing 元数据（分辨率固定，如 seedance / minimax-h3），分辨率下拉会锁定为「模型默认分辨率」，提交时不会发送 resolution，避免被上游忽略或报错。
- 分辨率会直接影响花费（例：wan30-720p 5 秒 480p=25、720p=40、1080p=89 credits），切换后会自动重新报价。
- 「报价（先看花费）」调用 POST /quote，返回本次冻结 credits、账户余额、是否够付、预计耗时；切换时长/比例/分辨率会自动重新报价。
- 提交走 POST /generations，查询走 GET /generations/{id}，成片地址在返回的 assets[].url，下载时会自动拼成完整 https 地址。
统一 NonLinear Key 与团队积分池（推荐，多人共用一把）
-------------------------------------------------
1. 在 server_config.json 中填写：
     "nonlinear_api_key": "nl_live_...",
     "nonlinear_org_id": "<团队 UUID，可留空>"
   然后重启服务；启动窗口会显示 "Unified NonLinear key: configured (org pool …)"。
2. 之后所有使用者打开页面即可直接选模型、报价、提交，浏览器里不需要填 Key 和团队 ID。
3. 也可用环境变量覆盖（优先级更高）：SPS_NL_KEY / SPS_NL_ORG。
4. 统一 Key 只存在服务端，不会下发到浏览器；/api/nl/config 只返回「是否已配置」和团队 ID。
5. 个人若填写自己的 Key / 团队 ID，会覆盖服务端配置（仅存在页面内存）。
6. 用 /api/nl/credits 查到的永远是「个人余额」，团队池余额通过报价接口返回，界面会同时显示两者。

参考素材：NonLinear 需要先上传（POST /uploads）拿到 asset id 再随参数提交，因此 API Key 必须带 library 权限；没有该权限时工具会明确提示，不会扣费（可移除参考素材改用纯文字生成）。
- 中文提示词可直接使用；Seedance 系列上限见各模型说明，超出会由接口返回错误。
- 密钥只存在页面内存，不写入项目文件；两个服务商的 Key 互不影响。

启动（macOS）
-------------
1. 解压整个文件夹。
2. 双击 start_mac.command。
3. 启动窗口会打印本机地址、局域网地址和访问密码，把局域网地址发给同事即可。
4. 关闭时回到启动窗口按 Control + C。

启动（Windows）
---------------
1. 解压整个文件夹。
2. 双击 start_windows.bat。
3. 启动窗口会打印本机地址、局域网地址和访问密码，把局域网地址发给同事即可。
4. 关闭命令窗口即可停止服务。

局域网共享与访问密码
--------------------
- 服务默认监听 0.0.0.0:8765，同一局域网的设备都能通过 http://<你的内网IP>:8765 打开。
- 首次启动会在程序目录生成 access_code.txt（随机访问密码），并打印在启动窗口；修改后重启生效。
- 也可用环境变量指定，优先级高于文件：
    set SPS_PASSWORD=你的密码      (Windows)
    export SPS_PASSWORD=你的密码   (macOS / Linux)
- 想只允许本机使用：set SPS_HOST=127.0.0.1 后启动。
- 端口可改：set SPS_PORT=9000。
- 登录后会话保存在 HttpOnly Cookie 中，有效期 12 小时；「接口设置 → 退出登录」可立即结束会话。
- 同一 IP 60 秒内连续输错 10 次会议被临时锁定（返回 429），稍等即可。
- 首次对外访问若被拦截，需要放行 Windows 防火墙（管理员 PowerShell）：
    netsh advfirewall firewall add rule name="Seedance Studio 8765" dir=in action=allow protocol=TCP localport=8765
  删除规则：netsh advfirewall firewall delete rule name="Seedance Studio 8765"

安全提示
--------
- 服务走的是 HTTP，不是 HTTPS。同一局域网内的其他人理论上可以嗅探到请求内容，包括你填写的 API Key 和提交的提示词。只在自己信任的网络里使用，不要接到公共 WiFi 后对外开放。
- API Key 只存在各自浏览器的页面内存里，刷新页面即失效，不会写入服务器文件；因此每个使用者都用自己的 Key，消耗各自的额度。
- 参考素材和提示词会经本机服务转发到 KOKO / DeepSeek，属于第三方 API 调用，请确认符合这两家的数据处理条款。
- 生成的视频落在运行服务的电脑的 downloads 目录，已登录的用户都能通过 /downloads/ 下载。

依赖
----
仅需要 Python 3.9+，不需要 pip 安装第三方库。界面为单页 HTML，无构建步骤。

KOKO API 配置
-------------
1. 登录 https://wutuobang.kokoaii.top/ 创建 API Key（koko_live_...）。
2. 在软件“接口设置”中粘贴 KOKO API Key。
3. 点击“测试 KOKO API”，读取当前账号可用模型与实时价格。
4. API Base URL：https://pay.kokoai.online/openapi/v1
5. 官方文档：https://pay.kokoai.online/docs/SEEDANCE-OPENAPI.md

密钥仅在当前页面内存中使用，不写入项目文件或日志；刷新页面后需要重新输入。
模型价格、开放状态和折扣以 API Key 实时调用 GET /models 返回为准。

本工具支持的模型与参数（与 GET /models 对齐，实际以接口返回为准）：

  模型              时长          分辨率       画面比例                      参考图
  koko-sd20         4–15 秒       480p / 720p  16:9 / 9:16 / 1:1 / 4:3 / 3:4   最多 9 张
  koko-sd20-fast    4–15 秒       480p / 720p  16:9 / 9:16 / 1:1 / 4:3 / 3:4   最多 9 张
  dp-sd20           5 / 15 秒     720p         16:9 / 9:16 / 1:1               最多 9 张

- 提交页的时长、比例、分辨率选项会随所选模型自动调整，本地后端提交前也会再次校验。
- 参考积分（10 积分 = 1 元，实际以账号实时价格为准）：koko-sd20 15、koko-sd20-fast 12、dp-sd20 25。
- 生成音频、水印等参数 KOKO OpenAPI 暂未提供，工具中不再显示对应开关。
- 提示词上限：dp-sd20 8000 字符，koko-sd20-fast 15000 字符；koko-sd20 以接口返回为准。

DeepSeek 母提示词裂变
---------------------
1. 在“创意与提示词”页面顶部粘贴一条母提示词。
2. 设置本次裂变数量、时长、比例等参数。母提示词中明确写出的时长、语言、市场、风格和格式优先级高于界面默认值。
3. 点击“生成提示词”。软件会对每条结果单独发起一次 DeepSeek API 请求，不提供本地模板生成的旁路。
4. 页面会显示 DeepSeek 生成进度；单条失败会显示错误原因，不会伪装成成功结果。
5. 建议先设置 2-3 条测试，检查裂变方向符合预期后再批量生成。

统一 DeepSeek Key（推荐，多人共用一把）
---------------------------------------
1. 复制 server_config.example.json 为 server_config.json（与 app.py 同目录，已加入 .gitignore）。
2. 填写 deepseek_api_key，可选改 deepseek_endpoint / deepseek_model，然后重启服务。
3. 配置后为强制生效：所有人生成提示词都会使用服务器统一 Key、接口地址与模型，浏览器里填写的 DeepSeek Key / 地址 / 模型会被忽略且不可编辑。
4. 也可用环境变量覆盖（优先级高于文件）：SPS_DEEPSEEK_KEY / SPS_DEEPSEEK_ENDPOINT / SPS_DEEPSEEK_MODEL。
5. 统一 Key 只在服务端使用，永远不会下发到浏览器；日志不打印 Key。
6. 未配置统一 Key 时，个人可在「接口设置」填写自己的 Key（仅存在页面内存）。

默认接入 DeepSeek 官方 Chat Completions：https://api.deepseek.com/chat/completions，模型 deepseek-flash（关闭思考模式，要求 JSON 输出）。

参考图 / 参考视频
-----------------
- 图片：JPEG / PNG / WebP，单张客户端限制 6 MB，最多 9 张。
- 视频：MP4 / WebM / MOV，单段客户端限制 20 MB，最多 3 段；仅 koko-sd20 与 koko-sd20-fast 支持参考视频，dp-sd20 不支持。
- 素材以 Base64 随创建任务请求发送（image_urls / video_urls），请求体上限 70 MB，参考素材总量限制 55 MB；超出会直接返回错误，不会提交计费任务。
- 素材解析后如需调整，可在缩略图上点 × 单独移除，不会清空其他素材。
- 若素材包含真人脸部，需遵守 KOKO / 上游平台对真人素材及授权的相关规定。

本地数据
--------
- 商品资料、提示词和任务记录保存在浏览器 localStorage；API Key 不保存。
- “我的提示词”一栏是裂变时唯一的商品事实来源；旧版本保存的分散字段会在打开时自动合并进这一栏。
- 生成的视频保存在本目录 downloads 文件夹。
- 支持导出 / 导入项目 JSON，建议定期导出备份。
- 清空本地项目会同时清除商品资料、参考图和任务记录。

排错
----
- 浏览器无法打开：确认启动窗口仍在运行，地址为 http://127.0.0.1:8765。
- macOS 无法双击启动：右键 start_mac.command → 打开；或在终端执行 python3 app.py。
- 401 INVALID_API_KEY：检查 API Key 是否有效、是否已停用。
- 402 INSUFFICIENT_POINTS：账号积分不足，提交前请先充值。
- 400 INVALID_DURATION / INVALID_RATIO / INVALID_RESOLUTION：所选参数与模型不匹配，按页面选项重新选择。
- 400 INVALID_PROMPT：提示词为空或超过该模型上限，精简后重试。
- 400 INVALID_REFERENCE_MEDIA：参考图数量、格式或体积不符合要求。
- 402 INSUFFICIENT_POINTS / NonLinear 余额不足：先充值或在「报价」里换成更便宜的模型/更短时长。
- NonLinear 403 `API key lacks the library scope`：该 Key 没有上传权限，生成参考素材需要到控制台重新创建带 library 权限的 Key，或先移除参考素材。
- NonLinear 400 `unknown model`：模型 ID 失效或未开放，点「查询余额」重新加载模型列表。
- NonLinear 团队池相关报错（`forbidden` / `not a member`）：确认团队 ID 正确且当前 Key 属于该团队成员；也可清空团队 ID 改回个人余额计费。
- NonLinear 503 `upstream_route_unavailable`（上游生成线路不可用）：该模型背后的供应商通道临时不可用，换一个模型重试即可；这类请求未被受理，失败的任务会退回冻结的 credits。
- Wan 3.0 系列（`wan-3.0` / `wan-3.0-ref`，旧 ID 为 `wan30-*`）目前不可用：提交直接被上游拒绝 `503 model_not_found: No available channel for model wan3.0-video`；此前带参考素材时还会在生成阶段失败（`generation_failure_unclassified`，卡在 27%）。需要参考素材请用 `seedance-2.5-flash-alpha-ref`（5 credits/秒）、`seedance-2.0-fast-ref`（8 credits/秒）或 `minimax-h3-ref`（2 credits/秒）。工具在选中 Wan 3.0 时会先弹窗提醒。
- 上游模型 ID 会整体改名（如 `wan30-720p` → `wan-3.0`、`seedance25-720p` → `seedance-2.5`）。改名后旧 ID 一律 `unknown model` / `model_not_found`，这时刷新页面（Ctrl+F5）并重新加载一次模型列表即可。
- NonLinear 400 `the prompt is N characters; X accepts at most M`：说明提示词超过该模型上限，工具通常会在提交前拦下；若换了模型仍出现，按返回的 M 手动精简或点「压缩超限提示词」。
- 429 RATE_LIMITED：单个 Key 超过每分钟 120 次请求，稍后重试。
- 任务失败：查看任务卡片中的 failure_reason；失败任务 KOKO 会自动退款。
- 任务报错现在会**完整显示**在任务卡片里（不再截断），点击报错文字即可复制「模型 / 任务 ID / 状态 / 完整上游原文」，方便反馈问题；查询失败的原因也会写进卡片。
- 服务端日志（启动窗口 / 重定向的 stdout）会输出 `[upstream] ... -> HTTP 4xx/5xx | 上游原文`，只记录状态与错误详情，不记录 API Key。
- 显示「生成失败 · 子任务 N」且原因是「模型没有按要求返回 JSON」：DeepSeek 偶尔会在 JSON 末尾多写一个逗号、或在字符串里写裸换行。工具现在会自动容错（去掉多余逗号、转义裸换行、剥离代码块和多余说明），仍解析不出时会对该条自动重试一次；连续两条都失败才会显示失败。
- 查询 / 提交时报 `[WinError 10061] 由于目标计算机积极拒绝，无法连接`（如「无法连接 NonLinear API」）：这不是上游故障，而是本机代理（v2rayN / Clash / sing-box 等）重启或换了端口后，服务进程还在用旧的代理地址。`app.py` 的 `open_url()` 每次请求都重新读取系统代理，所以现在换节点不必重启服务；若仍出现，先确认系统代理端口（Windows：设置 → 网络和 Internet → 代理）与代理软件监听端口一致，再重启本服务。
- 排错优先级：同一次故障里如果多个不同域名同时连不上，先查本机网络与代理，不要先去怀疑某个上游 API。
- 403 Cross-origin：请通过 http://127.0.0.1:8765 打开页面，不要用其他站点跨来源调用本地接口。